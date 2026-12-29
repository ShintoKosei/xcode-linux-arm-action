# SPDX-License-Identifier: GPL-3.0-only
from __future__ import annotations

import os
import plistlib
import shutil
import struct
import zipfile
from pathlib import Path

import pytest

from src import package_ipa, runtime_testing


def _locate_cached_rcodesign() -> Path | None:
    env_rc = os.environ.get("RCODESIGN_BIN", "").strip()
    if env_rc and Path(env_rc).is_file():
        return Path(env_rc)
    found = shutil.which("rcodesign")
    return Path(found) if found else None


def _stage_work_rcodesign(work_dir: Path) -> bool:
    rc = _locate_cached_rcodesign()
    if rc is None:
        return False
    dst = work_dir / "tools" / "rcodesign"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copy2(rc, dst)
        os.chmod(dst, 0o755)
    return True


def test_live_compile_uitree_probe_and_inject_into_real_tipa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "work"
    if not _stage_work_rcodesign(work_dir):
        pytest.skip("rcodesign binary not cached in offline environment")
    monkeypatch.setattr(runtime_testing, "ensure_rcodesign", lambda _wd: work_dir / "tools" / "rcodesign")

    # Synthesize a real clang+lld linked ARM64 Mach-O .tipa archive for probe injection.
    tipa_path = tmp_path / "ClassicApp.tipa"
    clang_bin, lld_bin = runtime_testing._ensure_clang_and_lld()
    stub = tmp_path / "stub"
    (stub / "usr" / "lib").mkdir(parents=True)
    (stub / "libSystem.B.tbd").write_text(runtime_testing._LIBSYSTEM_TBD, encoding="utf-8")
    c_src = tmp_path / "main.c"
    c_src.write_text("int main(void) { return 0; }\n", encoding="utf-8")
    obj = tmp_path / "main.o"
    exe = tmp_path / "DemoApp"
    import subprocess

    subprocess.run([clang_bin, "--target=arm64-apple-ios16.0", "-nostdinc", "-c", str(c_src), "-o", str(obj)], check=True)
    lld_prefix = [lld_bin] if "ld64" in Path(lld_bin).name.lower() else [lld_bin, "-flavor", "darwin"]
    subprocess.run(
        [*lld_prefix, "-dynamic", "-arch", "arm64", "-platform_version", "ios", "16.0", "18.0", "-syslibroot", str(stub), f"-L{stub}", "-lSystem.B", "-o", str(exe), str(obj)],
        check=True,
    )
    subprocess.run([str(work_dir / "tools" / "rcodesign"), "sign", str(exe)], check=True)
    with zipfile.ZipFile(tipa_path, "w") as zf:
        zf.writestr(
            "Payload/ClassicApp.app/Info.plist",
            plistlib.dumps(
                {
                    "CFBundleIdentifier": "com.example.classicapp",
                    "CFBundleExecutable": "ClassicApp",
                    "CFBundleName": "ClassicApp",
                }
            ),
        )
        zf.write(exe, "Payload/ClassicApp.app/ClassicApp")

    root_dir = tmp_path / "rootfs"
    root_dir.mkdir()
    plan = runtime_testing.stage_boot_guest_plan(
        root_dir,
        work_dir,
        system="ios",
        fwprep_path=tmp_path / "fwprep",
        app_path=str(tipa_path),
        compile_helper=False,
        inject_ui_probe=True,
    )

    assert plan["bundle_id"] == "com.example.classicapp"
    assert plan["ui_probe_lc_injected"] is True
    assert plan["ui_probe_dylib_guest"] == "/private/var/idroid/staged/ClassicApp.app/idroid-uitree-probe.dylib"

    staged_app = Path(plan["staged_app_host"])
    probe_dylib = staged_app / "idroid-uitree-probe.dylib"
    main_exe = staged_app / "ClassicApp"
    assert probe_dylib.is_file()
    assert main_exe.is_file()

    # Verify probe dylib is a valid signed ARM64 MH_DYLIB (filetype == 6)
    probe_info = package_ipa.parse_macho_bytes(probe_dylib.read_bytes())
    assert probe_info.slices[0].has_code_signature is True and probe_info.slices[0].filetype == 6
    assert probe_info.slices[0].cputype == 0x0100000C

    # Verify main executable still has valid code signature as final load command AND contains @executable_path/idroid-uitree-probe.dylib!
    exe_raw = main_exe.read_bytes()
    exe_info = package_ipa.parse_macho_bytes(exe_raw)
    assert exe_info.slices[0].has_code_signature is True
    assert b"@executable_path/idroid-uitree-probe.dylib" in exe_raw

    # Verify LC_CODE_SIGNATURE (0x1D) is strictly the final load command in the patched + re-signed executable
    _magic, _cpu, _sub, _ft, ncmds, _sz, _fl, _res = struct.unpack_from("<IIIIIIII", exe_raw, 0)
    pos = 32
    last_cmd = 0
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack_from("<II", exe_raw, pos)
        last_cmd = cmd
        pos += cmdsize
    assert last_cmd == 0x1D


def test_extract_root_app_zip_without_payload_wrapper(tmp_path: Path) -> None:
    app_zip = tmp_path / "MacWidget.app.zip"
    with zipfile.ZipFile(app_zip, "w") as zf:
        zf.writestr(
            "MacWidget.app/Contents/Info.plist",
            plistlib.dumps({"CFBundleIdentifier": "com.example.macwidget", "CFBundleExecutable": "MacWidget"}),
        )
        zf.writestr("MacWidget.app/Contents/MacOS/MacWidget", b"stub")

    extracted = runtime_testing._extract_app_bundle(app_zip, tmp_path / "Applications")
    assert extracted.name == "MacWidget.app"
    assert (extracted / "Contents" / "MacOS" / "MacWidget").is_file()


def test_local_cli_boot_and_test_inject_ui_probe_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src import local_cli

    captured: list[dict[str, object]] = []

    def _fake_run_boot_and_test(**kwargs: object) -> dict[str, object]:
        captured.append(dict(kwargs))
        return {"exit_code": 0}

    monkeypatch.setattr(local_cli, "run_boot_and_test", _fake_run_boot_and_test)
    monkeypatch.setattr(local_cli, "enforce_local_arm64_or_signpost", lambda _cmd: True)
    monkeypatch.setattr(local_cli, "enforce_apple_license", lambda _accepted: None)
    monkeypatch.setattr(local_cli, "validate_rootfs_filesystem", lambda raw: Path(raw))

    work_dir = tmp_path / "work"
    out_dir = tmp_path / "out"

    # Default: inject_ui_probe=True
    rc_default = local_cli.main(
        [
            "boot-and-test",
            "--accept-apple-license",
            "--work-dir",
            str(work_dir),
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc_default == 0
    assert captured[-1]["inject_ui_probe"] is True

    # Opt-out flag: --no-inject-ui-probe -> inject_ui_probe=False
    rc_opt_out = local_cli.main(
        [
            "boot-and-test",
            "--accept-apple-license",
            "--no-inject-ui-probe",
            "--work-dir",
            str(work_dir),
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc_opt_out == 0
    assert captured[-1]["inject_ui_probe"] is False
