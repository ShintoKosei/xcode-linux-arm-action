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


def _write_fake_tools(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    lipo = bin_dir / "lipo"
    lipo.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "-archs" ]; then\n'
        '  if [ "$(head -c 4 "$2" | od -An -tx1 | tr -d " \\n")" = "cafebabe" ]; then echo "x86_64 arm64"; else echo arm64; fi\n'
        '  exit 0\n'
        "fi\n"
        'if [ "$1" = "-thin" ]; then printf "THIN-ARM64" > "$5"; exit 0; fi\n'
        "exit 1\n",
        encoding="utf-8",
        newline="\n",
    )
    zstd = bin_dir / "zstd"
    zstd.write_text(
        "#!/usr/bin/env bash\n"
        'out=""\n'
        'while [ $# -gt 0 ]; do if [ "$1" = "-o" ]; then out="$2"; shift; fi; shift; done\n'
        'cat > "$out"\n',
        encoding="utf-8",
        newline="\n",
    )
    lipo.chmod(0o755)
    zstd.chmod(0o755)


def _run_pack(tmp_path: Path, xcode: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "fakebin"
    _write_fake_tools(bin_dir)
    env = dict(os.environ)
    env["PATH"] = _to_bash_path(bin_dir) + os.pathsep.replace(";", ":") + env.get("PATH", "")
    cmd = [_find_bash(), _to_bash_path(TOOL_SCRIPT), "--input", _to_bash_path(xcode), *extra]
    return subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)


def test_thin_arm64_skips_sdks_and_preserves_host_install(tmp_path: Path) -> None:
    import tarfile

    xcode = _create_valid_xcode_layout(tmp_path)
    fat = b"\xca\xfe\xba\xbe" + b"FAT-PAYLOAD" * 4
    host_tool = xcode / "Contents" / "Developer" / "usr" / "bin" / "hosttool"
    sdk_lib = (
        xcode / "Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS18.2.sdk/usr/lib/libfat.a"
    )
    clang_rt = (
        xcode / "Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/clang/17/lib/darwin/libclang_rt.osx.a"
    )
    swift_rt = (
        xcode / "Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/iphoneos/libswiftFat.dylib"
    )
    for f in (host_tool, sdk_lib, clang_rt, swift_rt):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(fat)
    if os.name == "posix":
        host_tool.chmod(0o555)

    out = tmp_path / "out" / "xcode-slim.tar.zst"
    res = _run_pack(tmp_path, xcode, "--output", _to_bash_path(out), "--thin-arm64")
    assert res.returncode == 0, res.stderr
    assert "Thinned 1 fat Mach-O" in res.stdout
    # Host install must be untouched.
    assert host_tool.read_bytes() == fat

    # fake zstd stores the raw tar stream
    with tarfile.open(out, "r:") as tf:
        members = {m.name: m for m in tf.getmembers() if m.isfile()}
        contents = {name: tf.extractfile(m).read() for name, m in members.items()}
    host_name = next(k for k in contents if k.endswith("hosttool"))
    assert contents[host_name] == b"THIN-ARM64"
    if os.name == "posix":
        assert (members[host_name].mode & 0o777) == 0o555
    assert contents[next(k for k in contents if k.endswith("libfat.a"))] == fat
    assert contents[next(k for k in contents if k.endswith("libclang_rt.osx.a"))] == fat
    assert contents[next(k for k in contents if k.endswith("libswiftFat.dylib"))] == fat


def test_emit_ios_sdk_layout(tmp_path: Path) -> None:
    import tarfile

    xcode = _create_valid_xcode_layout(tmp_path)
    dev = xcode / "Contents" / "Developer"
    sdk = dev / "Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS18.2.sdk"
    (sdk / "SDKSettings.json").write_text("{}", encoding="utf-8")
    swift = dev / "Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/iphoneos"
    swift.mkdir(parents=True)
    (swift / "libswiftCore.dylib").write_bytes(b"x")
    clang = dev / "Toolchains/XcodeDefault.xctoolchain/usr/lib/clang/17/lib/darwin"
    clang.mkdir(parents=True)
    (clang / "libclang_rt.ios.a").write_bytes(b"i")
    (clang / "libclang_rt.osx.a").write_bytes(b"o")

    out = tmp_path / "iphoneos-sdk.tar.zst"
    res = _run_pack(tmp_path, xcode, "--emit-ios-sdk", _to_bash_path(out))
    assert res.returncode == 0, res.stderr
    assert "IOS-SDK-SHA-256:" in res.stdout
    with tarfile.open(out, "r:") as tf:
        names = {m.name.lstrip("./") for m in tf.getmembers()}
    assert "iPhoneOS.sdk/SDKSettings.json" in names
    assert "usr/lib/swift/iphoneos/libswiftCore.dylib" in names
    assert "clang-rt/libclang_rt.ios.a" in names
    assert "clang-rt/libclang_rt.osx.a" in names
