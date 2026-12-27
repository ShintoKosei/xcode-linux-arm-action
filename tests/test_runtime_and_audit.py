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
    _LIBSYSTEM_TBD,
    RuntimeEnvironment,
    SYSTEM_PROFILES,
    UiAction,
    _ad_hoc_sign_if_unsigned_macho,
    _collect_guest_crash_logs,
    _compile_and_install_guest_boot_helper,
    _prepare_root_dir_for_device,
    _resolve_panel_script,
    _resolve_sym_script,
    _sign_staged_app_for_boot,
    _wait_for_boot_ready,
    _wait_for_panel_port,
    build_boot_ikernel_command,
    build_panel_command,
    build_panel_env,
    build_test_binary_command,
    compute_wav_rms,
    get_system_profile,
    parse_app_groups_input,
    parse_ui_script,
    resolve_ipsw_url,
    resolve_or_build_idroid,
    run_boot_and_test,
    run_test_binary,
    should_enable_dynamic_island,
    stage_boot_guest_plan,
    verify_wav_non_silent,
)
from src import stage_rootfs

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
        "ipados": "iPad14,1",
        "watchos": "Watch7,1",
        "tvos": "AppleTV14,1",
        "macos": "MacBookAir10,1",
    }
    for sys_key, expected_model in expected_defaults.items():
        resolved_sys, resolved_model, profile = get_system_profile(sys_key)
        assert resolved_sys == sys_key
        assert resolved_model == expected_model
        assert profile is SYSTEM_PROFILES[sys_key]
        assert resolve_ipsw_url(sys_key).startswith("https://updates.cdn-apple.com/")

    # Legacy iPad13,18 alias maps cleanly to fwprep-required iPad14,1
    assert get_system_profile("ipados", "iPad13,18")[1] == "iPad14,1"
    assert SYSTEM_PROFILES["tvos"]["is_ota_aea"] is True
    assert SYSTEM_PROFILES["tvos"]["default_ipsw_url"].endswith(".aea")

    # Dynamic Island resolution
    assert should_enable_dynamic_island("auto", "iPhone14,7") is False
    assert should_enable_dynamic_island("auto", "iPhone16,1") is True
    assert should_enable_dynamic_island("always", "iPhone14,7") is True
    assert should_enable_dynamic_island("never", "iPhone16,1") is False

    # Boot ikernel command builder: --refresh 60 default headless CPU rendering;
    # --gpu-record omitted unless an explicit existing .igdv gpu_record_path is provided
    boot_cmd = build_boot_ikernel_command(
        Path("/opt/bin/ikernel"),
        Path("/tmp/work/root"),
        system="ios",
        device_model="iPhone16,1",
        dynamic_island="auto",
        gpu_record=True,
        panel_port=9090,
        extra_env={"IDROID_CLIPBOARD_TEXT": "clip", "IDROID_GPS_LAT": "35.68"},
    )
    assert "--device-model" in boot_cmd and "iPhone16,1" in boot_cmd
    refresh_idx = boot_cmd.index("--refresh")
    assert boot_cmd[refresh_idx + 1] == "60"
    assert "--gpu-record" not in boot_cmd
    di_idx = boot_cmd.index("--dynamic-island")
    assert boot_cmd[di_idx + 1] == "activities"
    assert "OS_ACTIVITY_DT_MODE=1" in boot_cmd
    assert "IDROID_CLIPBOARD_TEXT=clip" in boot_cmd
    assert "IDROID_GPS_LAT=35.68" in boot_cmd
    assert boot_cmd[-1] == "/sbin/launchd"

    # Boot ikernel with explicit dynamic-island=always and explicit .igdv gpu_record_path
    boot_cmd_always = build_boot_ikernel_command(
        Path("/opt/bin/ikernel"),
        Path("/tmp/work/root"),
        system="ios",
        device_model="iPhone14,7",
        dynamic_island="always",
        gpu_record=True,
        gpu_record_path="/tmp/adreno840.igdv",
        panel_port=9091,
    )
    assert boot_cmd_always[boot_cmd_always.index("--refresh") + 1] == "60"
    assert boot_cmd_always[boot_cmd_always.index("--gpu-record") + 1] == str(Path("/tmp/adreno840.igdv"))
    assert boot_cmd_always[boot_cmd_always.index("--dynamic-island") + 1] == "always"

    # Non-crash .log files in DiagnosticReports must NOT trigger _collect_guest_crash_logs
    diag_root = tmp_path / "diag-root"
    diag_dir = diag_root / "Library" / "Logs" / "DiagnosticReports"
    diag_dir.mkdir(parents=True)
    (diag_dir / "harmless_jetsam_info.log").write_text("normal boot telemetry ok\n", encoding="utf-8")
    assert _collect_guest_crash_logs(diag_root) == ""
    (diag_dir / "real_crash.log").write_text("Exception Type: EXC_BAD_ACCESS (SIGSEGV)\n", encoding="utf-8")
    assert "EXC_BAD_ACCESS" in _collect_guest_crash_logs(diag_root)
    (diag_dir / "sample.ips").write_text('{"bug_type":"309"}\n', encoding="utf-8")
    assert '"bug_type":"309"' in _collect_guest_crash_logs(diag_root)

    # panel.py & sym.sh discovery prefers iDroid-src/tools/panel.py and falls back to cached ikernel dir
    probe_wd = tmp_path / "panel-probe"
    cached_bin_dir = tmp_path / "cached-idroid"
    cached_panel = cached_bin_dir / "tools" / "panel.py"
    cached_sym = cached_bin_dir / "scripts" / "sym.sh"
    cached_panel.parent.mkdir(parents=True)
    cached_sym.parent.mkdir(parents=True)
    cached_panel.write_text("# cached panel\n", encoding="utf-8")
    cached_sym.write_text("# cached sym\n", encoding="utf-8")
    assert _resolve_panel_script(probe_wd, cached_bin_dir / "ikernel") == cached_panel
    assert _resolve_sym_script(probe_wd, cached_bin_dir / "ikernel") == cached_sym

    scripts_panel = probe_wd / "iDroid-src" / "scripts" / "panel.py"
    scripts_panel.parent.mkdir(parents=True)
    scripts_panel.write_text("# fallback\n", encoding="utf-8")
    assert _resolve_panel_script(probe_wd, cached_bin_dir / "ikernel") == scripts_panel
    tools_panel = probe_wd / "iDroid-src" / "tools" / "panel.py"
    tools_panel.parent.mkdir(parents=True)
    tools_panel.write_text("# upstream\n", encoding="utf-8")
    assert _resolve_panel_script(probe_wd, cached_bin_dir / "ikernel") == tools_panel

    # App groups CSV parser
    groups = parse_app_groups_input("group.com.example.shared, group.com.example.widget")
    assert groups == ["group.com.example.shared", "group.com.example.widget"]

    # Upstream tools/panel.py contract: NO --port, IDROID_PANEL_PORT env, 0..1 coord normalization,
    # ms -> s duration conversion, and `listen <out.wav> <seconds>` argument order!
    panel_env = build_panel_env(9090, base_env={"EXISTING": "1"})
    assert panel_env["IDROID_PANEL_PORT"] == "9090"
    assert panel_env["EXISTING"] == "1"

    script = """
    # Watch & iOS test flow
    tap 195 420
    tap 0.25 0.75
    tap 585 1266
    swipe 195 600 195 200 500
    hold 195 420 750
    key home
    crown -3.5
    wait 1.5
    shot launch.png
    listen 3 audio.wav
    """
    actions = parse_ui_script(script)
    assert [a.kind for a in actions] == [
        "tap",
        "tap",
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

    # Logical iOS points (390x844) -> 0..1 normalized
    tap_logical = build_panel_command(panel, actions[0], out_dir, python_bin="python3", logical_size=(390, 844), scale=3)
    assert "--port" not in tap_logical
    assert tap_logical == ["python3", str(panel), "tap", "0.5", "0.49763"]

    # Already normalized 0..1 coordinates preserved as-is
    tap_norm = build_panel_command(panel, actions[1], out_dir, python_bin="python3", logical_size=(390, 844), scale=3)
    assert tap_norm == ["python3", str(panel), "tap", "0.25", "0.75"]

    # Physical pixels (1170x2532 @3x) -> 0..1 normalized
    tap_phys = build_panel_command(panel, actions[2], out_dir, python_bin="python3", logical_size=(390, 844), scale=3)
    assert tap_phys == ["python3", str(panel), "tap", "0.5", "0.5"]

    # Swipe with ms duration -> seconds
    swipe_cmd = build_panel_command(panel, actions[3], out_dir, python_bin="python3", logical_size=(390, 844), scale=3)
    assert swipe_cmd[:3] == ["python3", str(panel), "swipe"]
    assert swipe_cmd[3] == "0.5"
    assert swipe_cmd[-1] == "0.5"

    # Hold with 750ms -> 0.75s
    hold_cmd = build_panel_command(panel, actions[4], out_dir, python_bin="python3", logical_size=(390, 844), scale=3)
    assert hold_cmd == ["python3", str(panel), "hold", "0.5", "0.49763", "0.75"]

    crown_cmd = build_panel_command(panel, actions[6], out_dir, python_bin="python3")
    assert crown_cmd == ["python3", str(panel), "crown", "-3.5"]

    shot_cmd = build_panel_command(panel, actions[8], out_dir, python_bin="python3")
    assert shot_cmd == ["python3", str(panel), "shot", str(out_dir / "launch.png")]

    listen_cmd = build_panel_command(panel, actions[9], out_dir, python_bin="python3")
    assert listen_cmd == [
        "python3",
        str(panel),
        "listen",
        str(out_dir / "audio.wav"),
        "3",
    ]


def test_sub_action_manifests_are_node24_with_shared_post() -> None:
    from src.preflight import DEFAULT_RECLAIM_PATHS

    for expected_path in (
        "/usr/share/dotnet",
        "/usr/local/lib/android",
        "/opt/ghc",
        "/usr/local/.ghcup",
        "/opt/hostedtoolcache/CodeQL",
        "/usr/share/swift",
        "/usr/local/share/boost",
        "/opt/az",
        "/usr/share/miniconda",
        "/usr/local/share/chromium",
        "/opt/microsoft",
    ):
        assert expected_path in DEFAULT_RECLAIM_PATHS
    assert "/usr/lib/jvm" not in DEFAULT_RECLAIM_PATHS
    assert "/opt/hostedtoolcache/idroid" not in DEFAULT_RECLAIM_PATHS

    for rel in ("actions/test-binary/action.yml", "actions/boot-and-test/action.yml"):
        data = yaml.safe_load((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert data["author"] == "ShintoKosei"
        assert 1 <= len(data["description"]) <= 125
        assert data["inputs"]["free-disk-space"]["default"] == "true"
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
    panel_calls: list[tuple[list[str], dict[str, str]]] = []
    boot_cmds: list[list[str]] = []

    class _FakeBootProc:
        pid = 515151

        def __init__(self, cmd: list[str], *args: Any, **kwargs: Any) -> None:
            boot_cmds.append(list(cmd))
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
        panel_calls.append((list(cmd), dict(kwargs.get("env") or {})))
        if "shot" in cmd:
            Path(cmd[-1]).write_bytes(_make_png(120, 120))
        elif "listen" in cmd:
            # Upstream tools/panel.py: listen <out.wav> <seconds>
            _write_wav(Path(cmd[-2]), freq_hz=scenario["freq_hz"])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("src.runtime_testing.subprocess.Popen", _FakeBootProc)
    monkeypatch.setattr("src.runtime_testing.subprocess.run", fake_run)
    monkeypatch.setattr("src.ipa_audit_and_upload.subprocess.run", fake_run)
    monkeypatch.setattr("src.runtime_testing._is_posix_host", lambda: False)
    monkeypatch.setattr("src.runtime_testing.os.getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr("src.runtime_testing._kill_proc_group", lambda proc: proc.kill())
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "boot_scrub.json"))

    ipa = _build_ipa(tmp_path / "App.ipa")

    # 1. Passing run: boot-plan.env staging, clipboard/GPS env, normalized tap, shot, non-silent 440Hz audio
    out_ok = tmp_path / "out_ok"
    res_ok = run_boot_and_test(
        system="ios",
        app_path=str(ipa),
        app_groups="group.com.example.shared",
        gps_lat="37.7749",
        gps_lon="-122.4194",
        clipboard_text="hello-world",
        ui_script="tap 195 420\nshot home.png\nlisten 1 out.wav\n",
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

    # Verify zero fake fwprep install-app / panel.py launch/gps/clipboard calls!
    assert all("install-app" not in c for c, _ in panel_calls)
    assert all("--port" not in c for c, _ in panel_calls)
    assert all("IDROID_PANEL_PORT" in env for _, env in panel_calls)
    assert any(c[-3:] == ["tap", "0.5", "0.49763"] for c, _ in panel_calls)
    assert any(c[-3] == "listen" and c[-1] == "1" for c, _ in panel_calls)

    # Verify boot-plan.env, staged .app, clipboard file, and ikernel extra_env!
    plan_text = (root_dir / "private" / "var" / "idroid" / "boot-plan.env").read_text(encoding="utf-8")
    assert "BUNDLE_ID=com.example.demo" in plan_text
    assert "STAGED_APP=/private/var/idroid/staged/DemoApp.app" in plan_text
    assert "APP_GROUPS=group.com.example.shared" in plan_text
    assert "GPS_LAT=37.7749" in plan_text
    assert "GPS_LON=-122.4194" in plan_text
    assert "CLIPBOARD_TEXT=hello-world" in plan_text
    assert (root_dir / "private" / "var" / "idroid" / "staged" / "DemoApp.app" / "Info.plist").is_file()
    assert (
        root_dir / "private" / "var" / "mobile" / "Library" / "Caches" / "idroid-clipboard.txt"
    ).read_text(encoding="utf-8") == "hello-world"
    assert "IDROID_CLIPBOARD_TEXT=hello-world" in boot_cmds[0]
    assert "IDROID_GPS_LAT=37.7749" in boot_cmds[0]
    assert "IDROID_GPS_LON=-122.4194" in boot_cmds[0]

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


# ---------------------------------------------------------------------------
# 7. v1.0.1 Upstream iDroid Fixes: .idroid-device switch, auto-sign, boot plan, helper & cache
# ---------------------------------------------------------------------------


def test_idroid_device_marker_and_safe_rootfs_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. unpack_macos_rootfs writes .idroid-device marker
    root_dir = tmp_path / "root"
    fw_dir = tmp_path / "fw"
    fw_dir.mkdir()
    monkeypatch.setattr(
        stage_rootfs.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0),
    )
    stage_rootfs.unpack_macos_rootfs(
        tmp_path / "fwprep", tmp_path / "ikernel", fw_dir, root_dir, device="MacBookAir10,1"
    )
    assert (root_dir / ".idroid-device").read_text(encoding="utf-8").strip() == "MacBookAir10,1"

    # 2. Matching device keeps root_dir untouched
    sentinel = root_dir / "keep.txt"
    sentinel.write_text("stay", encoding="utf-8")
    assert _prepare_root_dir_for_device(root_dir, "MacBookAir10,1") is False
    assert sentinel.is_file()

    # 3. Mismatched device refuses rmtree if workspace bind mount is still mounted
    ws_mount = root_dir / "work" / "workspace"
    ws_mount.mkdir(parents=True)
    monkeypatch.setattr("src.runtime_testing._unmount_if_mounted", lambda p: False)
    with pytest.raises(RuntimeError, match="still mounted"):
        _prepare_root_dir_for_device(root_dir, "iPhone14,7")
    assert root_dir.exists()

    # 4. Mismatched device cleanly removes root_dir once bind mount is unmounted
    monkeypatch.setattr("src.runtime_testing._unmount_if_mounted", lambda p: True)
    assert _prepare_root_dir_for_device(root_dir, "iPhone14,7") is True
    assert not root_dir.exists()


def test_test_binary_auto_ad_hoc_signs_unsigned_macho(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Build an unsigned 64-bit ARM64 Mach-O (no LC_CODE_SIGNATURE)
    page_size = 0x4000
    cmd_text = struct.pack(
        "<II16sQQQQiiii", LC_SEGMENT_64, 72, _pad16(b"__TEXT"), 0x100000000, page_size, 0, page_size, 7, 5, 0, 0
    )
    header = struct.pack("<IiiIIIII", MH_MAGIC_64, CPU_TYPE_ARM64, 0, MH_EXECUTE, 1, len(cmd_text), 0, 0)
    unsigned_macho = header + cmd_text + b"\x00" * (page_size - len(header) - len(cmd_text))

    unsigned_file = tmp_path / "unsigned_test"
    unsigned_file.write_bytes(unsigned_macho)
    signed_file = tmp_path / "signed_test"
    signed_file.write_bytes(_make_macho_with_entitlements())

    fake_rcodesign = tmp_path / "bin" / "rcodesign"
    sign_cmds: list[list[str]] = []
    monkeypatch.setattr("src.runtime_testing._is_posix_host", lambda: True)
    monkeypatch.setattr("src.runtime_testing.ensure_rcodesign", lambda wd: fake_rcodesign)
    monkeypatch.setattr(
        "src.runtime_testing.subprocess.run",
        lambda cmd, **kw: (sign_cmds.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
    )

    assert _ad_hoc_sign_if_unsigned_macho(unsigned_file, tmp_path) is True
    assert sign_cmds == [[str(fake_rcodesign), "sign", str(unsigned_file)]]

    # Already signed Mach-O must NOT be re-signed
    sign_cmds.clear()
    assert _ad_hoc_sign_if_unsigned_macho(signed_file, tmp_path) is False
    assert sign_cmds == []


def test_stage_boot_guest_plan_app_groups_watchos_skip_and_helper_compile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "plan_scrub.json"))
    ipa = _build_ipa(tmp_path / "GroupApp.ipa")

    # 1. iOS staging with app_groups re-signs PlugIns/*.appex + main .app bottom-up with entitlements
    work_dir = tmp_path / "work"
    root_dir = work_dir / "root"
    idroid_var = root_dir / "private" / "var" / "idroid"
    idroid_var.mkdir(parents=True)
    (idroid_var / "boot-ready").write_text("stale\n", encoding="utf-8")
    (idroid_var / "home-ready").write_text("stale\n", encoding="utf-8")
    (idroid_var / "install-diag.log").write_text("stale diag\n", encoding="utf-8")

    sign_invocations: list[tuple[list[str], dict[str, Any]]] = []

    def fake_sign_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        ent_data: dict[str, Any] = {}
        if "--entitlements-xml-path" in cmd:
            ent_file = Path(cmd[cmd.index("--entitlements-xml-path") + 1])
            ent_data = plistlib.loads(ent_file.read_bytes())
        sign_invocations.append((list(cmd), ent_data))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    fake_rcodesign = tmp_path / "bin" / "rcodesign"
    fake_fwprep = tmp_path / "bin" / "fwprep"
    monkeypatch.setattr("src.runtime_testing._is_posix_host", lambda: True)
    monkeypatch.setattr("src.runtime_testing.ensure_rcodesign", lambda wd: fake_rcodesign)
    monkeypatch.setattr("src.runtime_testing.subprocess.run", fake_sign_run)

    plan = stage_boot_guest_plan(
        root_dir,
        work_dir,
        system="ios",
        fwprep_path=work_dir / "bin" / "fwprep",
        app_path=str(ipa),
        app_groups=["group.com.example.shared"],
        gps_lat="35.6812",
        gps_lon="139.7671",
        clipboard_text="idroid-e2e-ok",
        compile_helper=False,
    )
    assert not (idroid_var / "boot-ready").exists(), "Stale boot-ready must be cleared"
    assert not (idroid_var / "home-ready").exists(), "Stale home-ready must be cleared"
    assert not (idroid_var / "install-diag.log").exists(), "Stale install-diag.log must be cleared"
    assert plan["bundle_id"] == "com.example.demo"
    assert plan["staged_app_guest"] == "/private/var/idroid/staged/DemoApp.app"
    assert len(sign_invocations) == 2  # DemoWidget.appex first, then DemoApp.app
    assert sign_invocations[0][0][-1].endswith("DemoWidget.appex")
    assert sign_invocations[0][1]["application-identifier"] == "IDROIDAPPS.com.example.demo.widget"
    assert sign_invocations[0][1]["keychain-access-groups"] == ["IDROIDAPPS.com.example.demo.widget"]
    assert sign_invocations[0][1]["com.apple.security.application-groups"] == ["group.com.example.shared"]
    assert sign_invocations[1][0][-1].endswith("DemoApp.app")
    assert sign_invocations[1][1]["application-identifier"] == "IDROIDAPPS.com.example.demo"
    assert sign_invocations[1][1]["keychain-access-groups"] == ["IDROIDAPPS.com.example.demo"]

    # 2. watchOS cleanly skips an iOS-only .ipa bundle without crashing
    watch_root = tmp_path / "watch_root"
    watch_plan = stage_boot_guest_plan(
        watch_root,
        work_dir,
        system="watchos",
        fwprep_path=work_dir / "bin" / "fwprep",
        app_path=str(ipa),
        compile_helper=False,
    )
    assert watch_plan["skipped_watchos_ios_app"] is True
    assert watch_plan["staged_app_host"] == ""

    # 3. _compile_and_install_guest_boot_helper compiles with -nostdinc, merges entitlements, runs fwprep job
    helper_cmds: list[list[str]] = []
    merged_ent: dict[str, Any] = {}
    upstream_ent = work_dir / "iDroid-src" / "guest" / "installer" / "entitlements.plist"
    upstream_ent.parent.mkdir(parents=True, exist_ok=True)
    upstream_ent.write_bytes(plistlib.dumps({"com.apple.upstream.custom": True}))

    def fake_helper_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        helper_cmds.append(list(cmd))
        if cmd[0] == "/usr/bin/clang-20":
            obj_path = Path(cmd[cmd.index("-o") + 1])
            obj_path.write_bytes(b"\xcf\xfa\xed\xfeOBJ")
        elif cmd[0] == "/usr/bin/ld64.lld-20":
            out_path = Path(cmd[cmd.index("-o") + 1])
            out_path.write_bytes(_make_macho_with_entitlements())
        elif cmd[0] == str(fake_rcodesign):
            ent_file = Path(cmd[cmd.index("--entitlements-xml-path") + 1])
            merged_ent.update(plistlib.loads(ent_file.read_bytes()))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(
        "src.runtime_testing._ensure_clang_and_lld",
        lambda: ("/usr/bin/clang-20", "/usr/bin/ld64.lld-20"),
    )
    monkeypatch.setattr("src.runtime_testing.subprocess.run", fake_helper_run)

    installed = _compile_and_install_guest_boot_helper(
        root_dir,
        work_dir,
        system="ios",
        fwprep_path=fake_fwprep,
    )
    assert installed == root_dir / "usr" / "libexec" / "idroid-installd"
    assert installed.is_file()
    assert "-nostdinc" in helper_cmds[0] and "-c" in helper_cmds[0]
    assert helper_cmds[1][0] == "/usr/bin/ld64.lld-20"
    assert "-lSystem.B" in helper_cmds[1] and "-lobjc.A" in helper_cmds[1]
    assert merged_ent["com.apple.upstream.custom"] is True
    assert merged_ent["com.apple.locationd.simulation"] is True
    assert merged_ent["com.apple.locationd.authorizeapplications"] is True
    assert merged_ent["com.apple.frontboard.launchapplications"] is True
    assert helper_cmds[-1] == [str(fake_fwprep), "job", "-root", str(root_dir)]


def test_cache_persists_panel_sym_entitlements_and_guest_boot_helper_c_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Verify src/guest_boot_helper.c has zero #include directives (compiles cleanly with -nostdinc)
    helper_src = (REPO_ROOT / "src" / "guest_boot_helper.c").read_text(encoding="utf-8")
    assert "#include" not in helper_src
    for token in (
        "LSApplicationWorkspace",
        "MCMAppContainer",
        "MCMAppBundleContainer",
        "MCMAppDataContainer",
        "container_set_code_signing_info_for_identifier",
        "set_cs_info(bundle_id, outer_dict, NULL)",
        "_LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:",
        "applicationIsInstalled:",
        "SBSCopyFrontmostApplicationDisplayIdentifier",
        "/private/var/idroid/install-diag.log",
        "CLSimulationManager",
        "openApplicationWithBundleID:",
        "/private/var/idroid/home-ready",
        "/private/var/idroid/boot-ready",
    ):
        assert token in helper_src

    # 2. Verify build_idroid_binaries persists tools/panel.py, scripts/sym.sh, guest/installer/entitlements.plist
    work_dir = tmp_path / "work"
    cache_dir = tmp_path / "cache"
    idroid_src = work_dir / "iDroid-src"
    for rel, content in (
        ("tools/panel.py", "#!/usr/bin/env python3\n"),
        ("scripts/sym.sh", "#!/usr/bin/env bash\n"),
        ("guest/installer/entitlements.plist", "<plist><dict/></plist>\n"),
        ("gpu/record/adreno840.igdv", "IGDV"),
    ):
        p = idroid_src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def fake_build_sh(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        out_dir = Path(cmd[cmd.index("--out-dir") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        for name in ("ikernel", "fwprep"):
            f = out_dir / name
            f.write_bytes(b"\x7fELF")
            try:
                os.chmod(f, 0o755)
            except OSError:
                pass
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(stage_rootfs.subprocess, "run", fake_build_sh)
    ik, fw = stage_rootfs.build_idroid_binaries(
        work_dir, cache_ikernel=True, ikernel_cache_dir=cache_dir, require_panel=True
    )
    assert ik == cache_dir / "ikernel"
    assert fw == cache_dir / "fwprep"
    assert (cache_dir / "tools" / "panel.py").is_file()
    assert (cache_dir / "scripts" / "sym.sh").is_file()
    assert (cache_dir / "guest" / "installer" / "entitlements.plist").is_file()
    assert (cache_dir / "gpu" / "record" / "adreno840.igdv").is_file()

    # 3. resolve_or_build_idroid hits 0s cache when tools/panel.py is present,
    #    and falls through to build_idroid_binaries(require_panel=True) if tools/panel.py is missing!
    called_build: list[bool] = []
    monkeypatch.setattr(
        "src.runtime_testing.build_idroid_binaries",
        lambda *a, **kw: (called_build.append(bool(kw.get("require_panel"))), (ik, fw))[1],
    )
    assert resolve_or_build_idroid(work_dir, cache_ikernel=True, ikernel_cache_dir=str(cache_dir)) == (ik, fw)
    assert called_build == []

    (cache_dir / "tools" / "panel.py").unlink()
    resolve_or_build_idroid(work_dir, cache_ikernel=True, ikernel_cache_dir=str(cache_dir))
    assert called_build == [True]


def test_libsystem_tbd_exports_dyld_stub_binder_and_os_log_flushed_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. dyld_stub_binder MUST be exported without a leading underscore for ld64.lld lazy binding,
    #    and ___error MUST be exported for errno access in guest_boot_helper.c.
    assert "- dyld_stub_binder\n" in _LIBSYSTEM_TBD
    assert "- _dyld_stub_binder\n" not in _LIBSYSTEM_TBD
    assert "- ___error\n" in _LIBSYSTEM_TBD

    # 2. _wait_for_panel_port and _wait_for_boot_ready include os_log tail on premature guest exit
    class _ExitedProc:
        def poll(self) -> int:
            return 139

    sample_log = [f"guest line {i}\n" for i in range(40)]
    with pytest.raises(RuntimeError) as exc_panel:
        _wait_for_panel_port(1, _ExitedProc(), timeout=2.0, os_log_lines=sample_log)
    assert "guest line 39" in str(exc_panel.value)
    assert "guest line 0" not in str(exc_panel.value)

    with pytest.raises(RuntimeError) as exc_ready:
        _wait_for_boot_ready(tmp_path, _ExitedProc(), timeout=2.0, os_log_lines=sample_log)
    assert "guest line 39" in str(exc_ready.value)

    # 3. run_boot_and_test flushes os_log.txt in finally even when a UI action raises CalledProcessError
    work_dir = tmp_path / "fail_work"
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

    class _FailActionBootProc:
        pid = 616161

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.stdout = io.StringIO("boot diagnostic line A\nboot diagnostic line B\n")
            self._rc: int | None = None

        def poll(self) -> int | None:
            return self._rc

        def wait(self, timeout: float | None = None) -> int:
            self._rc = 0
            return 0

        def kill(self) -> None:
            self._rc = -9

    idroid_var = root_dir / "private" / "var" / "idroid"
    idroid_var.mkdir(parents=True, exist_ok=True)
    # Pre-seed a stale install-diag.log to ensure stage_boot_guest_plan clears it,
    # then simulate the guest writing a fresh install-diag.log before the UI action fails.
    (idroid_var / "install-diag.log").write_text("stale diag\n", encoding="utf-8")

    def failing_panel_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        (idroid_var / "install-diag.log").write_text("step2: cls_mcm=MCMAppContainer\n", encoding="utf-8")
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr("src.runtime_testing.subprocess.Popen", _FailActionBootProc)
    monkeypatch.setattr("src.runtime_testing.subprocess.run", failing_panel_run)
    monkeypatch.setattr("src.runtime_testing._is_posix_host", lambda: False)
    monkeypatch.setattr("src.runtime_testing.os.getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr("src.runtime_testing._kill_proc_group", lambda proc: proc.kill())
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "fail_scrub.json"))

    out_dir = tmp_path / "fail_artifacts"
    with pytest.raises(subprocess.CalledProcessError):
        run_boot_and_test(
            system="ios",
            ui_script="shot fail.png\n",
            output_dir=out_dir,
            work_dir=work_dir,
            staged_env=fake_env,
        )

    os_log_file = out_dir / "os_log.txt"
    assert os_log_file.is_file(), "os_log.txt MUST be written in finally even on UI action failure"
    log_content = os_log_file.read_text(encoding="utf-8")
    assert "boot diagnostic line A" in log_content
    assert "boot diagnostic line B" in log_content

    diag_out = out_dir / "install-diag.log"
    assert diag_out.is_file(), "install-diag.log MUST be copied in finally even on UI action failure"
    assert "cls_mcm=MCMAppContainer" in diag_out.read_text(encoding="utf-8")


def test_sign_staged_app_for_boot_always_resigns_frameworks_and_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_dir = tmp_path / "OpuixGallery.app"
    fw_dir = app_dir / "Frameworks" / "OpuixGallery.framework"
    fw_dir.mkdir(parents=True)
    (app_dir / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "com.nl8526.opuix.gallery",
                "CFBundleExecutable": "OpuixGallery",
            }
        )
    )
    (app_dir / "OpuixGallery").write_bytes(_make_macho_with_entitlements())
    (fw_dir / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "com.nl8526.opuix.gallery.fw",
                "CFBundleExecutable": "OpuixGallery",
            }
        )
    )
    (fw_dir / "OpuixGallery").write_bytes(_make_macho_with_entitlements())
    helper_dylib = app_dir / "Frameworks" / "libhelper.dylib"
    helper_dylib.write_bytes(_make_macho_with_entitlements())

    calls: list[tuple[list[str], dict[str, Any]]] = []
    fake_rcodesign = tmp_path / "bin" / "rcodesign"

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        ent: dict[str, Any] = {}
        if "--entitlements-xml-path" in cmd:
            ent = plistlib.loads(Path(cmd[cmd.index("--entitlements-xml-path") + 1]).read_bytes())
        calls.append((list(cmd), ent))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("src.runtime_testing._is_posix_host", lambda: True)
    monkeypatch.setattr("src.runtime_testing.ensure_rcodesign", lambda wd: fake_rcodesign)
    monkeypatch.setattr("src.runtime_testing.subprocess.run", fake_run)
    monkeypatch.setenv("XCODE_ACTION_SCRUB_MANIFEST", str(tmp_path / "resign_scrub.json"))

    _sign_staged_app_for_boot(
        app_dir,
        tmp_path / "work",
        bundle_id="com.nl8526.opuix.gallery",
        app_groups=(),
    )

    assert len(calls) == 3
    assert calls[0][0][-1].endswith("libhelper.dylib")
    assert calls[0][1] == {}
    assert calls[1][0][-1].endswith("OpuixGallery.framework")
    assert calls[1][1] == {}
    assert calls[2][0][-1].endswith("OpuixGallery.app")
    assert calls[2][1] == {
        "application-identifier": "IDROIDAPPS.com.nl8526.opuix.gallery",
        "keychain-access-groups": ["IDROIDAPPS.com.nl8526.opuix.gallery"],
    }


def test_live_rcodesign_boot_resign_with_nested_framework(tmp_path: Path) -> None:
    if not shutil.which("rcodesign"):
        pytest.skip("rcodesign binary not installed on PATH in this environment")

    from src.package_ipa import verify_macho_binary
    from tests.test_package_ipa import _create_test_app_bundle

    app_dir = _create_test_app_bundle(tmp_path / "main", signed=True)
    fw_bundle = _create_test_app_bundle(tmp_path / "fw", signed=True)
    fw_dir = app_dir / "Frameworks" / "NestedFw.framework"
    fw_dir.mkdir(parents=True)
    fw_info = plistlib.loads((fw_bundle / "Info.plist").read_bytes())
    fw_exec_name = str(fw_info["CFBundleExecutable"])
    (fw_dir / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "com.example.demo.nestedfw",
                "CFBundleExecutable": "NestedFw",
                "CFBundlePackageType": "FMWK",
            }
        )
    )
    shutil.copy2(fw_bundle / fw_exec_name, fw_dir / "NestedFw")

    main_info = plistlib.loads((app_dir / "Info.plist").read_bytes())
    main_bid = str(main_info["CFBundleIdentifier"])
    main_exec = app_dir / str(main_info["CFBundleExecutable"])

    _sign_staged_app_for_boot(
        app_dir,
        tmp_path / "work",
        bundle_id=main_bid,
        app_groups=(),
    )

    main_info_macho = verify_macho_binary(main_exec, require_code_signature=True, require_arm64=True)
    assert main_info_macho.has_superblob
    main_ent = extract_macho_entitlements(main_exec.read_bytes())
    assert main_ent.get("application-identifier") == f"IDROIDAPPS.{main_bid}"
    assert main_ent.get("keychain-access-groups") == [f"IDROIDAPPS.{main_bid}"]

    fw_macho = verify_macho_binary(fw_dir / "NestedFw", require_code_signature=True, require_arm64=True)
    assert fw_macho.has_superblob
