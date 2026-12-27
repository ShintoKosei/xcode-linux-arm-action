# SPDX-License-Identifier: GPL-3.0-only
"""Tests for preflight license/architecture/toolchain guards, disk reclamation, and host SwiftPM flags."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src import preflight, run_guest
from src.prepare_host_deps import (
    GUEST_SOURCE_PACKAGES_PATH,
    prepare_swiftpm_dependencies,
)
from src.run_guest import (
    DEFAULT_HEADLESS_XCODEBUILD_FLAGS,
    GUEST_DEVELOPER_DIR,
    GUEST_XCODE_PATH,
    build_guest_env_args,
    build_ikernel_exec_command,
    inject_xcodebuild_defaults,
    run_guest_command,
    write_runner_script,
)


@pytest.mark.parametrize("bad_value", ["", "false", "FALSE", "0", "no", "maybe"])
def test_enforce_apple_license_fails_closed_with_sla_urls(
    bad_value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        preflight.enforce_apple_license(bad_value)
    assert exc_info.value.code != 0
    err = capsys.readouterr().err
    assert preflight.APPLE_XCODE_SLA_URL in err
    assert preflight.APPLE_MACOS_SLA_URL in err


def test_enforce_apple_license_accepts_true() -> None:
    preflight.enforce_apple_license("true")
    preflight.enforce_apple_license(True)


@pytest.mark.parametrize("bad_arch", ["x86_64", "amd64", "i386", "arm64"])
def test_enforce_arm64_host_rejects_non_aarch64(
    bad_arch: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(preflight, "get_host_arch", lambda: bad_arch)
    with pytest.raises(SystemExit) as exc_info:
        preflight.enforce_arm64_host()
    assert exc_info.value.code != 0
    err = capsys.readouterr().err
    assert "runs-on: ubuntu-24.04-arm" in err
    assert bad_arch in err


def test_enforce_arm64_host_passes_on_aarch64(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight, "get_host_arch", lambda: "aarch64")
    assert preflight.enforce_arm64_host() == "aarch64"


def test_validate_toolchain_mode_allowlist_and_required_inputs() -> None:
    assert (
        preflight.validate_toolchain_mode(
            "url", xcode_archive_url="https://private.example.invalid/xcode-slim.tar.zst"
        )
        == "url"
    )
    assert (
        preflight.validate_toolchain_mode(
            "xcfetch", xcfetch_cookies_b64="eyJjb29raWVzIjpbXX0="
        )
        == "xcfetch"
    )

    for invalid_mode in ("", "public", "mirror", "github-release", "docker", "local"):
        with pytest.raises(ValueError, match="Unsupported toolchain-mode"):
            preflight.validate_toolchain_mode(invalid_mode, require_credentials=False)

    with pytest.raises(ValueError, match="xcode-archive-url"):
        preflight.validate_toolchain_mode("url", xcode_archive_url="")

    with pytest.raises(ValueError, match="xcfetch-cookies-b64"):
        preflight.validate_toolchain_mode("xcfetch", xcfetch_cookies_b64="")


def test_reclaim_disk_space_removes_configured_paths_when_enabled(tmp_path: Path) -> None:
    dotnet = tmp_path / "dotnet"
    android = tmp_path / "android"
    ghc = tmp_path / "ghc"
    for directory in (dotnet, android, ghc):
        directory.mkdir()
        (directory / "dummy.bin").write_bytes(b"1234")

    # Disabled mode leaves everything intact.
    assert preflight.reclaim_disk_space(enabled="false", paths=[dotnet, android, ghc]) == []
    assert dotnet.exists() and android.exists() and ghc.exists()

    # Enabled mode deletes all existing targets cleanly.
    removed = preflight.reclaim_disk_space(
        enabled="true", paths=[dotnet, android, ghc, tmp_path / "nonexistent"]
    )
    assert len(removed) == 3
    assert not dotnet.exists()
    assert not android.exists()
    assert not ghc.exists()


def test_prepare_swiftpm_and_xcodebuild_flag_injection(tmp_path: Path) -> None:
    proj = tmp_path / "AppProject"
    proj.mkdir()
    (proj / "Package.resolved").write_text(
        json.dumps({"version": 2, "pins": []}), encoding="utf-8"
    )

    sp_dir = tmp_path / "SourcePackages"
    prep = prepare_swiftpm_dependencies(proj, sp_dir)
    assert prep.guest_source_packages == GUEST_SOURCE_PACKAGES_PATH
    assert "-clonedSourcePackagesDirPath" in prep.xcodebuild_flags
    assert "/work/SourcePackages" in prep.xcodebuild_flags
    assert "-disableAutomaticPackageResolution" in prep.xcodebuild_flags
    assert "-skipPackageUpdates" in prep.xcodebuild_flags

    cmd = inject_xcodebuild_defaults(
        "xcodebuild -project Demo.xcodeproj -scheme Demo -sdk iphoneos build",
        extra_flags=prep.xcodebuild_flags,
    )
    for flag in DEFAULT_HEADLESS_XCODEBUILD_FLAGS:
        assert flag in cmd
    assert "-clonedSourcePackagesDirPath /work/SourcePackages" in cmd
    assert "-disableAutomaticPackageResolution" in cmd
    assert "-skipPackageUpdates" in cmd

    # Non-xcodebuild commands are untouched.
    assert inject_xcodebuild_defaults("echo hello") == "echo hello"


def test_guest_env_avoids_shadowed_duplicates_and_exports_xcode_path(tmp_path: Path) -> None:
    env_args = build_guest_env_args(
        proxy_env={"HTTPS_PROXY": "http://127.0.0.1:8080"},
        extra_env={"PATH": "/should/not/duplicate", "HOME": "/dup", "TMPDIR": "/dup", "CUSTOM": "1"},
    )
    keys = [env_args[i + 1].split("=", 1)[0] for i in range(0, len(env_args), 2)]
    assert "PATH" not in keys
    assert "HOME" not in keys
    assert "TMPDIR" not in keys
    assert "DEVELOPER_DIR" in keys
    assert "HTTPS_PROXY" in keys
    assert "CUSTOM" in keys

    exec_cmd = build_ikernel_exec_command(
        tmp_path / "ikernel",
        tmp_path / "root",
        "xcodebuild -version",
    )
    shell_script = exec_cmd[-1]
    assert f"export PATH={GUEST_XCODE_PATH}" in shell_script or f"PATH='{GUEST_XCODE_PATH}'" in shell_script
    assert GUEST_DEVELOPER_DIR in shell_script

    runner = write_runner_script(
        tmp_path / "idroid-run.sh",
        ikernel_path=tmp_path / "ikernel",
        root_dir=tmp_path / "root",
        work_dir=tmp_path,
        extra_xcodebuild_flags=("-skipPackageUpdates",),
    )
    text = runner.read_text(encoding="utf-8")
    assert 'exec "$IKERNEL"' not in text
    assert "trap cleanup EXIT INT TERM" in text
    assert '|| rc=$?' in text
    assert 'exit "$rc"' in text
    assert GUEST_XCODE_PATH in text
    assert GUEST_DEVELOPER_DIR in text
    assert "XCODE_SWIFTPM_FLAGS" in text


def test_run_guest_command_enforces_timeout_on_silent_sleeping_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "scrub.json"))
    monkeypatch.setattr(
        run_guest,
        "build_ikernel_exec_command",
        lambda *_args, **_kwargs: [sys.executable, "-c", "import time; time.sleep(30)"],
    )

    rc = run_guest_command(
        ikernel_path=tmp_path / "ikernel",
        root_dir=tmp_path / "root",
        work_dir=tmp_path / "work",
        command="sleep 30",
        timeout_minutes=0.005,  # 0.3s timeout
        boot_launchd=False,
    )
    assert rc == 124


def test_toolchain_mode_cache_requires_existing_archive(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("XCODE_CACHE_ARCHIVE_PATH", raising=False)
    with pytest.raises(ValueError, match="restore-xcode-cache"):
        preflight.validate_toolchain_mode("cache", xcode_archive_path="")
    with pytest.raises(ValueError, match="restore-xcode-cache"):
        preflight.validate_toolchain_mode("cache", xcode_archive_path=str(tmp_path / "missing.tar.zst"))

    archive = tmp_path / "xcode-slim.tar.zst"
    archive.write_bytes(b"x")
    assert preflight.validate_toolchain_mode("cache", xcode_archive_path=str(archive)) == "cache"

    monkeypatch.setenv("XCODE_CACHE_ARCHIVE_PATH", str(archive))
    assert preflight.validate_toolchain_mode("cache", xcode_archive_path="") == "cache"
