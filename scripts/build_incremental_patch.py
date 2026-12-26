#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CI 构建增量热更包（.mpatch）与汇总 MTools_update_manifest.json 的命令行入口。

用法：
  1) 单平台构建完成后（打包完整压缩包之前）写入 runtime_base.json 并产出 .mpatch：
     python scripts/build_incremental_patch.py stamp \
       --build-dir build/windows \
       --artifact-name MTools_Windows_amd64_CUDA_FULL \
       --version 0.2.21 \
       --out-dir .

  2) Release 阶段汇总所有平台 manifest_entry.json：
     python scripts/build_incremental_patch.py aggregate \
       --artifacts-dir artifacts \
       --version 0.2.21 \
       --out artifacts/MTools_update_manifest.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import importlib.util

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_PATCH_BUILDER_FILE = PROJECT_ROOT / "src" / "utils" / "patch_builder.py"

# 关键：CI 运行器只安装了 flet-cli，不能通过 `utils` 包导入（其 __init__ 会连带加载 PIL/httpx/onnxruntime 等重依赖），
# 此处按文件路径单独加载仅依赖标准库的 patch_builder 模块。
_spec = importlib.util.spec_from_file_location("mtools_patch_builder", _PATCH_BUILDER_FILE)
_pb = importlib.util.module_from_spec(_spec)
sys.modules["mtools_patch_builder"] = _pb
_spec.loader.exec_module(_pb)

UPDATE_MANIFEST_FILENAME = _pb.UPDATE_MANIFEST_FILENAME
aggregate_release_manifest = _pb.aggregate_release_manifest
sha256_file = _pb.sha256_file
stamp_and_build_patch = _pb.stamp_and_build_patch

_FULL_PACKAGE_SUFFIXES = (".zip", ".tar.gz", ".tar.xz")


def _collect_full_packages(artifacts_dir: Path) -> dict[str, dict[str, object]]:
    """计算 artifacts 目录下全部完整发布包的 SHA-256 与文件大小。"""
    result: dict[str, dict[str, object]] = {}
    if not artifacts_dir.is_dir():
        return result
    for p in sorted(artifacts_dir.rglob("*")):
        if not p.is_file():
            continue
        if p.name.endswith(_FULL_PACKAGE_SUFFIXES):
            result[p.name] = {
                "sha256": sha256_file(p),
                "size": int(p.stat().st_size),
            }
    return result


def _strip_mtools_prefix(artifact_name: str) -> str:
    if artifact_name.startswith("MTools_"):
        return artifact_name[len("MTools_") :]
    return artifact_name


def main() -> int:
    parser = argparse.ArgumentParser(description="MTools incremental patch & manifest builder")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_stamp = sub.add_parser("stamp", help="Stamp runtime_base.json and build .mpatch archive")
    p_stamp.add_argument("--build-dir", required=True, help="Flet build output dir (e.g. build/windows)")
    p_stamp.add_argument("--artifact-name", required=True, help="Artifact name (e.g. MTools_Windows_amd64)")
    p_stamp.add_argument("--version", required=True, help="Release version (e.g. 0.2.21)")
    p_stamp.add_argument("--out-dir", default=".", help="Directory to write .mpatch and .manifest_entry.json")

    p_agg = sub.add_parser("aggregate", help=f"Aggregate per-platform entries into {UPDATE_MANIFEST_FILENAME}")
    p_agg.add_argument("--artifacts-dir", required=True, help="Downloaded CI artifacts directory")
    p_agg.add_argument("--version", required=True, help="Release version")
    p_agg.add_argument("--out", required=True, help=f"Output path for {UPDATE_MANIFEST_FILENAME}")

    args = parser.parse_args()

    if args.cmd == "stamp":
        platform_name = _strip_mtools_prefix(args.artifact_name)
        entry = stamp_and_build_patch(
            project_root=PROJECT_ROOT,
            build_dir=Path(args.build_dir),
            platform_name=platform_name,
            version=args.version,
            out_dir=Path(args.out_dir),
        )
        size_mb = entry["patch_size"] / (1024 * 1024)
        print(
            f"[patch] Built {entry['patch_asset']} ({size_mb:.2f} MB, {entry['file_count']} files) "
            f"| fingerprint={entry['runtime_fingerprint'][:16]}..."
        )
        return 0

    if args.cmd == "aggregate":
        artifacts_dir = Path(args.artifacts_dir)
        out_path = Path(args.out)
        manifest = aggregate_release_manifest(
            artifacts_dir=artifacts_dir,
            version=args.version,
            out_path=out_path,
        )
        full_packages = _collect_full_packages(artifacts_dir)
        manifest["full_packages"] = full_packages
        out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            f"[manifest] Wrote {args.out} for v{manifest['version']} "
            f"({len(manifest['platforms'])} platform variants, {len(full_packages)} full packages)"
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
