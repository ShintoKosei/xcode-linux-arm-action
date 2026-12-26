# SPDX-License-Identifier: GPL-3.0-only
"""Tests for Linux .ipa/.tipa/.deb bundling, Mach-O LC_CODE_SIGNATURE verification, and rcodesign."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import plistlib
import shutil
import struct
import sys
import tarfile
import types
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
    package_deb,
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


def _parse_ar_members(raw: bytes) -> dict[str, bytes]:
    assert raw.startswith(b"!<arch>\n")
    pos = 8
    members: dict[str, bytes] = {}
    while pos + 60 <= len(raw):
        header = raw[pos : pos + 60]
        name = header[0:16].decode("ascii").strip().rstrip("/")
        size = int(header[48:58].decode("ascii").strip())
        pos += 60
        members[name] = raw[pos : pos + size]
        pos += size + (size % 2)
    return members


def test_deb_bundling_produces_valid_ar_archive(tmp_path: Path) -> None:
    app_dir = _create_test_app_bundle(tmp_path, signed=True)
    deb_path = bundle_app_to_deb(app_dir, tmp_path / "TestApp.deb")
    raw = deb_path.read_bytes()
    assert raw.startswith(b"!<arch>\n")
    assert b"debian-binary" in raw
    assert b"control.tar.gz" in raw
    assert b"data.tar.gz" in raw


@pytest.mark.parametrize(
    "scheme,expected_arch,expected_data_prefix",
    [
        ("rootless", "Architecture: iphoneos-arm64", "./var/jb/Applications/TestApp.app/Info.plist"),
        ("roothide", "Architecture: iphoneos-arm64e", "./Applications/TestApp.app/Info.plist"),
        ("standard", "Architecture: iphoneos-arm", "./Applications/TestApp.app/Info.plist"),
    ],
)
def test_deb_schemes_rootless_roothide_and_standard(
    tmp_path: Path,
    scheme: str,
    expected_arch: str,
    expected_data_prefix: str,
) -> None:
    app_dir = _create_test_app_bundle(tmp_path, signed=True)
    deb_path = package_deb(app_dir, tmp_path / f"TestApp-{scheme}.deb", deb_scheme=scheme)
    members = _parse_ar_members(deb_path.read_bytes())
    assert members["debian-binary"] == b"2.0\n"

    with tarfile.open(fileobj=io.BytesIO(members["control.tar.gz"]), mode="r:gz") as ctf:
        ctrl = ctf.extractfile("./control").read().decode("utf-8")
        assert expected_arch in ctrl
        if scheme == "roothide":
            assert "scheme::roothide" in ctrl

    with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"]), mode="r:gz") as dtf:
        names = dtf.getnames()
        assert expected_data_prefix in names

    with pytest.raises(ValueError, match="Unsupported deb-scheme"):
        package_deb(app_dir, tmp_path / "bad.deb", deb_scheme="unsupported")


def test_package_and_sign_app_wires_audit_ipa_and_upload_testflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_dir = _create_test_app_bundle(tmp_path, signed=True)
    recorded: dict[str, object] = {}

    fake_mod = types.ModuleType("src.ipa_audit_and_upload")

    def fake_audit(ipa_path, *, mobileprovision_path=None, require_privacy_manifest=True, summary_path=None):
        recorded["audit_ipa"] = str(ipa_path)
        recorded["require_privacy_manifest"] = require_privacy_manifest
        return {"passed": True, "errors": [], "warnings": [], "metadata": {}}

    def fake_upload(ipa_path, *, key_id, issuer_id, private_key_input, work_dir=None, app_id="", platform_name="IOS"):
        recorded["upload_ipa"] = str(ipa_path)
        recorded["key_id"] = key_id
        recorded["issuer_id"] = issuer_id
        return {"uploaded": True, "build_upload_id": "up-1", "file_id": "f-1"}

    fake_mod.audit_ipa_bundle = fake_audit
    fake_mod.upload_ipa_to_testflight = fake_upload
    monkeypatch.setitem(sys.modules, "src.ipa_audit_and_upload", fake_mod)

    out_ipa = package_and_sign_app(
        app_dir,
        output_path=tmp_path / "Audited.ipa",
        package_format="ipa",
        signer="none",
        audit_ipa=True,
        upload_testflight=True,
        asc_key_id="KEY123",
        asc_issuer_id="ISSUER456",
        asc_private_key="-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----",
        work_dir=tmp_path / "work",
        verify_signature=True,
    )
    assert recorded["audit_ipa"] == str(out_ipa)
    assert recorded["upload_ipa"] == str(out_ipa)
    assert recorded["key_id"] == "KEY123"
    assert recorded["issuer_id"] == "ISSUER456"

    # Audit failure must fail loudly before TestFlight upload.
    fake_mod.audit_ipa_bundle = lambda *_a, **_kw: {
        "passed": False,
        "errors": ["Missing PrivacyInfo.xcprivacy"],
        "warnings": [],
        "metadata": {},
    }
    with pytest.raises(RuntimeError, match="Missing PrivacyInfo.xcprivacy"):
        package_and_sign_app(
            app_dir,
            output_path=tmp_path / "FailAudit.ipa",
            package_format="ipa",
            signer="none",
            audit_ipa=True,
            work_dir=tmp_path / "work",
            verify_signature=True,
        )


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
