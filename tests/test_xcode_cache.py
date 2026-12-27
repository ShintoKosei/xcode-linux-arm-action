# SPDX-License-Identifier: GPL-3.0-only
"""Tests for private actions/cache Xcode seed/restore helpers and sub-action manifests."""

from __future__ import annotations

import io
import json
import os
import plistlib
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src import xcode_cache
from src.xcode_cache import (
    XcodeCacheError,
    compute_cache_keys,
    restore_finalize,
    seed_prepare,
    sha256_file,
)


@pytest.fixture(autouse=True)
def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "scrub.json"))
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    for var in ("GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_STATE", "MACOS_CROSS_SCRUB_MANIFEST", "APPLE_CLANG_RT_OSX"):
        monkeypatch.delenv(var, raising=False)


def _make_tar(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for name, data in members.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))


def _seed_cache_dir(root: Path, kind: str, members: dict[str, bytes], *, tamper: bool = False) -> Path:
    cache_dir = root / kind
    cache_dir.mkdir(parents=True)
    archive = cache_dir / xcode_cache.ARCHIVE_NAMES[kind]
    _make_tar(archive, members)
    manifest = {
        "component": "xcode-slim" if kind == "slim" else "iphoneos-sdk",
        "xcode_version": "16.2",
        "build_version": "16C5032a",
        "sha256": "0" * 64 if tamper else sha256_file(archive),
        "size_bytes": archive.stat().st_size,
        "thin_arm64": True,
    }
    (cache_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return archive


def _fake_xcode(tmp_path: Path) -> Path:
    app = tmp_path / "Applications" / "Xcode_16.2.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "16.2"}))
    (app / "Contents" / "version.plist").write_bytes(plistlib.dumps({"ProductBuildVersion": "16C5032a"}))
    return app


def test_cache_keys_are_deterministic() -> None:
    keys = compute_cache_keys("pfx", "16.2", "16C5032a")
    assert keys["slim-cache-key"] == "pfx-slim-16.2-16C5032a"
    assert keys["ios-sdk-cache-key"] == "pfx-ios-sdk-16.2-16C5032a"


def test_restore_slim_exports_env_and_verifies_sha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / "gh_env"
    out_file = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_ENV", str(env_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    root = tmp_path / "ws" / xcode_cache.DEFAULT_STAGING_DIRNAME
    archive = _seed_cache_dir(root, "slim", {"Contents/Info.plist": b"x"})

    outputs = restore_finalize(component="xcode-slim")
    assert outputs["cache-hit"] == "true"
    assert outputs["archive-path"] == str(archive)
    assert "XCODE_CACHE_ARCHIVE_PATH" in env_file.read_text(encoding="utf-8")
    assert sha256_file(archive) in env_file.read_text(encoding="utf-8")
    scrub = json.loads((tmp_path / "scrub.json").read_text(encoding="utf-8"))
    assert str(root) in scrub["scrub_paths"]


def test_restore_rejects_tampered_archive(tmp_path: Path) -> None:
    root = tmp_path / "ws" / xcode_cache.DEFAULT_STAGING_DIRNAME
    _seed_cache_dir(root, "slim", {"a": b"x"}, tamper=True)
    with pytest.raises(XcodeCacheError, match="SHA-256 mismatch"):
        restore_finalize(component="xcode-slim")


def test_restore_cache_miss_guidance_and_soft_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(XcodeCacheError, match="seed-xcode-cache"):
        restore_finalize(component="xcode-slim", fail_on_cache_miss=True)
    out_file = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    assert restore_finalize(component="xcode-slim", fail_on_cache_miss=False) == {"cache-hit": "false"}
    assert "cache-hit" in out_file.read_text(encoding="utf-8")
    with pytest.raises(XcodeCacheError, match="Unsupported component"):
        restore_finalize(component="bogus")


def test_restore_ios_sdk_extracts_deletes_archive_and_bridges_clang_rt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "gh_env"
    monkeypatch.setenv("GITHUB_ENV", str(env_file))
    osx_dir = tmp_path / "osx-rt"
    osx_dir.mkdir()
    osx_rt = osx_dir / "libclang_rt.osx.a"
    osx_rt.write_bytes(b"osx")
    monkeypatch.setenv("APPLE_CLANG_RT_OSX", str(osx_rt))

    root = tmp_path / "ws" / xcode_cache.DEFAULT_STAGING_DIRNAME
    archive = _seed_cache_dir(
        root,
        "ios-sdk",
        {
            "iPhoneOS.sdk/SDKSettings.json": b"{}",
            "clang-rt/libclang_rt.ios.a": b"ios",
        },
    )
    outputs = restore_finalize(component="iphoneos-sdk")
    sdk = root / "ios-sdk-extracted" / "iPhoneOS.sdk"
    assert outputs["ios-sdk-path"] == str(sdk)
    assert (sdk / "SDKSettings.json").is_file()
    assert not archive.exists(), "archive must be deleted after extraction to save disk"
    env_text = env_file.read_text(encoding="utf-8")
    assert "IPHONEOS_SDKROOT" in env_text and "APPLE_CLANG_RT_IOS" in env_text
    assert (osx_dir / "libclang_rt.ios.a").read_bytes() == b"ios"
    scrub = json.loads((tmp_path / "scrub.json").read_text(encoding="utf-8"))
    assert str(osx_dir / "libclang_rt.ios.a") in scrub["scrub_paths"]


def test_restore_ios_sdk_requires_sdk_settings(tmp_path: Path) -> None:
    root = tmp_path / "ws" / xcode_cache.DEFAULT_STAGING_DIRNAME
    _seed_cache_dir(root, "ios-sdk", {"iPhoneOS.sdk/readme.txt": b"x"})
    with pytest.raises(XcodeCacheError, match="SDKSettings"):
        restore_finalize(component="iphoneos-sdk")


def test_restore_also_registers_companion_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    companion = tmp_path / "companion.json"
    monkeypatch.setenv("MACOS_CROSS_SCRUB_MANIFEST", str(companion))
    root = tmp_path / "ws" / xcode_cache.DEFAULT_STAGING_DIRNAME
    _seed_cache_dir(root, "slim", {"a": b"x"})
    restore_finalize(component="xcode-slim")
    assert str(root) in json.loads(companion.read_text(encoding="utf-8"))["scrub_paths"]


def test_seed_prepare_rejects_pull_request_and_non_macos(tmp_path: Path) -> None:
    with pytest.raises(XcodeCacheError, match="macOS runner"):
        xcode_cache.seed_keys(platform="linux", event_name="workflow_dispatch")
    with pytest.raises(XcodeCacheError, match="pull_request"):
        xcode_cache.seed_keys(platform="darwin", event_name="pull_request")
    with pytest.raises(XcodeCacheError, match="macOS runner"):
        seed_prepare(platform="linux", event_name="workflow_dispatch")
    with pytest.raises(XcodeCacheError, match="pull_request"):
        seed_prepare(platform="darwin", event_name="pull_request")


def test_seed_prepare_sdk_only_skips_slim_pack(tmp_path: Path) -> None:
    app = _fake_xcode(tmp_path)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        cmd = list(cmd)
        calls.append(cmd)
        if cmd[0] == "bash":
            Path(cmd[cmd.index("--emit-ios-sdk") + 1]).write_bytes(b"sdk")
        return subprocess.CompletedProcess(cmd, 0, stdout="Authority=Software Signing\n", stderr="")

    out = seed_prepare(
        xcode_path=str(app),
        build_slim=False,
        build_ios_sdk=True,
        platform="darwin",
        event_name="workflow_dispatch",
        run=fake_run,
    )
    pack = next(c for c in calls if c[0] == "bash")
    assert "--emit-ios-sdk" in pack
    assert "--output" not in pack and "--thin-arm64" not in pack
    assert "ios-sdk-sha256" in out and "slim-sha256" not in out


def test_seed_prepare_verifies_signature_and_packages(tmp_path: Path) -> None:
    app = _fake_xcode(tmp_path)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        cmd = list(cmd)
        calls.append(cmd)
        if cmd[0] == "bash":
            Path(cmd[cmd.index("--output") + 1]).write_bytes(b"slim")
            if "--emit-ios-sdk" in cmd:
                Path(cmd[cmd.index("--emit-ios-sdk") + 1]).write_bytes(b"sdk")
        return subprocess.CompletedProcess(cmd, 0, stdout="Authority=Software Signing\n", stderr="")

    out = seed_prepare(
        xcode_path=str(app),
        platform="darwin",
        event_name="workflow_dispatch",
        run=fake_run,
    )
    assert calls[0][:3] == ["/usr/bin/codesign", "--verify", "--verbose=2"]
    pack = next(c for c in calls if c[0] == "bash")
    assert "--thin-arm64" in pack and "--emit-ios-sdk" in pack
    assert out["slim-cache-key"] == "xcode-linux-arm-v1-slim-16.2-16C5032a"
    root = tmp_path / "ws" / xcode_cache.DEFAULT_STAGING_DIRNAME
    slim_manifest = json.loads((root / "slim" / "manifest.json").read_text(encoding="utf-8"))
    sdk_manifest = json.loads((root / "ios-sdk" / "manifest.json").read_text(encoding="utf-8"))
    assert slim_manifest["thin_arm64"] is True and slim_manifest["component"] == "xcode-slim"
    assert slim_manifest["sha256"] == out["slim-sha256"]
    assert sdk_manifest["component"] == "iphoneos-sdk"
    scrub = json.loads((tmp_path / "scrub.json").read_text(encoding="utf-8"))
    assert str(root) in scrub["scrub_paths"]


def test_seed_prepare_fails_when_signature_invalid(tmp_path: Path) -> None:
    app = _fake_xcode(tmp_path)

    def bad_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="invalid signature")

    with pytest.raises(XcodeCacheError, match="codesign --verify failed"):
        seed_prepare(xcode_path=str(app), platform="darwin", event_name="workflow_dispatch", run=bad_run)


def test_locate_xcode_by_version_and_xcode_select(tmp_path: Path) -> None:
    app = _fake_xcode(tmp_path)
    assert xcode_cache.locate_xcode("", "16.2", applications_dir=app.parent) == app

    def fake_select(cmd, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(list(cmd), 0, stdout=f"{app}/Contents/Developer\n", stderr="")

    assert xcode_cache.locate_xcode(run=fake_select) == app
    with pytest.raises(XcodeCacheError):
        xcode_cache.locate_xcode("", "99.9", applications_dir=app.parent)


def test_license_gate_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INPUT_ACCEPT_APPLE_LICENSE", raising=False)
    monkeypatch.delenv("INPUT_ACCEPT-APPLE-LICENSE", raising=False)
    with pytest.raises(SystemExit):
        xcode_cache.main(["check-license"])
    monkeypatch.setenv("INPUT_ACCEPT-APPLE-LICENSE", "true")
    assert xcode_cache.main(["check-license"]) == 0
    assert xcode_cache.main(["bogus"]) == 2


@pytest.mark.parametrize("rel", ["seed-xcode-cache", "restore-xcode-cache", "cleanup-hook"])
def test_sub_action_manifests(rel: str) -> None:
    path = REPO_ROOT / "actions" / rel / "action.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["author"] == "ShintoKosei"
    assert 1 <= len(data["description"]) <= 125
    assert data["inputs"]["accept-apple-license"]["default"] == "false"
    if rel == "cleanup-hook":
        assert data["runs"]["using"] == "node24"
        assert data["runs"]["post"] == "../../dist/post.mjs"
        assert (path.parent / data["runs"]["main"]).resolve().is_file()
    else:
        assert data["runs"]["using"] == "composite"
        uses = [s.get("uses", "") for s in data["runs"]["steps"]]
        assert any(u.endswith("actions/cleanup-hook@v1") for u in uses)
        assert any(u.startswith("actions/cache/") and u.endswith("@v6") for u in uses)


def test_register_cleanup_hook_initializes_manifest_and_enforces_license(tmp_path: Path) -> None:
    import shutil

    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    script = REPO_ROOT / "dist" / "register-cleanup-main.mjs"
    manifest = tmp_path / "m.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith("INPUT_")}
    env["XCODE_ACTION_SCRUB_MANIFEST"] = str(manifest)
    denied = subprocess.run([node, str(script)], env=env, capture_output=True, text=True)
    assert denied.returncode == 1 and "xcode.pdf" in denied.stderr
    env["INPUT_ACCEPT-APPLE-LICENSE"] = "true"
    env["INPUT_SCRUB-PATHS"] = "/tmp/extra-xcode-scrub\nrel-xcode-cache"
    ok = subprocess.run([node, str(script)], env=env, capture_output=True, text=True)
    assert ok.returncode == 0
    scrub_paths = json.loads(manifest.read_text(encoding="utf-8"))["scrub_paths"]
    assert "/tmp/extra-xcode-scrub" in scrub_paths
    assert str((tmp_path / "ws" / "rel-xcode-cache").resolve()) in scrub_paths


def test_restore_action_registers_scrub_and_exact_suffix() -> None:
    data = yaml.safe_load((REPO_ROOT / "actions" / "restore-xcode-cache" / "action.yml").read_text(encoding="utf-8"))
    steps = data["runs"]["steps"]
    hook = next(s for s in steps if str(s.get("uses", "")).endswith("actions/cleanup-hook@v1"))
    assert "scrub-paths" in hook.get("with", {})
    coords = next(s for s in steps if s.get("id") == "coords")
    assert 'echo "restore-key="' in coords["run"]

