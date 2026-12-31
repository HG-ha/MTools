# -*- coding: utf-8 -*-
"""GGUF 二进制文件头零依赖高速解析与动态模态架构识别。"""

from __future__ import annotations

from pathlib import Path
import re
from stat import S_ISREG as stat_is_reg
import struct
import threading
from typing import Any, Callable, Optional
from ._compat import resolve_external_diffusion_companions
from .catalog import (
    _MUSIC_GEN_TAGS,
    _TTS_TAGS,
    _VIDEO_GEN_TAGS,
    _IMAGE_GEN_TAGS,
    _normalize_tags,
    infer_repo_capability,
    _GGUF_SCALAR_SIZES,
    _GGUF_VIDEO_ARCHS,
    _GGUF_IMAGE_ARCHS,
    _GGUF_TTS_ARCHS,
    _GEN_AUDIO_PROJECTORS,
    _INPUT_AUDIO_PROJECTORS,
    _is_audio_vae_name,
    _is_ple_or_ngram_gguf,
)


_GGUF_HEADER_CACHE: dict[tuple[str, int, int, int, int], dict[str, Any]] = {}


_GGUF_CACHE_LOCK = threading.Lock()


_KEEP_ARR_CAP = 1024
_MAX_TENSOR_NDIMS = 16
_MAX_ARRAY_DEPTH = 8
_MAX_NESTED_ARRAY_STEPS = 262_144


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            try:
                return int(float(s))
            except ValueError:
                return default
    return default


def inspect_gguf_file(file_path: Path, *, max_kv: int = 256, max_tensors: int = 20000) -> dict[str, Any]:
    """零依赖毫秒级解析任意 .gguf 二进制文件头与张量签名，动态识别架构、上下文、模板与多模态/扩散布局。"""
    p = Path(file_path)
    out: dict[str, Any] = {
        "valid_gguf": False,
        "partial_scan": False,
        "architecture": "",
        "gguf_type": "",
        "name": "",
        "model_hint": "",
        "tags": [],
        "languages": [],
        "context_length": 0,
        "has_chat_template": False,
        "supports_thinking_kwarg": False,
        "has_vision_encoder": False,
        "has_audio_encoder": False,
        "has_gen_audio_encoder": False,
        "has_input_audio_encoder": False,
        "has_speaker_encoder": False,
        "projector_type": "",
        "vision_max_pixels": 0,
        "vision_image_size": 0,
        "vision_patch_size": 0,
        "vision_merge_size": 1,
        "vision_max_tiles": 0,
        "vision_query_num": 0,
        "diffusion_layout": "",
        "tensor_family": "",
        "patch_in_channels": 0,
        "has_guidance_embed": False,
        "has_5d_video_tensors": False,
        "has_ref_image_tensors": False,
        "has_img_emb_tensors": False,
        "has_flf_tensors": False,
        "has_vace_tensors": False,
        "has_vid_audio_tensors": False,
        "embedded_voices": [],
        "default_voice": "",
        "aux_role": "",
    }
    cache_key: Optional[tuple[str, int, int, int, int]] = None
    try:
        st = p.stat()
        if not stat_is_reg(st.st_mode) or st.st_size < 28:
            return out
        cache_key = (str(p), st.st_mtime_ns, st.st_size, max_kv, max_tensors)
        with _GGUF_CACHE_LOCK:
            hit = _GGUF_HEADER_CACHE.get(cache_key)
            if hit is not None:
                return dict(hit)
        file_size = int(st.st_size)
        nested_steps_left = _MAX_NESTED_ARRAY_STEPS
        with p.open("rb") as f:
            if f.read(4) != b"GGUF":
                return out
            ver, n_tensors, n_kv = struct.unpack("<IQQ", f.read(20))
            if ver not in (1, 2, 3) or n_kv > 100_000 or n_tensors > 200_000:
                return out

            def _read_exact(n: int) -> bytes:
                if n < 0 or f.tell() + n > file_size:
                    raise struct.error("truncated gguf header")
                b = f.read(n)
                if len(b) != n:
                    raise struct.error("truncated gguf header")
                return b

            def _safe_seek_rel(delta: int) -> None:
                if delta < 0:
                    raise ValueError("negative gguf seek")
                if f.tell() + delta > file_size:
                    raise struct.error("gguf seek past end of file")
                if delta > 0:
                    f.seek(delta, 1)

            def _consume_nested_step() -> None:
                nonlocal nested_steps_left
                nested_steps_left -= 1
                if nested_steps_left < 0:
                    raise ValueError("gguf nested array step budget exceeded")

            def _read_str(decode: bool = True) -> str:
                (ln,) = struct.unpack("<Q", _read_exact(8))
                if f.tell() + ln > file_size:
                    raise struct.error("gguf string past end of file")
                if not decode or ln > 8_388_608:
                    _safe_seek_rel(ln)
                    return ""
                return _read_exact(ln).decode("utf-8", errors="replace")

            def _skip_str_array(count: int) -> None:
                """大块缓冲跳过 15万~25万词表/BPE 字符串数组，避免几十万次小块 read 与 UTF-8 解码。"""
                if count < 0 or count > (file_size // 8):
                    raise struct.error("gguf string array exceeds file size")
                chunk_sz = 2_097_152
                buf = b""
                pos = 0
                buf_len = 0
                rem = count
                while rem > 0:
                    while buf_len - pos < 8:
                        tail = buf[pos:] if pos < buf_len else b""
                        more = f.read(chunk_sz)
                        if not more:
                            raise struct.error("truncated gguf string array")
                        buf = tail + more
                        pos = 0
                        buf_len = len(buf)
                    slen = int.from_bytes(buf[pos : pos + 8], "little")
                    pos += 8
                    avail = buf_len - pos
                    if slen <= avail:
                        pos += slen
                    else:
                        _safe_seek_rel(slen - avail)
                        buf = b""
                        pos = 0
                        buf_len = 0
                    rem -= 1
                if pos < buf_len:
                    f.seek(-(buf_len - pos), 1)

            def _read_val(vtype: int, keep: bool = True, depth: int = 0) -> Any:
                if depth > _MAX_ARRAY_DEPTH:
                    raise ValueError("gguf array nesting too deep")
                if vtype == 0:
                    return struct.unpack("<B", _read_exact(1))[0]
                if vtype == 1:
                    return struct.unpack("<b", _read_exact(1))[0]
                if vtype == 2:
                    return struct.unpack("<H", _read_exact(2))[0]
                if vtype == 3:
                    return struct.unpack("<h", _read_exact(2))[0]
                if vtype == 4:
                    return struct.unpack("<I", _read_exact(4))[0]
                if vtype == 5:
                    return struct.unpack("<i", _read_exact(4))[0]
                if vtype == 6:
                    return struct.unpack("<f", _read_exact(4))[0]
                if vtype == 7:
                    return struct.unpack("<?", _read_exact(1))[0]
                if vtype == 8:
                    return _read_str(decode=keep)
                if vtype == 9:
                    atype, alen = struct.unpack("<IQ", _read_exact(12))
                    if alen > file_size:
                        raise struct.error("gguf array length exceeds file size")
                    elem_sz = _GGUF_SCALAR_SIZES.get(atype)
                    if not keep:
                        if elem_sz is not None:
                            _safe_seek_rel(alen * elem_sz)
                        elif atype == 8 and alen > 64:
                            _skip_str_array(alen)
                        else:
                            for _ in range(alen):
                                _consume_nested_step()
                                _read_val(atype, keep=False, depth=depth + 1)
                        return []
                    if alen > _KEEP_ARR_CAP:
                        kept: list[Any] = []
                        if atype == 8:
                            kept = [_read_str(decode=True) for _ in range(_KEEP_ARR_CAP)]
                            rem = alen - _KEEP_ARR_CAP
                            if rem > 64:
                                _skip_str_array(rem)
                            else:
                                for _ in range(rem):
                                    _read_str(decode=False)
                            return kept
                        kept = [_read_val(atype, keep=True, depth=depth + 1) for _ in range(_KEEP_ARR_CAP)]
                        rem = alen - _KEEP_ARR_CAP
                        if elem_sz is not None:
                            _safe_seek_rel(rem * elem_sz)
                        else:
                            for _ in range(rem):
                                _consume_nested_step()
                                _read_val(atype, keep=False, depth=depth + 1)
                        return kept
                    return [_read_val(atype, keep=True, depth=depth + 1) for _ in range(alen)]
                if vtype == 10:
                    return struct.unpack("<Q", _read_exact(8))[0]
                if vtype == 11:
                    return struct.unpack("<q", _read_exact(8))[0]
                if vtype == 12:
                    return struct.unpack("<d", _read_exact(8))[0]
                raise ValueError(f"unsupported gguf value type: {vtype}")

            meta: dict[str, Any] = {}
            reached_tensors = True
            partial_scan = False
            for idx in range(n_kv):
                if idx >= max_kv:
                    # 继续跳过剩余 KV 以便采样头部张量名（上限 2048 项防极端超大头）
                    if n_kv > 2048:
                        reached_tensors = False
                        partial_scan = True
                        break
                    _read_str(decode=False)
                    (vt,) = struct.unpack("<I", _read_exact(4))
                    _read_val(vt, keep=False)
                    continue
                k = _read_str(decode=True)
                (vt,) = struct.unpack("<I", _read_exact(4))
                if vt == 9:
                    keep_arr = k in ("general.tags", "general.languages") or k.endswith(".voices")
                    meta[k] = _read_val(vt, keep=keep_arr)
                else:
                    meta[k] = _read_val(vt, keep=True)

            tensor_samples: list[tuple[str, tuple[int, ...]]] = []
            if reached_tensors:
                for _ in range(min(n_tensors, max_tensors)):
                    tname = _read_str()
                    (ndims,) = struct.unpack("<I", _read_exact(4))
                    if ndims > _MAX_TENSOR_NDIMS:
                        raise ValueError(f"invalid gguf tensor ndims: {ndims}")
                    dims = struct.unpack(f"<{ndims}Q", _read_exact(8 * ndims))
                    _read_exact(12)  # tensor_type (uint32) + offset (uint64)
                    tensor_samples.append((tname, dims))
    except Exception:
        return out

    out["valid_gguf"] = True
    out["partial_scan"] = partial_scan
    out["n_tensors"] = int(n_tensors)
    out["n_kv"] = int(n_kv)
    arch = str(meta.get("general.architecture") or "").strip().lower()
    gtype = str(meta.get("general.type") or "").strip().lower()
    gname = str(meta.get("general.name") or meta.get("general.basename") or "").strip()
    out["architecture"] = arch
    out["gguf_type"] = gtype
    out["name"] = gname
    if isinstance(meta.get("general.tags"), list):
        out["tags"] = [str(x).lower() for x in meta["general.tags"] if x]
    if isinstance(meta.get("general.languages"), list):
        out["languages"] = [str(x).lower() for x in meta["general.languages"] if x]

    ctx_val = meta.get(f"{arch}.context_length") if arch else None
    if ctx_val is None:
        for k, v in meta.items():
            if k.endswith(".context_length") and isinstance(v, int) and not isinstance(v, bool):
                ctx_val = v
                break
    out["context_length"] = int(ctx_val) if isinstance(ctx_val, int) and not isinstance(ctx_val, bool) and ctx_val > 0 else 0

    raw_tpl = meta.get("tokenizer.chat_template")
    if isinstance(raw_tpl, str) and raw_tpl.strip():
        out["has_chat_template"] = True
        out["supports_thinking_kwarg"] = ("enable_thinking" in raw_tpl) or ("<think>" in raw_tpl)

    s_topk = meta.get("general.sampling.top_k")
    if isinstance(s_topk, int) and not isinstance(s_topk, bool) and s_topk > 0:
        out["sampling_top_k"] = int(s_topk)
    s_topp = meta.get("general.sampling.top_p")
    if isinstance(s_topp, (int, float)) and not isinstance(s_topp, bool) and 0.0 < float(s_topp) <= 1.0:
        out["sampling_top_p"] = round(float(s_topp), 4)
    s_minp = meta.get("general.sampling.min_p")
    if isinstance(s_minp, (int, float)) and not isinstance(s_minp, bool) and 0.0 <= float(s_minp) < 1.0:
        out["sampling_min_p"] = round(float(s_minp), 4)

    raw_vis = bool(meta.get("clip.has_vision_encoder"))
    raw_aud = bool(meta.get("clip.has_audio_encoder"))
    raw_gen_aud = bool(meta.get("clip.has_gen_audio_encoder") or meta.get("clip.gen.audio.projector_type"))
    proj_vis = str(meta.get("clip.projector_type") or "").strip().lower()
    proj_aud = str(meta.get("clip.audio.projector_type") or "").strip().lower()
    proj_gen = str(meta.get("clip.gen.audio.projector_type") or "").strip().lower()
    out["projector_type"] = proj_vis or proj_aud or proj_gen
    model_hint = str(meta.get("model") or meta.get("general.basename") or "").strip().lower()
    out["model_hint"] = model_hint

    has_voice_bank = any(t.startswith("voice.") for t, _ in tensor_samples) or any(
        k.endswith(".voices") and isinstance(v, list) and bool(v) for k, v in meta.items()
    )
    is_gen_aud = bool(
        raw_gen_aud
        or has_voice_bank
        or proj_gen.endswith("_gen")
        or proj_aud.endswith("_gen")
        or proj_gen in _GEN_AUDIO_PROJECTORS
        or proj_aud in _GEN_AUDIO_PROJECTORS
        or "spkenc" in proj_aud
    )
    is_in_aud = bool(
        (proj_aud in _INPUT_AUDIO_PROJECTORS or "audio-text-to-text" in out["tags"])
        and not is_gen_aud
    )
    out["has_vision_encoder"] = raw_vis
    out["has_audio_encoder"] = bool(raw_aud or raw_gen_aud)
    out["has_gen_audio_encoder"] = bool(is_gen_aud)
    out["has_input_audio_encoder"] = bool(is_in_aud or (raw_aud and not is_gen_aud))

    out["vision_max_pixels"] = _safe_int(meta.get("clip.vision.image_max_pixels"), 0)
    out["vision_image_size"] = _safe_int(meta.get("clip.vision.image_size"), 0) or _safe_int(meta.get("clip.vision.preproc_image_size"), 0)
    out["vision_patch_size"] = _safe_int(meta.get("clip.vision.patch_size"), 0)
    out["vision_merge_size"] = max(
        1,
        _safe_int(meta.get("clip.vision.spatial_merge_size"), 0) or _safe_int(meta.get("clip.vision.merge_size"), 1),
    )
    out["vision_max_tiles"] = _safe_int(meta.get("clip.vision.preproc_max_tiles"), 0) or _safe_int(meta.get("clip.vision.max_slice_nums"), 0)
    out["vision_query_num"] = _safe_int(meta.get("clip.minicpmv_query_num"), 0)

    tnames = [t[0] for t in tensor_samples]
    has_token_embd = any(t.startswith(("token_embd.", "tok_embeddings.")) for t in tnames)
    # 一体包自带逐层词表。独立的 PLE 分片也有同名张量，但不含主模型。
    out["has_embedded_ple"] = "per_layer_token_embd.weight" in tnames and (
        has_token_embd or out["context_length"] > 0
    )
    has_first_stage = any(t.startswith(("first_stage_model.", "vae.")) for t in tnames)
    has_cond_stage = any(t.startswith(("cond_stage_model.", "text_encoders.")) for t in tnames)
    has_dit_blocks = any(
        t.startswith((
            "double_blocks.", "single_blocks.", "joint_blocks.", "model.diffusion_model.",
            "patch_embedding.", "patch_embed.", "blocks.0.", "transformer_blocks.",
            "time_embed.", "img_in.", "txt_in.", "emb_in.image", "video_patch_proj.",
            "vace_blocks.", "z_image.", "z_image_l2p.", "qwen_image.", "ming_image.",
            "llada_image.", "boogu.", "cap_embedder.", "context_refiner.", "noise_refiner.",
        ))
        for t in tnames
    )
    out["has_guidance_embed"] = any("guidance" in t.lower() for t in tnames)
    out["has_5d_video_tensors"] = any(len(dims) >= 5 for _, dims in tensor_samples)

    patch_in_ch = 0
    for t, dims in tensor_samples:
        if ("patch_embedding.weight" in t or "patch_embed.proj.weight" in t) and len(dims) == 5:
            patch_in_ch = int(dims[3])
            break
    out["patch_in_channels"] = patch_in_ch

    # 扩散与视频张量家族签名：优先依据 explicit arch，再回退到张量前缀签名（防 lumina2 误判 z_image、泛型 .adaln_proj. 误判 H3）
    t_family = ""
    if arch == "z_image_l2p":
        t_family = "z_image_l2p"
    elif arch == "ming_image":
        t_family = "ming_image"
    elif arch == "z_image":
        t_family = "z_image"
    elif arch == "lumina2":
        t_family = "lumina2"
    elif arch in ("qwen_image", "qwen_image_layered"):
        t_family = "qwen_image"
    elif arch in ("minimax_h3_image", "minimax-h3-image"):
        t_family = "minimax_h3_image"
    elif arch in ("minimax_h3", "minimax-h3"):
        t_family = "minimax_h3_av"
    elif any(t.startswith("z_image_l2p.") for t in tnames):
        t_family = "z_image_l2p"
    elif any(t.startswith("ming_image.") for t in tnames):
        t_family = "ming_image"
    elif (
        any(t.startswith("z_image.") for t in tnames)
        or (
            arch not in ("lumina2", "flux", "flux2", "flux3")
            and any(t.startswith("cap_embedder.") for t in tnames)
            and any("noise_refiner" in t for t in tnames)
        )
    ):
        t_family = "z_image"
    elif (
        any(t.startswith(("qwen_image.", "boogu.")) for t in tnames)
        # Qwen-Image 2.1：门控 MLP（img_mlp.gate_up），leejet 转换的 GGUF 头部没有 general.architecture
        or any("transformer_blocks." in t and t.endswith(".img_mlp.gate_up.weight") for t in tnames)
    ):
        t_family = "qwen_image"
    elif any(t.startswith(("video_patch_proj.", "model.diffusion_model.video_patch_proj.")) for t in tnames) and any(
        t.startswith(("audio_patch_proj.", "model.diffusion_model.audio_patch_proj.")) for t in tnames
    ):
        t_family = "minimax_h3_av"
    elif (
        any(t == "adaln_t_table" or t.endswith(".adaln_t_table") for t in tnames)
        or (
            any(".adaln_proj." in t for t in tnames)
            and any(k in f"{gname} {model_hint} {p.name}".lower() for k in ("minimax-h3", "minimax_h3", "minimaxh3", "h3-image", "h3_image", "mmh3"))
        )
    ):
        t_family = "minimax_h3_image"
    elif arch not in _GGUF_VIDEO_ARCHS and (
        any(".image_cond" in t or t.startswith("ref_time_in.") for t in tnames)
        or model_hint.startswith(("f3-image", "f2-image", "flux-3", "flux-2"))
    ):
        t_family = "flux_edit"
    out["tensor_family"] = t_family
    # Qwen-Image 2.1 与 1.0 使用不同的文本编码器（Qwen3-VL-8B / Qwen2.5-VL-7B）和 VAE，需要区分
    out["qwen_image_v21"] = bool(
        t_family == "qwen_image"
        and any("transformer_blocks." in t and t.endswith(".img_mlp.gate_up.weight") for t in tnames)
    )

    out["has_ref_image_tensors"] = bool(
        t_family in ("qwen_image", "flux_edit")
        or any(
            any(k in t for k in ("ref_image_patch_embedder", "ref_image_refiner", ".image_cond", "ref_time_in."))
            for t in tnames
        )
    )
    out["has_img_emb_tensors"] = bool(
        patch_in_ch >= 32
        or any(
            t.startswith(("img_emb.", "img_embedder.", "net.img_embedder.", "model.diffusion_model.img_emb."))
            or any(k in t for k in (".img_emb.", ".k_img.", ".v_img.", "norm_k_img"))
            for t in tnames
        )
    )
    out["has_flf_tensors"] = any("img_emb.emb_pos" in t or "flf_" in t for t in tnames)
    out["has_vace_tensors"] = any(
        t.startswith(("vace_blocks.", "vace_patch_embedding")) or ".vace_blocks." in t
        for t in tnames
    )
    out["has_vid_audio_tensors"] = any(
        any(
            k in t
            for k in (
                "audio_injector", "casual_audio_encoder", "audio_proj_out",
                "trainable_cond_mask", "wav2vec2.encoder",
            )
        )
        for t in tnames
    )

    voices: list[str] = []
    for t in tnames:
        if t.startswith("voice."):
            parts = t.split(".")
            if len(parts) >= 2 and parts[1] not in voices:
                voices.append(parts[1])
    for mk, mv in meta.items():
        if mk.endswith(".voices") and isinstance(mv, list):
            for v_item in mv:
                vs = str(v_item or "").strip()
                if vs and vs not in voices:
                    voices.append(vs)
    if not voices:
        low_hint = f"{arch} {gname} {p.name}".lower()
        if "orpheus" in low_hint and ("tts" in low_hint or "3b" in low_hint):
            voices = ["tara", "leah", "jess", "leo", "dan", "mia", "zac", "zoe"]
        elif "qwen3" in low_hint and "tts" in low_hint and any(
            w in low_hint for w in ("customvoice", "custom_voice", "custom-voice")
        ):
            voices = ["vivian", "serena", "uncle_fu", "dylan", "eric", "ryan", "aiden", "ono_anna", "sohee"]
    out["embedded_voices"] = voices
    out["default_voice"] = str(meta.get("clip.gen.audio.default_voice") or "").strip()

    has_spk_kv = any(k.startswith("clip.audio.spk.") or "spk_emb" in k.lower() for k in meta)
    has_spk_tag = "voice-cloning" in out["tags"]
    _spk_proj_str = proj_gen or (proj_aud if not is_in_aud else "")
    has_spk_proj = ("spkenc" in proj_aud) or _spk_proj_str == "spark" or any(
        tok in _spk_proj_str
        for tok in ("chatterbox", "qwen3tts", "pockettts", "voxcpm", "zonos", "fish", "outetts", "cosyvoice", "sparktts", "spark_tts", "f5tts", "f5_tts")
    )
    has_spk_tensor = any(
        t.startswith(("a.spk.", "a.ve.", "spk.", "spk_enc.", "speaker_encoder."))
        or any(tok in t.lower() for tok in ("spkenc", "speaker_emb", "ref_enc"))
        for t in tnames
    )
    has_dual_tts_enc = bool(raw_gen_aud and raw_aud)
    out["has_speaker_encoder"] = bool(has_spk_kv or has_spk_tag or has_spk_proj or has_spk_tensor or has_dual_tts_enc)

    fname_low = p.name.lower()
    # 识别附属组件角色 (mmproj / ple / vae / t5xxl / clip_l / clip_g / clip_vision)
    is_mmproj_hdr = (
        gtype == "mmproj"
        or "mmproj" in fname_low
        or (
            arch == "clip"
            and (bool(out["projector_type"]) or out["has_gen_audio_encoder"] or out["has_input_audio_encoder"])
        )
    )
    is_vision_encoder_only = (
        arch in ("clip_vision", "siglip", "eva", "eva02", "vit", "dinov2", "dinov3", "open_clip")
        or (
            raw_vis
            and not has_dit_blocks
            and not has_token_embd
            and arch not in _GGUF_IMAGE_ARCHS
            and arch not in _GGUF_VIDEO_ARCHS
        )
    )
    if is_mmproj_hdr:
        out["aux_role"] = (
            "mmproj_audio"
            if (
                (out["has_gen_audio_encoder"] or out["has_input_audio_encoder"] or out["has_audio_encoder"])
                and not out["has_vision_encoder"]
            )
            else "mmproj_vision"
        )
    elif _is_ple_or_ngram_gguf(fname_low) or (
        "per_layer_token_embd.weight" in tnames
        and int(n_tensors) <= 4
        and out["context_length"] == 0
    ):
        out["aux_role"] = "ple"
    elif (arch in ("pig", "vae", "taesd") and not t_family and not has_dit_blocks) or (
        not has_token_embd
        and not has_dit_blocks
        and not has_cond_stage
        and any(t.startswith(("decoder.conv", "encoder.conv", "conv1.", "decoder.head")) for t in tnames)
    ):
        if _is_audio_vae_name(fname_low) or any(t.startswith(("vocoder.", "mel_")) for t in tnames):
            out["aux_role"] = "audio_vae"
            out["diffusion_layout"] = "audio_vae"
        else:
            out["aux_role"] = "vae"
            out["diffusion_layout"] = "vae"
    elif arch in ("t5encoder", "t5", "umt5"):
        out["aux_role"] = "t5xxl"
    elif arch == "clip" and gtype != "mmproj":
        if out["has_vision_encoder"] or "vision" in fname_low:
            out["aux_role"] = "clip_vision"
        elif "clip_g" in fname_low or "bigg" in fname_low:
            out["aux_role"] = "clip_g"
        else:
            out["aux_role"] = "clip_l"
    elif is_vision_encoder_only:
        out["aux_role"] = "clip_vision"
    elif has_first_stage or has_cond_stage:
        out["diffusion_layout"] = "bundled"
    elif (
        bool(t_family)
        or (has_dit_blocks and not has_token_embd)
        or (arch in _GGUF_VIDEO_ARCHS or arch in _GGUF_IMAGE_ARCHS)
    ):
        out["diffusion_layout"] = "standalone_dit"

    if cache_key is not None:
        with _GGUF_CACHE_LOCK:
            if len(_GGUF_HEADER_CACHE) >= 512:
                _GGUF_HEADER_CACHE.clear()
            _GGUF_HEADER_CACHE[cache_key] = dict(out)
    return out


def select_sibling_projector(model: Path, siblings: list[Path]) -> Optional[Path]:
    """共享目录中的视觉投影器优先匹配同名主模型，不能被无关的纯文本模型抢用。"""
    main = inspect_gguf_file(model)
    projectors: list[tuple[Path, dict[str, Any]]] = []
    peers: list[tuple[Path, dict[str, Any]]] = []
    for path in siblings:
        if path.suffix.lower() != ".gguf":
            continue
        meta = inspect_gguf_file(path)
        role = meta.get("aux_role") or ""
        if role.startswith("mmproj") or "mmproj" in path.name.lower():
            projectors.append((path, meta))
        elif not role and meta.get("context_length"):
            peers.append((path, meta))

    def _stem_base(s: str) -> str:
        b = re.sub(r"^mmproj[-_.]?", "", s.casefold())
        b = re.sub(
            r"[-_.](?:bf16|fp16|fp32|f16|f32|ud-[a-z0-9_]+|iq\d[a-z0-9_]*|q\d[a-z0-9_]*)(?:[-_.]|$).*$",
            "",
            b,
        )
        return b.strip("-_.")

    def score(weight_path: Path, weight: dict[str, Any], projector_path: Path, projector: dict[str, Any]) -> int:
        name = str(projector.get("name") or "").casefold()
        if name and name == str(weight.get("name") or "").casefold():
            return 2
        family = projector.get("model_hint")
        if family and family in (weight.get("model_hint"), weight.get("architecture")):
            return 1
        w_stem = _stem_base(weight_path.stem)
        p_stem = _stem_base(projector_path.stem)
        if len(w_stem) >= 4 and len(p_stem) >= 4 and (p_stem == w_stem or p_stem.startswith(w_stem) or w_stem.startswith(p_stem)):
            return 1
        return 0

    main_arch = str(main.get("architecture") or "").lower()
    main_tags = {str(t).lower() for t in (main.get("tags") or [])}
    main_low = f"{model.name} {main.get('name') or ''} {main_arch}".lower()
    is_audio_or_tts_main = (
        main_arch in _GGUF_TTS_ARCHS
        or bool(main_tags & (_TTS_TAGS | _MUSIC_GEN_TAGS | {"audio-text-to-text", "automatic-speech-recognition"}))
        or infer_repo_capability(main_low, list(main_tags)) in ("tts", "music_gen")
        or any(k in main_low for k in ("audio", "omni", "whisper", "asr", "speech", "voxtral", "ultravox", "tts", "voice", "music", "yue"))
    )

    candidates: list[tuple[int, Path]] = []
    for path, projector in projectors:
        role = str(projector.get("aux_role") or "")
        is_audio_proj = (role == "mmproj_audio") or (
            bool(projector.get("has_gen_audio_encoder"))
            or (bool(projector.get("has_audio_encoder")) and not bool(projector.get("has_vision_encoder")))
        )
        if is_audio_proj and not is_audio_or_tts_main and peers:
            continue
        own = score(model, main, path, projector)
        if peers and own <= 0:
            continue
        if any(score(peer_path, peer_meta, path, projector) > own for peer_path, peer_meta in peers):
            continue
        candidates.append((own, path))
    if not candidates:
        return None
    return max(candidates, key=lambda pair: pair[0])[1]


def resolve_dynamic_capability(
    repo_or_name: str,
    *,
    main_meta: Optional[dict[str, Any]] = None,
    mmproj_meta: Optional[dict[str, Any]] = None,
    has_mmproj_file: bool = False,
) -> str:
    """结合 GGUF 二进制头元数据与名称标签，动态推断任意非预设模型的真实模态能力。"""
    m = main_meta or {}
    mm = mmproj_meta or {}
    arch = str(m.get("architecture") or "").lower()
    all_tags = set(_normalize_tags([*(m.get("tags") or []), *(mm.get("tags") or [])]))
    combined_name = f"{repo_or_name} {m.get('name', '')} {mm.get('name', '')} {mm.get('projector_type', '')}".lower()
    name_hint = infer_repo_capability(combined_name, list(all_tags))

    # 1. 根据 GGUF 头部 tags、投影器类型与音频/视觉/扩散张量签名精确判定
    mm_proj = str(mm.get("projector_type") or "").lower()
    t_family = str(m.get("tensor_family") or "").lower()
    if (
        bool(all_tags & _MUSIC_GEN_TAGS)
        or mm_proj in ("yue2_gen", "music3", "acestep")
        or any(
            k in combined_name
            for k in (
                "minimax-music", "yue2", "yue-", "acestep", "ace-step",
                "ace-music", "acemusic", "yingmusic", "songbloom", "diffrhythm", "musicgen",
            )
        )
    ):
        return "music_gen"
    if (
        arch in _GGUF_TTS_ARCHS
        or bool(all_tags & _TTS_TAGS)
        or (
            (mm.get("has_gen_audio_encoder") or mm.get("has_audio_encoder"))
            and not mm.get("has_vision_encoder")
            and not mm.get("has_input_audio_encoder")
        )
    ):
        return "tts"
    if t_family == "minimax_h3_image":
        return "image_gen"
    if (
        (arch in _GGUF_VIDEO_ARCHS)
        or t_family == "minimax_h3_av"
        or m.get("has_vace_tensors")
        or m.get("has_flf_tensors")
        or m.get("has_vid_audio_tensors")
        or (bool(all_tags & _VIDEO_GEN_TAGS) and name_hint != "image_gen")
        or (
            m.get("diffusion_layout") in ("bundled", "standalone_dit")
            and (m.get("has_5d_video_tensors") or name_hint == "video_gen")
        )
    ):
        return "video_gen"
    if (
        arch in _GGUF_IMAGE_ARCHS
        or bool(t_family)
        or m.get("has_ref_image_tensors")
        or bool(all_tags & _IMAGE_GEN_TAGS)
        or m.get("diffusion_layout") in ("bundled", "standalone_dit")
    ):
        return "image_gen"
    if name_hint == "svg":
        return "svg"
    if (
        mm.get("has_vision_encoder")
        or mm.get("has_input_audio_encoder")
        or ("image-text-to-text" in all_tags and has_mmproj_file)
        or ("audio-text-to-text" in all_tags and has_mmproj_file)
    ):
        return "vision"

    # 2. 当二进制头未包含特定标签（或测试桩文件）时，回退至仓库/文件名启发式
    fallback = name_hint
    if fallback == "chat" and has_mmproj_file and not mm.get("has_gen_audio_encoder") and not (
        mm.get("has_audio_encoder") and not mm.get("has_vision_encoder") and not mm.get("has_input_audio_encoder")
    ):
        return "vision"
    if fallback == "vision" and m.get("valid_gguf") and not has_mmproj_file and not m.get("has_vision_encoder"):
        return "chat"
    return fallback


def is_image_to_svg_model(item: Optional[dict[str, Any]]) -> bool:
    """判断模型是否为「图转矢量 SVG」专用视觉模型（如 baidu/Unlimited-SVG / markldn/Unlimited-SVG-GGUF）。

    此类模型基于 DeepSeek-OCR 视觉编码器，要求单轮输入预处理后的图片 + 极简提示词 `SVG:`，
    而不接受系统提示词或多轮纯文字闲聊。
    """
    if not isinstance(item, dict):
        return False
    cap = str(item.get("capability") or "").strip().lower()
    meta = item.get("gguf_meta") or item.get("_gguf_meta") or {}
    if not isinstance(meta, dict):
        meta = {}
    low = " ".join(
        [
            *(str(item.get(k) or "") for k in ("repo_id", "title", "id", "model_path", "remote_rel_path")),
            str(meta.get("name") or ""),
        ]
    ).lower()
    if any(k in low for k in ("unlimited-svg", "unlimited_svg", "unlimitedsvg", "unlimited svg", "image-to-svg", "img2svg")):
        return True
    if cap != "svg":
        return False
    arch = str(meta.get("architecture") or "").strip().lower()
    proj = str(meta.get("projector_type") or "").strip().lower()
    tags = {str(t).strip().lower() for t in (meta.get("tags") or item.get("tags") or []) if t}
    has_mmproj = bool(
        item.get("has_mmproj")
        or item.get("mmproj")
        or str(item.get("mmproj_path") or "").strip()
    )
    if has_mmproj or arch == "deepseek2-ocr" or proj == "deepseekocr":
        return True
    if bool(tags & {"image-text-to-text", "vision-language", "deepseek-ocr"}):
        return True
    return False


def _collect_local_binary_traits(
    item: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], bool, bool, bool, bool]:
    """统一读取本地已安装 GGUF 主权重与附属编码器的实时二进制特征（命中内存缓存 <0.01ms，兼容测试桩字典）。

    返回 (main_meta, mm_meta, is_local, has_mmproj, has_clip_vis, has_llm_vis)。
    """
    is_local = bool(item.get("model_path"))
    raw_meta = item.get("gguf_meta") or item.get("_gguf_meta")
    main_meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    mm_meta: dict[str, Any] = {}
    has_mmproj = bool(item.get("has_mmproj") or item.get("mmproj"))
    has_clip_vis = bool(item.get("clip_vision") or item.get("clip_vision_path"))
    has_llm_vis = bool(item.get("llm_vision") or item.get("llm_vision_path"))

    if is_local:
        mp = Path(str(item["model_path"]))
        if mp.is_file():
            live_m = inspect_gguf_file(mp)
            if live_m.get("valid_gguf"):
                main_meta = {**main_meta, **live_m}
            elif main_meta.get("architecture") and "valid_gguf" not in main_meta:
                main_meta = {"valid_gguf": True, **main_meta}
        mm_raw = str(item.get("mmproj_path") or "").strip()
        mm_file = Path(mm_raw) if mm_raw else None
        has_mmproj = bool(mm_file and mm_file.is_file())
        if has_mmproj and mm_file is not None:
            live_mm = inspect_gguf_file(mm_file)
            if live_mm.get("valid_gguf"):
                mm_meta = live_mm
            else:
                aud_flag = bool(main_meta.get("has_audio_encoder"))
                mm_meta = {
                    "has_audio_encoder": aud_flag,
                    "has_vision_encoder": not aud_flag,
                }
        cv_raw = str(item.get("clip_vision_path") or "").strip()
        has_clip_vis = bool(cv_raw and Path(cv_raw).is_file())
        lv_raw = str(item.get("llm_vision_path") or "").strip()
        ext_comp = resolve_external_diffusion_companions(
            str(item.get("repo_id") or ""),
            mp.name,
            architecture=str(main_meta.get("architecture") or ""),
            tensor_family=str(main_meta.get("tensor_family") or ""),
            qwen_image_v21=bool(main_meta.get("qwen_image_v21")),
        )
        has_llm_vis = bool(lv_raw and Path(lv_raw).is_file()) or bool(ext_comp.get("llm_vision"))

    return main_meta, mm_meta, is_local, has_mmproj, has_clip_vis, has_llm_vis
