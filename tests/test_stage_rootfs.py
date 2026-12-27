# SPDX-License-Identifier: GPL-3.0-only
"""Tests for rootfs staging order, guest idroid-dns compilation, and headless launchd pruning."""

from __future__ import annotations

import http.server
import json
import os
import plistlib
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src import prepare_host_deps, stage_rootfs


def _sample_launchd_doc() -> dict:
    return {
        "LaunchDaemons": {
            "/System/Library/LaunchDaemons/com.apple.WindowServer.plist": {
                "Label": "com.apple.WindowServer",
                "ProgramArguments": [
                    "/System/Library/PrivateFrameworks/SkyLight.framework/Resources/WindowServer"
                ],
            },
            "/System/Library/LaunchDaemons/com.apple.loginwindow.plist": {
                "Label": "com.apple.loginwindow",
                "Program": "/System/Library/CoreServices/loginwindow.app/Contents/MacOS/loginwindow",
            },
            "/System/Library/LaunchDaemons/com.apple.custom.gui.plist": {
                "Label": "com.apple.custom.gui",
                "ProgramArguments": ["/opt/gui/WindowServer", "--headless-off"],
            },
            "/System/Library/LaunchDaemons/dev.idroid.dns.plist": {
                "Label": "dev.idroid.dns",
                "ProgramArguments": ["/usr/libexec/idroid-dns"],
            },
            "/System/Library/LaunchDaemons/com.example.ci.runner.plist": {
                "Label": "com.example.ci.runner",
                "ProgramArguments": ["/usr/local/bin/ci-runner"],
            },
            "/System/Library/LaunchDaemons/com.apple.syslogd.plist": {
                "Label": "com.apple.syslogd",
                "Program": "/usr/sbin/syslogd",
            },
        }
    }


def test_unpack_macos_rootfs_runs_install_and_data_only_without_premature_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, check=True, **_kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(stage_rootfs.subprocess, "run", fake_run)

    fwprep = tmp_path / "fwprep"
    ikernel = tmp_path / "ikernel"
    fw_dir = tmp_path / "firmware"
    root_dir = tmp_path / "root"
    fw_dir.mkdir()
    root_dir.mkdir()

    stage_rootfs.unpack_macos_rootfs(fwprep, ikernel, fw_dir, root_dir)

    assert len(calls) == 2
    assert calls[0][0:2] == [str(fwprep), "install"]
    assert calls[1][0:2] == [str(fwprep), "data"]
    assert all(cmd[1] != "job" for cmd in calls)


def test_stage_environment_strict_post_xcode_sequence_and_guest_idroid_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "scrub.json"))
    events: list[str] = []
    captured_ikernel_cmd: list[str] = []

    work_dir = tmp_path / "work"
    root_dir = work_dir / "root"
    ikernel_path = work_dir / "bin" / "ikernel"
    fwprep_path = work_dir / "bin" / "fwprep"
    host_ws = tmp_path / "workspace"
    host_ws.mkdir()

    # Prepare upstream guest/dns sources inside work_dir/iDroid-src.
    dns_src_dir = work_dir / "iDroid-src" / "guest" / "dns"
    dns_src_dir.mkdir(parents=True)
    (dns_src_dir / "idroid-dns.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    (dns_src_dir / "idroid-dns.entitlements").write_text(
        "<plist><dict/></plist>\n", encoding="utf-8"
    )

    # Prepare launchd.plist.orig so simulated fwprep job refreshes launchd.plist from .orig.
    xpc_dir = root_dir / "System" / "Library" / "xpc"
    xpc_dir.mkdir(parents=True)
    orig_plist = xpc_dir / "launchd.plist.orig"
    orig_plist.write_bytes(plistlib.dumps(_sample_launchd_doc(), fmt=plistlib.FMT_BINARY))

    disabled_dir = root_dir / "private" / "var" / "db" / "com.apple.xpc.launchd"
    disabled_dir.mkdir(parents=True)
    disabled_plist = disabled_dir / "disabled.plist"
    disabled_plist.write_bytes(plistlib.dumps({"com.apple.other": True}, fmt=plistlib.FMT_XML))

    def fake_build(wd: Path, **_kwargs):
        events.append("build_idroid_binaries")
        ikernel_path.parent.mkdir(parents=True, exist_ok=True)
        ikernel_path.write_bytes(b"ELF")
        fwprep_path.write_bytes(b"ELF")
        return ikernel_path, fwprep_path

    def fake_ipsw(wd: Path, *, ipsw_url: str = ""):
        events.append("stage_ipsw_firmware")
        fw = wd / "firmware"
        fw.mkdir(parents=True, exist_ok=True)
        return fw

    def fake_unpack(fwp: Path, ik: Path, fw: Path, rd: Path):
        events.append("unpack_macos_rootfs")
        return rd

    def fake_sync(rd: Path):
        events.append("sync_host_certificates_and_network")
        return {}

    def fake_mount(rd: Path, ws: Path, *, work_dir: Path):
        events.append("mount_guest_workspace")
        return rd / "work" / "workspace"

    def fake_provision_xcode(rd: Path, wd: Path, **_kwargs):
        events.append("provision_xcode")
        xcode = rd / "Applications" / "Xcode.app"
        (xcode / "Contents").mkdir(parents=True, exist_ok=True)
        (xcode / "Contents" / "Info.plist").write_text("<plist><dict/></plist>", encoding="utf-8")
        return xcode

    def fake_subprocess_run(cmd, check=True, **_kwargs):
        cmd_list = list(cmd)
        if cmd_list[0] == str(ikernel_path):
            events.append("compile_and_stage_guest_idroid_dns")
            captured_ikernel_cmd[:] = cmd_list
            # Verify source files were staged into /private/tmp/idroid-dns-build before compile.
            staged_tmp = root_dir / "private" / "tmp" / "idroid-dns-build"
            assert (staged_tmp / "idroid-dns.c").is_file()
            assert (staged_tmp / "idroid-dns.entitlements").is_file()
            # Simulate compiled + signed Mach-O output at /usr/libexec/idroid-dns.
            out_bin = root_dir / "usr" / "libexec" / "idroid-dns"
            out_bin.parent.mkdir(parents=True, exist_ok=True)
            out_bin.write_bytes(b"\xcf\xfa\xed\xfe")
            return subprocess.CompletedProcess(cmd_list, 0)

        if cmd_list[0] == str(fwprep_path) and cmd_list[1] == "job":
            events.append("fwprep_job")
            assert (root_dir / "usr" / "libexec" / "idroid-dns").is_file()
            # Simulate upstream fwprep job refreshing launchd.plist from launchd.plist.orig.
            (xpc_dir / "launchd.plist").write_bytes(orig_plist.read_bytes())
            return subprocess.CompletedProcess(cmd_list, 0)

        raise AssertionError(f"Unexpected subprocess command: {cmd_list}")

    real_prune = stage_rootfs.prune_headless_launchd_plist

    def tracked_prune(rd: Path):
        events.append("prune_headless_launchd_plist")
        return real_prune(rd)

    monkeypatch.setattr(stage_rootfs, "build_idroid_binaries", fake_build)
    monkeypatch.setattr(stage_rootfs, "stage_ipsw_firmware", fake_ipsw)
    monkeypatch.setattr(stage_rootfs, "unpack_macos_rootfs", fake_unpack)
    monkeypatch.setattr(stage_rootfs, "sync_host_certificates_and_network", fake_sync)
    monkeypatch.setattr(stage_rootfs, "mount_guest_workspace", fake_mount)
    monkeypatch.setattr(stage_rootfs, "provision_xcode", fake_provision_xcode)
    monkeypatch.setattr(stage_rootfs, "stage_optional_guest_dns", lambda _wd, _rd: None)
    monkeypatch.setattr(stage_rootfs.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(stage_rootfs, "prune_headless_launchd_plist", tracked_prune)

    stage_rootfs.stage_environment(
        work_dir=work_dir,
        toolchain_mode="url",
        xcode_archive_url="https://private.example.invalid/xcode-slim.tar.zst",
        host_workspace=host_ws,
    )

    # Verify strict required ordering after provision_xcode.
    assert events[-4:] == [
        "provision_xcode",
        "compile_and_stage_guest_idroid_dns",
        "fwprep_job",
        "prune_headless_launchd_plist",
    ]

    # Verify exact guest xcrun clang + codesign command line.
    assert captured_ikernel_cmd[:6] == [
        str(ikernel_path),
        "--root",
        str(root_dir),
        "--panel-port",
        "0",
        "/bin/sh",
    ]
    shell_cmd = captured_ikernel_cmd[-1]
    assert (
        "/usr/bin/xcrun --sdk macosx clang -arch arm64 -mmacosx-version-min=15.0 "
        "-O1 -fblocks -framework CoreFoundation -framework SystemConfiguration"
    ) in shell_cmd
    assert (
        "/usr/bin/codesign -f -s - --entitlements "
        "/private/tmp/idroid-dns-build/idroid-dns.entitlements /usr/libexec/idroid-dns"
    ) in shell_cmd

    # Verify temp build directory was cleaned up in finally and output exists.
    assert not (root_dir / "private" / "tmp" / "idroid-dns-build").exists()
    assert (root_dir / "usr" / "libexec" / "idroid-dns").is_file()

    # Verify launchd.plist stayed binary and removed WindowServer/loginwindow while keeping idroid-dns & runner.
    final_raw = (xpc_dir / "launchd.plist").read_bytes()
    assert final_raw.startswith(b"bplist")
    final_doc = plistlib.loads(final_raw)
    daemons = final_doc["LaunchDaemons"]
    assert "/System/Library/LaunchDaemons/com.apple.WindowServer.plist" not in daemons
    assert "/System/Library/LaunchDaemons/com.apple.loginwindow.plist" not in daemons
    assert "/System/Library/LaunchDaemons/com.apple.custom.gui.plist" not in daemons
    assert "/System/Library/LaunchDaemons/dev.idroid.dns.plist" in daemons
    assert "/System/Library/LaunchDaemons/com.example.ci.runner.plist" in daemons
    assert "/System/Library/LaunchDaemons/com.apple.syslogd.plist" in daemons

    # Verify disabled.plist marked com.apple.WindowServer = True and preserved XML format.
    disabled_raw = disabled_plist.read_bytes()
    assert not disabled_raw.startswith(b"bplist")
    disabled_doc = plistlib.loads(disabled_raw)
    assert disabled_doc["com.apple.WindowServer"] is True
    assert disabled_doc["com.apple.other"] is True


@pytest.mark.parametrize(
    "plist_fmt,expect_binary",
    [
        (plistlib.FMT_BINARY, True),
        (plistlib.FMT_XML, False),
    ],
)
def test_prune_headless_launchd_plist_handles_binary_and_xml_after_orig_refresh(
    tmp_path: Path, plist_fmt: plistlib.PlistFormat, expect_binary: bool
) -> None:
    root_dir = tmp_path / "root"
    xpc_dir = root_dir / "System" / "Library" / "xpc"
    xpc_dir.mkdir(parents=True)

    # Simulate fwprep job refreshing launchd.plist directly from launchd.plist.orig.
    orig_bytes = plistlib.dumps(_sample_launchd_doc(), fmt=plist_fmt)
    (xpc_dir / "launchd.plist.orig").write_bytes(orig_bytes)
    launchd_plist = xpc_dir / "launchd.plist"
    launchd_plist.write_bytes(orig_bytes)

    removed = stage_rootfs.prune_headless_launchd_plist(root_dir)
    assert len(removed) == 3

    after_bytes = launchd_plist.read_bytes()
    assert after_bytes.startswith(b"bplist") is expect_binary

    parsed = plistlib.loads(after_bytes)
    daemons = parsed["LaunchDaemons"]
    assert "/System/Library/LaunchDaemons/com.apple.WindowServer.plist" not in daemons
    assert "/System/Library/LaunchDaemons/com.apple.loginwindow.plist" not in daemons
    assert "/System/Library/LaunchDaemons/com.apple.custom.gui.plist" not in daemons
    assert "/System/Library/LaunchDaemons/dev.idroid.dns.plist" in daemons
    assert "/System/Library/LaunchDaemons/com.example.ci.runner.plist" in daemons
    assert "/System/Library/LaunchDaemons/com.apple.syslogd.plist" in daemons


def test_compile_and_stage_guest_idroid_dns_cleans_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_dir = tmp_path / "work"
    root_dir = work_dir / "root"
    dns_src_dir = work_dir / "iDroid-src" / "guest" / "dns"
    dns_src_dir.mkdir(parents=True)
    (dns_src_dir / "idroid-dns.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    (dns_src_dir / "idroid-dns.entitlements").write_text("<plist><dict/></plist>\n", encoding="utf-8")

    monkeypatch.setattr(stage_rootfs, "stage_optional_guest_dns", lambda _wd, _rd: None)
    monkeypatch.setattr(
        stage_rootfs.subprocess,
        "run",
        lambda cmd, **_kwargs: subprocess.CompletedProcess(cmd, 0),
    )

    with pytest.raises(RuntimeError, match="did not produce"):
        stage_rootfs.compile_and_stage_guest_idroid_dns(work_dir, root_dir, work_dir / "ikernel")

    assert not (root_dir / "private" / "tmp" / "idroid-dns-build").exists()


def test_compile_and_stage_guest_idroid_dns_honors_prebuilt_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_dir = tmp_path / "work"
    root_dir = work_dir / "root"
    prebuilt_src = work_dir / "guest" / "idroid-dns-mac"
    prebuilt_src.parent.mkdir(parents=True)
    prebuilt_src.write_bytes(b"\xcf\xfa\xed\xfeOVERRIDE")

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("ikernel compile should not run when prebuilt override exists")

    monkeypatch.setattr(stage_rootfs.subprocess, "run", fail_if_called)

    staged = stage_rootfs.compile_and_stage_guest_idroid_dns(
        work_dir, root_dir, work_dir / "ikernel"
    )
    assert staged == root_dir / "usr" / "libexec" / "idroid-dns"
    assert staged.read_bytes() == b"\xcf\xfa\xed\xfeOVERRIDE"


def test_build_idroid_binaries_reuses_ikernel_cache_dir_without_scrub_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = tmp_path / "scrub.json"
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(manifest))

    cache_dir = tmp_path / "persistent-idroid-cache"
    cache_dir.mkdir()
    cached_ik = cache_dir / "ikernel"
    cached_fw = cache_dir / "fwprep"
    cached_ik.write_bytes(b"\x7fELF-ikernel")
    cached_fw.write_bytes(b"\x7fELF-fwprep")
    try:
        os.chmod(cached_ik, 0o755)
        os.chmod(cached_fw, 0o755)
    except OSError:
        pass

    def fail_if_built(*_args, **_kwargs):
        raise AssertionError("build_idroid.sh must not run on a warm ikernel-cache-dir hit")

    monkeypatch.setattr(stage_rootfs.subprocess, "run", fail_if_built)

    ik, fw = stage_rootfs.build_idroid_binaries(
        tmp_path / "work",
        cache_ikernel=True,
        ikernel_cache_dir=cache_dir,
    )
    assert ik == cached_ik
    assert fw == cached_fw
    # Persistent GPL-3.0 cache directory must NEVER be registered for post.mjs scrub.
    assert not manifest.exists()

    # Verify default RUNNER_TOOL_CACHE resolution path matches pinned commit.
    tool_cache = tmp_path / "toolcache"
    monkeypatch.setenv("RUNNER_TOOL_CACHE", str(tool_cache))
    resolved = stage_rootfs.resolve_ikernel_cache_dir("", cache_ikernel=True)
    assert resolved == tool_cache / "idroid" / stage_rootfs.IDROID_COMMIT / "aarch64"


class _PrivateCacheServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, expected_auth: str) -> None:
        self.expected_auth = expected_auth
        self.blob: bytes | None = None
        super().__init__(("127.0.0.1", 0), _PrivateCacheHandler)


class _PrivateCacheHandler(http.server.BaseHTTPRequestHandler):
    server: _PrivateCacheServer

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _check_auth(self) -> bool:
        if self.headers.get("Authorization") != self.server.expected_auth:
            self.send_error(403, "Forbidden")
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_auth():
            return
        if self.server.blob is None:
            self.send_error(404, "Not Found")
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.server.blob)))
        self.end_headers()
        self.wfile.write(self.server.blob)

    def do_PUT(self) -> None:  # noqa: N802
        if not self._check_auth():
            return
        length = int(self.headers.get("Content-Length", "0"))
        self.server.blob = self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


def test_private_rootfs_cache_read_write_roundtrip_and_404_cold_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = tmp_path / "scrub.json"
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(manifest))
    # Force pure-Python tar.gz fallback for portable cross-platform roundtrip testing.
    monkeypatch.setattr(stage_rootfs.shutil, "which", lambda _name: None)

    server = _PrivateCacheServer(expected_auth="Bearer secret-cache-token")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/macos-rootfs.tar.zst"
    headers_raw = "Authorization: Bearer secret-cache-token"

    try:
        work_dir = tmp_path / "work"
        cold_root = work_dir / "cold-root"
        (cold_root / "private" / "var").mkdir(parents=True)
        (cold_root / ".system-volume").write_text("macOS-base\n", encoding="utf-8")
        (cold_root / "private" / "var" / ".data-volume").write_text("data-ok\n", encoding="utf-8")

        # 1. Cold HTTP 404 returns False so staging falls back cleanly to IPSW unpack.
        assert (
            stage_rootfs.restore_private_rootfs_cache(
                url, tmp_path / "miss-root", work_dir, headers_raw=headers_raw
            )
            is False
        )

        # 2. HTTP PUT uploads the base rootfs snapshot to the user's private URL.
        uploaded_bytes = stage_rootfs.upload_private_rootfs_cache(
            url, cold_root, work_dir, headers_raw=headers_raw
        )
        assert uploaded_bytes > 0
        assert server.blob is not None and len(server.blob) == uploaded_bytes

        # 3. Warm HTTP GET restores the snapshot directly into a fresh root_dir.
        warm_root = work_dir / "warm-root"
        assert (
            stage_rootfs.restore_private_rootfs_cache(
                url, warm_root, work_dir, headers_raw=headers_raw
            )
            is True
        )
        assert (warm_root / ".system-volume").read_text(encoding="utf-8") == "macOS-base\n"
        assert (
            warm_root / "private" / "var" / ".data-volume"
        ).read_text(encoding="utf-8") == "data-ok\n"

        # Verify temp cache transfer paths were registered in post.mjs scrub manifest.
        scrub_data = json.loads(manifest.read_text(encoding="utf-8"))
        assert any("private-rootfs" in p for p in scrub_data["scrub_paths"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_prepare_cocoapods_prefers_bundle_exec_and_preserves_pods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], str]] = []

    def fake_run(cmd, cwd=None, check=True, **_kwargs):
        calls.append((list(cmd), str(cwd)))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(prepare_host_deps.subprocess, "run", fake_run)

    # 1. No Podfile -> clean no-op.
    empty_proj = tmp_path / "no-pods"
    empty_proj.mkdir()
    res_empty = prepare_host_deps.prepare_cocoapods(empty_proj)
    assert res_empty.executed is False

    # 2. React Native / Flutter ios/Podfile + Gemfile -> bundle exec pod install.
    rn_proj = tmp_path / "rn-app"
    (rn_proj / "ios" / "Pods").mkdir(parents=True)
    (rn_proj / "ios" / "Podfile").write_text("platform :ios, '16.0'\n", encoding="utf-8")
    (rn_proj / "Gemfile").write_text("gem 'cocoapods'\n", encoding="utf-8")
    monkeypatch.setattr(
        prepare_host_deps.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("bundle", "pod") else None,
    )
    res_bundle = prepare_host_deps.prepare_cocoapods(rn_proj)
    assert res_bundle.executed is True
    assert res_bundle.command == ("/usr/bin/bundle", "exec", "pod", "install")
    assert calls[-1][1] == str((rn_proj / "ios").resolve())
    assert (rn_proj / "ios" / "Pods").is_dir()

    # 3. Direct Podfile without Gemfile -> pod install.
    plain_proj = tmp_path / "plain-ios"
    plain_proj.mkdir()
    (plain_proj / "Podfile").write_text("platform :ios, '16.0'\n", encoding="utf-8")
    res_pod = prepare_host_deps.prepare_cocoapods(plain_proj)
    assert res_pod.executed is True
    assert res_pod.command == ("/usr/bin/pod", "install")


def test_prepare_xcodegen_default_2_49_1_and_tauri_spec_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert prepare_host_deps.DEFAULT_XCODEGEN_VERSION == "2.49.1"

    tauri_proj = tmp_path / "tauri-app"
    spec_dir = tauri_proj / "src-tauri" / "gen" / "apple"
    spec_dir.mkdir(parents=True)
    spec_file = spec_dir / "project.yml"
    spec_file.write_text("name: TauriApp\n", encoding="utf-8")

    calls: list[tuple[list[str], str]] = []

    def fake_run(cmd, cwd=None, check=True, **_kwargs):
        calls.append((list(cmd), str(cwd)))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(prepare_host_deps.subprocess, "run", fake_run)
    monkeypatch.setattr(
        prepare_host_deps.shutil,
        "which",
        lambda name: "/usr/local/bin/xcodegen" if name == "xcodegen" else None,
    )

    res = prepare_host_deps.prepare_xcodegen(tauri_proj)
    assert res.executed is True
    assert res.version == "2.49.1"
    assert res.spec_path == spec_file.resolve()
    assert res.command == (
        str(Path("/usr/local/bin/xcodegen")),
        "generate",
        "--spec",
        str(spec_file.resolve()),
    )
    assert calls[-1][1] == str(spec_dir.resolve())


def _make_slim_tar(tmp_path: Path) -> Path:
    import tarfile

    src = tmp_path / "src" / "Xcode.app" / "Contents"
    src.mkdir(parents=True)
    (src / "Info.plist").write_text("<plist/>", encoding="utf-8")
    archive = tmp_path / "cache" / "xcode-slim.tar.zst"
    archive.parent.mkdir()
    with tarfile.open(archive, "w") as tf:
        tf.add(src.parent, arcname="Xcode.app")
    return archive


def test_provision_xcode_from_cache_extracts_and_deletes_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "scrub.json"))
    monkeypatch.setattr(stage_rootfs.shutil, "which", lambda _n: None)
    archive = _make_slim_tar(tmp_path)
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    (archive.parent / "manifest.json").write_text(json.dumps({"sha256": sha}), encoding="utf-8")

    root = tmp_path / "root"
    app = stage_rootfs.provision_xcode(
        root,
        tmp_path / "work",
        toolchain_mode="cache",
        xcode_archive_path=str(archive),
    )
    assert (app / "Contents" / "Info.plist").is_file()
    assert not archive.exists(), "archive must be removed after extraction"
    scrub = json.loads((tmp_path / "scrub.json").read_text(encoding="utf-8"))
    assert str(archive.parent) in scrub["scrub_paths"]


def test_provision_xcode_from_cache_rejects_tampered_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "scrub.json"))
    archive = _make_slim_tar(tmp_path)
    monkeypatch.setenv("XCODE_CACHE_ARCHIVE_SHA256", "0" * 64)
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        stage_rootfs.provision_xcode(
            tmp_path / "root",
            tmp_path / "work",
            toolchain_mode="cache",
            xcode_archive_path=str(archive),
        )
    assert archive.exists()


def test_provision_xcode_from_cache_uses_env_path_and_missing_guides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XCODE_CACHE_ARCHIVE_PATH", raising=False)
    with pytest.raises(ValueError, match="restore-xcode-cache"):
        stage_rootfs.provision_xcode(
            tmp_path / "root", tmp_path / "work", toolchain_mode="cache"
        )
