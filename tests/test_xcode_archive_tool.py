# SPDX-License-Identifier: GPL-3.0-only
"""Tests for tools/create-private-xcode-archive.sh slim Xcode layout validation."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOL_SCRIPT = REPO_ROOT / "tools" / "create-private-xcode-archive.sh"


def _find_bash() -> str:
    if os.name == "nt":
        candidates: list[Path] = []
        git_exe = shutil.which("git")
        if git_exe:
            git_root = Path(git_exe).resolve().parent.parent
            candidates.extend([git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"])
        prog_files = os.environ.get("ProgramFiles")
        if prog_files:
            pf = Path(prog_files)
            candidates.extend([pf / "Git" / "bin" / "bash.exe", pf / "Git" / "usr" / "bin" / "bash.exe"])
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash executable not found")
    return bash


def _to_bash_path(path: Path) -> str:
    if os.name != "nt":
        return str(path)
    resolved = str(path.resolve())
    if len(resolved) >= 2 and resolved[1] == ":":
        drive = resolved[0].lower()
        rest = resolved[2:].replace("\\", "/")
        return f"/{drive}{rest}"
    return resolved.replace("\\", "/")


def _create_valid_xcode_layout(base_dir: Path, *, with_metal: bool = False) -> Path:
    xcode = base_dir / "Xcode.app"
    (xcode / "Contents").mkdir(parents=True, exist_ok=True)
    (xcode / "Contents" / "Info.plist").write_text(
        "<plist><dict><key>CFBundleShortVersionString</key><string>16.2</string></dict></plist>\n",
        encoding="utf-8",
    )
    (xcode / "Contents" / "Developer" / "Toolchains" / "XcodeDefault.xctoolchain").mkdir(
        parents=True, exist_ok=True
    )
    (
        xcode
        / "Contents"
        / "Developer"
        / "Platforms"
        / "iPhoneOS.platform"
        / "Developer"
        / "SDKs"
        / "iPhoneOS18.2.sdk"
    ).mkdir(parents=True, exist_ok=True)
    (
        xcode
        / "Contents"
        / "Developer"
        / "Platforms"
        / "MacOSX.platform"
        / "Developer"
        / "SDKs"
        / "MacOSX15.2.sdk"
    ).mkdir(parents=True, exist_ok=True)
    if with_metal:
        (xcode / "Contents" / "Developer" / "Toolchains" / "Metal.xctoolchain").mkdir(
            parents=True, exist_ok=True
        )
    return xcode


def _run_validate(xcode_dir: Path, *, include_metal: bool = False) -> subprocess.CompletedProcess[str]:
    bash = _find_bash()
    cmd = [bash, _to_bash_path(TOOL_SCRIPT), "--validate-only", _to_bash_path(xcode_dir)]
    if include_metal:
        cmd.append("--include-metal")
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def test_validate_only_accepts_valid_slim_xcode_layout(tmp_path: Path) -> None:
    xcode = _create_valid_xcode_layout(tmp_path, with_metal=False)
    res = _run_validate(xcode)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    assert "[ok] Valid slim Xcode layout" in res.stdout


def test_validate_only_handles_include_metal_flag(tmp_path: Path) -> None:
    xcode = _create_valid_xcode_layout(tmp_path, with_metal=False)
    fail_res = _run_validate(xcode, include_metal=True)
    assert fail_res.returncode != 0
    assert "Metal.xctoolchain" in fail_res.stderr

    (xcode / "Contents" / "Developer" / "Toolchains" / "Metal.xctoolchain").mkdir(parents=True)
    pass_res = _run_validate(xcode, include_metal=True)
    assert pass_res.returncode == 0, f"stderr={pass_res.stderr}"
    assert "Metal.xctoolchain" in pass_res.stdout


@pytest.mark.parametrize(
    "missing_rel",
    [
        "Contents/Info.plist",
        "Contents/Developer/Toolchains/XcodeDefault.xctoolchain",
        "Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS18.2.sdk",
        "Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX15.2.sdk",
    ],
)
def test_validate_only_rejects_incomplete_xcode_layout(
    tmp_path: Path, missing_rel: str
) -> None:
    xcode = _create_valid_xcode_layout(tmp_path)
    target = xcode / missing_rel
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()

    res = _run_validate(xcode)
    assert res.returncode != 0
    assert "Missing required paths" in res.stderr
