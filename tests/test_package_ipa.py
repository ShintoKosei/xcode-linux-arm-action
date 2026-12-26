# SPDX-License-Identifier: GPL-3.0-only
"""Tests for Linux .ipa/.tipa/.deb bundling, Mach-O LC_CODE_SIGNATURE verification, and rcodesign."""

from __future__ import annotations

import base64
import hashlib
import os
import plistlib
import shutil
import struct
import sys
import zipfile
from pathlib import Path

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.package_ipa import (
    CPU_TYPE_ARM64,
    CSMAGIC_EMBEDDED_SIGNATURE,
    LC_CODE_SIGNATURE,
    MH_MAGIC_64,
    RCODESIGN_SHA256,
    bundle_app_to_deb,
    bundle_app_to_ipa,
    package_and_sign_app,
    verify_ipa_archive,
    verify_macho_binary,
    verify_sha256_file,
)

LC_SEGMENT_64 = 0x19
LC_MAIN = 0x80000028
LC_BUILD_VERSION = 0x32
MH_EXECUTE = 0x2


def _pad16(name: bytes) -> bytes:
    return name.ljust(16, b"\x00")[:16]


def build_synthetic_arm64_macho(*, with_code_signature: bool = False) -> bytes:
    """Build a page-aligned 64-bit ARM64 Mach-O executable valid for both parser and rcodesign."""
    page_size = 0x4000
    text_code_offset = 0x3F00
    text_code = struct.pack("<I", 0xD65F03C0)  # ARM64 `ret`
    linkedit_offset = page_size
    linkedit_base_size = 0x100

    sig_blob = b""
    sig_offset = linkedit_offset + linkedit_base_size
    if with_code_signature:
        # SuperBlob: magic=0xFADE0CC0, length=64, count=0, padded to 64 bytes.
        sig_blob = struct.pack(">III", CSMAGIC_EMBEDDED_SIGNATURE, 64, 0).ljust(64, b"\x00")

    linkedit_filesize = linkedit_base_size + len(sig_blob)
    linkedit_vmsize = page_size

    # 1. __PAGEZERO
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

    # 2. __TEXT + __text section
    sec_text = struct.pack(
        "<16s16sQQIIIIIIII",
        _pad16(b"__text"),
        _pad16(b"__TEXT"),
        0x100000000 + text_code_offset,
        len(text_code),
        text_code_offset,
        2,  # align = 2^2 = 4
        0,
        0,
        0x80000400,  # S_ATTR_PURE_INSTRUCTIONS | S_ATTR_SOME_INSTRUCTIONS
        0,
        0,
        0,
    )
    cmd_text = (
        struct.pack(
            "<II16sQQQQiiii",
            LC_SEGMENT_64,
            72 + len(sec_text),
            _pad16(b"__TEXT"),
            0x100000000,
            page_size,
            0,
            page_size,
            7,  # maxprot RWX
            5,  # initprot RX
            1,  # nsects
            0,
        )
        + sec_text
    )

    # 3. __LINKEDIT (must be last segment for rcodesign)
    cmd_linkedit = struct.pack(
        "<II16sQQQQiiii",
        LC_SEGMENT_64,
        72,
        _pad16(b"__LINKEDIT"),
        0x100000000 + page_size,
        linkedit_vmsize,
        linkedit_offset,
        linkedit_filesize,
        7,
        1,
        0,
        0,
    )

    # 4. LC_BUILD_VERSION (iOS 16.0, SDK 18.0)
    cmd_build_ver = struct.pack(
        "<IIIIII",
        LC_BUILD_VERSION,
        24,
        2,  # PLATFORM_IOS
        (16 << 16),
        (18 << 16),
        0,
    )

    # 5. LC_MAIN
    cmd_main = struct.pack("<IIQQ", LC_MAIN, 24, text_code_offset, 0)

    cmds = [cmd_pagezero, cmd_text, cmd_linkedit, cmd_build_ver, cmd_main]
    if with_code_signature:
        cmds.append(struct.pack("<IIII", LC_CODE_SIGNATURE, 16, sig_offset, len(sig_blob)))

    all_cmds = b"".join(cmds)
    header = struct.pack(
        "<IiiIIIII",
        MH_MAGIC_64,
        CPU_TYPE_ARM64,
        0,  # CPU_SUBTYPE_ARM64_ALL
        MH_EXECUTE,
        len(cmds),
        len(all_cmds),
        0x00200085,  # MH_NOUNDEFS | MH_DYLDLINK | MH_TWOLEVEL | MH_PIE
        0,
    )

    buf = bytearray(linkedit_offset + linkedit_filesize)
    buf[0 : len(header)] = header
    buf[len(header) : len(header) + len(all_cmds)] = all_cmds
    buf[text_code_offset : text_code_offset + len(text_code)] = text_code
    if sig_blob:
        buf[sig_offset : sig_offset + len(sig_blob)] = sig_blob
    return bytes(buf)


def _create_test_app_bundle(tmp_path: Path, *, signed: bool) -> Path:
    app_dir = tmp_path / "TestApp.app"
    app_dir.mkdir(parents=True, exist_ok=True)
    plist_data = {
        "CFBundleExecutable": "TestApp",
        "CFBundleIdentifier": "com.example.testapp",
        "CFBundleName": "TestApp",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.2.3",
        "CFBundleVersion": "42",
        "LSRequiresIPhoneOS": True,
    }
    (app_dir / "Info.plist").write_bytes(plistlib.dumps(plist_data))
    exec_path = app_dir / "TestApp"
    exec_path.write_bytes(build_synthetic_arm64_macho(with_code_signature=signed))
    try:
        os.chmod(exec_path, 0o755)
    except OSError:
        pass
    return app_dir


def test_macho_signature_verifier_positive_and_negative_controls(tmp_path: Path) -> None:
    signed_bin = tmp_path / "signed_macho"
    unsigned_bin = tmp_path / "unsigned_macho"
    signed_bin.write_bytes(build_synthetic_arm64_macho(with_code_signature=True))
    unsigned_bin.write_bytes(build_synthetic_arm64_macho(with_code_signature=False))

    info = verify_macho_binary(signed_bin, require_code_signature=True, require_arm64=True)
    assert info.has_arm64 is True
    assert info.has_code_signature is True
    assert info.has_superblob is True

    unsigned_info = verify_macho_binary(
        unsigned_bin, require_code_signature=False, require_arm64=True
    )
    assert unsigned_info.has_arm64 is True
    assert unsigned_info.has_code_signature is False

    with pytest.raises(ValueError, match="LC_CODE_SIGNATURE"):
        verify_macho_binary(unsigned_bin, require_code_signature=True)


def test_ipa_and_tipa_bundling_mobileprovision_and_verification(tmp_path: Path) -> None:
    app_dir = _create_test_app_bundle(tmp_path, signed=True)
    fake_prov_b64 = base64.b64encode(b"FAKE-MOBILEPROVISION-CMS-BLOB").decode("ascii")

    ipa_path = package_and_sign_app(
        app_dir,
        output_path=tmp_path / "out" / "TestApp.ipa",
        package_format="ipa",
        signer="none",
        mobileprovision_base64=fake_prov_b64,
        work_dir=tmp_path / "work",
        verify_signature=True,
    )
    res = verify_ipa_archive(ipa_path, require_code_signature=True, require_arm64=True)
    assert res.app_bundle_name == "TestApp.app"
    assert res.bundle_id == "com.example.testapp"
    assert res.executable_name == "TestApp"
    assert res.macho.has_arm64 is True
    assert res.macho.has_code_signature is True
    assert res.macho.has_superblob is True
    assert res.has_embedded_mobileprovision is True

    tipa_path = bundle_app_to_ipa(app_dir, tmp_path / "out" / "TestApp.tipa")
    tipa_res = verify_ipa_archive(tipa_path, require_code_signature=True, require_arm64=True)
    assert tipa_res.app_bundle_name == "TestApp.app"

    # Negative control: unsigned app bundled into .ipa must fail signature verification.
    unsigned_app = _create_test_app_bundle(tmp_path / "unsigned", signed=False)
    unsigned_ipa = bundle_app_to_ipa(unsigned_app, tmp_path / "out" / "Unsigned.ipa")
    with pytest.raises(ValueError, match="LC_CODE_SIGNATURE"):
        verify_ipa_archive(unsigned_ipa, require_code_signature=True)


def test_deb_bundling_produces_valid_ar_archive(tmp_path: Path) -> None:
    app_dir = _create_test_app_bundle(tmp_path, signed=True)
    deb_path = bundle_app_to_deb(app_dir, tmp_path / "TestApp.deb")
    raw = deb_path.read_bytes()
    assert raw.startswith(b"!<arch>\n")
    assert b"debian-binary" in raw
    assert b"control.tar.gz" in raw
    assert b"data.tar.gz" in raw


def test_rcodesign_pinned_sha256_constant_and_verification(tmp_path: Path) -> None:
    assert (
        RCODESIGN_SHA256["aarch64"]
        == "4af92c87ddf52f5f2d1258a3b4e56c7dcb8f1b2468df744976c5f139e031961f"
    )
    sample = tmp_path / "rcodesign-sample.tar.gz"
    sample.write_bytes(b"deterministic-content")
    digest = hashlib.sha256(b"deterministic-content").hexdigest()
    assert verify_sha256_file(sample, digest) == digest
    with pytest.raises(RuntimeError, match="SHA-256 verification failed"):
        verify_sha256_file(sample, "0" * 64)


def test_live_rcodesign_adhoc_signing_when_available(tmp_path: Path) -> None:
    if not shutil.which("rcodesign"):
        pytest.skip("rcodesign binary not installed on PATH in this environment")

    app_dir = _create_test_app_bundle(tmp_path, signed=False)
    # Confirm unsigned before signing.
    with pytest.raises(ValueError, match="LC_CODE_SIGNATURE"):
        verify_macho_binary(app_dir / "TestApp", require_code_signature=True)

    ipa_path = package_and_sign_app(
        app_dir,
        output_path=tmp_path / "TestApp-signed.ipa",
        package_format="ipa",
        signer="rcodesign",
        work_dir=tmp_path / "work",
    )
    res = verify_ipa_archive(ipa_path, require_code_signature=True, require_arm64=True)
    assert res.macho.has_code_signature is True
    assert res.macho.has_superblob is True
    with zipfile.ZipFile(ipa_path, "r") as zf:
        assert "Payload/TestApp.app/_CodeSignature/CodeResources" in zf.namelist()
