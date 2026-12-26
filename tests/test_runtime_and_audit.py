# SPDX-License-Identifier: GPL-3.0-only
"""Comprehensive tests for IPA audit, crash symbolication, TestFlight upload, runtime sub-actions, and local CLI."""

from __future__ import annotations

import base64
import io
import json
import math
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import wave
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.ipa_audit_and_upload import (
    CSMAGIC_EMBEDDED_ENTITLEMENTS,
    CSSLOT_ENTITLEMENTS,
    _der_ecdsa_to_raw_p256,
    audit_ipa_bundle,
    extract_macho_entitlements,
    find_llvm_symbolizer,
    parse_crash_frames,
    parse_mobileprovision_bytes,
    parse_png_dimensions,
    symbolicate_crash_log,
    upload_ipa_to_testflight,
)
from src.local_cli import (
    enforce_local_arm64_or_signpost,
    format_x86_64_signpost,
    main as local_cli_main,
    validate_rootfs_filesystem,
)
from src.package_ipa import (
    CPU_TYPE_ARM64,
    CSMAGIC_EMBEDDED_SIGNATURE,
    LC_CODE_SIGNATURE,
    MH_MAGIC_64,
)
from src.runtime_testing import (
    RuntimeEnvironment,
    SYSTEM_PROFILES,
    UiAction,
    _resolve_panel_script,
    build_boot_ikernel_command,
    build_install_app_command,
    build_panel_command,
    build_test_binary_command,
    compute_wav_rms,
    get_system_profile,
    parse_app_groups_input,
    parse_ui_script,
    run_boot_and_test,
    run_test_binary,
    should_enable_dynamic_island,
    verify_wav_non_silent,
)

LC_SEGMENT_64 = 0x19
LC_MAIN = 0x80000028
MH_EXECUTE = 0x2


def _pad16(name: bytes) -> bytes:
    return name.ljust(16, b"\x00")[:16]


def _make_png(width: int, height: int) -> bytes:
    """Create a minimal valid PNG header with IHDR dimensions."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    ihdr_chunk = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + struct.pack(">I", 0)
    iend_chunk = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", 0)
    return b"\x89PNG\r\n\x1a\n" + ihdr_chunk + iend_chunk


def _make_macho_with_entitlements(entitlements: dict[str, Any] | None = None) -> bytes:
    """Construct a valid 64-bit ARM64 Mach-O with optional embedded XML entitlements blob."""
    page_size = 0x4000
    text_code_offset = 0x3F00
    text_code = struct.pack("<I", 0xD65F03C0)
    linkedit_offset = page_size
    linkedit_base = 0x100

    if entitlements is not None:
        xml_bytes = plistlib.dumps(entitlements, fmt=plistlib.FMT_XML)
        ent_blob = struct.pack(">II", CSMAGIC_EMBEDDED_ENTITLEMENTS, 8 + len(xml_bytes)) + xml_bytes
        header_len = 12 + 8  # SuperBlob header (12) + 1 BlobIndex entry (8)
        total_len = header_len + len(ent_blob)
        sig_blob = (
            struct.pack(">III", CSMAGIC_EMBEDDED_SIGNATURE, total_len, 1)
            + struct.pack(">II", CSSLOT_ENTITLEMENTS, header_len)
            + ent_blob
        )
    else:
        sig_blob = struct.pack(">III", CSMAGIC_EMBEDDED_SIGNATURE, 64, 0).ljust(64, b"\x00")

    sig_offset = linkedit_offset + linkedit_base
    linkedit_filesize = linkedit_base + len(sig_blob)

    cmd_pagezero = struct.pack(
        "<II16sQQQQiiii",
        LC_SEGMENT_64,
        72,
        _pad16(b"__PAGEZERO"),
        0,
        0x100000000,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    cmd_text = struct.pack(
        "<II16sQQQQiiii",
        LC_SEGMENT_64,
        72,
        _pad16(b"__TEXT"),
        0x100000000,
        page_size,
        0,
        page_size,
        7,
        5,
        0,
        0,
    )
    cmd_linkedit = struct.pack(
        "<II16sQQQQiiii",
        LC_SEGMENT_64,
        72,
        _pad16(b"__LINKEDIT"),
        0x100000000 + page_size,
        page_size,
        linkedit_offset,
        linkedit_filesize,
        7,
        1,
        0,
        0,
    )
    cmd_main = struct.pack("<IIQQ", LC_MAIN, 24, text_code_offset, 0)
    cmd_sig = struct.pack("<IIII", LC_CODE_SIGNATURE, 16, sig_offset, len(sig_blob))

    cmds = b"".join([cmd_pagezero, cmd_text, cmd_linkedit, cmd_main, cmd_sig])
    header = struct.pack(
        "<IiiIIIII",
        MH_MAGIC_64,
        CPU_TYPE_ARM64,
        0,
        MH_EXECUTE,
        5,
        len(cmds),
        0x00200085,
        0,
    )

    buf = bytearray(linkedit_offset + linkedit_filesize)
    buf[0 : len(header)] = header
    buf[len(header) : len(header) + len(cmds)] = cmds
    buf[text_code_offset : text_code_offset + len(text_code)] = text_code
    buf[sig_offset : sig_offset + len(sig_blob)] = sig_blob
    return bytes(buf)


def _make_cms_mobileprovision(entitlements: dict[str, Any]) -> bytes:
    """Wrap a provisioning profile plist inside synthetic CMS/DER prefix & trailer bytes."""
    profile = {
        "AppIDName": "Demo App",
        "Name": "Demo Distribution Profile",
        "TeamIdentifier": ["ABCDE12345"],
        "Entitlements": entitlements,
    }
    xml_bytes = plistlib.dumps(profile, fmt=plistlib.FMT_XML)
    return b"\x30\x82\x05\x00SYNTHETIC-CMS-HEADER" + xml_bytes + b"SYNTHETIC-CMS-SIGNATURE\x00"


def _build_ipa(
    dest: Path,
    *,
    bundle_id: str = "com.example.demo",
    info_overrides: dict[str, Any] | None = None,
    include_privacy: bool = True,
    privacy_dict: dict[str, Any] | None = None,
    icon_dim: tuple[int, int] | None = (180, 180),
    plugin_bundle_id: str | None = "com.example.demo.widget",
    macho_entitlements: dict[str, Any] | None = None,
    profile_entitlements: dict[str, Any] | None = None,
) -> Path:
    info: dict[str, Any] = {
        "CFBundleIdentifier": bundle_id,
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "10",
        "CFBundleExecutable": "DemoApp",
        "MinimumOSVersion": "16.0",
        "CFBundleIcons": {
            "CFBundlePrimaryIcon": {
                "CFBundleIconFiles": ["AppIcon60x60"],
            }
        },
    }
    if info_overrides:
        for k, v in info_overrides.items():
            if v is None:
                info.pop(k, None)
            else:
                info[k] = v

    default_ent = {
        "application-identifier": f"ABCDE12345.{bundle_id}",
        "com.apple.developer.team-identifier": "ABCDE12345",
        "get-task-allow": False,
        "com.apple.security.application-groups": ["group.com.example.shared"],
    }
    m_ent = default_ent if macho_entitlements is None else macho_entitlements
    p_ent = (
        {
            "application-identifier": "ABCDE12345.com.example.*",
            "com.apple.developer.team-identifier": "ABCDE12345",
            "get-task-allow": False,
            "com.apple.security.application-groups": ["group.com.example.*"],
        }
        if profile_entitlements is None
        else profile_entitlements
    )

    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Payload/DemoApp.app/Info.plist", plistlib.dumps(info))
        zf.writestr("Payload/DemoApp.app/DemoApp", _make_macho_with_entitlements(m_ent))
        if include_privacy:
            priv = (
                {
                    "NSPrivacyTracking": False,
                    "NSPrivacyAccessedAPITypes": [
                        {
                            "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryUserDefaults",
                            "NSPrivacyAccessedAPITypeReasons": ["CA92.1"],
                        }
                    ],
                    "NSPrivacyCollectedDataTypes": [],
                }
                if privacy_dict is None
                else privacy_dict
            )
            zf.writestr("Payload/DemoApp.app/PrivacyInfo.xcprivacy", plistlib.dumps(priv))
        if icon_dim is not None:
            zf.writestr(
                "Payload/DemoApp.app/AppIcon60x60@3x.png",
                _make_png(icon_dim[0], icon_dim[1]),
            )
        if plugin_bundle_id is not None:
            ext_info = {
                "CFBundleIdentifier": plugin_bundle_id,
                "CFBundleExecutable": "DemoWidget",
                "CFBundlePackageType": "XPC!",
            }
            zf.writestr(
                "Payload/DemoApp.app/PlugIns/DemoWidget.appex/Info.plist",
                plistlib.dumps(ext_info),
            )
        zf.writestr(
            "Payload/DemoApp.app/embedded.mobileprovision",
            _make_cms_mobileprovision(p_ent),
        )
    return dest


def _write_wav(path: Path, *, freq_hz: float | None, duration_sec: float = 0.25, sample_rate: int = 16000, channels: int = 1) -> Path:
    nframes = int(sample_rate * duration_sec)
    frames = bytearray()
    for i in range(nframes):
        if freq_hz is None:
            val = 0
        else:
            val = int(24000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
        for _ in range(channels):
            frames.extend(struct.pack("<h", val))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


# ---------------------------------------------------------------------------
# 1. Pre-submission .ipa audit (positive + negative controls)
# ---------------------------------------------------------------------------


def test_audit_ipa_valid_bundle_passes(tmp_path: Path) -> None:
    ipa = _build_ipa(tmp_path / "Valid.ipa")
    summary_file = tmp_path / "summary.md"

    result = audit_ipa_bundle(ipa, summary_path=summary_file)
    assert result["passed"] is True, f"Unexpected errors: {result['errors']}"
    assert result["errors"] == []
    assert result["metadata"]["bundle_id"] == "com.example.demo"
    assert result["metadata"]["has_privacy_manifest"] is True
    assert result["metadata"]["icons"][0]["width"] == 180
    assert result["metadata"]["plugins"][0]["bundle_id"] == "com.example.demo.widget"
    assert "PASSED" in summary_file.read_text(encoding="utf-8")


def test_audit_ipa_negative_controls(tmp_path: Path) -> None:
    # A. Missing PrivacyInfo.xcprivacy
    ipa_no_priv = _build_ipa(tmp_path / "NoPrivacy.ipa", include_privacy=False)
    res_no_priv = audit_ipa_bundle(ipa_no_priv, summary_path=tmp_path / "s1.md")
    assert res_no_priv["passed"] is False
    assert any("PrivacyInfo.xcprivacy" in err for err in res_no_priv["errors"])

    # B. Wrong .appex bundle ID prefix
    ipa_bad_ext = _build_ipa(
        tmp_path / "BadExt.ipa",
        plugin_bundle_id="com.other.company.widget",
    )
    res_bad_ext = audit_ipa_bundle(ipa_bad_ext, summary_path=tmp_path / "s2.md")
    assert res_bad_ext["passed"] is False
    assert any("must start with 'com.example.demo.'" in err for err in res_bad_ext["errors"])

    # C. Mach-O embedded entitlement mismatch vs .mobileprovision Entitlements
    ipa_bad_ent = _build_ipa(
        tmp_path / "BadEnt.ipa",
        macho_entitlements={
            "application-identifier": "ABCDE12345.com.example.demo",
            "get-task-allow": True,  # Mismatch: profile has False
            "aps-environment": "production",  # Missing from profile
        },
        profile_entitlements={
            "application-identifier": "ABCDE12345.com.example.demo",
            "get-task-allow": False,
        },
    )
    res_bad_ent = audit_ipa_bundle(ipa_bad_ent, summary_path=tmp_path / "s3.md")
    assert res_bad_ent["passed"] is False
    assert any("get-task-allow" in err for err in res_bad_ent["errors"])
    assert any("aps-environment" in err for err in res_bad_ent["errors"])

    # D. Tiny PNG icon (< 120x120)
    ipa_tiny_icon = _build_ipa(tmp_path / "TinyIcon.ipa", icon_dim=(32, 32))
    res_tiny = audit_ipa_bundle(ipa_tiny_icon, summary_path=tmp_path / "s4.md")
    assert res_tiny["passed"] is False
    assert any("32x32" in err for err in res_tiny["errors"])

    # E. Missing icon entirely
    ipa_no_icon = _build_ipa(tmp_path / "NoIcon.ipa", icon_dim=None)
    res_no_icon = audit_ipa_bundle(ipa_no_icon, summary_path=tmp_path / "s5.md")
    assert res_no_icon["passed"] is False
    assert any("AppIcon" in err for err in res_no_icon["errors"])

    # F. Missing required Info.plist key (MinimumOSVersion)
    ipa_no_min_os = _build_ipa(
        tmp_path / "NoMinOS.ipa", info_overrides={"MinimumOSVersion": None}
    )
    res_min_os = audit_ipa_bundle(ipa_no_min_os, summary_path=tmp_path / "s6.md")
    assert res_min_os["passed"] is False
    assert any("MinimumOSVersion" in err for err in res_min_os["errors"])


def test_png_macho_and_mobileprovision_helpers() -> None:
    assert parse_png_dimensions(_make_png(120, 120)) == (120, 120)
    ent = {"application-identifier": "TEAM1.com.test.app", "beta-reports-active": True}
    macho = _make_macho_with_entitlements(ent)
    assert extract_macho_entitlements(macho) == ent
    parsed_prov = parse_mobileprovision_bytes(_make_cms_mobileprovision(ent))
    assert parsed_prov["Entitlements"] == ent


# ---------------------------------------------------------------------------
# 2. WAV 16-bit PCM non-silence RMS validator
# ---------------------------------------------------------------------------


def test_wav_non_silence_rms_validator(tmp_path: Path) -> None:
    silent_wav = _write_wav(tmp_path / "silent.wav", freq_hz=None)
    tone_wav = _write_wav(tmp_path / "tone440.wav", freq_hz=440.0)
    stereo_wav = _write_wav(tmp_path / "stereo440.wav", freq_hz=440.0, channels=2)

    silent_res = verify_wav_non_silent(silent_wav, threshold=0.002)
    assert silent_res["passed"] is False
    assert silent_res["rms"] == 0.0

    tone_res = verify_wav_non_silent(tone_wav, threshold=0.002)
    assert tone_res["passed"] is True
    assert 0.45 < tone_res["rms"] < 0.60
    assert tone_res["duration_seconds"] == pytest.approx(0.25, abs=0.01)

    stereo_metrics = compute_wav_rms(stereo_wav)
    assert stereo_metrics["channels"] == 2
    assert stereo_metrics["rms"] > 0.45


# ---------------------------------------------------------------------------
# 3. Crash log parser, descending llvm-symbolizer probe, & GITHUB_STEP_SUMMARY
# ---------------------------------------------------------------------------


def test_find_llvm_symbolizer_descending_order(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_which(name: str) -> str | None:
        seen.append(name)
        if name == "llvm-symbolizer-19":
            return "/usr/bin/llvm-symbolizer-19"
        return None

    monkeypatch.setattr("src.ipa_audit_and_upload.os.access", lambda *a, **k: False)
    monkeypatch.setattr("src.ipa_audit_and_upload.shutil.which", fake_which)

    found = find_llvm_symbolizer()
    assert found == "/usr/bin/llvm-symbolizer-19"
    assert seen == ["llvm-symbolizer-21", "llvm-symbolizer-20", "llvm-symbolizer-19"]


def test_crash_parser_and_symbolicate_markdown_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    classic_crash = """\
Exception Type:  EXC_BAD_ACCESS (SIGSEGV)
Thread 0 Crashed:
0   DemoApp                       0x0000000104104040 0x104100000 + 16448
1   CoreFoundation                0x0000000180200100 0x180200000 + 256
"""
    frames = parse_crash_frames(classic_crash)
    assert len(frames) == 2
    assert frames[0].image == "DemoApp"
    assert frames[0].offset == 16448

    # Also test modern 2-part JSON .ips format
    ips_header = json.dumps({"app_name": "DemoApp", "bug_type": "309"})
    ips_body = json.dumps(
        {
            "faultingThread": 0,
            "usedImages": [{"base": 0x104100000, "name": "DemoApp"}],
            "threads": [{"triggered": True, "frames": [{"imageIndex": 0, "imageOffset": 0x4040}]}],
        }
    )
    ips_frames = parse_crash_frames(f"{ips_header}\n{ips_body}")
    assert len(ips_frames) == 1
    assert ips_frames[0].address == 0x104104040

    # Prepare mock .dSYM bundle and mock llvm-symbolizer subprocess
    dsym_dwarf = tmp_path / "DemoApp.dSYM" / "Contents" / "Resources" / "DWARF" / "DemoApp"
    dsym_dwarf.parent.mkdir(parents=True)
    dsym_dwarf.write_bytes(_make_macho_with_entitlements())

    captured_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_cmds.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="DemoApp.triggerCrash() -> ()\nSources/DemoApp/ContentView.swift:42:13\n\n",
            stderr="",
        )

    monkeypatch.setattr("src.ipa_audit_and_upload.subprocess.run", fake_run)
    summary_file = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    md = symbolicate_crash_log(
        classic_crash,
        dsym_path=tmp_path / "DemoApp.dSYM",
        llvm_symbolizer="/usr/bin/llvm-symbolizer-21",
    )
    assert len(captured_cmds) == 1
    assert captured_cmds[0][0] == "/usr/bin/llvm-symbolizer-21"
    assert hex(0x100000000 + 16448) in captured_cmds[0]
    assert "| Frame | Image | Address | Symbol | Source |" in md
    assert "DemoApp.triggerCrash() -> ()" in md
    assert "Sources/DemoApp/ContentView.swift:42:13" in md
    assert "Sources/DemoApp/ContentView.swift:42:13" in summary_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 4. TestFlight upload (.p8 scrub manifest & ASC API v1 flow)
# ---------------------------------------------------------------------------


def test_der_ecdsa_converter_and_testflight_upload_scrubs_p8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Synthetic ASN.1 DER ECDSA signature with leading 0x00 positive sign byte on r
    r_val = b"\x80" + b"\x11" * 31
    s_val = b"\x22" * 32
    der_sig = (
        bytes([0x30, 2 + 33 + 2 + 32])
        + bytes([0x02, 33, 0x00])
        + r_val
        + bytes([0x02, 32])
        + s_val
    )
    raw_rs = _der_ecdsa_to_raw_p256(der_sig)
    assert len(raw_rs) == 64
    assert raw_rs == r_val + s_val

    ipa = _build_ipa(tmp_path / "Release.ipa")
    work_dir = tmp_path / "work"
    manifest = tmp_path / "scrub.json"
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(manifest))
    monkeypatch.setattr("src.ipa_audit_and_upload.shutil.which", lambda name: "/usr/bin/openssl" if name == "openssl" else None)

    p8_seen_during_sign: list[Path] = []

    def fake_openssl(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        p8_seen_during_sign.append(Path(cmd[-1]))
        assert Path(cmd[-1]).is_file()
        return subprocess.CompletedProcess(cmd, 0, stdout=der_sig, stderr=b"")

    monkeypatch.setattr("src.ipa_audit_and_upload.subprocess.run", fake_openssl)

    class _FakeResp:
        def __init__(self, body: bytes, status: int = 200) -> None:
            self._body = body
            self.status = status

        def read(self) -> bytes:
            return self._body

        def getcode(self) -> int:
            return self.status

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

    api_calls: list[tuple[str, str]] = []

    def fake_urlopen(req: Any, timeout: float = 120) -> _FakeResp:
        api_calls.append((req.get_method(), req.full_url))
        url = req.full_url
        if "/v1/apps?" in url:
            return _FakeResp(json.dumps({"data": [{"id": "6440001234"}]}).encode())
        if url.endswith("/v1/buildUploads"):
            return _FakeResp(json.dumps({"data": {"id": "bu-1"}}).encode())
        if url.endswith("/v1/buildUploadFiles"):
            return _FakeResp(
                json.dumps(
                    {
                        "data": {
                            "id": "buf-1",
                            "attributes": {
                                "uploadOperations": [
                                    {
                                        "method": "PUT",
                                        "url": "https://upload.example.invalid/part1",
                                        "offset": 0,
                                        "length": ipa.stat().st_size,
                                        "requestHeaders": [
                                            {"name": "Content-Type", "value": "application/octet-stream"}
                                        ],
                                    }
                                ]
                            },
                        }
                    }
                ).encode()
            )
        if "upload.example.invalid" in url:
            return _FakeResp(b"", status=200)
        if "/v1/buildUploadFiles/buf-1" in url:
            return _FakeResp(json.dumps({"data": {"id": "buf-1"}}).encode())
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("src.ipa_audit_and_upload.urllib.request.urlopen", fake_urlopen)

    pem_b64 = base64.b64encode(b"-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n").decode()
    res = upload_ipa_to_testflight(
        ipa,
        key_id="KEY1234567",
        issuer_id="00000000-0000-0000-0000-000000000001",
        private_key_input=pem_b64,
        work_dir=work_dir,
    )
    assert res["uploaded"] is True
    assert res["app_id"] == "6440001234"
    assert res["build_upload_id"] == "bu-1"
    assert len(p8_seen_during_sign) == 1
    assert not p8_seen_during_sign[0].exists(), "Temp .p8 MUST be scrubbed in finally"
    manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
    assert str(p8_seen_during_sign[0]) in manifest_data["scrub_paths"]
    assert [m for m, _ in api_calls] == ["GET", "POST", "POST", "PUT", "PATCH"]


# ---------------------------------------------------------------------------
# 5. test-binary zero-Xcode flow & boot-and-test multi-OS command builders
# ---------------------------------------------------------------------------


def test_test_binary_zero_xcode_flow_and_crash_symbolication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_dir = tmp_path / "work" / "root"
    root_dir.mkdir(parents=True)
    ikernel_path = tmp_path / "work" / "bin" / "ikernel"
    fwprep_path = tmp_path / "work" / "bin" / "fwprep"
    ikernel_path.parent.mkdir(parents=True)
    ikernel_path.write_text("#!/bin/sh\n", encoding="utf-8")
    fwprep_path.write_text("#!/bin/sh\n", encoding="utf-8")

    test_bin = tmp_path / "rust_unit_tests"
    test_bin.write_bytes(_make_macho_with_entitlements())

    cmd = build_test_binary_command(
        ikernel_path,
        root_dir,
        binary_args=["--nocapture", "--test-threads=1"],
        env_vars={"RUST_BACKTRACE": "1"},
    )
    assert "--root" in cmd
    assert "--panel-port" in cmd and "0" in cmd
    assert "RUST_BACKTRACE=1" in cmd
    assert cmd[-3:] == ["/private/tmp/test-bin", "--nocapture", "--test-threads=1"]

    # Ensure zero-Xcode staged_env executes cleanly without calling provision_xcode
    fake_env = RuntimeEnvironment(
        work_dir=tmp_path / "work",
        root_dir=root_dir,
        ikernel_path=ikernel_path,
        fwprep_path=fwprep_path,
        system="macos",
        device_model="MacBookAir10,1",
        panel_script=None,
        sym_script=None,
        proxy_env={},
    )

    class _FakeProc:
        pid = 424242

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.stdout = io.StringIO(
                "running 1 test\n"
                "0   rust_unit_tests   0x0000000104104040 0x104100000 + 16448\n"
                "SIGABRT\n"
            )
            self._rc: int | None = None

        def poll(self) -> int | None:
            return self._rc

        def wait(self, timeout: float | None = None) -> int:
            self._rc = 134
            return 134

        def kill(self) -> None:
            self._rc = 134

    monkeypatch.setattr("src.runtime_testing.subprocess.Popen", _FakeProc)
    monkeypatch.setattr("src.runtime_testing.os.getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr("src.runtime_testing._kill_proc_group", lambda proc: proc.kill())
    monkeypatch.setattr(
        "src.ipa_audit_and_upload.find_llvm_symbolizer",
        lambda *a, **k: "/usr/bin/llvm-symbolizer-21",
    )
    monkeypatch.setattr(
        "src.ipa_audit_and_upload.subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd,
            0,
            stdout="rust_unit_tests::panicking_test\nsrc/lib.rs:42:5\n\n",
            stderr="",
        ),
    )
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "tb_scrub.json"))
    summary_file = tmp_path / "tb_summary.md"
    result = run_test_binary(
        binary_path=test_bin,
        binary_args="--nocapture",
        system="macos",
        work_dir=tmp_path / "work",
        summary_path=summary_file,
        staged_env=fake_env,
    )
    assert result["exit_code"] == 134
    assert (root_dir / "private" / "tmp" / "test-bin").is_file()
    assert Path(result["log_path"]).is_file()
    assert "rust_unit_tests" in result["symbolicated_summary"]
    assert "rust_unit_tests::panicking_test" in result["symbolicated_summary"]
    assert "src/lib.rs:42:5" in result["symbolicated_summary"]
    assert "Crash Symbolication Summary" in summary_file.read_text(encoding="utf-8")


def test_boot_and_test_multi_os_and_panel_command_builders(tmp_path: Path) -> None:
    expected_defaults = {
        "ios": "iPhone14,7",
        "ipados": "iPad13,18",
        "watchos": "Watch7,1",
        "tvos": "AppleTV14,1",
        "macos": "MacBookAir10,1",
    }
    for sys_key, expected_model in expected_defaults.items():
        resolved_sys, resolved_model, profile = get_system_profile(sys_key)
        assert resolved_sys == sys_key
        assert resolved_model == expected_model
        assert profile is SYSTEM_PROFILES[sys_key]

    # Dynamic Island resolution
    assert should_enable_dynamic_island("auto", "iPhone14,7") is False
    assert should_enable_dynamic_island("auto", "iPhone16,1") is True
    assert should_enable_dynamic_island("always", "iPhone14,7") is True
    assert should_enable_dynamic_island("never", "iPhone16,1") is False

    # Boot ikernel command builder (auto -> --dynamic-island activities; --gpu-record <path>)
    boot_cmd = build_boot_ikernel_command(
        Path("/opt/bin/ikernel"),
        Path("/tmp/work/root"),
        system="ios",
        device_model="iPhone16,1",
        dynamic_island="auto",
        gpu_record=True,
        panel_port=9090,
    )
    assert "--device-model" in boot_cmd and "iPhone16,1" in boot_cmd
    gpu_idx = boot_cmd.index("--gpu-record")
    assert boot_cmd[gpu_idx + 1] == str(Path("/tmp/work/gpu-record.bin"))
    di_idx = boot_cmd.index("--dynamic-island")
    assert boot_cmd[di_idx + 1] == "activities"
    assert "OS_ACTIVITY_DT_MODE=1" in boot_cmd
    assert boot_cmd[-1] == "/sbin/launchd"

    # Boot ikernel with explicit dynamic-island=always and custom gpu_record_path
    boot_cmd_always = build_boot_ikernel_command(
        Path("/opt/bin/ikernel"),
        Path("/tmp/work/root"),
        system="ios",
        device_model="iPhone14,7",
        dynamic_island="always",
        gpu_record=True,
        gpu_record_path="/tmp/custom-gpu.bin",
        panel_port=9091,
    )
    assert boot_cmd_always[boot_cmd_always.index("--gpu-record") + 1] == str(Path("/tmp/custom-gpu.bin"))
    assert boot_cmd_always[boot_cmd_always.index("--dynamic-island") + 1] == "always"

    # panel.py discovery prefers upstream iDroid tools/panel.py over scripts/panel.py
    probe_wd = tmp_path / "panel-probe"
    scripts_panel = probe_wd / "iDroid-src" / "scripts" / "panel.py"
    scripts_panel.parent.mkdir(parents=True)
    scripts_panel.write_text("# fallback\n", encoding="utf-8")
    assert _resolve_panel_script(probe_wd) == scripts_panel
    tools_panel = probe_wd / "iDroid-src" / "tools" / "panel.py"
    tools_panel.parent.mkdir(parents=True)
    tools_panel.write_text("# upstream\n", encoding="utf-8")
    assert _resolve_panel_script(probe_wd) == tools_panel

    # App group install command builder
    groups = parse_app_groups_input("group.com.example.shared, group.com.example.widget")
    assert groups == ["group.com.example.shared", "group.com.example.widget"]
    install_cmd = build_install_app_command(
        Path("/opt/bin/fwprep"),
        Path("/tmp/work/root"),
        Path("/tmp/Demo.ipa"),
        app_groups=groups,
    )
    assert install_cmd.count("--app-group") == 2
    assert "group.com.example.shared" in install_cmd
    assert "group.com.example.widget" in install_cmd

    # Declarative ui-script parser + panel.py commands (including watchOS crown, shot, listen)
    script = """
    # Watch & iOS test flow
    tap 120 340
    swipe 100 500 100 100
    hold 150 200 750
    key home
    crown -3.5
    wait 1.5
    shot launch.png
    listen 3 audio.wav
    """
    actions = parse_ui_script(script)
    assert [a.kind for a in actions] == [
        "tap",
        "swipe",
        "hold",
        "key",
        "crown",
        "wait",
        "shot",
        "listen",
    ]
    out_dir = tmp_path / "artifacts"
    panel = Path("/tmp/work/iDroid-src/tools/panel.py")

    crown_cmd = build_panel_command(panel, 9090, actions[4], out_dir, python_bin="python3")
    assert crown_cmd == ["python3", str(panel), "--port", "9090", "crown", "-3.5"]

    shot_cmd = build_panel_command(panel, 9090, actions[6], out_dir, python_bin="python3")
    assert shot_cmd == ["python3", str(panel), "--port", "9090", "shot", str(out_dir / "launch.png")]

    listen_cmd = build_panel_command(panel, 9090, actions[7], out_dir, python_bin="python3")
    assert listen_cmd == [
        "python3",
        str(panel),
        "--port",
        "9090",
        "listen",
        "3",
        str(out_dir / "audio.wav"),
    ]


def test_sub_action_manifests_are_node24_with_shared_post() -> None:
    for rel in ("actions/test-binary/action.yml", "actions/boot-and-test/action.yml"):
        data = yaml.safe_load((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert data["author"] == "ShintoKosei"
        assert 1 <= len(data["description"]) <= 125
        assert data["runs"]["using"] == "node24"
        assert data["runs"]["post"] == "../../dist/post.mjs"
        main_target = (REPO_ROOT / rel).parent / data["runs"]["main"]
        assert main_target.resolve().is_file()


# ---------------------------------------------------------------------------
# 6. Local CLI, DrvFS rejection, x86_64 signposting, bash -n & PowerShell AST
# ---------------------------------------------------------------------------


def test_local_cli_drvfs_rejection_and_x86_64_signposting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # DrvFS /mnt/c rejection for rootfs/work-dir
    with pytest.raises(ValueError, match="DrvFS"):
        validate_rootfs_filesystem("/mnt/c/Users/dev/work")

    # Mountinfo 9p / drvfs rejection
    fake_mountinfo = (
        "23 1 8:16 / / rw,relatime - ext4 /dev/sdc rw\n"
        "44 23 0:42 / /custom-win rw,noatime - 9p drvfs rw\n"
    )
    with pytest.raises(ValueError, match="9p"):
        validate_rootfs_filesystem("/custom-win/idroid-work", mountinfo_text=fake_mountinfo)

    # Native ext4 rootfs passes validation
    ext4_res = validate_rootfs_filesystem("/home/user/.cache/xcode-linux-arm/work", mountinfo_text=fake_mountinfo)
    assert ext4_res.name == "work"

    # x86_64 Companion Signposting
    monkeypatch.setattr("src.local_cli.get_host_arch", lambda: "x86_64")
    assert enforce_local_arm64_or_signpost("test-binary") is False
    err_out = capsys.readouterr().err
    assert "ShintoKosei/macos-cross-action" in err_out
    assert "macos-cross remote-test" in err_out
    assert "ubuntu-24.04-arm" in err_out

    # audit-ipa subcommand still works on x86_64 (pure Python!)
    ipa = _build_ipa(tmp_path / "LocalAudit.ipa")
    rc = local_cli_main(["audit-ipa", str(ipa), "--json"])
    assert rc == 0
    assert '"passed": true' in capsys.readouterr().out


def test_bash_launcher_syntax_and_lf() -> None:
    launcher = REPO_ROOT / "bin" / "xcode-linux-arm"
    raw = launcher.read_bytes()
    assert b"\r\n" not in raw, "bin/xcode-linux-arm MUST use pure LF line endings"
    assert raw.startswith(b"#!/usr/bin/env bash\n")

    bash_bin = shutil.which("bash")
    if not bash_bin:
        git_bin = shutil.which("git")
        if git_bin:
            candidate = Path(git_bin).resolve().parent.parent / "bin" / "bash.exe"
            if candidate.is_file():
                bash_bin = str(candidate)
    if bash_bin:
        proc = subprocess.run([bash_bin, "-n", str(launcher)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"bash -n failed: {proc.stderr}"


def test_boot_and_test_end_to_end_audio_and_crash_assertions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_dir = tmp_path / "work"
    root_dir = work_dir / "root"
    root_dir.mkdir(parents=True)
    ikernel_path = work_dir / "bin" / "ikernel"
    fwprep_path = work_dir / "bin" / "fwprep"
    panel_script = work_dir / "iDroid-src" / "tools" / "panel.py"
    for p in (ikernel_path, fwprep_path, panel_script):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

    fake_env = RuntimeEnvironment(
        work_dir=work_dir,
        root_dir=root_dir,
        ikernel_path=ikernel_path,
        fwprep_path=fwprep_path,
        system="ios",
        device_model="iPhone14,7",
        panel_script=panel_script,
        sym_script=None,
        proxy_env={},
    )

    scenario = {"os_log": "App launched cleanly\n", "freq_hz": 440.0}
    panel_calls: list[list[str]] = []

    class _FakeBootProc:
        pid = 515151

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.stdout = io.StringIO(scenario["os_log"])
            self._rc: int | None = None

        def poll(self) -> int | None:
            return self._rc

        def wait(self, timeout: float | None = None) -> int:
            self._rc = 0
            return 0

        def kill(self) -> None:
            self._rc = -9

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        panel_calls.append(cmd)
        if "shot" in cmd:
            Path(cmd[-1]).write_bytes(_make_png(120, 120))
        elif "listen" in cmd:
            _write_wav(Path(cmd[-1]), freq_hz=scenario["freq_hz"])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("src.runtime_testing.subprocess.Popen", _FakeBootProc)
    monkeypatch.setattr("src.runtime_testing.subprocess.run", fake_run)
    monkeypatch.setattr("src.ipa_audit_and_upload.subprocess.run", fake_run)
    monkeypatch.setattr("src.runtime_testing.os.getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr("src.runtime_testing._kill_proc_group", lambda proc: proc.kill())
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "boot_scrub.json"))

    ipa = _build_ipa(tmp_path / "App.ipa")

    # 1. Passing run: GPS, clipboard, screenshot, non-silent 440Hz audio
    out_ok = tmp_path / "out_ok"
    res_ok = run_boot_and_test(
        system="ios",
        app_path=str(ipa),
        app_groups="group.com.example.shared",
        gps_lat="37.7749",
        gps_lon="-122.4194",
        clipboard_text="hello-world",
        ui_script="tap 50 50\nshot home.png\nlisten 1 out.wav\n",
        verify_non_silent_audio=True,
        audio_rms_threshold=0.002,
        output_dir=out_ok,
        work_dir=work_dir,
        staged_env=fake_env,
    )
    assert res_ok["exit_code"] == 0
    assert res_ok["crash_detected"] is False
    assert res_ok["audio_check"]["passed"] is True
    assert Path(res_ok["screenshot_paths"][0]).is_file()
    assert any("gps" in c and "37.7749" in c for c in panel_calls)
    assert any("clipboard" in c and "hello-world" in c for c in panel_calls)
    assert any("--app-group" in c and "group.com.example.shared" in c for c in panel_calls)

    # 2. Failing run: silent .wav triggers verify_non_silent_audio failure
    scenario["freq_hz"] = None
    res_silent = run_boot_and_test(
        system="ios",
        ui_script="listen 1 silent.wav\n",
        verify_non_silent_audio=True,
        audio_rms_threshold=0.002,
        output_dir=tmp_path / "out_silent",
        work_dir=work_dir,
        staged_env=fake_env,
    )
    assert res_silent["exit_code"] == 1
    assert res_silent["audio_check"]["passed"] is False

    # 3. Failing run: guest crash in os_log triggers crash_detected + symbolication
    scenario["freq_hz"] = 440.0
    scenario["os_log"] = (
        "Exception Type: EXC_BAD_ACCESS (SIGSEGV)\n"
        "0   DemoApp   0x0000000104104040 0x104100000 + 16448\n"
    )
    res_crash = run_boot_and_test(
        system="ios",
        ui_script="shot before_crash.png\n",
        output_dir=tmp_path / "out_crash",
        work_dir=work_dir,
        summary_path=tmp_path / "crash_summary.md",
        staged_env=fake_env,
    )
    assert res_crash["exit_code"] == 1
    assert res_crash["crash_detected"] is True
    assert "DemoApp" in res_crash["symbolicated_summary"]


def test_testflight_upload_scrubs_p8_even_on_api_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ipa = _build_ipa(tmp_path / "FailUpload.ipa")
    work_dir = tmp_path / "work_fail"
    created_p8: list[Path] = []

    def fake_openssl(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        created_p8.append(Path(cmd[-1]))
        r_val = b"\x11" * 32
        s_val = b"\x22" * 32
        der = bytes([0x30, 68, 0x02, 32]) + r_val + bytes([0x02, 32]) + s_val
        return subprocess.CompletedProcess(cmd, 0, stdout=der, stderr=b"")

    def boom_urlopen(req: Any, timeout: float = 120) -> Any:
        raise RuntimeError("Simulated ASC network failure")

    monkeypatch.setattr("src.ipa_audit_and_upload.shutil.which", lambda name: "/usr/bin/openssl" if name == "openssl" else None)
    monkeypatch.setattr("src.ipa_audit_and_upload.subprocess.run", fake_openssl)
    monkeypatch.setattr("src.ipa_audit_and_upload.urllib.request.urlopen", boom_urlopen)

    with pytest.raises(RuntimeError, match="Simulated ASC network failure"):
        upload_ipa_to_testflight(
            ipa,
            key_id="FAILKEY123",
            issuer_id="00000000-0000-0000-0000-000000000002",
            private_key_input="-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
            work_dir=work_dir,
        )

    assert len(created_p8) == 1
    assert not created_p8[0].exists(), "Temp .p8 MUST be scrubbed even when upload fails"


def test_powershell_launcher_ast_and_x86_64_signposting() -> None:
    ps1 = REPO_ROOT / "bin" / "xcode-arm.ps1"
    assert ps1.is_file()
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        pytest.skip("PowerShell not available on PATH")

    # 1. PowerShell AST syntax check
    ast_cmd = (
        f"$errs = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{ps1}', [ref]$null, [ref]$errs) | Out-Null; "
        f"if ($errs.Count -gt 0) {{ $errs | ForEach-Object {{ Write-Error $_.Message }}; exit 1 }}"
    )
    proc = subprocess.run([pwsh, "-NoProfile", "-Command", ast_cmd], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"PowerShell AST check failed: {proc.stderr}"

    # 2. Simulate x86_64 Windows host -> verify Companion Signposting
    env = os.environ.copy()
    env["XCODE_ARM_HOST_ARCH"] = "x64"
    run_proc = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(ps1), "test-binary", "--binary-path", "demo"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_proc.returncode != 0
    combined = run_proc.stdout + run_proc.stderr
    assert "ShintoKosei/macos-cross-action" in combined
    assert "macos-cross remote-test" in combined
    assert "ubuntu-24.04-arm" in combined
