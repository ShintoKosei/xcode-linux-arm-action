# SPDX-License-Identifier: GPL-3.0-only
"""Tests for zero-Mac actions/stage-ios-sdk and src/stage_ios_sdk.py."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src import stage_ios_sdk


def _build_tar_bytes(
    files: dict[str, bytes],
    *,
    symlinks: dict[str, str] | None = None,
    compress_zstd: bool = False,
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
        for link_name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(link_name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tf.addfile(info)
    raw = buf.getvalue()
    if compress_zstd:
        zstd_bin = shutil.which("zstd")
        assert zstd_bin is not None
        return subprocess.run(
            [zstd_bin, "-q", "-c"],
            input=raw,
            capture_output=True,
            check=True,
        ).stdout
    return raw


@pytest.fixture()
def http_files() -> Iterator[tuple[str, dict[str, bytes], list[dict[str, str]]]]:
    routes: dict[str, bytes] = {}
    seen_headers: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen_headers.append({k.lower(): v for k, v in self.headers.items()})
            payload = routes.get(self.path)
            if payload is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", routes, seen_headers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "scrub.json"))
    for var in ("GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_STATE", "MACOS_CROSS_SCRUB_MANIFEST", "APPLE_CLANG_RT_OSX"):
        monkeypatch.delenv(var, raising=False)


def test_stage_ios_sdk_dedicated_archive_bridges_and_registers_scrub(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    http_files: tuple[str, dict[str, bytes], list[dict[str, str]]],
) -> None:
    base_url, routes, seen_headers = http_files
    payload = _build_tar_bytes(
        {
            "iPhoneOS.sdk/SDKSettings.json": b'{"CanonicalName":"iphoneos"}',
            "usr/lib/swift/iphoneos/libswiftCore.dylib": b"swift",
            "clang-rt/libclang_rt.ios.a": b"ios-rt",
        }
    )
    digest = hashlib.sha256(payload).hexdigest()
    routes["/iphoneos-sdk.tar.zst"] = payload

    env_file = tmp_path / "gh_env"
    out_file = tmp_path / "gh_out"
    companion = tmp_path / "companion.json"
    osx_dir = tmp_path / "osx-rt"
    osx_dir.mkdir()
    osx_rt = osx_dir / "libclang_rt.osx.a"
    osx_rt.write_bytes(b"osx-rt")
    monkeypatch.setenv("GITHUB_ENV", str(env_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    monkeypatch.setenv("MACOS_CROSS_SCRUB_MANIFEST", str(companion))
    monkeypatch.setenv("APPLE_CLANG_RT_OSX", str(osx_rt))

    stage_dir = tmp_path / "staged"
    outputs = stage_ios_sdk.stage_ios_sdk(
        ios_sdk_archive_url=f"{base_url}/iphoneos-sdk.tar.zst",
        ios_sdk_archive_sha256=digest,
        archive_headers="Authorization: Bearer demo-token",
        stage_dir=stage_dir,
    )

    assert seen_headers[0].get("authorization") == "Bearer demo-token"
    assert outputs["sha256"] == digest
    assert outputs["ios-sdk-path"] == str(stage_dir / "iPhoneOS.sdk")
    assert outputs["clang-rt-ios-path"] == str(stage_dir / "clang-rt" / "libclang_rt.ios.a")
    assert not (stage_dir / "_tmp_iphoneos-sdk.tar.zst").exists()
    assert (stage_dir / "iPhoneOS.sdk" / "SDKSettings.json").is_file()
    assert (osx_dir / "libclang_rt.ios.a").read_bytes() == b"ios-rt"

    env_text = env_file.read_text(encoding="utf-8")
    assert "IPHONEOS_SDKROOT" in env_text and "APPLE_CLANG_RT_IOS" in env_text
    out_text = out_file.read_text(encoding="utf-8")
    assert "ios-sdk-path" in out_text and "clang-rt-ios-path" in out_text and digest in out_text

    scrub = json.loads((tmp_path / "scrub.json").read_text(encoding="utf-8"))["scrub_paths"]
    assert str(stage_dir) in scrub
    assert str(osx_dir / "libclang_rt.ios.a") in scrub
    comp = json.loads(companion.read_text(encoding="utf-8"))["scrub_paths"]
    assert str(stage_dir) in comp and str(osx_dir / "libclang_rt.ios.a") in comp


@pytest.mark.parametrize("use_zstd", [False, True])
def test_stage_ios_sdk_streams_selectively_from_xcode_archive(
    tmp_path: Path,
    http_files: tuple[str, dict[str, bytes], list[dict[str, str]]],
    use_zstd: bool,
) -> None:
    if use_zstd and not shutil.which("zstd"):
        pytest.skip("zstd not available on PATH")
    base_url, routes, _ = http_files
    payload = _build_tar_bytes(
        {
            "Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS18.2.sdk/SDKSettings.json": b"{}",
            "Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/iphoneos/libswiftCore.dylib": b"swift",
            "Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/clang/17/lib/darwin/libclang_rt.ios.a": b"ios-rt",
            "Xcode.app/Contents/Developer/usr/bin/clang": b"BIG-HOST-BINARY-MUST-BE-SKIPPED",
        },
        symlinks={
            "Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS.sdk": "iPhoneOS18.2.sdk",
        },
        compress_zstd=use_zstd,
    )
    digest = hashlib.sha256(payload).hexdigest()
    routes["/xcode-slim.tar.zst"] = payload

    stage_dir = tmp_path / "streamed"
    outputs = stage_ios_sdk.stage_ios_sdk(
        xcode_archive_url=f"{base_url}/xcode-slim.tar.zst",
        xcode_archive_sha256=digest,
        stage_dir=stage_dir,
    )
    assert outputs["sha256"] == digest
    assert (stage_dir / "iPhoneOS.sdk" / "SDKSettings.json").is_file()
    assert (stage_dir / "usr" / "lib" / "swift" / "iphoneos" / "libswiftCore.dylib").read_bytes() == b"swift"
    assert (stage_dir / "clang-rt" / "libclang_rt.ios.a").read_bytes() == b"ios-rt"
    assert not any(stage_dir.rglob("clang")), "non-SDK host binaries must never be written to disk"
    assert not (stage_dir / "_raw_sdks").exists()


def test_stage_ios_sdk_rejects_sha_mismatch_for_both_modes(
    tmp_path: Path,
    http_files: tuple[str, dict[str, bytes], list[dict[str, str]]],
) -> None:
    base_url, routes, _ = http_files
    routes["/sdk.tar.zst"] = _build_tar_bytes({"iPhoneOS.sdk/SDKSettings.json": b"{}"})
    routes["/xcode.tar.zst"] = _build_tar_bytes(
        {"Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS18.2.sdk/SDKSettings.json": b"{}"}
    )

    stage_a = tmp_path / "bad-a"
    with pytest.raises(stage_ios_sdk.StageIosSdkError, match="SHA-256 mismatch"):
        stage_ios_sdk.stage_ios_sdk(
            ios_sdk_archive_url=f"{base_url}/sdk.tar.zst",
            ios_sdk_archive_sha256="0" * 64,
            stage_dir=stage_a,
        )
    assert not stage_a.exists()

    stage_b = tmp_path / "bad-b"
    with pytest.raises(stage_ios_sdk.StageIosSdkError, match="SHA-256 mismatch"):
        stage_ios_sdk.stage_ios_sdk(
            xcode_archive_url=f"{base_url}/xcode.tar.zst",
            xcode_archive_sha256="0" * 64,
            stage_dir=stage_b,
        )
    assert not stage_b.exists(), "failed streaming SHA verification must wipe extracted files"


def test_stage_ios_sdk_license_gate_and_missing_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INPUT_ACCEPT_APPLE_LICENSE", raising=False)
    monkeypatch.delenv("INPUT_ACCEPT-APPLE-LICENSE", raising=False)
    with pytest.raises(SystemExit):
        stage_ios_sdk.main()
    with pytest.raises(stage_ios_sdk.StageIosSdkError, match="ios-sdk-archive-url"):
        stage_ios_sdk.stage_ios_sdk()


def test_stage_ios_sdk_action_manifest() -> None:
    data = yaml.safe_load((REPO_ROOT / "actions" / "stage-ios-sdk" / "action.yml").read_text(encoding="utf-8"))
    assert data["author"] == "ShintoKosei"
    assert 1 <= len(data["description"]) <= 125
    assert data["inputs"]["accept-apple-license"]["default"] == "false"
    assert data["runs"]["using"] == "composite"
    steps = data["runs"]["steps"]
    hook = next(s for s in steps if str(s.get("uses", "")).endswith("actions/cleanup-hook@v1"))
    assert "scrub-paths" in hook.get("with", {})
