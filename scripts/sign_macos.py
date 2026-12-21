# -*- coding: utf-8 -*-
"""macOS Developer ID 代码签名与可选公证（Notarization）脚本。

设计要点：
1. 从环境变量读取 `MACOS_SIGN_IDENTITY`（及可选 `MACOS_SIGN_KEYCHAIN`）；若未配置则直接跳过，
   保持原有的 ad-hoc 签名，保证未配置 Secrets 时 CI 依然正常通过。
2. 签名时自动导出外层 `.app` 既有 Entitlements，剔除 Apple 公证禁止的
   `com.apple.security.get-task-allow`，并完整保留 TCC 隐私与 Hardened Runtime 能力声明
   （摄像头、麦克风、自动化 AppleEvents、JIT、unsigned executable memory、disable-library-validation）。
3. 由内到外按深度签名嵌套 Mach-O 动态库/可执行文件与 `.framework` / `.app` 包，
   均附加 `--timestamp --options runtime`。
4. 若同时配置了公证凭据（`APPLE_ID` + `APPLE_APP_SPECIFIC_PASSWORD` + `APPLE_TEAM_ID`，
   或 App Store Connect API Key），自动执行 `notarytool submit --wait` + `stapler staple` + `spctl` 校验。
"""

from __future__ import annotations

import argparse
import base64
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

_MACHO_MAGICS = (
    b"\xfe\xed\xfa\xce",  # MH_MAGIC
    b"\xce\xfa\xed\xfe",  # MH_CIGAM
    b"\xfe\xed\xfa\xcf",  # MH_MAGIC_64
    b"\xcf\xfa\xed\xfe",  # MH_CIGAM_64
    b"\xca\xfe\xba\xbe",  # FAT_MAGIC
    b"\xbe\xba\xfe\xca",  # FAT_CIGAM
)

_REQUIRED_TCC_ENTITLEMENTS = (
    "com.apple.security.device.camera",
    "com.apple.security.device.audio-input",
    "com.apple.security.automation.apple-events",
)

_REQUIRED_RUNTIME_ENTITLEMENTS = (
    "com.apple.security.cs.allow-jit",
    "com.apple.security.cs.allow-unsigned-executable-memory",
    "com.apple.security.cs.disable-library-validation",
)


def _is_macho_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    ext = path.suffix.lower()
    if ext not in (".dylib", ".so", ""):
        try:
            mode = path.stat().st_mode
        except OSError:
            return False
        if not (mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)):
            return False
    try:
        with path.open("rb") as fh:
            magic = fh.read(4)
    except OSError:
        return False
    return magic in _MACHO_MAGICS


def _run(cmd: list[str], *, capture: bool = False, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=capture, text=capture)


def _extract_entitlements_dict(target: Path) -> dict:
    cp = subprocess.run(
        ["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", str(target)],
        capture_output=True,
        check=False,
    )
    raw = cp.stdout or b""
    start = raw.find(b"<?xml")
    if start < 0:
        start = raw.find(b"<plist")
    if start < 0:
        return {}
    try:
        data = plistlib.loads(raw[start:])
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def prepare_release_entitlements(existing: dict, *, strip_get_task_allow: bool = True) -> dict:
    """规范化正式签名版 Entitlements：剔除公证拒绝项，保留关键 TCC 与 Python/Flutter 运行时能力。"""
    ent = dict(existing or {})
    if strip_get_task_allow:
        ent.pop("com.apple.security.get-task-allow", None)
    for k in _REQUIRED_TCC_ENTITLEMENTS:
        ent[k] = True
    for k in _REQUIRED_RUNTIME_ENTITLEMENTS:
        ent[k] = True
    ent.setdefault("com.apple.security.app-sandbox", False)
    ent.setdefault("com.apple.security.files.user-selected.read-write", True)
    ent.setdefault("com.apple.security.network.client", True)
    ent.setdefault("com.apple.security.network.server", True)
    return ent


def _sign_path(
    target: Path,
    *,
    identity: str,
    keychain: str = "",
    entitlements_plist: Path | None = None,
    runtime: bool = True,
    preserve_identifier: bool = False,
) -> None:
    cmd = ["/usr/bin/codesign", "--force", "--sign", identity, "--timestamp"]
    if keychain:
        cmd.extend(["--keychain", keychain])
    if runtime:
        cmd.extend(["--options", "runtime"])
    if preserve_identifier:
        cmd.append("--preserve-metadata=identifier")
    if entitlements_plist is not None:
        cmd.extend(["--entitlements", str(entitlements_plist)])
    cmd.append(str(target))
    _run(cmd)


def _collect_nested_items(app_bundle: Path) -> tuple[list[Path], list[Path]]:
    """收集包内嵌套 Mach-O 文件与子 bundle（.framework / .app / .xpc），按由深到浅排序。"""
    contents_dir = app_bundle / "Contents"
    macos_dir = contents_dir / "MacOS"
    main_executables = {p.resolve() for p in macos_dir.iterdir()} if macos_dir.is_dir() else set()

    machos: list[Path] = []
    bundles: list[Path] = []
    for root, dirs, files in os.walk(contents_dir):
        root_p = Path(root)
        # 跳过纯 Python 业务字节码目录以加速扫描
        if root_p.name == "app" and "serious_python" in str(root_p):
            dirs[:] = []
            continue
        for d in dirs:
            dp = root_p / d
            if dp.is_symlink():
                continue
            if dp.suffix.lower() in (".framework", ".app", ".xpc", ".appex"):
                bundles.append(dp)
        for fn in files:
            fp = root_p / fn
            if fp.resolve() in main_executables:
                continue
            if _is_macho_file(fp):
                machos.append(fp)

    machos.sort(key=lambda p: len(p.parts), reverse=True)
    bundles.sort(key=lambda p: len(p.parts), reverse=True)
    return machos, bundles


def _write_plist(path: Path, data: dict) -> None:
    path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_XML, sort_keys=True))


def sign_app_bundle(
    app_bundle: Path,
    *,
    identity: str,
    keychain: str = "",
) -> None:
    """使用 Developer ID Application 证书对 MTools.app 执行由内到外正式签名并校验。"""
    app_bundle = app_bundle.resolve()
    if not app_bundle.is_dir() or app_bundle.suffix != ".app":
        raise RuntimeError(f"无效的 .app 路径: {app_bundle}")

    raw_app_ent = _extract_entitlements_dict(app_bundle)
    app_ent = prepare_release_entitlements(raw_app_ent, strip_get_task_allow=True)
    machos, bundles = _collect_nested_items(app_bundle)
    print(f"[sign_macos] 发现嵌套 Mach-O {len(machos)} 个、嵌套 Bundle {len(bundles)} 个")

    with tempfile.TemporaryDirectory(prefix="mtools_sign_") as td:
        tmp = Path(td)
        app_ent_plist = tmp / "app_entitlements.plist"
        _write_plist(app_ent_plist, app_ent)

        # 1) 签嵌套动态库、Python 扩展 .so 和辅助可执行文件
        helper_ent_plist = tmp / "helper_entitlements.plist"
        helper_ent = {
            "com.apple.security.cs.allow-jit": True,
            "com.apple.security.cs.allow-unsigned-executable-memory": True,
            "com.apple.security.cs.disable-library-validation": True,
        }
        _write_plist(helper_ent_plist, helper_ent)

        for mp in machos:
            is_exec = mp.suffix.lower() == ""
            _sign_path(
                mp,
                identity=identity,
                keychain=keychain,
                entitlements_plist=(helper_ent_plist if is_exec else None),
                runtime=True,
                preserve_identifier=False,
            )

        # 2) 由深到浅签嵌套 Framework / XPC / 子 App（剔除 get-task-allow）
        for idx, bp in enumerate(bundles):
            b_raw = _extract_entitlements_dict(bp)
            b_ent_plist: Path | None = None
            if b_raw:
                b_raw.pop("com.apple.security.get-task-allow", None)
                b_ent_plist = tmp / f"bundle_{idx}.plist"
                _write_plist(b_ent_plist, b_raw)
            _sign_path(
                bp,
                identity=identity,
                keychain=keychain,
                entitlements_plist=b_ent_plist,
                runtime=True,
                preserve_identifier=False,
            )

        # 3) 签名外层主应用 .app（挂载规范化 TCC + Hardened Runtime Entitlements）
        _sign_path(
            app_bundle,
            identity=identity,
            keychain=keychain,
            entitlements_plist=app_ent_plist,
            runtime=True,
            preserve_identifier=False,
        )

    # 4) 严格完整性与 designated requirement 校验
    _run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app_bundle)])
    dr_cp = _run(["/usr/bin/codesign", "-dr", "-", str(app_bundle)], capture=True, check=False)
    dr_out = ((dr_cp.stdout or "") + "\n" + (dr_cp.stderr or "")).strip()
    print(f"[sign_macos] designated requirement: {dr_out}")
    if "subject.OU" not in dr_out:
        raise RuntimeError(f"签名结果异常，designated requirement 未包含 Team OU: {dr_out}")
    final_ent = _extract_entitlements_dict(app_bundle)
    if final_ent.get("com.apple.security.get-task-allow") is True:
        raise RuntimeError("正式签名包仍包含 com.apple.security.get-task-allow=true，将被公证拒绝")
    for req_k in _REQUIRED_TCC_ENTITLEMENTS:
        if final_ent.get(req_k) is not True:
            raise RuntimeError(f"正式签名包缺少关键 TCC 权限声明: {req_k}")
    print(f"[sign_macos] 正式签名与校验通过: {app_bundle.name}")


def notarize_and_staple(app_bundle: Path) -> bool:
    """若环境变量提供公证凭据，自动提交 Apple Notary Service 并装订票据。返回是否执行了公证。"""
    apple_id = os.environ.get("APPLE_ID", "").strip()
    apple_pwd = os.environ.get("APPLE_APP_SPECIFIC_PASSWORD", "").strip()
    team_id = os.environ.get("APPLE_TEAM_ID", "").strip()
    api_key_b64 = os.environ.get("APPLE_API_KEY_BASE64", "").strip()
    api_key_id = os.environ.get("APPLE_API_KEY_ID", "").strip()
    api_issuer = os.environ.get("APPLE_API_ISSUER_ID", "").strip()

    use_api_key = bool(api_key_b64 and api_key_id and api_issuer)
    use_apple_id = bool(apple_id and apple_pwd and team_id)
    if not use_api_key and not use_apple_id:
        print("[sign_macos] 未检测到公证凭据，跳过 Notarization（已完成 Developer ID 签名，更新仍免重授权）")
        return False

    with tempfile.TemporaryDirectory(prefix="mtools_notary_") as td:
        tmp = Path(td)
        zip_path = tmp / f"{app_bundle.stem}.zip"
        _run(["/usr/bin/ditto", "-c", "-k", "--keepParent", str(app_bundle), str(zip_path)])
        cmd = ["/usr/bin/xcrun", "notarytool", "submit", str(zip_path), "--wait"]
        if use_api_key:
            p8_path = tmp / f"AuthKey_{api_key_id}.p8"
            p8_path.write_bytes(base64.b64decode(api_key_b64))
            os.chmod(p8_path, 0o600)
            cmd.extend(["--key", str(p8_path), "--key-id", api_key_id, "--issuer", api_issuer])
        else:
            cmd.extend(["--apple-id", apple_id, "--password", apple_pwd, "--team-id", team_id])
        print(f"[sign_macos] 提交公证: {app_bundle.name} ...")
        res = _run(cmd, capture=True, check=False)
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        print(out)
        if res.returncode != 0 or "status: Accepted" not in out:
            raise RuntimeError(f"Apple 公证未通过（returncode={res.returncode}）")

    _run(["/usr/bin/xcrun", "stapler", "staple", str(app_bundle)])
    _run(["/usr/bin/xcrun", "stapler", "validate", str(app_bundle)])
    _run(["/usr/sbin/spctl", "--assess", "--type", "execute", "--verbose=2", str(app_bundle)])
    print(f"[sign_macos] 公证、装订与 Gatekeeper 校验通过: {app_bundle.name}")
    return True


def _detect_identity_from_keychain(keychain: str) -> str:
    cmd = ["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"]
    if keychain:
        cmd.append(keychain)
    cp = _run(cmd, capture=True, check=False)
    out = (cp.stdout or "").strip()
    if out:
        print(f"[sign_macos] find-identity -v:\n{out}")
    for line in out.splitlines():
        if "Developer ID Application:" in line and '"' in line:
            parts = line.split('"')
            if len(parts) >= 2:
                return parts[1].strip()
    # 若临时钥匙串查询无结果，再检查无 -v 诊断输出（仅打印公开证书标签）
    cmd_all = ["/usr/bin/security", "find-identity", "-p", "codesigning"]
    if keychain:
        cmd_all.append(keychain)
    cp_all = _run(cmd_all, capture=True, check=False)
    out_all = (cp_all.stdout or "").strip()
    if out_all:
        print(f"[sign_macos] find-identity (all):\n{out_all}")
    # 兜底：若用户已在搜索列表挂载临时钥匙串，直接查全局有效列表
    if keychain:
        cp_global = _run(["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"], capture=True, check=False)
        out_g = (cp_global.stdout or "").strip()
        if out_g:
            print(f"[sign_macos] find-identity -v (global):\n{out_g}")
        for line in out_g.splitlines():
            if "Developer ID Application:" in line and '"' in line:
                parts = line.split('"')
                if len(parts) >= 2:
                    return parts[1].strip()
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Sign (and optionally notarize) macOS MTools.app")
    parser.add_argument("--build-dir", default="build/macos", help="包含 *.app 的目录")
    parser.add_argument("--skip-notarize", action="store_true", help="仅执行签名，跳过公证")
    args = parser.parse_args()

    if sys.platform != "darwin":
        print("[sign_macos] 非 macOS 平台，跳过")
        return 0

    keychain = os.environ.get("MACOS_SIGN_KEYCHAIN", "").strip()
    require_sign = os.environ.get("REQUIRE_MACOS_SIGN", "").strip().lower() in ("1", "true", "yes")
    identity = os.environ.get("MACOS_SIGN_IDENTITY", "").strip() or _detect_identity_from_keychain(keychain)
    if not identity:
        msg = "[sign_macos] 未配置 MACOS_SIGN_IDENTITY 且临时钥匙串无有效 Developer ID Application 证书"
        if require_sign:
            raise RuntimeError(msg)
        print(f"{msg}，保留 ad-hoc 签名")
        return 0

    build_dir = Path(args.build_dir).resolve()
    apps = sorted(build_dir.glob("*.app"))
    if not apps:
        raise RuntimeError(f"未在 {build_dir} 找到 .app 应用")

    for app in apps:
        sign_app_bundle(app, identity=identity, keychain=keychain)
        if not args.skip_notarize:
            notarize_and_staple(app)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
