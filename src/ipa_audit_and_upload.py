# SPDX-License-Identifier: GPL-3.0-only
"""Pre-submission .ipa audit, Darwin crash symbolication, and Linux TestFlight upload."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from src.package_ipa import (
    CPU_TYPE_ARM64,
    CSMAGIC_EMBEDDED_SIGNATURE,
    FAT_MAGIC,
    FAT_MAGIC_64,
    LC_CODE_SIGNATURE,
    MH_CIGAM_64,
    MH_MAGIC_64,
    parse_macho_bytes,
)
from src.preflight import register_scrub_path

CSSLOT_ENTITLEMENTS = 5
CSMAGIC_EMBEDDED_ENTITLEMENTS = 0xFADE7171
LC_SEGMENT_64 = 0x19

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_APP_ICON_DIMENSION = 120

REQUIRED_INFO_PLIST_KEYS = (
    "CFBundleIdentifier",
    "CFBundleShortVersionString",
    "CFBundleVersion",
    "CFBundleExecutable",
    "MinimumOSVersion",
)

REQUIRED_PRIVACY_MANIFEST_KEYS = (
    ("NSPrivacyTracking", bool),
    ("NSPrivacyAccessedAPITypes", list),
    ("NSPrivacyCollectedDataTypes", list),
)

ASC_API_BASE = "https://api.appstoreconnect.apple.com/v1"

_CLASSIC_FRAME_BASE_RE = re.compile(
    r"^\s*(\d+)\s+(.+?)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s*\+\s*(\d+)\s*$"
)
_CLASSIC_FRAME_SYM_RE = re.compile(
    r"^\s*(\d+)\s+(.+?)\s+(0x[0-9a-fA-F]+)\s+(.+?)\s*\+\s*(\d+)\s*$"
)
_CLASSIC_FRAME_ADDR_RE = re.compile(
    r"^\s*(\d+)\s+(.+?)\s+(0x[0-9a-fA-F]+)\s*$"
)
_BINARY_IMAGE_RE = re.compile(
    r"^\s*(0x[0-9a-fA-F]+)\s*-\s*(0x[0-9a-fA-F]+)\s+\+?(\S+)\s+"
)


@dataclass
class CrashFrame:
    """Normalized backtrace frame parsed from a Darwin crash report or .ips log."""

    index: int
    image: str
    address: int
    load_base: int | None = None
    offset: int | None = None
    raw_symbol: str = ""
    symbol: str = ""
    source: str = ""


def parse_png_dimensions(data: bytes) -> tuple[int, int]:
    """Read (width, height) from a PNG IHDR chunk header."""
    if len(data) < 24 or data[:8] != PNG_SIGNATURE:
        raise ValueError("Invalid PNG signature")
    chunk_len = struct.unpack_from(">I", data, 8)[0]
    chunk_type = data[12:16]
    if chunk_type != b"IHDR" or chunk_len < 13:
        raise ValueError("Missing or malformed PNG IHDR chunk")
    width, height = struct.unpack_from(">II", data, 16)
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid PNG dimensions: {width}x{height}")
    return width, height


def parse_mobileprovision_bytes(raw: bytes) -> dict[str, Any]:
    """Extract and parse the XML plist embedded inside a CMS .mobileprovision blob."""
    start = raw.find(b"<?xml")
    if start == -1:
        start = raw.find(b"<plist")
    end = raw.find(b"</plist>", start if start != -1 else 0)
    if start == -1 or end == -1:
        raise ValueError("Unable to locate embedded XML plist inside .mobileprovision")
    plist_bytes = raw[start : end + len(b"</plist>")]
    parsed = plistlib.loads(plist_bytes)
    if not isinstance(parsed, dict):
        raise ValueError(".mobileprovision plist root is not a dictionary")
    return parsed


def _extract_entitlements_from_slice(data: bytes, offset: int, size: int) -> dict[str, Any]:
    if size < 32 or offset + size > len(data):
        return {}
    raw_magic = struct.unpack_from("<I", data, offset)[0]
    if raw_magic == MH_MAGIC_64:
        endian = "<"
    elif raw_magic == MH_CIGAM_64:
        endian = ">"
    else:
        return {}

    _, _cputype, _sub, _ftype, ncmds, sizeofcmds, _flags, _res = struct.unpack_from(
        f"{endian}IiiIIIII", data, offset
    )
    pos = offset + 32
    end_cmds = min(offset + size, pos + sizeofcmds)

    sig_off = 0
    sig_size = 0
    for _ in range(ncmds):
        if pos + 8 > end_cmds:
            break
        cmd, cmdsize = struct.unpack_from(f"{endian}II", data, pos)
        if cmdsize < 8 or pos + cmdsize > end_cmds:
            break
        if cmd == LC_CODE_SIGNATURE and cmdsize >= 16:
            sig_off, sig_size = struct.unpack_from(f"{endian}II", data, pos + 8)
            break
        pos += cmdsize

    if sig_size < 12 or offset + sig_off + sig_size > len(data):
        return {}

    sb_start = offset + sig_off
    sb_magic, sb_len, sb_count = struct.unpack_from(">III", data, sb_start)
    if sb_magic != CSMAGIC_EMBEDDED_SIGNATURE or sb_len > sig_size:
        return {}

    for idx in range(sb_count):
        entry_off = sb_start + 12 + idx * 8
        if entry_off + 8 > sb_start + sb_len:
            break
        slot_type, blob_rel_off = struct.unpack_from(">II", data, entry_off)
        blob_abs = sb_start + blob_rel_off
        if blob_abs + 8 > sb_start + sb_len:
            continue
        blob_magic, blob_len = struct.unpack_from(">II", data, blob_abs)
        if blob_len < 8 or blob_abs + blob_len > sb_start + sb_len:
            continue
        if slot_type == CSSLOT_ENTITLEMENTS or blob_magic == CSMAGIC_EMBEDDED_ENTITLEMENTS:
            xml_payload = data[blob_abs + 8 : blob_abs + blob_len].strip(b"\x00")
            if xml_payload:
                parsed = plistlib.loads(xml_payload)
                if isinstance(parsed, dict):
                    return parsed
    return {}


def extract_macho_entitlements(macho_bytes: bytes) -> dict[str, Any]:
    """Extract embedded XML entitlements plist from a thin or universal 64-bit Mach-O."""
    if len(macho_bytes) < 32:
        return {}
    be_magic = struct.unpack_from(">I", macho_bytes, 0)[0]
    if be_magic in (FAT_MAGIC, FAT_MAGIC_64):
        is_fat64 = be_magic == FAT_MAGIC_64
        nfat = struct.unpack_from(">I", macho_bytes, 4)[0]
        entry_size = 32 if is_fat64 else 20
        candidates: list[tuple[int, int, int]] = []
        for idx in range(nfat):
            ep = 8 + idx * entry_size
            if ep + entry_size > len(macho_bytes):
                break
            if is_fat64:
                cputype, _sub, s_off, s_size, _align, _res = struct.unpack_from(
                    ">iiQQII", macho_bytes, ep
                )
            else:
                cputype, _sub, s_off, s_size, _align = struct.unpack_from(
                    ">iiIII", macho_bytes, ep
                )
            candidates.append((cputype, s_off, s_size))
        # Prefer arm64 slice first.
        candidates.sort(key=lambda item: 0 if item[0] == CPU_TYPE_ARM64 else 1)
        for _cpu, s_off, s_size in candidates:
            ent = _extract_entitlements_from_slice(macho_bytes, s_off, s_size)
            if ent:
                return ent
        return {}

    return _extract_entitlements_from_slice(macho_bytes, 0, len(macho_bytes))


def _entitlement_value_matches(app_val: Any, prov_val: Any) -> bool:
    if prov_val == "*":
        return True
    if isinstance(prov_val, bool):
        if isinstance(app_val, bool):
            return app_val == prov_val
        if prov_val is True and isinstance(app_val, list):
            return True
        return False
    if isinstance(app_val, str) and isinstance(prov_val, str):
        return fnmatch.fnmatchcase(app_val, prov_val)
    if isinstance(app_val, list) and isinstance(prov_val, list):
        for item in app_val:
            item_str = str(item)
            if not any(fnmatch.fnmatchcase(item_str, str(pat)) for pat in prov_val):
                return False
        return True
    return app_val == prov_val


def _collect_icon_candidates(info_plist: dict[str, Any], app_prefix: str, names: Sequence[str]) -> list[str]:
    referenced_stems: set[str] = set()

    def _add_icon_name(raw_name: Any) -> None:
        if isinstance(raw_name, str) and raw_name.strip():
            referenced_stems.add(raw_name.strip().lower())

    _add_icon_name(info_plist.get("CFBundleIconFile"))
    _add_icon_name(info_plist.get("CFBundleIconName"))
    for item in info_plist.get("CFBundleIconFiles") or []:
        _add_icon_name(item)

    for icons_key in ("CFBundleIcons", "CFBundleIcons~ipad"):
        icons_dict = info_plist.get(icons_key)
        if isinstance(icons_dict, dict):
            primary = icons_dict.get("CFBundlePrimaryIcon")
            if isinstance(primary, dict):
                _add_icon_name(primary.get("CFBundleIconName"))
                for item in primary.get("CFBundleIconFiles") or []:
                    _add_icon_name(item)

    matched: list[str] = []
    for member in names:
        if not member.startswith(app_prefix):
            continue
        rel = member[len(app_prefix) :]
        if "/" in rel or not rel.lower().endswith(".png"):
            continue
        rel_lower = rel.lower()
        stem_lower = rel_lower[:-4]
        is_named_icon = "icon" in rel_lower
        matches_plist = any(
            rel_lower == ref or stem_lower == ref or stem_lower.startswith(ref)
            for ref in referenced_stems
        )
        if is_named_icon or matches_plist:
            matched.append(member)
    return sorted(set(matched))


def _append_markdown_summary(markdown: str, summary_path: str | Path | None = None) -> None:
    target_raw = str(summary_path) if summary_path is not None else os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not target_raw.strip():
        return
    target = Path(target_raw)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(markdown.rstrip() + "\n\n")


def _format_audit_summary(result: dict[str, Any]) -> str:
    meta = result["metadata"]
    status = "PASSED" if result["passed"] else "FAILED"
    lines = [
        f"### IPA Pre-Submission Audit ({status})",
        "",
        f"- **Archive:** `{Path(meta.get('ipa_path', '')).name}`",
        f"- **Bundle ID:** `{meta.get('bundle_id') or 'N/A'}`",
        f"- **Version:** `{meta.get('version') or 'N/A'}` (`{meta.get('build_version') or 'N/A'}`)",
        f"- **MinimumOSVersion:** `{meta.get('minimum_os_version') or 'N/A'}`",
        f"- **PrivacyInfo.xcprivacy:** `{'present' if meta.get('has_privacy_manifest') else 'missing'}`",
        f"- **Errors:** {len(result['errors'])} | **Warnings:** {len(result['warnings'])}",
    ]
    if result["errors"]:
        lines.append("")
        lines.append("#### Errors")
        for err in result["errors"]:
            lines.append(f"- {err}")
    if result["warnings"]:
        lines.append("")
        lines.append("#### Warnings")
        for warn in result["warnings"]:
            lines.append(f"- {warn}")
    return "\n".join(lines)


def audit_ipa_bundle(
    ipa_path: str | Path,
    *,
    mobileprovision_path: str | Path | None = None,
    require_privacy_manifest: bool = True,
    summary_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run App Store pre-submission checks on a packaged .ipa/.tipa archive."""
    archive = Path(ipa_path).resolve()
    errors: list[str] = []
    warnings: list[str] = []
    metadata: dict[str, Any] = {
        "ipa_path": str(archive),
        "app_bundle_name": "",
        "bundle_id": "",
        "version": "",
        "build_version": "",
        "minimum_os_version": "",
        "executable": "",
        "has_privacy_manifest": False,
        "icons": [],
        "plugins": [],
        "has_mobileprovision": False,
        "embedded_entitlements": {},
        "profile_entitlements": {},
    }

    if not archive.is_file():
        errors.append(f"IPA archive not found: {archive}")
        result = {"passed": False, "errors": errors, "warnings": warnings, "metadata": metadata}
        _append_markdown_summary(_format_audit_summary(result), summary_path=summary_path)
        return result

    try:
        zf_ctx = zipfile.ZipFile(archive, "r")
    except zipfile.BadZipFile as exc:
        errors.append(f"Invalid ZIP/.ipa archive '{archive.name}': {exc}")
        result = {"passed": False, "errors": errors, "warnings": warnings, "metadata": metadata}
        _append_markdown_summary(_format_audit_summary(result), summary_path=summary_path)
        return result

    with zf_ctx as zf:
        names = zf.namelist()
        plist_candidates = [
            name
            for name in names
            if name.startswith("Payload/")
            and name.endswith(".app/Info.plist")
            and name.count("/") == 2
        ]
        if not plist_candidates:
            errors.append(f"Archive '{archive.name}' does not contain Payload/<App>.app/Info.plist")
            result = {"passed": False, "errors": errors, "warnings": warnings, "metadata": metadata}
            _append_markdown_summary(_format_audit_summary(result), summary_path=summary_path)
            return result

        plist_member = sorted(plist_candidates)[0]
        app_prefix = plist_member[: -len("Info.plist")]
        metadata["app_bundle_name"] = app_prefix.split("/")[1]

        # 1. Info.plist validation
        try:
            info_plist = plistlib.loads(zf.read(plist_member))
        except Exception as exc:
            errors.append(f"Failed to parse {plist_member}: {exc}")
            info_plist = {}

        if not isinstance(info_plist, dict):
            errors.append(f"{plist_member} root must be a dictionary")
            info_plist = {}

        for key in REQUIRED_INFO_PLIST_KEYS:
            val = info_plist.get(key)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"Info.plist is missing required key '{key}'")

        parent_bundle_id = str(info_plist.get("CFBundleIdentifier") or "").strip()
        executable_name = str(info_plist.get("CFBundleExecutable") or "").strip()
        metadata["bundle_id"] = parent_bundle_id
        metadata["version"] = str(info_plist.get("CFBundleShortVersionString") or "").strip()
        metadata["build_version"] = str(info_plist.get("CFBundleVersion") or "").strip()
        metadata["minimum_os_version"] = str(info_plist.get("MinimumOSVersion") or "").strip()
        metadata["executable"] = executable_name

        # 2. Mach-O executable & embedded entitlements
        embedded_entitlements: dict[str, Any] = {}
        if executable_name:
            exec_member = f"{app_prefix}{executable_name}"
            if exec_member not in names:
                errors.append(f"CFBundleExecutable '{exec_member}' is missing from archive")
            else:
                exec_bytes = zf.read(exec_member)
                try:
                    macho_info = parse_macho_bytes(exec_bytes)
                    if not macho_info.has_arm64:
                        errors.append(f"Executable '{exec_member}' is missing an arm64 Mach-O slice")
                    embedded_entitlements = extract_macho_entitlements(exec_bytes)
                except ValueError as exc:
                    errors.append(f"Invalid Mach-O executable '{exec_member}': {exc}")
        metadata["embedded_entitlements"] = embedded_entitlements

        # 3. PrivacyInfo.xcprivacy validation
        privacy_member = f"{app_prefix}PrivacyInfo.xcprivacy"
        if privacy_member not in names:
            msg = f"Missing mandatory PrivacyInfo.xcprivacy manifest at '{privacy_member}'"
            if require_privacy_manifest:
                errors.append(msg)
            else:
                warnings.append(msg)
        else:
            metadata["has_privacy_manifest"] = True
            try:
                privacy_plist = plistlib.loads(zf.read(privacy_member))
                if not isinstance(privacy_plist, dict):
                    errors.append("PrivacyInfo.xcprivacy root must be a plist dictionary")
                else:
                    for key, expected_type in REQUIRED_PRIVACY_MANIFEST_KEYS:
                        if key not in privacy_plist:
                            errors.append(f"PrivacyInfo.xcprivacy is missing required key '{key}'")
                        elif not isinstance(privacy_plist[key], expected_type):
                            errors.append(
                                f"PrivacyInfo.xcprivacy key '{key}' must be {expected_type.__name__}"
                            )
                    api_types = privacy_plist.get("NSPrivacyAccessedAPITypes")
                    if isinstance(api_types, list):
                        for idx, entry in enumerate(api_types):
                            if not isinstance(entry, dict):
                                errors.append(
                                    f"PrivacyInfo.xcprivacy NSPrivacyAccessedAPITypes[{idx}] must be a dict"
                                )
                                continue
                            if not entry.get("NSPrivacyAccessedAPIType"):
                                errors.append(
                                    f"PrivacyInfo.xcprivacy NSPrivacyAccessedAPITypes[{idx}] missing NSPrivacyAccessedAPIType"
                                )
                            reasons = entry.get("NSPrivacyAccessedAPITypeReasons")
                            if not isinstance(reasons, list) or not reasons:
                                errors.append(
                                    f"PrivacyInfo.xcprivacy NSPrivacyAccessedAPITypes[{idx}] requires non-empty NSPrivacyAccessedAPITypeReasons"
                                )
            except Exception as exc:
                errors.append(f"Failed to parse PrivacyInfo.xcprivacy: {exc}")

        # 4. App Icon PNG IHDR dimension validation
        icon_members = _collect_icon_candidates(info_plist, app_prefix, names)
        has_valid_icon = False
        largest_dim = (0, 0)
        for icon_member in icon_members:
            raw_icon = zf.read(icon_member)
            try:
                w, h = parse_png_dimensions(raw_icon)
                valid = w >= MIN_APP_ICON_DIMENSION and h >= MIN_APP_ICON_DIMENSION
                if valid:
                    has_valid_icon = True
                if (w * h) > (largest_dim[0] * largest_dim[1]):
                    largest_dim = (w, h)
                metadata["icons"].append(
                    {"name": icon_member, "width": w, "height": h, "valid": valid}
                )
            except ValueError as exc:
                metadata["icons"].append({"name": icon_member, "error": str(exc), "valid": False})

        if icon_members:
            if not has_valid_icon:
                errors.append(
                    f"App icon PNG dimensions too small or invalid (largest found: "
                    f"{largest_dim[0]}x{largest_dim[1]}; minimum required: "
                    f"{MIN_APP_ICON_DIMENSION}x{MIN_APP_ICON_DIMENSION})"
                )
        else:
            has_assets_car = f"{app_prefix}Assets.car" in names
            has_icon_ref = bool(
                info_plist.get("CFBundleIcons")
                or info_plist.get("CFBundleIconName")
                or info_plist.get("CFBundleIconFiles")
            )
            if has_assets_car and has_icon_ref:
                warnings.append(
                    "No standalone AppIcon PNG found in bundle root; relying on compiled Assets.car"
                )
            else:
                errors.append(
                    f"Missing valid AppIcon PNG (>= {MIN_APP_ICON_DIMENSION}x{MIN_APP_ICON_DIMENSION}) "
                    "in app bundle"
                )

        # 5. PlugIns/*.appex/Info.plist bundle identifier prefix validation
        plugins_prefix = f"{app_prefix}PlugIns/"
        plugin_plists = sorted(
            name
            for name in names
            if name.startswith(plugins_prefix)
            and name.endswith(".appex/Info.plist")
            and name[len(plugins_prefix) :].count("/") == 1
        )
        for plugin_plist_member in plugin_plists:
            plugin_name = plugin_plist_member[len(plugins_prefix) :].split("/")[0]
            try:
                ext_plist = plistlib.loads(zf.read(plugin_plist_member))
                ext_bid = str(ext_plist.get("CFBundleIdentifier") or "").strip() if isinstance(ext_plist, dict) else ""
            except Exception as exc:
                errors.append(f"Failed to parse plugin plist '{plugin_plist_member}': {exc}")
                ext_bid = ""
            metadata["plugins"].append({"name": plugin_name, "bundle_id": ext_bid})
            if not ext_bid:
                errors.append(f"PlugIn '{plugin_name}' is missing CFBundleIdentifier")
            elif parent_bundle_id and (
                not ext_bid.startswith(f"{parent_bundle_id}.")
                or len(ext_bid) <= len(parent_bundle_id) + 1
            ):
                errors.append(
                    f"PlugIn '{plugin_name}' CFBundleIdentifier '{ext_bid}' must start with "
                    f"'{parent_bundle_id}.'"
                )

        # 6. Provisioning profile (.mobileprovision) vs Mach-O embedded entitlements validation
        prov_bytes: bytes | None = None
        if mobileprovision_path is not None and str(mobileprovision_path).strip():
            prov_file = Path(mobileprovision_path).resolve()
            if not prov_file.is_file():
                errors.append(f"mobileprovision_path not found: {prov_file}")
            else:
                prov_bytes = prov_file.read_bytes()
        elif f"{app_prefix}embedded.mobileprovision" in names:
            prov_bytes = zf.read(f"{app_prefix}embedded.mobileprovision")

        if prov_bytes is not None:
            metadata["has_mobileprovision"] = True
            try:
                prov_plist = parse_mobileprovision_bytes(prov_bytes)
                prov_entitlements = prov_plist.get("Entitlements")
                if not isinstance(prov_entitlements, dict):
                    errors.append(".mobileprovision is missing Entitlements dictionary")
                    prov_entitlements = {}
                metadata["profile_entitlements"] = prov_entitlements

                # Validate profile application-identifier against Info.plist CFBundleIdentifier.
                prof_app_id = prov_entitlements.get("application-identifier")
                if isinstance(prof_app_id, str) and "." in prof_app_id and parent_bundle_id:
                    _, bid_pattern = prof_app_id.split(".", 1)
                    if not fnmatch.fnmatchcase(parent_bundle_id, bid_pattern):
                        errors.append(
                            f"Info.plist CFBundleIdentifier '{parent_bundle_id}' does not match "
                            f"provisioning profile application-identifier '{prof_app_id}'"
                        )

                # Validate every embedded Mach-O entitlement against profile Entitlements.
                for key, app_val in embedded_entitlements.items():
                    if key not in prov_entitlements:
                        errors.append(
                            f"Mach-O embedded entitlement '{key}' is not present in "
                            ".mobileprovision Entitlements"
                        )
                    elif not _entitlement_value_matches(app_val, prov_entitlements[key]):
                        errors.append(
                            f"Mach-O embedded entitlement '{key}' value {app_val!r} does not "
                            f"match .mobileprovision value {prov_entitlements[key]!r}"
                        )
            except Exception as exc:
                errors.append(f"Failed to parse .mobileprovision CMS plist: {exc}")

    result = {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "metadata": metadata,
    }
    summary_md = _format_audit_summary(result)
    print(summary_md, flush=True)
    _append_markdown_summary(summary_md, summary_path=summary_path)
    return result


def find_llvm_symbolizer(
    *,
    preferred_versions: Sequence[str] = ("21", "20", "19", "18"),
) -> str | None:
    """Locate llvm-symbolizer preferring newest LLVM versions (21 -> 20 -> 19 -> 18 -> unversioned)."""
    for ver in preferred_versions:
        if os.name == "posix":
            llvm_dir_bin = Path(f"/usr/lib/llvm-{ver}/bin/llvm-symbolizer")
            if llvm_dir_bin.is_file() and os.access(llvm_dir_bin, os.X_OK):
                return str(llvm_dir_bin)
        found = shutil.which(f"llvm-symbolizer-{ver}")
        if found:
            return found

    unversioned = shutil.which("llvm-symbolizer")
    if unversioned:
        return unversioned
    return None


def _parse_ips_json_frames(crash_text: str) -> list[CrashFrame]:
    """Parse modern Apple .ips JSON crash reports (single JSON or header + body JSON)."""
    stripped = crash_text.strip()
    if not stripped.startswith("{"):
        return []

    payload: dict[str, Any] | None = None
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict) and "threads" in obj:
            payload = obj
    except ValueError:
        # Standard Apple .ips files contain a 1-line JSON header followed by the JSON body.
        lines = stripped.splitlines()
        if len(lines) >= 2:
            try:
                body = json.loads("\n".join(lines[1:]))
                if isinstance(body, dict) and "threads" in body:
                    payload = body
            except ValueError:
                return []

    if not payload:
        return []

    threads = payload.get("threads")
    if not isinstance(threads, list) or not threads:
        return []
    used_images = payload.get("usedImages") if isinstance(payload.get("usedImages"), list) else []

    target_thread: dict[str, Any] | None = None
    for thread in threads:
        if isinstance(thread, dict) and thread.get("triggered"):
            target_thread = thread
            break
    if target_thread is None:
        faulting = payload.get("faultingThread")
        if isinstance(faulting, int) and 0 <= faulting < len(threads):
            target_thread = threads[faulting]
    if target_thread is None:
        target_thread = threads[0] if isinstance(threads[0], dict) else None
    if not target_thread or not isinstance(target_thread.get("frames"), list):
        return []

    frames: list[CrashFrame] = []
    for idx, frame in enumerate(target_thread["frames"]):
        if not isinstance(frame, dict):
            continue
        img_idx = frame.get("imageIndex")
        img_info = (
            used_images[img_idx]
            if isinstance(img_idx, int) and 0 <= img_idx < len(used_images) and isinstance(used_images[img_idx], dict)
            else {}
        )
        image = str(img_info.get("name") or frame.get("imageName") or "unknown")
        base_val = img_info.get("base")
        offset_val = frame.get("imageOffset")
        load_base = int(base_val) if isinstance(base_val, int) else None
        offset = int(offset_val) if isinstance(offset_val, int) else None
        if load_base is not None and offset is not None:
            addr = load_base + offset
        elif isinstance(frame.get("address"), int):
            addr = int(frame["address"])
        else:
            addr = offset or 0
        raw_sym = str(frame.get("symbol") or "")
        frames.append(
            CrashFrame(
                index=idx,
                image=image,
                address=addr,
                load_base=load_base,
                offset=offset,
                raw_symbol=raw_sym,
                symbol=raw_sym,
            )
        )
    return frames


def parse_crash_frames(crash_text: str) -> list[CrashFrame]:
    """Parse backtrace frames from either Apple JSON .ips or classic Darwin text crash logs."""
    ips_frames = _parse_ips_json_frames(crash_text)
    if ips_frames:
        return ips_frames

    image_bases: dict[str, int] = {}
    in_binary_images = False
    for line in crash_text.splitlines():
        if line.strip().startswith("Binary Images:"):
            in_binary_images = True
            continue
        if in_binary_images:
            m_img = _BINARY_IMAGE_RE.match(line)
            if m_img:
                image_bases[m_img.group(3)] = int(m_img.group(1), 16)

    frames: list[CrashFrame] = []
    for line in crash_text.splitlines():
        m_base = _CLASSIC_FRAME_BASE_RE.match(line)
        if m_base:
            idx = int(m_base.group(1))
            image = m_base.group(2).strip()
            addr = int(m_base.group(3), 16)
            base = int(m_base.group(4), 16)
            offset = int(m_base.group(5))
            frames.append(
                CrashFrame(index=idx, image=image, address=addr, load_base=base, offset=offset)
            )
            continue

        m_sym = _CLASSIC_FRAME_SYM_RE.match(line)
        if m_sym:
            idx = int(m_sym.group(1))
            image = m_sym.group(2).strip()
            addr = int(m_sym.group(3), 16)
            raw_sym = m_sym.group(4).strip()
            base = image_bases.get(image)
            offset = (addr - base) if (base is not None and addr >= base) else int(m_sym.group(5))
            frames.append(
                CrashFrame(
                    index=idx,
                    image=image,
                    address=addr,
                    load_base=base,
                    offset=offset,
                    raw_symbol=raw_sym,
                    symbol=raw_sym,
                )
            )
            continue

        m_addr = _CLASSIC_FRAME_ADDR_RE.match(line)
        if m_addr:
            idx = int(m_addr.group(1))
            image = m_addr.group(2).strip()
            addr = int(m_addr.group(3), 16)
            base = image_bases.get(image)
            offset = (addr - base) if (base is not None and addr >= base) else None
            frames.append(
                CrashFrame(index=idx, image=image, address=addr, load_base=base, offset=offset)
            )

    return frames


def _read_macho_text_vmaddr(binary_file: Path) -> int:
    """Return __TEXT vmaddr for an ARM64 Mach-O (0x100000000 for executables, 0 for dylibs/mocks)."""
    try:
        data = binary_file.read_bytes()
    except OSError:
        return 0
    if len(data) < 32:
        return 0

    slice_off = 0
    slice_len = len(data)
    be_magic = struct.unpack_from(">I", data, 0)[0]
    if be_magic in (FAT_MAGIC, FAT_MAGIC_64):
        is_fat64 = be_magic == FAT_MAGIC_64
        nfat = struct.unpack_from(">I", data, 4)[0]
        entry_size = 32 if is_fat64 else 20
        for idx in range(nfat):
            ep = 8 + idx * entry_size
            if ep + entry_size > len(data):
                break
            if is_fat64:
                cputype, _sub, s_off, s_size, _align, _res = struct.unpack_from(">iiQQII", data, ep)
            else:
                cputype, _sub, s_off, s_size, _align = struct.unpack_from(">iiIII", data, ep)
            if cputype == CPU_TYPE_ARM64 or idx == 0:
                slice_off, slice_len = s_off, s_size
                if cputype == CPU_TYPE_ARM64:
                    break

    if slice_off + 32 > len(data):
        return 0
    raw_magic = struct.unpack_from("<I", data, slice_off)[0]
    if raw_magic == MH_MAGIC_64:
        endian = "<"
    elif raw_magic == MH_CIGAM_64:
        endian = ">"
    else:
        return 0

    _, _cpu, _sub, _ftype, ncmds, sizeofcmds, _flags, _res = struct.unpack_from(
        f"{endian}IiiIIIII", data, slice_off
    )
    pos = slice_off + 32
    end_cmds = min(slice_off + slice_len, pos + sizeofcmds)
    for _ in range(ncmds):
        if pos + 8 > end_cmds:
            break
        cmd, cmdsize = struct.unpack_from(f"{endian}II", data, pos)
        if cmdsize < 8 or pos + cmdsize > end_cmds:
            break
        if cmd == LC_SEGMENT_64 and cmdsize >= 72:
            segname = data[pos + 8 : pos + 24].split(b"\x00", 1)[0]
            if segname == b"__TEXT":
                vmaddr = struct.unpack_from(f"{endian}Q", data, pos + 24)[0]
                return int(vmaddr)
        pos += cmdsize
    return 0


def _resolve_dwarf_files(
    dsym_path: str | Path | None,
    binary_path: str | Path | None,
    tmp_dir: Path,
) -> dict[str, Path]:
    """Return mapping of image stem -> DWARF/binary file suitable for llvm-symbolizer."""
    targets: dict[str, Path] = {}

    def _collect_dsym_dir(dsym_root: Path) -> None:
        dwarf_dir = dsym_root / "Contents" / "Resources" / "DWARF"
        if dwarf_dir.is_dir():
            for item in sorted(dwarf_dir.iterdir()):
                if item.is_file():
                    targets[item.name] = item
            return
        for nested in sorted(dsym_root.rglob("Contents/Resources/DWARF/*")):
            if nested.is_file():
                targets[nested.name] = nested

    if dsym_path is not None and str(dsym_path).strip():
        dp = Path(dsym_path).resolve()
        if dp.is_dir():
            _collect_dsym_dir(dp)
        elif dp.is_file() and dp.suffix.lower() == ".zip":
            extract_dir = tmp_dir / "dsym-extract"
            extract_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(dp, "r") as zf:
                for member in zf.infolist():
                    member_path = (extract_dir / member.filename).resolve()
                    if not str(member_path).startswith(str(extract_dir.resolve())):
                        continue
                    zf.extract(member, extract_dir)
            _collect_dsym_dir(extract_dir)
        elif dp.is_file():
            targets[dp.name] = dp

    if binary_path is not None and str(binary_path).strip():
        bp = Path(binary_path).resolve()
        if bp.is_file() and bp.name not in targets:
            targets[bp.name] = bp

    return targets


def _parse_llvm_symbolizer_stdout(stdout: str, count: int) -> list[tuple[str, str]]:
    """Parse llvm-symbolizer stdout (standard 2-line blocks or JSON lines)."""
    stripped = stdout.strip()
    if not stripped:
        return [("", "")] * count

    # Support JSON output style if returned by a wrapper/mock.
    if stripped.startswith("[") or stripped.startswith("{"):
        results: list[tuple[str, str]] = []
        try:
            parsed = json.loads(stripped)
            items = parsed if isinstance(parsed, list) else [parsed]
            for item in items:
                syms = item.get("Symbol") if isinstance(item, dict) else None
                if isinstance(syms, list) and syms:
                    top = syms[0]
                    fn = str(top.get("FunctionName") or "")
                    fname = str(top.get("FileName") or "")
                    line = top.get("Line")
                    src = f"{fname}:{line}" if fname and line else fname
                    results.append((fn, src))
                else:
                    results.append(("", ""))
            while len(results) < count:
                results.append(("", ""))
            return results[:count]
        except ValueError:
            pass

    # Standard llvm-symbolizer output: pairs of (func, file:line:col) separated by blank lines.
    blocks = [b.strip().splitlines() for b in re.split(r"\r?\n\s*\r?\n", stripped) if b.strip()]
    results = []
    if len(blocks) == 1 and len(blocks[0]) >= 2 * count:
        flat = blocks[0]
        for idx in range(count):
            fn = flat[2 * idx].strip()
            src = flat[2 * idx + 1].strip()
            results.append((fn, src))
    else:
        for block in blocks:
            fn = block[0].strip() if len(block) >= 1 else ""
            src = block[1].strip() if len(block) >= 2 else ""
            results.append((fn, src))

    cleaned: list[tuple[str, str]] = []
    for fn, src in results[:count]:
        clean_fn = "" if fn in ("??", "") else fn
        clean_src = "" if src.startswith("??") or src in ("", ":0:0") else src
        cleaned.append((clean_fn, clean_src))
    while len(cleaned) < count:
        cleaned.append(("", ""))
    return cleaned


def symbolicate_crash_log(
    crash_text: str,
    *,
    dsym_path: str | Path | None = None,
    binary_path: str | Path | None = None,
    idroid_sym_script: str | Path | None = None,
    summary_path: str | Path | None = None,
    llvm_symbolizer: str | Path | None = None,
) -> str:
    """Parse Darwin crash frames, resolve symbols/lines via llvm-symbolizer, and render Markdown."""
    frames = parse_crash_frames(crash_text)
    sym_bin = str(llvm_symbolizer) if llvm_symbolizer else find_llvm_symbolizer()

    tmp_dir = Path(tempfile.mkdtemp(prefix="xcode-sym-"))
    try:
        dwarf_map = _resolve_dwarf_files(dsym_path, binary_path, tmp_dir)
        fallback_dwarf = next(iter(dwarf_map.values())) if len(dwarf_map) == 1 else None

        if sym_bin and dwarf_map and frames:
            # Group matching frames per DWARF file to batch llvm-symbolizer calls.
            batches: dict[Path, list[tuple[CrashFrame, int]]] = {}
            vmaddr_cache: dict[Path, int] = {}
            for frame in frames:
                dwarf_file = dwarf_map.get(frame.image)
                if dwarf_file is None and fallback_dwarf is not None:
                    if frame.image.lower() == fallback_dwarf.name.lower() or frame.index == 0:
                        dwarf_file = fallback_dwarf
                if dwarf_file is None:
                    continue
                if dwarf_file not in vmaddr_cache:
                    vmaddr_cache[dwarf_file] = _read_macho_text_vmaddr(dwarf_file)
                base_vm = vmaddr_cache[dwarf_file]
                if frame.offset is not None:
                    query_addr = base_vm + frame.offset
                else:
                    query_addr = frame.address
                batches.setdefault(dwarf_file, []).append((frame, query_addr))

            for dwarf_file, items in batches.items():
                addr_args = [hex(addr) for _, addr in items]
                cmd = [sym_bin, "-f", "-C", "-e", str(dwarf_file), *addr_args]
                proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
                if proc.returncode == 0 and proc.stdout.strip():
                    resolved = _parse_llvm_symbolizer_stdout(proc.stdout, len(items))
                    for (frame, _), (fn, src) in zip(items, resolved):
                        if fn:
                            frame.symbol = fn
                        if src:
                            frame.source = src

        # Optional iDroid scripts/sym.sh fallback for dyld shared cache system frames.
        if idroid_sym_script is not None and str(idroid_sym_script).strip():
            sym_script = Path(idroid_sym_script)
            if sym_script.is_file():
                for frame in frames:
                    if frame.symbol and frame.source:
                        continue
                    if frame.offset is None:
                        continue
                    proc = subprocess.run(
                        ["bash", str(sym_script), frame.image, hex(frame.offset)],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        line = proc.stdout.strip().splitlines()[0].strip()
                        if line and not frame.symbol:
                            frame.symbol = line
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    lines = [
        "### Crash Symbolication Summary",
        "",
    ]
    if not frames:
        lines.append("_No Darwin crash backtrace frames detected in log._")
    else:
        lines.extend(
            [
                "| Frame | Image | Address | Symbol | Source |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for frame in frames:
            sym_cell = (frame.symbol or frame.raw_symbol or "(unresolved)").replace("|", "\\|")
            src_cell = (frame.source or "-").replace("|", "\\|")
            img_cell = frame.image.replace("|", "\\|")
            lines.append(
                f"| {frame.index} | `{img_cell}` | `0x{frame.address:x}` | `{sym_cell}` | `{src_cell}` |"
            )

    markdown = "\n".join(lines)
    _append_markdown_summary(markdown, summary_path=summary_path)
    return markdown


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode_p8_private_key(private_key_input: str) -> bytes:
    """Accept raw PEM text, base64-encoded PEM, or a path to an AuthKey_*.p8 file."""
    cleaned = private_key_input.strip()
    if not cleaned:
        raise ValueError("private_key_input (.p8 key) must not be empty")

    if "-----BEGIN" in cleaned:
        pem_text = cleaned.replace("\\n", "\n")
        return pem_text.encode("utf-8")

    # Check if input is an existing file path (short single-line string without PEM headers).
    if "\n" not in cleaned and len(cleaned) < 512:
        candidate = Path(cleaned)
        try:
            if candidate.is_file():
                raw = candidate.read_bytes()
                if b"-----BEGIN" in raw:
                    return raw
                cleaned = raw.decode("utf-8", errors="strict").strip()
        except OSError:
            pass

    decoded = base64.b64decode(cleaned, validate=True)
    if b"-----BEGIN" not in decoded:
        raise ValueError("Decoded .p8 private key is missing a PEM '-----BEGIN' header")
    return decoded


def _der_ecdsa_to_raw_p256(der: bytes) -> bytes:
    """Convert ASN.1 DER-encoded ECDSA signature (SEQUENCE { INT r, INT s }) to 64-byte r||s."""
    if len(der) < 8 or der[0] != 0x30:
        raise ValueError("Invalid ASN.1 DER ECDSA signature header")

    idx = 1
    seq_len = der[idx]
    idx += 1
    if seq_len & 0x80:
        nbytes = seq_len & 0x7F
        seq_len = int.from_bytes(der[idx : idx + nbytes], "big")
        idx += nbytes

    if idx + seq_len > len(der):
        raise ValueError("Truncated ASN.1 DER ECDSA sequence")

    coords: list[bytes] = []
    for _ in range(2):
        if idx + 2 > len(der) or der[idx] != 0x02:
            raise ValueError("Expected ASN.1 INTEGER tag in ECDSA signature")
        idx += 1
        int_len = der[idx]
        idx += 1
        if int_len & 0x80:
            nbytes = int_len & 0x7F
            int_len = int.from_bytes(der[idx : idx + nbytes], "big")
            idx += nbytes
        raw_int = der[idx : idx + int_len]
        idx += int_len
        raw_int = raw_int.lstrip(b"\x00")
        if len(raw_int) > 32:
            raise ValueError(f"ECDSA P-256 coordinate exceeds 32 bytes ({len(raw_int)})")
        coords.append(raw_int.rjust(32, b"\x00"))

    return coords[0] + coords[1]


def create_asc_jwt(
    *,
    key_id: str,
    issuer_id: str,
    p8_path: Path,
    ttl_seconds: int = 1140,
    now: int | None = None,
) -> str:
    """Create an App Store Connect API v1 ES256 JWT using openssl dgst -sha256 -sign."""
    openssl_bin = shutil.which("openssl")
    if not openssl_bin:
        raise RuntimeError("openssl binary is required on PATH to sign App Store Connect ES256 JWTs")

    issued_at = int(time.time()) if now is None else int(now)
    header = {"alg": "ES256", "kid": key_id.strip(), "typ": "JWT"}
    payload = {
        "iss": issuer_id.strip(),
        "iat": issued_at,
        "exp": issued_at + min(1200, max(60, int(ttl_seconds))),
        "aud": "appstoreconnect-v1",
    }

    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    proc = subprocess.run(
        [openssl_bin, "dgst", "-sha256", "-sign", str(p8_path)],
        input=signing_input,
        check=False,
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        stderr_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"openssl ES256 JWT signing failed: {stderr_msg}")

    raw_sig = _der_ecdsa_to_raw_p256(proc.stdout)
    return f"{header_b64}.{payload_b64}.{_b64url_encode(raw_sig)}"


def _asc_json_request(
    method: str,
    url: str,
    jwt_token: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {jwt_token}",
        "Accept": "application/json",
        "User-Agent": "xcode-linux-arm-action/1.0",
    }
    data_bytes: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:1000]
        except Exception:
            pass
        raise RuntimeError(
            f"App Store Connect API {method} {url} failed with HTTP {exc.code}: {body}"
        ) from exc


def _read_ipa_metadata_and_checksums(ipa_file: Path) -> tuple[str, str, str, int, str, str]:
    with zipfile.ZipFile(ipa_file, "r") as zf:
        plist_candidates = [
            name
            for name in zf.namelist()
            if name.startswith("Payload/")
            and name.endswith(".app/Info.plist")
            and name.count("/") == 2
        ]
        if not plist_candidates:
            raise ValueError(f"Archive '{ipa_file}' does not contain Payload/<App>.app/Info.plist")
        info = plistlib.loads(zf.read(sorted(plist_candidates)[0]))

    bundle_id = str(info.get("CFBundleIdentifier") or "").strip()
    version = str(info.get("CFBundleShortVersionString") or "").strip()
    build_version = str(info.get("CFBundleVersion") or "").strip()
    if not bundle_id or not version or not build_version:
        raise ValueError(
            "IPA Info.plist must contain CFBundleIdentifier, CFBundleShortVersionString, and CFBundleVersion"
        )

    md5_hasher = hashlib.md5()
    sha256_hasher = hashlib.sha256()
    file_size = 0
    with open(ipa_file, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            file_size += len(chunk)
            md5_hasher.update(chunk)
            sha256_hasher.update(chunk)

    return (
        bundle_id,
        version,
        build_version,
        file_size,
        md5_hasher.hexdigest().lower(),
        sha256_hasher.hexdigest().lower(),
    )


def upload_ipa_to_testflight(
    ipa_path: str | Path,
    *,
    key_id: str,
    issuer_id: str,
    private_key_input: str,
    work_dir: str | Path | None = None,
    app_id: str = "",
    platform_name: str = "IOS",
) -> dict[str, Any]:
    """Upload a signed .ipa directly from Linux to TestFlight via App Store Connect API v1."""
    ipa_file = Path(ipa_path).resolve()
    if not ipa_file.is_file():
        raise FileNotFoundError(f"IPA file not found for TestFlight upload: {ipa_file}")
    if not key_id.strip():
        raise ValueError("App Store Connect key_id is required")
    if not issuer_id.strip():
        raise ValueError("App Store Connect issuer_id is required")

    p8_bytes = _decode_p8_private_key(private_key_input)

    owned_tmp_root: Path | None = None
    if work_dir is not None and str(work_dir).strip():
        wd: Path | None = Path(work_dir).resolve()
        secret_dir = wd / "tmp" / "asc-secrets"
    else:
        wd = None
        owned_tmp_root = Path(tempfile.mkdtemp(prefix="xcode-asc-"))
        secret_dir = owned_tmp_root

    secret_dir.mkdir(parents=True, exist_ok=True)
    temp_p8 = secret_dir / f"AuthKey_{key_id.strip()}.p8"

    # Register BEFORE writing secret bytes so dist/post.mjs wipes it even on abrupt termination.
    register_scrub_path(temp_p8, work_dir=wd)
    register_scrub_path(secret_dir, work_dir=wd)

    try:
        fd = os.open(temp_p8, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, p8_bytes)
        finally:
            os.close(fd)

        bundle_id, version, build_version, file_size, md5_hex, sha256_hex = (
            _read_ipa_metadata_and_checksums(ipa_file)
        )
        jwt_token = create_asc_jwt(key_id=key_id, issuer_id=issuer_id, p8_path=temp_p8)

        # 1. Resolve App Store Connect app ID by bundle ID when not explicitly passed.
        resolved_app_id = app_id.strip()
        if not resolved_app_id:
            qs = urllib.parse.urlencode({"filter[bundleId]": bundle_id})
            apps_resp = _asc_json_request("GET", f"{ASC_API_BASE}/apps?{qs}", jwt_token)
            apps_data = apps_resp.get("data") or []
            if not apps_data:
                raise RuntimeError(
                    f"No App Store Connect app record found for bundleId '{bundle_id}'"
                )
            resolved_app_id = str(apps_data[0]["id"])

        # 2. Create BuildUpload session.
        build_upload_resp = _asc_json_request(
            "POST",
            f"{ASC_API_BASE}/buildUploads",
            jwt_token,
            payload={
                "data": {
                    "type": "buildUploads",
                    "attributes": {
                        "cfBundleShortVersionString": version,
                        "cfBundleVersion": build_version,
                        "platform": platform_name.upper(),
                    },
                    "relationships": {
                        "app": {"data": {"type": "apps", "id": resolved_app_id}},
                    },
                }
            },
        )
        build_upload_id = str(build_upload_resp["data"]["id"])

        # 3. Reserve BuildUploadFile and obtain presigned chunk uploadOperations.
        file_resp = _asc_json_request(
            "POST",
            f"{ASC_API_BASE}/buildUploadFiles",
            jwt_token,
            payload={
                "data": {
                    "type": "buildUploadFiles",
                    "attributes": {
                        "assetType": "ASSET",
                        "fileName": ipa_file.name,
                        "fileSize": file_size,
                        "uti": "com.apple.ipa",
                    },
                    "relationships": {
                        "buildUpload": {
                            "data": {"type": "buildUploads", "id": build_upload_id}
                        }
                    },
                }
            },
        )
        file_id = str(file_resp["data"]["id"])
        operations = file_resp["data"].get("attributes", {}).get("uploadOperations") or []
        if not operations:
            raise RuntimeError(
                f"App Store Connect buildUploadFiles returned no uploadOperations for '{file_id}'"
            )

        # 4. Stream-upload binary slices to each presigned URL.
        with open(ipa_file, "rb") as fh:
            for op in operations:
                op_method = str(op.get("method") or "PUT").upper()
                op_url = str(op["url"])
                op_offset = int(op.get("offset", 0))
                op_length = int(op.get("length", file_size))
                op_headers = {
                    str(h["name"]): str(h["value"])
                    for h in (op.get("requestHeaders") or [])
                    if isinstance(h, dict) and "name" in h and "value" in h
                }
                fh.seek(op_offset)
                chunk = fh.read(op_length)
                if len(chunk) != op_length:
                    raise IOError(
                        f"Short read from '{ipa_file.name}' at offset {op_offset}: "
                        f"expected {op_length}, got {len(chunk)}"
                    )
                req = urllib.request.Request(
                    op_url, data=chunk, headers=op_headers, method=op_method
                )
                with urllib.request.urlopen(req, timeout=300) as resp:
                    status = getattr(resp, "status", resp.getcode())
                    if status < 200 or status >= 300:
                        raise RuntimeError(
                            f"Chunk upload to {op_url} failed with HTTP {status}"
                        )

        # 5. Commit upload with MD5 + SHA-256 verification checksums.
        _asc_json_request(
            "PATCH",
            f"{ASC_API_BASE}/buildUploadFiles/{file_id}",
            jwt_token,
            payload={
                "data": {
                    "type": "buildUploadFiles",
                    "id": file_id,
                    "attributes": {
                        "uploaded": True,
                        "sourceFileChecksums": {
                            "file": {
                                "hash": sha256_hex,
                                "algorithm": "SHA_256",
                            },
                            "composite": {
                                "hash": md5_hex,
                                "algorithm": "MD5",
                            },
                        },
                    },
                }
            },
        )

        return {
            "uploaded": True,
            "build_upload_id": build_upload_id,
            "file_id": file_id,
            "app_id": resolved_app_id,
            "bundle_id": bundle_id,
            "version": version,
            "build_version": build_version,
            "sha256": sha256_hex,
            "method": "app-store-connect-build-uploads-v1",
        }
    finally:
        if temp_p8.exists():
            try:
                temp_p8.unlink()
            except OSError:
                pass
        if owned_tmp_root is not None and owned_tmp_root.exists():
            shutil.rmtree(owned_tmp_root, ignore_errors=True)
        elif secret_dir.exists():
            shutil.rmtree(secret_dir, ignore_errors=True)
