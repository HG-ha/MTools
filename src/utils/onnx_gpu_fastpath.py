# -*- coding: utf-8 -*-
"""Zero-dependency ONNX graph fusion & shape-specialized GPU/CoreML session acceleration.

Solves two critical video super-resolution & frame-interpolation bottlenecks:
1. Rewrites ONNX `PRelu(x, slope)` into CoreML-native `Relu(x) - Reshape(slope, [1,-1,1,1]) * Relu(0 - x)`
   so `realesr-animevideov3` and `realesr-general-x4v3` compile into 1 single Metal GPU partition
   instead of bouncing between GPU and CPU 18~35 times per tile.
2. Specializes dynamic symbolic input dimensions (`batch`, `height`, `width`) per shape with persistent
   `ModelCacheDirectory` so Apple Silicon Metal (`MLProgram` + `CPUAndGPU`) runs at full hardware speed.
"""

from __future__ import annotations

from pathlib import Path
import os
import struct
from typing import Any


def _read_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while val > 0x7F:
        out.append((val & 0x7F) | 0x80)
        val >>= 7
    out.append(val & 0x7F)
    return bytes(out)


def _field_bytes(field_no: int, data: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(data)) + data


def _field_varint(field_no: int, val: int) -> bytes:
    return _encode_varint((field_no << 3) | 0) + _encode_varint(val)


def _make_node(op_type: str, inputs: list[str], outputs: list[str], name: str) -> bytes:
    b = bytearray()
    for inp in inputs:
        b += _field_bytes(1, inp.encode("utf-8"))
    for out in outputs:
        b += _field_bytes(2, out.encode("utf-8"))
    b += _field_bytes(3, name.encode("utf-8"))
    b += _field_bytes(4, op_type.encode("utf-8"))
    return bytes(b)


def _make_int64_init(name: str, vals: list[int]) -> bytes:
    b = bytearray()
    b += _field_varint(1, len(vals))
    b += _field_varint(2, 7)  # TensorProto.INT64
    b += _field_bytes(8, name.encode("utf-8"))
    b += _field_bytes(9, struct.pack(f"<{len(vals)}q", *vals))
    return bytes(b)


def _make_f32_scalar_init(name: str, val: float) -> bytes:
    b = bytearray()
    b += _field_varint(2, 1)  # TensorProto.FLOAT scalar
    b += _field_bytes(8, name.encode("utf-8"))
    b += _field_bytes(9, struct.pack("<f", val))
    return bytes(b)


def _parse_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    pos = 0
    n = len(buf)
    fields: list[tuple[int, int, Any]] = []
    while pos < n:
        tag, pos = _read_varint(buf, pos)
        fno, wtype = tag >> 3, tag & 7
        if wtype == 0:
            v, pos = _read_varint(buf, pos)
            fields.append((fno, wtype, v))
        elif wtype == 2:
            ln, pos = _read_varint(buf, pos)
            fields.append((fno, wtype, buf[pos : pos + ln]))
            pos += ln
        elif wtype == 5:
            fields.append((fno, wtype, buf[pos : pos + 4]))
            pos += 4
        elif wtype == 1:
            fields.append((fno, wtype, buf[pos : pos + 8]))
            pos += 8
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wtype}")
    return fields


def _serialize_fields(fields: list[tuple[int, int, Any]]) -> bytes:
    out = bytearray()
    for fno, wtype, val in fields:
        if wtype == 0:
            out += _field_varint(fno, val)
        elif wtype == 2:
            out += _field_bytes(fno, val)
        else:
            out += _encode_varint((fno << 3) | wtype) + val
    return bytes(out)


def ensure_coreml_fused_onnx(model_path: Path) -> Path:
    """Return a sibling ONNX file with `PRelu` rewritten to CoreML-native ops if `PRelu` is present."""
    try:
        if not model_path.is_file() or model_path.stat().st_size > 64 * 1024 * 1024:
            # Giant inline-weight ONNX (>64 MB without external .data): check magic quickly or skip rewrite if no PRelu
            with model_path.open("rb") as f:
                raw_probe = f.read(min(model_path.stat().st_size, 8 * 1024 * 1024))
            if b"PRelu" not in raw_probe:
                return model_path
        raw = model_path.read_bytes()
        if b"PRelu" not in raw:
            return model_path

        fused_path = model_path.with_name(f".{model_path.stem}.cml_fused_v1.onnx")
        if fused_path.is_file() and fused_path.stat().st_mtime >= model_path.stat().st_mtime:
            return fused_path

        model_fields = _parse_fields(raw)
        new_model_fields = []
        replaced = 0
        for fno, wtype, val in model_fields:
            if fno == 7 and wtype == 2:  # ModelProto.graph
                g_fields = _parse_fields(val)
                new_g = []
                shape_name = "__mtools_prelu_1c11"
                zero_name = "__mtools_zero_f32"
                for gfno, gwtype, gval in g_fields:
                    if gfno == 1 and gwtype == 2:  # GraphProto.node
                        nf = _parse_fields(gval)
                        op = next((v.decode("utf-8", errors="ignore") for fn, wt, v in nf if fn == 4 and wt == 2), "")
                        if op == "PRelu":
                            inps = [v.decode("utf-8") for fn, wt, v in nf if fn == 1 and wt == 2]
                            outs = [v.decode("utf-8") for fn, wt, v in nf if fn == 2 and wt == 2]
                            if len(inps) == 2 and len(outs) == 1:
                                uid = f"__mtools_prelu_{replaced}"
                                replaced += 1
                                x, slope, y = inps[0], inps[1], outs[0]
                                for nd in (
                                    _make_node("Relu", [x], [f"{uid}_p"], f"{uid}_n1"),
                                    _make_node("Sub", [zero_name, x], [f"{uid}_nx"], f"{uid}_n2"),
                                    _make_node("Relu", [f"{uid}_nx"], [f"{uid}_nr"], f"{uid}_n3"),
                                    _make_node("Reshape", [slope, shape_name], [f"{uid}_s4"], f"{uid}_n4"),
                                    _make_node("Mul", [f"{uid}_nr", f"{uid}_s4"], [f"{uid}_sn"], f"{uid}_n5"),
                                    _make_node("Sub", [f"{uid}_p", f"{uid}_sn"], [y], f"{uid}_n6"),
                                ):
                                    new_g.append((1, 2, nd))
                                continue
                    new_g.append((gfno, gwtype, gval))
                if replaced > 0:
                    new_g.append((5, 2, _make_int64_init(shape_name, [1, -1, 1, 1])))
                    new_g.append((5, 2, _make_f32_scalar_init(zero_name, 0.0)))
                new_model_fields.append((7, 2, _serialize_fields(new_g)))
            else:
                new_model_fields.append((fno, wtype, val))

        if replaced == 0:
            return model_path
        tmp_path = fused_path.with_suffix(".onnx.tmp")
        tmp_path.write_bytes(_serialize_fields(new_model_fields))
        tmp_path.replace(fused_path)
        return fused_path
    except Exception:
        return model_path


def build_coreml_shaped_session(
    model_path: Path,
    dim_overrides: list[tuple[str, int]],
    *,
    cache_dir: Path | None = None,
    cpu_threads: int = 0,
    enable_disk_cache: bool = True,
):
    """Build a static-shape Apple Silicon Metal (`CoreMLExecutionProvider` MLProgram) session."""
    import onnxruntime as ort

    effective_model = ensure_coreml_fused_onnx(model_path)
    opts = ort.SessionOptions()
    opts.enable_mem_pattern = True
    opts.enable_mem_reuse = True
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.log_severity_level = 3
    opts.intra_op_num_threads = cpu_threads if cpu_threads > 0 else max(2, min(6, (os.cpu_count() or 4) // 2))
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.add_session_config_entry("session.inter_op.allow_spinning", "0")

    shape_sig = "_".join(f"{name}{val}" for name, val in dim_overrides) or "static"
    for sym_name, fixed_val in dim_overrides:
        opts.add_free_dimension_override_by_name(sym_name, int(fixed_val))

    cml_opts: dict[str, str] = {
        "ModelFormat": "MLProgram",
        "MLComputeUnits": "CPUAndGPU",
    }
    if enable_disk_cache:
        base_cache = cache_dir or (model_path.parent / ".coreml_cache")
        target_cache = base_cache / f"{effective_model.stem}_{shape_sig}"
        try:
            target_cache.mkdir(parents=True, exist_ok=True)
            cml_opts["ModelCacheDirectory"] = str(target_cache)
        except OSError:
            pass

    return ort.InferenceSession(
        str(effective_model),
        sess_options=opts,
        providers=[("CoreMLExecutionProvider", cml_opts), "CPUExecutionProvider"],
    )
