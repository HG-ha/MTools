#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 macOS 构建产物编译原生多外观（Light / Dark / Tintable）Liquid Glass 应用图标。

解决痛点：
Flet 默认仅使用单张位图生成单外观 Assets.car，在开启 macOS 深色图标模式
（AppleIconAppearanceTheme = RegularDark）时会被系统启发式反色，导致原本放大位图边缘
出现锯齿黑边与怪异浮雕。通过 Xcode 26+ 原生 ``AppIcon.icon`` + 矢量 ``glyph.svg`` 编译
多外观 ``Assets.car`` 与 ``AppIcon.icns``，同时原生适配浅色、深色与着色图标模式。
"""

from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ICON_BUNDLE = PROJECT_ROOT / "scripts" / "macos_icon" / "AppIcon.icon"


def find_macos_app_bundle(target: Path) -> Optional[Path]:
    """在给定路径定位 .app bundle。"""
    target = target.resolve()
    if target.is_dir() and target.suffix == ".app":
        return target
    if not target.is_dir():
        return None
    direct = sorted(p for p in target.glob("*.app") if p.is_dir())
    if direct:
        return direct[0]
    nested = sorted(p for p in target.rglob("*.app") if p.is_dir() and (p / "Contents" / "Info.plist").is_file())
    return nested[0] if nested else None


def compile_macos_liquid_icon(
    target_path: Path,
    *,
    icon_bundle: Path = DEFAULT_ICON_BUNDLE,
    strict: bool = False,
) -> bool:
    """使用 xcrun actool 将 AppIcon.icon 编译写入目标 .app/Contents/Resources。"""
    if sys.platform != "darwin":
        return False

    app_bundle = find_macos_app_bundle(target_path)
    if app_bundle is None:
        msg = f"未在 {target_path} 中找到 macOS .app bundle"
        if strict:
            raise FileNotFoundError(msg)
        print(f"[macos-icon] 跳过：{msg}")
        return False

    if not (icon_bundle / "icon.json").is_file():
        msg = f"图标定义不存在: {icon_bundle / 'icon.json'}"
        if strict:
            raise FileNotFoundError(msg)
        print(f"[macos-icon] 跳过：{msg}")
        return False

    if shutil.which("xcrun") is None:
        if strict:
            raise RuntimeError("当前环境缺少 xcrun，无法编译 macOS 多外观图标")
        print("[macos-icon] 跳过：未检测到 xcrun")
        return False

    resources_dir = app_bundle / "Contents" / "Resources"
    info_plist_path = app_bundle / "Contents" / "Info.plist"
    resources_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mtools_actool_") as tmp_str:
        tmp_dir = Path(tmp_str)
        out_res = tmp_dir / "Resources"
        out_res.mkdir(parents=True, exist_ok=True)
        partial_plist = tmp_dir / "partial_info.plist"

        cmd = [
            "xcrun",
            "actool",
            str(icon_bundle),
            "--compile",
            str(out_res),
            "--platform",
            "macosx",
            "--minimum-deployment-target",
            "12.0",
            "--app-icon",
            "AppIcon",
            "--output-partial-info-plist",
            str(partial_plist),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        compiled_car = out_res / "Assets.car"
        compiled_icns = out_res / "AppIcon.icns"

        if proc.returncode != 0 or not compiled_car.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()
            if strict:
                raise RuntimeError(f"xcrun actool 编译 AppIcon.icon 失败 (rc={proc.returncode}): {detail}")
            print(f"[macos-icon] 当前 Xcode 版本可能低于 26，保留默认图标 (rc={proc.returncode}): {detail[:200]}")
            return False

        # 校验 Assets.car 确实写入了深色外观（NSAppearanceNameDarkAqua）
        verify = subprocess.run(
            ["xcrun", "--sdk", "macosx", "assetutil", "--info", str(compiled_car)],
            capture_output=True,
            text=True,
        )
        if verify.returncode == 0 and "NSAppearanceNameDarkAqua" not in verify.stdout:
            if strict:
                raise RuntimeError("编译后的 Assets.car 未包含 NSAppearanceNameDarkAqua 深色图标外观")
            print("[macos-icon] 警告：Assets.car 未检测到 NSAppearanceNameDarkAqua")

        shutil.copy2(compiled_car, resources_dir / "Assets.car")
        if compiled_icns.is_file():
            shutil.copy2(compiled_icns, resources_dir / "AppIcon.icns")

        if info_plist_path.is_file() and partial_plist.is_file():
            try:
                info_data = plistlib.loads(info_plist_path.read_bytes())
                partial_data = plistlib.loads(partial_plist.read_bytes())
                changed = False
                for key in ("CFBundleIconFile", "CFBundleIconName"):
                    if key in partial_data and info_data.get(key) != partial_data[key]:
                        info_data[key] = partial_data[key]
                        changed = True
                if changed:
                    info_plist_path.write_bytes(plistlib.dumps(info_data))
            except Exception as exc:
                if strict:
                    raise
                print(f"[macos-icon] 合并 Info.plist 图标键时出现非致命异常: {exc}")

    print(f"[macos-icon] 已为 {app_bundle.name} 编译多外观 Liquid Glass 图标 (Aqua + DarkAqua + Tintable) ✓")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Compile multi-appearance macOS AppIcon.icon into .app bundle")
    parser.add_argument("target", type=Path, help="Path to build/macos directory or MTools.app")
    parser.add_argument("--icon", type=Path, default=DEFAULT_ICON_BUNDLE, help="Path to AppIcon.icon directory")
    parser.add_argument("--strict", action="store_true", help="Fail with non-zero exit code if compilation fails")
    args = parser.parse_args()

    compile_macos_liquid_icon(args.target, icon_bundle=args.icon, strict=args.strict)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
