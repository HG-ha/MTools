# -*- coding: utf-8 -*-
"""增量热更新基座指纹计算、runtime_base.json 写入与 .mpatch 补丁打包工具。

设计要点：
1. Flet 1.0 (serious_python 5.0) 桌面三端（Windows / macOS / Linux）中，业务代码均以未封包的
   ``app/`` 目录（Python .pyc + assets/，压缩后约 5 MB）与 ``site-packages/`` 并列存放。
2. ``runtime_base.json`` 写入 ``app/`` 的同级父目录（而非 ``app/`` 内部），使其始终真实反映当前磁盘上
   原生宿主与 ``site-packages`` 的基座版本，不会被增量补丁覆盖伪造。
3. 增量包统一使用 ``.mpatch`` 扩展名（标准 ZIP 格式，命名为 ``MTools_Patch_<platform>.mpatch``），
   确保 ``<= v0.2.20`` 旧版客户端的 ``.endswith((".zip", ".tar.gz", ".tar.xz"))`` 规则绝不会误匹配增量包。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional


RUNTIME_BASE_FILENAME = "runtime_base.json"
PATCH_META_FILENAME = "patch_meta.json"
UPDATE_MANIFEST_FILENAME = "MTools_update_manifest.json"
PATCH_ARCHIVE_SUFFIX = ".mpatch"
PATCH_FILE_PREFIX = "MTools_Patch_"
FINGERPRINT_SCHEMA = "mtools-runtime-base-v1"

_EXTENSION_SKIP_DIRS = {".git", "__pycache__", ".dart_tool", "build", ".pytest_cache", "node_modules"}


def make_patch_asset_name(platform_name: str) -> str:
    """生成指定平台变体的增量补丁文件名（如 MTools_Patch_Windows_amd64_CUDA_FULL.mpatch）。"""
    return f"{PATCH_FILE_PREFIX}{platform_name}{PATCH_ARCHIVE_SUFFIX}"


def sha256_file(path: Path) -> str:
    """计算文件的 SHA-256 十六进制摘要。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _normalize_dependency_spec(dep: str) -> str:
    """将构建期临时注入的本地绝对路径依赖还原为稳定的包名声明，避免不同机器路径导致指纹漂移。"""
    s = " ".join(dep.strip().split())
    # flet_build.py 构建前可能将 "flet-gpt-markdown" 临时替换为 "flet-gpt-markdown @ file:///.../extensions/flet-gpt-markdown"
    m = re.match(r"^([A-Za-z0-9_.-]+)\s*@\s*file:///.*/extensions/([A-Za-z0-9_.-]+)$", s)
    if m:
        return m.group(1) if m.group(1) == m.group(2) else f"{m.group(1)}@local:{m.group(2)}"
    return s


def _extract_workflow_flet_cli_pin(project_root: Path) -> str:
    """从 .github/workflows/build.yml 提取 flet-cli 版本约束（若不存在则回退空串）。"""
    wf = project_root / ".github" / "workflows" / "build.yml"
    if not wf.is_file():
        return ""
    try:
        text = wf.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"flet-cli==([^\s'\"`]+)", text)
        return m.group(1).strip() if m else ""
    except Exception:
        return ""


def _hash_extensions_tree(project_root: Path) -> List[Dict[str, str]]:
    """对 extensions/ 下所有源码与资源文件按相对路径排序计算哈希，捕捉自定义 Flutter 插件变更。"""
    ext_root = project_root / "extensions"
    records: List[Dict[str, str]] = []
    if not ext_root.is_dir():
        return records

    for dirpath, dirnames, filenames in os.walk(ext_root):
        dirnames[:] = sorted(d for d in dirnames if d not in _EXTENSION_SKIP_DIRS)
        for fn in sorted(filenames):
            if fn.endswith((".pyc", ".pyo", ".DS_Store")):
                continue
            fp = Path(dirpath) / fn
            rel = fp.relative_to(project_root).as_posix()
            records.append({"path": rel, "sha256": sha256_file(fp)})
    return records


def _sha256_text_normalized(path: Path) -> str:
    """计算文本文件内容哈希（统一换行符，避免 Windows CI checkout 的 CRLF 导致跨平台漂移）。"""
    if not path.is_file():
        return ""
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def _workflow_build_job_digest(path: Path) -> str:
    """仅对 CI 工作流中 `jobs.build`（真正产出安装包的作业）取哈希。

    忽略触发条件（``on:``）、发版作业（``release:``，只负责上传资产）、纯注释行与空行，
    避免调整发版说明、触发分支或注释时误使所有用户退回完整包更新。
    若未找到 build 作业则退化为整文件哈希（保守处理）。
    """
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").split("\n")
    kept: List[str] = []
    in_jobs = False
    in_build = False
    found_build = False
    for raw in lines:
        if re.match(r"^[A-Za-z0-9_-]+:", raw):
            in_jobs = raw.startswith("jobs:")
            in_build = False
            continue
        if in_jobs and re.match(r"^  [A-Za-z0-9_-]+:\s*$", raw):
            in_build = raw.strip() == "build:"
            found_build = found_build or in_build
            continue
        if not in_build:
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        kept.append(raw.rstrip())
    if not found_build:
        return _sha256_text_normalized(path)
    return hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()


# 会影响 app/ 之外原生产物（DLL 捆绑、CUDA 库搬运、exe 清单嵌入等）的构建脚本
_NATIVE_BUILD_INPUTS = (
    "flet_build.py",
    ".github/workflows/build.yml",
    "scripts/prepare_cuda_variant.py",
    "scripts/fetch_zlibwapi.py",
)

# 仅影响 macOS .app 外层资源（Assets.car / AppIcon.icns 多外观图标）的构建输入
_MACOS_NATIVE_BUILD_INPUTS = (
    "scripts/compile_macos_icon.py",
    "scripts/macos_icon/AppIcon.icon/icon.json",
    "scripts/macos_icon/AppIcon.icon/Assets/glyph.svg",
)


def _canonical_dist_name(name: str) -> str:
    """PEP 503 规范化发行包名（onnxruntime-directml / onnxruntime_directml → onnxruntime_directml）。"""
    return re.sub(r"[-_.]+", "_", name.strip()).lower()


def _direct_dependency_names(dep_specs: List[str]) -> set:
    names = set()
    for spec in dep_specs:
        m = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
        if m:
            names.add(_canonical_dist_name(m.group(1)))
    return names


def _collect_installed_distributions(site_packages_dir: Optional[Path], direct_names: Optional[set] = None) -> List[str]:
    """读取构建产物 site-packages 中「直接依赖」实际解析安装的版本（*.dist-info）。

    pyproject 中大量直接依赖使用 ``>=`` 范围约束，业务代码会直接 import 它们，版本漂移必须使指纹失效。
    传递依赖（certifi / idna / protobuf 等几乎每月都会发版）不计入，否则增量更新几乎永远无法命中。
    """
    if site_packages_dir is None or not Path(site_packages_dir).is_dir():
        return []
    names = []
    for p in Path(site_packages_dir).iterdir():
        if not (p.is_dir() and p.name.endswith((".dist-info", ".egg-info"))):
            continue
        stem = p.name.rsplit(".", 1)[0]
        dist_name, _, version = stem.partition("-")
        canon = _canonical_dist_name(dist_name)
        if direct_names is not None and canon not in direct_names:
            continue
        names.append(f"{canon}=={version.lower()}")
    return sorted(names)


def compute_runtime_fingerprint(
    project_root: Path,
    platform_name: str,
    *,
    python_mm: Optional[str] = None,
    site_packages_dir: Optional[Path] = None,
) -> str:
    """计算决定「非 app/ 运行时基座是否发生变更」的确定性 SHA-256 指纹。

    参与指纹计算的输入：
    - 目标平台与 CUDA 变体标识（如 ``Windows_amd64_CUDA_FULL``）
    - Python 主次版本（如 ``3.12``，决定 .pyc 魔数与 C 扩展 ABI）
    - ``pyproject.toml`` 中的 ``requires-python``、``dependencies``（剔除 ``project.version``）与 ``tool.flet`` 配置
    - 构建产物 site-packages 中实际安装的发行包版本清单
    - ``flet_build.py``、CI 工作流与原生后处理脚本哈希及 CI ``flet-cli`` 版本号
    - ``src/assets/icon.png`` 应用宿主图标哈希
    - ``extensions/`` 下全部原生/Flutter 扩展包文件哈希

    不参与指纹计算的输入：
    - ``project.version`` / ``APP_VERSION``、``src/`` 业务代码与其他静态资源、``docs/``、``tests/``
    """
    project_root = Path(project_root).resolve()
    py_ver = python_mm or f"{sys.version_info.major}.{sys.version_info.minor}"

    pyproject_path = project_root / "pyproject.toml"
    raw_toml = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project_sec = raw_toml.get("project") or {}
    deps = sorted(_normalize_dependency_spec(str(d)) for d in (project_sec.get("dependencies") or []))
    requires_python = str(project_sec.get("requires-python") or "")
    tool_flet = (raw_toml.get("tool") or {}).get("flet") or {}

    icon_file = project_root / "src" / "assets" / "icon.png"
    build_inputs = list(_NATIVE_BUILD_INPUTS)
    if platform_name.startswith("Darwin"):
        build_inputs.extend(_MACOS_NATIVE_BUILD_INPUTS)

    payload = {
        "schema": FINGERPRINT_SCHEMA,
        "platform_name": platform_name,
        "python_mm": py_ver,
        "requires_python": requires_python,
        "dependencies": deps,
        "installed_distributions": _collect_installed_distributions(
            site_packages_dir, _direct_dependency_names(list(project_sec.get("dependencies") or []))
        ),
        "tool_flet": tool_flet,
        "flet_cli_pin": _extract_workflow_flet_cli_pin(project_root),
        "native_build_inputs": {
            rel: (
                _workflow_build_job_digest(project_root / rel)
                if rel.endswith(".yml")
                else _sha256_text_normalized(project_root / rel)
            )
            for rel in build_inputs
        },
        "icon_sha256": sha256_file(icon_file) if icon_file.is_file() else "",
        "extensions": _hash_extensions_tree(project_root),
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def find_built_app_dir(build_dir: Path) -> Path:
    """在 flet build 产物目录（build/windows、build/macos、build/linux）中精确定位业务代码 app/ 目录。"""
    build_dir = Path(build_dir).resolve()
    if not build_dir.exists():
        raise FileNotFoundError(f"构建目录不存在: {build_dir}")

    candidates: List[Path] = []
    if (build_dir / "app" / "main.pyc").is_file() or (build_dir / "app" / "main.py").is_file():
        candidates.append(build_dir / "app")

    for p in sorted(build_dir.rglob("app")):
        if not p.is_dir():
            continue
        if (p / "main.pyc").is_file() or (p / "main.py").is_file():
            if p not in candidates:
                candidates.append(p)

    if not candidates:
        raise FileNotFoundError(f"未在构建产物 {build_dir} 中找到包含 main.pyc/main.py 的 app/ 目录")

    # 优先选择与 site-packages 同级的真实运行 app 目录
    candidates.sort(key=lambda d: (not (d.parent / "site-packages").is_dir(), len(d.parts)))
    return candidates[0]


def reseal_macos_app_bundle(app_bundle: Path) -> None:
    """在修改 macOS .app 内部资源（如写入 runtime_base.json 或热更 app/）后重签嵌套 Framework 与外层 Bundle，保留全部 TCC Entitlements。"""
    if sys.platform != "darwin":
        return
    app_bundle = Path(app_bundle).resolve()
    if not app_bundle.is_dir() or app_bundle.suffix != ".app":
        raise ValueError(f"无效的 macOS .app 路径: {app_bundle}")

    # 若 serious_python_darwin.framework 内部携带了 python.bundle，先重签该嵌套 framework，再重签外层 .app
    sp_fw = app_bundle / "Contents" / "Frameworks" / "serious_python_darwin.framework"
    if sp_fw.is_dir():
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--force",
                "--sign",
                "-",
                "--preserve-metadata=identifier,entitlements,flags,runtime",
                str(sp_fw),
            ],
            check=True,
        )

    subprocess.run(
        [
            "/usr/bin/codesign",
            "--force",
            "--sign",
            "-",
            "--preserve-metadata=identifier,entitlements,flags,runtime",
            str(app_bundle),
        ],
        check=True,
    )
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app_bundle)],
        check=True,
    )


def stamp_and_build_patch(
    *,
    project_root: Path,
    build_dir: Path,
    platform_name: str,
    version: str,
    out_dir: Path,
    python_mm: Optional[str] = None,
) -> Dict[str, Any]:
    """在打包完整产物前写入 runtime_base.json（macOS 自动保留权限重签），并生成对应的 .mpatch 增量包。"""
    project_root = Path(project_root).resolve()
    build_dir = Path(build_dir).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    clean_ver = version.lstrip("vV")
    py_ver = python_mm or f"{sys.version_info.major}.{sys.version_info.minor}"
    app_dir = find_built_app_dir(build_dir)
    fingerprint = compute_runtime_fingerprint(
        project_root,
        platform_name,
        python_mm=py_ver,
        site_packages_dir=app_dir.parent / "site-packages",
    )
    # 计算 app/ 相对于外层安装根（macOS 为 MTools.app）的相对路径，便于诊断与校验
    macos_apps = [p for p in [build_dir, *app_dir.parents] if p.suffix == ".app" and p.is_dir()]
    macos_app_bundle = macos_apps[0] if macos_apps else None
    rel_app_path = (
        app_dir.relative_to(macos_app_bundle).as_posix()
        if macos_app_bundle is not None
        else app_dir.relative_to(build_dir).as_posix()
    )

    runtime_base_data = {
        "schema": 1,
        "base_version": clean_ver,
        "platform_name": platform_name,
        "python_version": py_ver,
        "runtime_fingerprint": fingerprint,
        "rel_app_path": rel_app_path,
    }
    runtime_base_path = app_dir.parent / RUNTIME_BASE_FILENAME
    runtime_base_path.write_text(
        json.dumps(runtime_base_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # macOS 写入包内文件后必须刷新签名密封，否则完整包落地后无法通过 --strict 校验
    if sys.platform == "darwin" and macos_app_bundle is not None:
        reseal_macos_app_bundle(macos_app_bundle)

    patch_filename = make_patch_asset_name(platform_name)
    patch_path = out_dir / patch_filename

    app_files: List[Path] = sorted(
        p for p in app_dir.rglob("*")
        if p.is_file() and p.name != ".DS_Store"
    )
    if not app_files:
        raise RuntimeError(f"{app_dir} 内没有任何可打包文件")

    patch_meta = {
        "schema": 1,
        "patch_type": "app_dir",
        "version": clean_ver,
        "platform_name": platform_name,
        "python_version": py_ver,
        "runtime_fingerprint": fingerprint,
        "rel_app_path": rel_app_path,
        "file_count": len(app_files),
    }

    with zipfile.ZipFile(patch_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr(PATCH_META_FILENAME, json.dumps(patch_meta, indent=2, ensure_ascii=False) + "\n")
        for fp in app_files:
            arcname = "app/" + fp.relative_to(app_dir).as_posix()
            zf.write(fp, arcname=arcname)

    patch_size = patch_path.stat().st_size
    patch_hash = sha256_file(patch_path)

    entry = {
        "platform_name": platform_name,
        "version": clean_ver,
        "python_version": py_ver,
        "runtime_fingerprint": fingerprint,
        "rel_app_path": rel_app_path,
        "patch_asset": patch_filename,
        "patch_size": patch_size,
        "patch_sha256": patch_hash,
        "file_count": len(app_files),
    }
    entry_path = out_dir / f"MTools_{platform_name}.manifest_entry.json"
    entry_path.write_text(json.dumps(entry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return entry


def aggregate_release_manifest(artifacts_dir: Path, version: str, out_path: Path) -> Dict[str, Any]:
    """在 CI release 阶段汇总各平台 manifest_entry.json 与完整包信息，输出 MTools_update_manifest.json。"""
    artifacts_dir = Path(artifacts_dir).resolve()
    clean_ver = version.lstrip("vV")

    full_archives: Dict[str, Path] = {}
    for fp in sorted(artifacts_dir.rglob("*")):
        if fp.is_file() and fp.name.endswith((".zip", ".tar.gz", ".tar.xz")):
            full_archives[fp.name] = fp

    platforms: Dict[str, Any] = {}
    for entry_file in sorted(artifacts_dir.rglob("*.manifest_entry.json")):
        entry = json.loads(entry_file.read_text(encoding="utf-8"))
        pname = entry["platform_name"]
        expected_prefix = f"MTools_{pname}."
        for arc_name, arc_path in full_archives.items():
            if arc_name.startswith(expected_prefix):
                entry["full_asset"] = arc_name
                entry["full_size"] = arc_path.stat().st_size
                entry["full_sha256"] = sha256_file(arc_path)
                break
        platforms[pname] = entry

    manifest = {
        "schema": 1,
        "version": clean_ver,
        "platforms": platforms,
    }
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def resolve_packaged_app_dir() -> Optional[Path]:
    """在打包后的运行态进程中定位当前加载的 app/ 目录（开发环境返回 None）。"""
    # 1) FLET_ASSETS_DIR 在 Flet 1.0 生产模式固定为 <appDir>/assets
    assets_dir = os.environ.get("FLET_ASSETS_DIR")
    if assets_dir:
        cand = Path(assets_dir).resolve().parent
        if cand.is_dir() and ((cand / "main.pyc").exists() or (cand / "main.py").exists()):
            return cand

    # 2) SERIOUS_PYTHON_SITE_PACKAGES 的同级 app/ 目录
    sp_dir = os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES")
    if sp_dir:
        cand = Path(sp_dir).resolve().parent / "app"
        if cand.is_dir() and ((cand / "main.pyc").exists() or (cand / "main.py").exists()):
            return cand

    # 3) 从当前已编译模块路径向上回溯名为 app 且同级含 site-packages 的目录
    here = Path(__file__).resolve()
    for parent in here.parents:
        if parent.name == "app" and (parent.parent / "site-packages").is_dir():
            if (parent / "main.pyc").exists() or (parent / "main.py").exists():
                return parent

    return None


def get_local_runtime_base(app_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """读取当前安装包的 runtime_base.json 基座元数据（旧版本或开发环境不存在时返回 None）。"""
    resolved_app = app_dir if app_dir is not None else resolve_packaged_app_dir()
    if resolved_app is None:
        return None
    base_file = Path(resolved_app).resolve().parent / RUNTIME_BASE_FILENAME
    if not base_file.is_file():
        return None
    try:
        data = json.loads(base_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("runtime_fingerprint"):
            return data
    except Exception:
        return None
    return None
