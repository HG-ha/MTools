"""A post-build Python resource repair must not leave a broken macOS seal."""

import plistlib
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest

import flet_build


@pytest.mark.skipif(sys.platform != "darwin", reason="Uses native macOS code signing")
def test_resource_repair_is_resealed_and_strictly_verifies(tmp_path):
    app = tmp_path / "build/macos/Signing QA.app"
    binary = app / "Contents/MacOS/QA"
    binary.parent.mkdir(parents=True)
    shutil.copyfile("/usr/bin/true", binary)
    binary.chmod(0o755)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleExecutable": "QA", "CFBundleIdentifier": "com.hgha.signing.qa",
        "CFBundlePackageType": "APPL",
    }))
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(app)],
                   check=True, capture_output=True)
    resource = app / "Contents/Resources/site-packages/cv2/config.py"
    resource.parent.mkdir(parents=True)
    resource.write_text("# post-build loader repair\n")
    assert subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(app)],
                          capture_output=True).returncode != 0
    with patch.object(flet_build, "PROJECT_ROOT", tmp_path):
        flet_build._seal_macos_bundles()
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)],
                   check=True, capture_output=True)


def test_signing_failure_blocks_packaging(tmp_path):
    (tmp_path / "build/macos/QA.app").mkdir(parents=True)
    with patch.object(flet_build, "PROJECT_ROOT", tmp_path), \
         patch.object(flet_build.sys, "platform", "darwin"), \
         patch.object(flet_build.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "codesign")):
        with pytest.raises(subprocess.CalledProcessError):
            flet_build._seal_macos_bundles()
