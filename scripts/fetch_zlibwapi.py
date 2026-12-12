# -*- coding: utf-8 -*-
"""为 Windows cuda_full 构建下载 cudnn 依赖的 zlibwapi.dll 并放入 onnxruntime/capi。

NVIDIA 的 Python 包不含该文件。原先用 shell 的 unzip / file 命令处理，但 CI 镜像更新后 unzip 可能不存在
（exit code 127）导致整个构建失败，这里改为纯 Python 实现；下载失败只告警，不让构建失败。
"""

from __future__ import annotations

import io
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

URLS = (
    "http://www.winimage.com/zLibDll/zlib123dllx64.zip",
    "https://github.com/nicoboss/zlibwapi.dll/raw/main/zlibwapi_x64/zlibwapi.dll",
)


def find_capi(root: Path) -> Path | None:
    for sp in root.rglob("site-packages"):
        capi = sp / "onnxruntime" / "capi"
        if capi.is_dir():
            return capi
    return None


def extract_dll(data: bytes) -> bytes | None:
    """从 zip 压缩包或直接的 PE 文件内容中取出 zlibwapi.dll（x64）。"""
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for name in zf.namelist():
                norm = name.replace("\\", "/").lower()
                if norm.endswith("dll_x64/zlibwapi.dll"):
                    return zf.read(name)
        return None
    if data[:2] == b"MZ" and len(data) > 10_000:
        return data
    return None


def download(url: str, attempts: int = 3) -> bytes | None:
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "MTools-CI"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            print(f"download failed ({url}) attempt {i + 1}/{attempts}: {exc}")
            time.sleep(3)
    return None


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else "build/windows")
    capi = find_capi(root)
    if capi is None:
        print("onnxruntime/capi not found, skip")
        return 0
    target = capi / "zlibwapi.dll"
    if target.is_file():
        print("zlibwapi.dll exists, skip")
        return 0
    for url in URLS:
        data = download(url)
        dll = extract_dll(data) if data else None
        if dll:
            target.write_bytes(dll)
            print(f"Copied zlibwapi.dll ({len(dll)} bytes) from {url}")
            return 0
        print(f"no usable zlibwapi.dll from {url}")
    print("WARNING: Failed to download zlibwapi.dll, CUDA cudnn may not work")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
