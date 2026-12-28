# SPDX-License-Identifier: GPL-3.0-only
"""Zero-Xcode-secret ARM64 runtime testing engine (test-binary & boot-and-test)."""

from __future__ import annotations

import json
import math
import os
import plistlib
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import wave
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from src.ipa_audit_and_upload import symbolicate_crash_log
from src.package_ipa import ensure_rcodesign, parse_macho_bytes
from src.preflight import (
    enforce_apple_license,
    get_bool_input,
    get_host_arch,
    get_input,
    reclaim_disk_space,
    register_guest_process,
    register_scrub_path,
    set_github_output,
)
from src.range_zip64 import (
    DEFAULT_MACOS_DEVICE,
    DEFAULT_MACOS_IPSW_MEMBERS,
    DEFAULT_MACOS_IPSW_URL,
    RemoteZip64,
    select_ipsw_members,
)
from src.stage_rootfs import (
    IDROID_COMMIT,
    REPO_ROOT,
    build_idroid_binaries,
    collect_proxy_env,
    parse_headers_input,
    prune_headless_launchd_plist,
    resolve_ikernel_cache_dir,
    sync_host_certificates_and_network,
    unpack_macos_rootfs,
)

SUPPORTED_TEST_BINARY_SYSTEMS = ("macos", "ios")
SUPPORTED_BOOT_SYSTEMS = ("ios", "ipados", "watchos", "tvos", "macos")
ALLOWED_DYNAMIC_ISLAND_MODES = ("auto", "always", "never")

LEGACY_DEVICE_MODEL_ALIASES: dict[str, str] = {
    "iPad13,18": "iPad14,1",
}

# Verified upstream tiann/iDroid@1a7bdada05131e92e64c99215f5cbeb6381c6528
# (Device.java + tools/fwprep/install.go) Apple CDN URLs, members, and logical display metrics.
SYSTEM_PROFILES: dict[str, dict[str, Any]] = {
    "ios": {
        "default_device_model": "iPhone14,7",
        "os_label": "iOS",
        "approx_image_gb": 7.5,
        "default_ipsw_url": (
            "https://updates.cdn-apple.com/2026FallFCS/"
            "c88fcdd7-5c0b-4f57-81f3-42fc081327fc/"
            "iPhone14,7_27.2.1_24B156_Restore.ipsw"
        ),
        "default_ipsw_members": (
            "Firmware/all_flash/DeviceTree.d27ap.im4p",
            "141-08824-252.dmg",
            "141-09773-235.dmg.aea",
            "141-10327-223.dmg.aea",
        ),
        "logical_size": (390, 844),
        "scale": 3,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "ipados": {
        "default_device_model": "iPad14,1",
        "os_label": "iPadOS",
        "approx_image_gb": 8.0,
        "default_ipsw_url": (
            "https://updates.cdn-apple.com/2026FallFCS/"
            "3817acb0-03ca-45b0-9e74-e37622c5d7a6/"
            "iPad_Fall_2021_27.2.1_24B156_Restore.ipsw"
        ),
        "default_ipsw_members": (
            "Firmware/all_flash/DeviceTree.j310ap.im4p",
            "141-08824-252.dmg",
            "141-09336-234.dmg.aea",
            "141-10472-224.dmg.aea",
        ),
        "logical_size": (744, 1133),
        "scale": 2,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "watchos": {
        "default_device_model": "Watch7,1",
        "os_label": "watchOS",
        "approx_image_gb": 5.0,
        "default_ipsw_url": (
            "https://updates.cdn-apple.com/2026FallFCS/fullrestores/142-48899/"
            "8300757E-0764-4393-ACB8-F3B486BF7D19/"
            "Watch7,1_27.2_24S118_Restore.ipsw"
        ),
        "default_ipsw_members": (
            "Firmware/all_flash/DeviceTree.n207sap.im4p",
            "141-08453-168.dmg.aea",
        ),
        "logical_size": (176, 215),
        "scale": 2,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "tvos": {
        "default_device_model": "AppleTV14,1",
        "os_label": "tvOS",
        "approx_image_gb": 5.5,
        "default_ipsw_url": (
            "https://updates.cdn-apple.com/2026FallFCS/"
            "a93d10cd-4d00-446a-9de2-b795e2d4c68e/"
            "com_apple_MobileAsset_SoftwareUpdate/"
            "e5684ea174d0f327dbd3b8ecb297520eb0aa24f6d6d0a79facce1273800e80b3.aea"
        ),
        "is_ota_aea": True,
        "ota_filename": "e5684ea174d0f327dbd3b8ecb297520eb0aa24f6d6d0a79facce1273800e80b3.aea",
        "logical_size": (1920, 1080),
        "scale": 2,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "macos": {
        "default_device_model": DEFAULT_MACOS_DEVICE,
        "os_label": "macOS",
        "approx_image_gb": 13.5,
        "default_ipsw_url": DEFAULT_MACOS_IPSW_URL,
        "default_ipsw_members": DEFAULT_MACOS_IPSW_MEMBERS,
        "logical_size": (1920, 1080),
        "scale": 1,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": True,
    },
}

DYNAMIC_ISLAND_MODELS = frozenset(
    {
        "iPhone15,2",
        "iPhone15,3",
        "iPhone15,4",
        "iPhone15,5",
        "iPhone16,1",
        "iPhone16,2",
        "iPhone17,1",
        "iPhone17,2",
        "iPhone17,3",
        "iPhone17,4",
        "iPhone17,5",
    }
)

_IKERNEL_DEFAULT_ENV_KEYS = frozenset({"PATH", "HOME", "TMPDIR"})
_CRASH_LOG_MARKERS = (
    "EXC_BAD_ACCESS",
    "EXC_CRASH",
    "EXC_BREAKPOINT",
    "EXC_BAD_INSTRUCTION",
    "Termination Signal:",
    "SIGABRT",
    "SIGSEGV",
    "SIGBUS",
    "SIGILL",
    "Fatal error:",
    "Thread 0 Crashed",
)

GPU_RECORD_SCOPE_NOTE = (
    "[boot-and-test] Headless CPU software rasterization mode (--refresh 60): "
    "CoreAnimation and UI rendering run via CPU software rendering on headless "
    "Linux ARM64 cloud runners without requiring a hardware Vulkan GPU host."
)

_LIBSYSTEM_TBD = """\
--- !tapi-tbd
tbd-version: 4
targets: [ arm64-ios, arm64-tvos, arm64-macos ]
install-name: '/usr/lib/libSystem.B.dylib'
current-version: 1351.0.0
compatibility-version: 1.0.0
exports:
  - targets: [ arm64-ios, arm64-tvos, arm64-macos ]
    symbols:
      - _access
      - _bzero
      - _chmod
      - _dlopen
      - _dlsym
      - _exit
      - _fclose
      - _fgets
      - _fopen
      - _fputc
      - _fwrite
      - _getenv
      - _memcpy
      - _memmove
      - _memset
      - _mkdir
      - _pthread_create
      - _pthread_detach
      - _rename
      - _sleep
      - _snprintf
      - _strchr
      - _strcmp
      - _strlen
      - _strncmp
      - _strtod
      - _unlink
      - _usleep
      - ___error
      - ___stack_chk_fail
      - ___stack_chk_guard
      - dyld_stub_binder
...
"""

_LIBOBJC_TBD = """\
--- !tapi-tbd
tbd-version: 4
targets: [ arm64-ios, arm64-tvos, arm64-macos ]
install-name: '/usr/lib/libobjc.A.dylib'
current-version: 228.0.0
compatibility-version: 1.0.0
exports:
  - targets: [ arm64-ios, arm64-tvos, arm64-macos ]
    symbols:
      - _class_addMethod
      - _objc_allocateClassPair
      - _objc_autoreleasePoolPop
      - _objc_autoreleasePoolPush
      - _objc_getClass
      - _objc_registerClassPair
      - _objc_msgSend
      - _sel_registerName
...
"""

_DEFAULT_INSTALLER_ENTITLEMENTS: dict[str, Any] = {
    "platform-application": True,
    "com.apple.private.security.container-manager": True,
    "com.apple.private.security.no-container": True,
    "com.apple.private.security.storage.AppBundles": True,
    "com.apple.private.security.storage.AppDataContainers": True,
    "com.apple.private.coreservices.canmaplsdatabase": True,
    "com.apple.backboardd.launchapplications": True,
}

_EXTRA_HELPER_ENTITLEMENTS: dict[str, Any] = {
    "com.apple.locationd.simulation": True,
    "com.apple.locationd.authorizeapplications": True,
    "com.apple.frontboard.launchapplications": True,
}


@dataclass(frozen=True)
class RuntimeEnvironment:
    """Staged minimal Apple runtime environment (ZERO Xcode archive required)."""

    work_dir: Path
    root_dir: Path
    ikernel_path: Path
    fwprep_path: Path
    system: str
    device_model: str
    panel_script: Path | None
    sym_script: Path | None
    proxy_env: dict[str, str]


@dataclass(frozen=True)
class UiAction:
    """Single parsed declarative command from ui-script."""

    kind: str
    args: tuple[str, ...]
    line_number: int


def _is_posix_host() -> bool:
    return os.name == "posix"


def get_system_profile(system: str, device_model: str = "") -> tuple[str, str, dict[str, Any]]:
    """Validate target Apple OS system and resolve effective device model."""
    sys_key = system.strip().lower()
    if sys_key not in SYSTEM_PROFILES:
        raise ValueError(
            f"Unsupported system '{system}'. Allowed: {', '.join(SUPPORTED_BOOT_SYSTEMS)}."
        )
    profile = SYSTEM_PROFILES[sys_key]
    raw_model = device_model.strip() or str(profile["default_device_model"])
    model = LEGACY_DEVICE_MODEL_ALIASES.get(raw_model, raw_model)
    return sys_key, model, profile


def should_enable_dynamic_island(mode: str, device_model: str) -> bool:
    """Resolve dynamic-island ('auto' | 'always' | 'never') for a target device model."""
    norm = mode.strip().lower() or "auto"
    if norm not in ALLOWED_DYNAMIC_ISLAND_MODES:
        raise ValueError(
            f"Unsupported dynamic-island mode '{mode}'. Allowed: {', '.join(ALLOWED_DYNAMIC_ISLAND_MODES)}."
        )
    if norm == "always":
        return True
    if norm == "never":
        return False
    return device_model in DYNAMIC_ISLAND_MODELS


def parse_env_vars_input(raw: str) -> dict[str, str]:
    """Parse newline-separated KEY=VALUE strings into a dictionary."""
    result: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise ValueError(f"Malformed env-vars line (expected KEY=VALUE): {stripped!r}")
        key, val = stripped.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Empty environment variable name in line: {stripped!r}")
        result[key] = val
    return result


def parse_app_groups_input(raw: str) -> list[str]:
    """Parse comma- or newline-separated App Group identifiers."""
    groups: list[str] = []
    for token in re.split(r"[,\r\n]+", raw):
        cleaned = token.strip()
        if cleaned and cleaned not in groups:
            groups.append(cleaned)
    return groups


def resolve_ipsw_url(
    system: str,
    device_model: str = "",
    *,
    explicit_ipsw_url: str = "",
) -> str:
    """Resolve an official Apple CDN Restore IPSW/OTA URL for the requested system/device."""
    if explicit_ipsw_url.strip():
        return explicit_ipsw_url.strip()

    sys_key, model, profile = get_system_profile(system, device_model)
    default_url = str(profile.get("default_ipsw_url") or "")
    if default_url and model == profile["default_device_model"]:
        return default_url

    catalog_url = str(profile["ipsw_catalog_url"]).format(
        model=urllib.parse.quote(model, safe=",")
    )
    req = urllib.request.Request(
        catalog_url,
        headers={
            "Accept": "application/json",
            "User-Agent": "xcode-linux-arm-action/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    firmwares = payload.get("firmwares") if isinstance(payload, dict) else None
    if not isinstance(firmwares, list) or not firmwares:
        raise RuntimeError(
            f"Unable to resolve official Apple IPSW for {sys_key} ({model}); "
            "pass an explicit 'ipsw-url' input."
        )

    signed = [fw for fw in firmwares if isinstance(fw, dict) and fw.get("signed") and fw.get("url")]
    chosen = signed[0] if signed else next(
        (fw for fw in firmwares if isinstance(fw, dict) and fw.get("url")), None
    )
    if not chosen:
        raise RuntimeError(
            f"No downloadable IPSW URL found in catalog for {sys_key} ({model}); "
            "pass an explicit 'ipsw-url' input."
        )

    url = str(chosen["url"]).strip()
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if not (host.endswith(".apple.com") or host.endswith(".cdn-apple.com")):
        raise RuntimeError(
            f"Refusing non-Apple IPSW catalog URL host '{host}' for {model}; "
            "pass an explicit 'ipsw-url' if intentional."
        )
    return url


def _resolve_panel_script(work_dir: Path, ikernel_path: Path | None = None) -> Path | None:
    """Probe upstream iDroid tools/panel.py (work_dir, scripts fallback, cached bin dir)."""
    candidates = [
        work_dir / "iDroid-src" / "tools" / "panel.py",
        work_dir / "iDroid-src" / "scripts" / "panel.py",
    ]
    if ikernel_path is not None:
        candidates.append(ikernel_path.parent / "tools" / "panel.py")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _resolve_sym_script(work_dir: Path, ikernel_path: Path | None = None) -> Path | None:
    """Probe upstream iDroid scripts/sym.sh in work_dir or cached ikernel directory."""
    candidates = [work_dir / "iDroid-src" / "scripts" / "sym.sh"]
    if ikernel_path is not None:
        candidates.append(ikernel_path.parent / "scripts" / "sym.sh")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _resolve_installer_entitlements(
    work_dir: Path, ikernel_path: Path | None = None
) -> Path | None:
    """Probe upstream iDroid guest/installer/entitlements.plist in work_dir or cache dir."""
    candidates = [work_dir / "iDroid-src" / "guest" / "installer" / "entitlements.plist"]
    if ikernel_path is not None:
        candidates.append(ikernel_path.parent / "guest" / "installer" / "entitlements.plist")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def resolve_or_build_idroid(
    work_dir: Path,
    *,
    cache_ikernel: bool = True,
    ikernel_cache_dir: str = "",
) -> tuple[Path, Path]:
    """Reuse cached GPL-3.0 ikernel/fwprep/tools/panel.py when complete, else build natively."""
    cache_dir = resolve_ikernel_cache_dir(ikernel_cache_dir, cache_ikernel=cache_ikernel)
    if cache_dir is not None:
        cached_ikernel = cache_dir / "ikernel"
        cached_fwprep = cache_dir / "fwprep"
        cached_panel = cache_dir / "tools" / "panel.py"
        if cached_ikernel.is_file() and cached_fwprep.is_file() and cached_panel.is_file():
            print(
                f"[runtime_testing] Reusing cached GPL-3.0 iDroid binaries & panel.py from {cache_dir}",
                flush=True,
            )
            return cached_ikernel, cached_fwprep

    return build_idroid_binaries(
        work_dir,
        cache_ikernel=cache_ikernel,
        ikernel_cache_dir=ikernel_cache_dir,
        require_panel=True,
    )


def restore_rootfs_cache(
    root_dir: Path,
    read_url: str,
    *,
    headers: Mapping[str, str] | None = None,
    work_dir: Path,
) -> bool:
    """Restore a user's private .tar.zst/.tar.gz base rootfs snapshot into root_dir."""
    if not read_url.strip():
        return False

    tmp_archive = work_dir / "tmp" / "rootfs-cache-download.tar.zst"
    tmp_archive.parent.mkdir(parents=True, exist_ok=True)
    register_scrub_path(tmp_archive, work_dir=work_dir)

    req_headers = {"User-Agent": "xcode-linux-arm-action/1.0"}
    if headers:
        req_headers.update(headers)

    try:
        print(f"[runtime_testing] Restoring private rootfs cache from {read_url}", flush=True)
        req = urllib.request.Request(read_url.strip(), headers=req_headers, method="GET")
        with urllib.request.urlopen(req, timeout=300) as resp, open(tmp_archive, "wb") as out_fh:
            shutil.copyfileobj(resp, out_fh)

        root_dir.mkdir(parents=True, exist_ok=True)
        with open(tmp_archive, "rb") as magic_fh:
            magic = magic_fh.read(4)
        is_zstd = magic == b"\x28\xb5\x2f\xfd"
        if is_zstd:
            if not (shutil.which("zstd") and shutil.which("tar")):
                raise RuntimeError("Unable to extract zstd rootfs cache archive (install zstd + tar)")
            subprocess.run(
                ["tar", "--use-compress-program=zstd", "-xf", str(tmp_archive), "-C", str(root_dir)],
                check=True,
            )
        elif tarfile.is_tarfile(tmp_archive):
            with tarfile.open(tmp_archive, "r:*") as tf:
                from src.xcode_cache import safe_tar_extractall

                safe_tar_extractall(tf, root_dir)
        elif shutil.which("zstd") and shutil.which("tar"):
            subprocess.run(
                ["tar", "--use-compress-program=zstd", "-xf", str(tmp_archive), "-C", str(root_dir)],
                check=True,
            )
        else:
            raise RuntimeError("Unable to extract rootfs cache archive (install zstd + tar)")
        return True
    finally:
        if tmp_archive.exists():
            try:
                tmp_archive.unlink()
            except OSError:
                pass


def upload_rootfs_cache(
    root_dir: Path,
    write_url: str,
    *,
    headers: Mapping[str, str] | None = None,
    work_dir: Path,
) -> None:
    """Pack root_dir into a temporary archive and stream HTTP PUT to user's private cache URL."""
    if not write_url.strip():
        return

    tmp_archive = work_dir / "tmp" / "rootfs-cache-upload.tar.zst"
    tmp_archive.parent.mkdir(parents=True, exist_ok=True)
    register_scrub_path(tmp_archive, work_dir=work_dir)

    try:
        if shutil.which("zstd") and shutil.which("tar"):
            zstd_env = os.environ.copy()
            zstd_env["ZSTD_NBTHREADS"] = "0"
            subprocess.run(
                [
                    "tar",
                    "--use-compress-program=zstd",
                    "-cf",
                    str(tmp_archive),
                    "-C",
                    str(root_dir),
                    ".",
                ],
                env=zstd_env,
                check=True,
            )
        else:
            with tarfile.open(tmp_archive, "w:gz") as tf:
                tf.add(root_dir, arcname=".")

        file_size = tmp_archive.stat().st_size
        req_headers = {
            "User-Agent": "xcode-linux-arm-action/1.0",
            "Content-Type": "application/zstd",
        }
        if headers:
            req_headers.update(headers)
        req_headers["Content-Length"] = str(file_size)

        print(
            f"[runtime_testing] Streaming rootfs snapshot ({file_size:,} bytes) to private cache URL",
            flush=True,
        )
        with open(tmp_archive, "rb") as body_fh:
            req = urllib.request.Request(
                write_url.strip(),
                data=body_fh,
                headers=req_headers,
                method="PUT",
            )
            with urllib.request.urlopen(req, timeout=300) as resp:
                status = getattr(resp, "status", resp.getcode())
                if status < 200 or status >= 300:
                    raise RuntimeError(f"Rootfs cache upload failed with HTTP {status}")
    finally:
        if tmp_archive.exists():
            try:
                tmp_archive.unlink()
            except OSError:
                pass


def _is_linux_mountpoint(target: Path, *, mountinfo_text: str | None = None) -> bool:
    if mountinfo_text is None:
        if not _is_posix_host():
            return False
        mi = Path("/proc/self/mountinfo")
        if not mi.is_file():
            return False
        mountinfo_text = mi.read_text(encoding="utf-8", errors="ignore")

    target_str = str(target)
    try:
        resolved_str = str(target.resolve())
    except OSError:
        resolved_str = target_str

    for line in mountinfo_text.splitlines():
        fields = line.split(" ")
        if len(fields) >= 5:
            mp = fields[4].replace("\\040", " ")
            if mp == resolved_str or mp == target_str:
                return True
    return False


def _unmount_if_mounted(target: Path) -> bool:
    if not _is_linux_mountpoint(target):
        return True
    for cmd in (
        ["umount", str(target)],
        ["sudo", "-n", "umount", str(target)],
        ["umount", "-l", str(target)],
        ["sudo", "-n", "umount", "-l", str(target)],
    ):
        if not shutil.which(cmd[0]):
            continue
        res = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if res.returncode == 0 and not _is_linux_mountpoint(target):
            return True
    return not _is_linux_mountpoint(target)


def _prepare_root_dir_for_device(root_dir: Path, target_model: str) -> bool:
    """Wipe mismatched/unmarked root_dir safely after unmounting any workspace bind mount.

    Returns True if an existing incompatible root_dir was removed.
    """
    if not root_dir.exists():
        return False

    marker = root_dir / ".idroid-device"
    existing_device = (
        marker.read_text(encoding="utf-8", errors="ignore").strip() if marker.is_file() else ""
    )
    if existing_device == target_model:
        return False

    ws_mount = root_dir / "work" / "workspace"
    if ws_mount.exists() and not _unmount_if_mounted(ws_mount):
        raise RuntimeError(
            f"Refusing to remove mismatched rootfs '{root_dir}' (existing='{existing_device or 'unknown'}', "
            f"target='{target_model}'): bind mount '{ws_mount}' is still mounted."
        )

    print(
        f"[runtime_testing] Switching rootfs device ({existing_device or 'unmarked'} -> {target_model}); "
        f"reclaiming {root_dir}",
        flush=True,
    )
    shutil.rmtree(root_dir)
    return True


def _download_ota_aea_file(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(
        url, headers={"User-Agent": "xcode-linux-arm-action/1.0"}, method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp, open(part, "wb") as out_fh:
            shutil.copyfileobj(resp, out_fh, length=1 << 20)
        os.replace(part, dest)
        return dest
    except Exception:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        raise


_NANO_ROOTFS_PRUNE_RELPATHS: tuple[str, ...] = (
    "System/Library/PreinstalledAssetsV2",
    "System/Library/AssetsV2",
    "System/Library/Audio",
    "System/Library/Desktop Pictures",
    "System/Library/Screen Savers",
    "System/Library/Speech",
    "Library/Wallpaper",
    "Library/Audio",
)


def prune_nano_rootfs(root_dir: Path) -> list[str]:
    """Prune bulky non-CLI media/wallpaper/asset directories for fast `test-binary` Nano-Rootfs runs."""
    removed: list[str] = []
    for rel in _NANO_ROOTFS_PRUNE_RELPATHS:
        cand = root_dir / rel
        if cand.exists() or cand.is_symlink():
            if cand.is_dir() and not cand.is_symlink():
                shutil.rmtree(cand, ignore_errors=True)
            else:
                try:
                    cand.unlink()
                except OSError:
                    pass
            removed.append(rel)
    return removed


def stage_runtime_rootfs(
    *,
    work_dir: str | Path,
    system: str = "macos",
    device_model: str = "",
    ipsw_url: str = "",
    cache_ikernel: bool = True,
    ikernel_cache_dir: str = "",
    rootfs_cache_read_url: str = "",
    rootfs_cache_write_url: str = "",
    rootfs_cache_headers: str = "",
    prune_windowserver: bool = True,
    nano_rootfs: bool = False,
) -> RuntimeEnvironment:
    """Stage minimal Apple runtime rootfs via HTTP Range IPSW or OTA .aea (NO Xcode needed)."""
    sys_key, model, profile = get_system_profile(system, device_model)
    wd = Path(work_dir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    register_scrub_path(wd, is_work_dir=True)

    ikernel_path, fwprep_path = resolve_or_build_idroid(
        wd,
        cache_ikernel=cache_ikernel,
        ikernel_cache_dir=ikernel_cache_dir,
    )

    root_dir = wd / "root"
    _prepare_root_dir_for_device(root_dir, model)

    cache_headers = (
        parse_headers_input(rootfs_cache_headers) if rootfs_cache_headers.strip() else {}
    )

    restored = False
    if rootfs_cache_read_url.strip():
        try:
            restored = restore_rootfs_cache(
                root_dir,
                rootfs_cache_read_url,
                headers=cache_headers,
                work_dir=wd,
            )
            if restored:
                (root_dir / ".idroid-device").write_text(f"{model}\n", encoding="utf-8")
        except Exception as exc:
            print(
                f"[runtime_testing] Rootfs cache restore missed/failed ({exc}); falling back to Apple CDN",
                flush=True,
            )
            restored = False

    if not restored:
        resolved_url = resolve_ipsw_url(sys_key, model, explicit_ipsw_url=ipsw_url)
        fw_dir = wd / "firmware"
        fw_dir.mkdir(parents=True, exist_ok=True)

        url_path = urllib.parse.urlparse(resolved_url).path
        is_aea = url_path.lower().endswith(".aea") or (
            bool(profile.get("is_ota_aea")) and not ipsw_url.strip()
        )
        if is_aea:
            ota_name = (
                str(profile.get("ota_filename"))
                if (not ipsw_url.strip() and profile.get("ota_filename"))
                else (Path(url_path).name or "firmware.aea")
            )
            print(
                f"[runtime_testing] Staging {profile['os_label']} ({model}) OTA .aea directly: {ota_name}",
                flush=True,
            )
            _download_ota_aea_file(resolved_url, fw_dir / ota_name)
        else:
            remote = RemoteZip64(resolved_url)
            entries = remote.list_entries()
            requested = (
                profile.get("default_ipsw_members")
                if not ipsw_url.strip() and model == profile["default_device_model"]
                else None
            )
            members = select_ipsw_members(entries, requested=requested)
            print(
                f"[runtime_testing] Staging {profile['os_label']} ({model}, ~{profile['approx_image_gb']} GB profile): "
                f"selected {len(members)} IPSW members via HTTP Range",
                flush=True,
            )
            remote.extract_members(members, fw_dir, flatten=True, verify_crc=True)

        unpack_macos_rootfs(fwprep_path, ikernel_path, fw_dir, root_dir, device=model)
        if fw_dir.exists():
            shutil.rmtree(fw_dir, ignore_errors=True)

        if rootfs_cache_write_url.strip():
            upload_rootfs_cache(
                root_dir,
                rootfs_cache_write_url,
                headers=cache_headers,
                work_dir=wd,
            )

    proxy_env = sync_host_certificates_and_network(root_dir)
    if nano_rootfs:
        pruned_nano = prune_nano_rootfs(root_dir)
        if pruned_nano:
            print(f"[runtime_testing] Nano-Rootfs pruned {len(pruned_nano)} non-CLI directories", flush=True)
    if prune_windowserver and profile.get("headless_prune_windowserver"):
        prune_headless_launchd_plist(root_dir)

    panel_candidate = _resolve_panel_script(wd, ikernel_path)
    sym_candidate = _resolve_sym_script(wd, ikernel_path)

    return RuntimeEnvironment(
        work_dir=wd,
        root_dir=root_dir,
        ikernel_path=ikernel_path,
        fwprep_path=fwprep_path,
        system=sys_key,
        device_model=model,
        panel_script=panel_candidate,
        sym_script=sym_candidate,
        proxy_env=proxy_env,
    )


def build_test_binary_command(
    ikernel_path: Path,
    root_dir: Path,
    *,
    guest_binary: str = "/private/tmp/test-bin",
    binary_args: Sequence[str] = (),
    env_vars: Mapping[str, str] | None = None,
    proxy_env: Mapping[str, str] | None = None,
    scratch_dir: Path | None = None,
) -> list[str]:
    """Build headless ikernel command executing a standalone ARM64 test binary."""
    cmd = [
        str(ikernel_path),
        "--root",
        str(root_dir),
        "--panel-port",
        "0",
    ]
    if scratch_dir is not None:
        cmd.extend(["--scratch", str(scratch_dir)])

    merged_env: dict[str, str] = {"SSL_CERT_FILE": "/private/etc/ssl/cert.pem"}
    if proxy_env:
        merged_env.update(proxy_env)
    if env_vars:
        merged_env.update(env_vars)

    for key, val in sorted(merged_env.items()):
        if key not in _IKERNEL_DEFAULT_ENV_KEYS:
            cmd.extend(["-e", f"{key}={val}"])

    cmd.append(guest_binary)
    cmd.extend(list(binary_args))
    return cmd


def _kill_proc_group(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if _is_posix_host():
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def detect_crash_in_text(log_text: str) -> bool:
    """Return True if guest stdout/os_log text contains Darwin crash indicators."""
    return any(marker in log_text for marker in _CRASH_LOG_MARKERS)


def _collect_guest_crash_logs(root_dir: Path) -> str:
    crash_dirs = (
        root_dir / "private" / "var" / "mobile" / "Library" / "Logs" / "CrashReporter",
        root_dir / "Library" / "Logs" / "DiagnosticReports",
        root_dir / "private" / "var" / "root" / "Library" / "Logs" / "DiagnosticReports",
    )
    chunks: list[str] = []
    for cdir in crash_dirs:
        if not cdir.is_dir():
            continue
        for item in sorted(cdir.iterdir()):
            if not item.is_file():
                continue
            suffix = item.suffix.lower()
            if suffix not in (".ips", ".crash", ".log"):
                continue
            try:
                text = item.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if suffix == ".log" and not detect_crash_in_text(text):
                continue
            chunks.append(text)
    return "\n\n".join(chunks)


def _ad_hoc_sign_if_unsigned_macho(target_bin: Path, work_dir: Path) -> bool:
    """Ad-hoc sign an unsigned Mach-O binary via rcodesign on POSIX hosts."""
    if not _is_posix_host() or not target_bin.is_file():
        return False
    try:
        info = parse_macho_bytes(target_bin.read_bytes())
    except ValueError:
        return False
    if info.has_code_signature:
        return False
    rcodesign_bin = ensure_rcodesign(work_dir)
    print(f"[runtime_testing] Ad-hoc signing unsigned Mach-O via rcodesign: {target_bin.name}", flush=True)
    subprocess.run([str(rcodesign_bin), "sign", str(target_bin)], check=True)
    return True


def run_test_binary(
    *,
    binary_path: str | Path,
    binary_args: str = "",
    env_vars: str = "",
    dsym_path: str = "",
    system: str = "macos",
    ipsw_url: str = "",
    cache_ikernel: bool = True,
    ikernel_cache_dir: str = "",
    rootfs_cache_read_url: str = "",
    rootfs_cache_write_url: str = "",
    rootfs_cache_headers: str = "",
    free_disk_space: bool = True,
    nano_rootfs: bool = False,
    timeout_minutes: float = 15.0,
    work_dir: str | Path = "/tmp/idroid-work",
    summary_path: str | Path | None = None,
    staged_env: RuntimeEnvironment | None = None,
) -> dict[str, Any]:
    """Stage minimal runtime rootfs (no Xcode), run ARM64 test binary in ikernel, symbolicate crashes."""
    sys_key = system.strip().lower()
    if sys_key not in SUPPORTED_TEST_BINARY_SYSTEMS:
        raise ValueError(
            f"test-binary supports only {', '.join(SUPPORTED_TEST_BINARY_SYSTEMS)}, got '{system}'"
        )

    src_bin = Path(binary_path).resolve()
    if not src_bin.is_file():
        raise FileNotFoundError(f"binary-path not found: {src_bin}")

    parsed_args = shlex.split(binary_args) if binary_args.strip() else []
    parsed_env = parse_env_vars_input(env_vars) if env_vars.strip() else {}

    if staged_env is None:
        reclaimed = reclaim_disk_space(enabled=free_disk_space)
        if reclaimed:
            print(
                f"[runtime_testing] Reclaimed runner directories: {', '.join(reclaimed)}",
                flush=True,
            )

    env = staged_env or stage_runtime_rootfs(
        work_dir=work_dir,
        system=sys_key,
        ipsw_url=ipsw_url,
        cache_ikernel=cache_ikernel,
        ikernel_cache_dir=ikernel_cache_dir,
        rootfs_cache_read_url=rootfs_cache_read_url,
        rootfs_cache_write_url=rootfs_cache_write_url,
        rootfs_cache_headers=rootfs_cache_headers,
        prune_windowserver=True,
        nano_rootfs=nano_rootfs,
    )

    guest_bin_host = env.root_dir / "private" / "tmp" / "test-bin"
    guest_bin_host.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_bin, guest_bin_host)
    try:
        os.chmod(guest_bin_host, 0o755)
    except OSError:
        pass

    _ad_hoc_sign_if_unsigned_macho(guest_bin_host, env.work_dir)

    log_path = env.work_dir / "test-binary.log"
    cmd = build_test_binary_command(
        env.ikernel_path,
        env.root_dir,
        guest_binary="/private/tmp/test-bin",
        binary_args=parsed_args,
        env_vars=parsed_env,
        proxy_env=env.proxy_env,
    )

    timeout_seconds = max(1.0, float(timeout_minutes) * 60.0)
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "bufsize": 1,
    }
    if _is_posix_host():
        popen_kwargs["start_new_session"] = True

    output_lines: list[str] = []
    proc = subprocess.Popen(cmd, **popen_kwargs)
    pgid = os.getpgid(proc.pid) if _is_posix_host() else proc.pid
    register_guest_process(pid=proc.pid, pgid=pgid, work_dir=env.work_dir)

    def _reader() -> None:
        assert proc.stdout is not None
        for line in iter(proc.stdout.readline, ""):
            output_lines.append(line)
            sys.stdout.write(line)
            sys.stdout.flush()
        proc.stdout.close()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    try:
        exit_code = int(proc.wait(timeout=timeout_seconds))
    except subprocess.TimeoutExpired:
        sys.stderr.write(
            f"[test-binary] ERROR: Guest test binary exceeded timeout ({timeout_minutes} min).\n"
        )
        _kill_proc_group(proc)
        exit_code = 124
    finally:
        _kill_proc_group(proc)
        t.join(timeout=2.0)

    log_text = "".join(output_lines)
    log_path.write_text(log_text, encoding="utf-8")

    symbolicated_summary = ""
    if exit_code != 0 or detect_crash_in_text(log_text):
        guest_crash_logs = _collect_guest_crash_logs(env.root_dir)
        combined_crash = guest_crash_logs or log_text
        symbolicated_summary = symbolicate_crash_log(
            combined_crash,
            dsym_path=dsym_path.strip() or None,
            binary_path=src_bin,
            idroid_sym_script=env.sym_script,
            summary_path=summary_path,
        )

    return {
        "exit_code": exit_code,
        "log_path": str(log_path),
        "symbolicated_summary": symbolicated_summary,
    }


def parse_ui_script(script: str) -> list[UiAction]:
    """Parse multiline declarative ui-script commands for upstream iDroid tools/panel.py."""
    actions: list[UiAction] = []
    for line_no, raw_line in enumerate(script.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = shlex.split(stripped)
        if not tokens:
            continue
        cmd = tokens[0].lower()
        args = tokens[1:]

        if cmd == "tap":
            if len(args) != 2:
                raise ValueError(f"ui-script line {line_no}: 'tap' requires 2 args (X Y)")
            float(args[0])
            float(args[1])
        elif cmd == "swipe":
            if len(args) not in (4, 5):
                raise ValueError(
                    f"ui-script line {line_no}: 'swipe' requires 4 or 5 args (X1 Y1 X2 Y2 [SEC_OR_MS])"
                )
            for val in args:
                float(val)
        elif cmd == "hold":
            if len(args) != 3:
                raise ValueError(f"ui-script line {line_no}: 'hold' requires 3 args (X Y SEC_OR_MS)")
            for val in args:
                float(val)
        elif cmd == "key":
            if len(args) != 1:
                raise ValueError(f"ui-script line {line_no}: 'key' requires 1 arg (NAME)")
        elif cmd == "crown":
            if len(args) != 1:
                raise ValueError(f"ui-script line {line_no}: 'crown' requires 1 arg (DELTA)")
            float(args[0])
        elif cmd == "wait":
            if len(args) != 1:
                raise ValueError(f"ui-script line {line_no}: 'wait' requires 1 arg (SEC)")
            if float(args[0]) < 0:
                raise ValueError(f"ui-script line {line_no}: 'wait' seconds must be >= 0")
        elif cmd == "shot":
            if len(args) != 1:
                raise ValueError(f"ui-script line {line_no}: 'shot' requires 1 arg (NAME.png)")
        elif cmd == "listen":
            if len(args) != 2:
                raise ValueError(
                    f"ui-script line {line_no}: 'listen' requires 2 args (SEC OUT.wav)"
                )
            if float(args[0]) <= 0:
                raise ValueError(f"ui-script line {line_no}: 'listen' duration must be > 0")
        elif cmd == "assert-non-blank":
            if len(args) not in (1, 2):
                raise ValueError(
                    f"ui-script line {line_no}: 'assert-non-blank' requires 1 or 2 args (NAME.png [MAX_DOMINANT_RATIO])"
                )
            if len(args) == 2:
                ratio = float(args[1])
                if not (0.0 < ratio <= 1.0):
                    raise ValueError(f"ui-script line {line_no}: MAX_DOMINANT_RATIO must be in (0, 1]")
        elif cmd == "assert-shot":
            if len(args) not in (2, 3):
                raise ValueError(
                    f"ui-script line {line_no}: 'assert-shot' requires 2 or 3 args (ACTUAL.png BASELINE.png [MAX_DIFF_RATIO])"
                )
            if len(args) == 3:
                diff_r = float(args[2])
                if not (0.0 <= diff_r <= 1.0):
                    raise ValueError(f"ui-script line {line_no}: MAX_DIFF_RATIO must be in [0, 1]")
        elif cmd == "wait-text":
            if len(args) not in (1, 2):
                raise ValueError(
                    f"ui-script line {line_no}: 'wait-text' requires 1 or 2 args (TEXT [TIMEOUT_SEC])"
                )
            if len(args) == 2 and float(args[1]) <= 0:
                raise ValueError(f"ui-script line {line_no}: 'wait-text' timeout must be > 0")
        elif cmd in ("tap-text", "assert-text", "type", "open-url"):
            if len(args) != 1 or not args[0].strip():
                raise ValueError(f"ui-script line {line_no}: '{cmd}' requires 1 non-empty argument")
        elif cmd == "dump-ui":
            if len(args) > 1:
                raise ValueError(f"ui-script line {line_no}: 'dump-ui' accepts at most 1 arg ([OUT.json])")
        else:
            raise ValueError(
                f"ui-script line {line_no}: unsupported command '{cmd}'. "
                "Allowed: tap, swipe, hold, key, crown, wait, shot, listen, "
                "assert-non-blank, assert-shot, wait-text, tap-text, assert-text, type, open-url, dump-ui."
            )

        actions.append(UiAction(kind=cmd, args=tuple(args), line_number=line_no))
    return actions


def build_boot_ikernel_command(
    ikernel_path: Path,
    root_dir: Path,
    *,
    system: str = "ios",
    device_model: str = "",
    dynamic_island: str = "auto",
    gpu_record: bool = True,
    gpu_record_path: str | Path | None = None,
    panel_port: int = 8080,
    proxy_env: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> list[str]:
    """Construct headless ikernel /sbin/launchd boot command for iOS/iPadOS/watchOS/tvOS/macOS."""
    _, model, _ = get_system_profile(system, device_model)
    enable_di = should_enable_dynamic_island(dynamic_island, model)

    cmd = [
        str(ikernel_path),
        "--root",
        str(root_dir),
        "--device-model",
        model,
        "--panel-port",
        str(panel_port),
        "--refresh",
        "60",
    ]
    if gpu_record and gpu_record_path is not None and str(gpu_record_path).strip():
        cmd.extend(["--gpu-record", str(Path(gpu_record_path))])
    if enable_di:
        di_arg = "always" if dynamic_island.strip().lower() == "always" else "activities"
        cmd.extend(["--dynamic-island", di_arg])

    env_map: dict[str, str] = {
        "OS_ACTIVITY_DT_MODE": "1",
        "SSL_CERT_FILE": "/private/etc/ssl/cert.pem",
    }
    if proxy_env:
        env_map.update(proxy_env)
    if extra_env:
        env_map.update(extra_env)

    for key, val in sorted(env_map.items()):
        if key not in _IKERNEL_DEFAULT_ENV_KEYS:
            cmd.extend(["-e", f"{key}={val}"])

    cmd.append("/sbin/launchd")
    return cmd


def build_panel_env(
    panel_port: int,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build subprocess environment passing IDROID_PANEL_PORT to upstream tools/panel.py."""
    env = dict(os.environ if base_env is None else base_env)
    env["IDROID_PANEL_PORT"] = str(panel_port)
    return env


def _fmt_panel_float(val: float) -> str:
    formatted = f"{val:.6f}".rstrip("0").rstrip(".")
    return formatted if formatted and formatted != "-0" else "0"


def _normalize_panel_coord(
    x_raw: str,
    y_raw: str,
    *,
    logical_size: tuple[int, int] = (390, 844),
    scale: int = 3,
) -> tuple[str, str]:
    x = float(x_raw)
    y = float(y_raw)
    lw, lh = logical_size
    if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
        nx, ny = x, y
    elif 0.0 <= x <= lw and 0.0 <= y <= lh:
        nx, ny = x / float(lw), y / float(lh)
    else:
        nx = x / float(lw * max(1, scale))
        ny = y / float(lh * max(1, scale))
    nx = max(0.0, min(1.0, nx))
    ny = max(0.0, min(1.0, ny))
    return _fmt_panel_float(nx), _fmt_panel_float(ny)


def _normalize_panel_duration(raw: str) -> str:
    val = float(raw)
    if val > 20.0:
        val = val / 1000.0
    return _fmt_panel_float(val)


def build_panel_command(
    panel_script: Path,
    action: UiAction,
    output_dir: Path,
    *,
    python_bin: str = sys.executable,
    logical_size: tuple[int, int] = (390, 844),
    scale: int = 3,
) -> list[str]:
    """Build exact upstream tools/panel.py CLI command (port passed via IDROID_PANEL_PORT env)."""
    base = [python_bin, str(panel_script)]
    if action.kind == "tap":
        nx, ny = _normalize_panel_coord(
            action.args[0], action.args[1], logical_size=logical_size, scale=scale
        )
        return [*base, "tap", nx, ny]
    if action.kind == "swipe":
        nx1, ny1 = _normalize_panel_coord(
            action.args[0], action.args[1], logical_size=logical_size, scale=scale
        )
        nx2, ny2 = _normalize_panel_coord(
            action.args[2], action.args[3], logical_size=logical_size, scale=scale
        )
        cmd = [*base, "swipe", nx1, ny1, nx2, ny2]
        if len(action.args) == 5:
            cmd.append(_normalize_panel_duration(action.args[4]))
        return cmd
    if action.kind == "hold":
        nx, ny = _normalize_panel_coord(
            action.args[0], action.args[1], logical_size=logical_size, scale=scale
        )
        dur = _normalize_panel_duration(action.args[2])
        return [*base, "hold", nx, ny, dur]
    if action.kind == "key":
        return [*base, "key", action.args[0]]
    if action.kind == "crown":
        return [*base, "crown", action.args[0]]
    if action.kind == "shot":
        out_file = output_dir / Path(action.args[0]).name
        return [*base, "shot", str(out_file)]
    if action.kind == "listen":
        # Upstream tools/panel.py order: listen <output.wav> <seconds>
        out_file = output_dir / Path(action.args[1]).name
        return [*base, "listen", str(out_file), action.args[0]]
    raise ValueError(f"Action '{action.kind}' does not map to a panel.py command")


def compute_wav_rms(wav_path: str | Path) -> dict[str, Any]:
    """Compute normalized 16-bit PCM RMS energy and peak amplitude for a .wav file."""
    path = Path(wav_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"WAV audio file not found: {path}")

    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        nframes = wf.getnframes()
        if sampwidth != 2:
            raise ValueError(
                f"Expected 16-bit PCM WAV (sampwidth=2), got sampwidth={sampwidth} in {path.name}"
            )
        raw = wf.readframes(nframes)

    total_samples = nframes * channels
    if total_samples == 0:
        return {
            "path": str(path),
            "rms": 0.0,
            "peak": 0.0,
            "channels": channels,
            "sample_rate": sample_rate,
            "duration_seconds": 0.0,
        }

    samples = struct.unpack(f"<{total_samples}h", raw)
    sum_sq = 0.0
    max_abs = 0
    for s in samples:
        abs_s = -s if s < 0 else s
        if abs_s > max_abs:
            max_abs = abs_s
        norm = s / 32768.0
        sum_sq += norm * norm

    rms = math.sqrt(sum_sq / total_samples)
    peak = max_abs / 32768.0
    duration = nframes / float(sample_rate) if sample_rate > 0 else 0.0
    return {
        "path": str(path),
        "rms": rms,
        "peak": peak,
        "channels": channels,
        "sample_rate": sample_rate,
        "duration_seconds": duration,
    }


def verify_wav_non_silent(
    wav_path: str | Path,
    *,
    threshold: float = 0.002,
) -> dict[str, Any]:
    """Verify that a captured 16-bit PCM .wav file has RMS energy >= threshold."""
    metrics = compute_wav_rms(wav_path)
    metrics["threshold"] = float(threshold)
    metrics["passed"] = bool(metrics["rms"] >= float(threshold))
    return metrics


def _read_app_info_plist(app_dir: Path) -> dict[str, Any]:
    info_plist = app_dir / "Info.plist"
    if not info_plist.is_file():
        return {}
    try:
        parsed = plistlib.loads(info_plist.read_bytes())
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _is_ios_only_bundle_for_watchos(info: Mapping[str, Any]) -> bool:
    if info.get("WKApplication") or info.get("WKWatchKitApp"):
        return False
    platform_name = str(info.get("DTPlatformName") or "").lower()
    if "watchos" in platform_name:
        return False
    supported = info.get("CFBundleSupportedPlatforms")
    if isinstance(supported, list) and any("watch" in str(p).lower() for p in supported):
        return False
    return True


def _extract_app_bundle(app_or_ipa: Path, dest_parent: Path) -> Path:
    """Extract Payload/<App>.app from .ipa/.tipa or copy an existing .app bundle into dest_parent."""
    dest_parent.mkdir(parents=True, exist_ok=True)
    if app_or_ipa.is_dir():
        target = dest_parent / app_or_ipa.name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(app_or_ipa, target, symlinks=True)
        return target

    if app_or_ipa.is_file() and app_or_ipa.suffix.lower() in (".ipa", ".tipa", ".zip"):
        with zipfile.ZipFile(app_or_ipa, "r") as zf:
            app_prefixes = sorted(
                {
                    name[: name.index(".app/") + 5]
                    for name in zf.namelist()
                    if name.startswith("Payload/") and ".app/" in name
                }
            )
            if not app_prefixes:
                app_prefixes = sorted(
                    {
                        name[: name.index(".app/") + 5]
                        for name in zf.namelist()
                        if ".app/" in name and not name.startswith("__MACOSX/")
                    }
                )
            if not app_prefixes:
                raise ValueError(f"Archive '{app_or_ipa}' does not contain Payload/<App>.app/ or <App>.app/")
            prefix = app_prefixes[0]
            app_name = Path(prefix.rstrip("/")).name
            target = dest_parent / app_name
            if target.exists():
                shutil.rmtree(target)
            target.mkdir(parents=True, exist_ok=True)
            target_root = target.resolve()

            for member in zf.infolist():
                if not member.filename.startswith(prefix):
                    continue
                rel = member.filename[len(prefix) :]
                if not rel or rel.endswith("/"):
                    continue
                out_path = (target / rel).resolve()
                if not str(out_path).startswith(str(target_root)):
                    continue
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src_fh, open(out_path, "wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh)
                unix_mode = (member.external_attr >> 16) & 0o777
                if unix_mode:
                    try:
                        os.chmod(out_path, unix_mode)
                    except OSError:
                        pass
            return target

    raise ValueError(f"Unsupported app-path (expected .ipa or .app): {app_or_ipa}")


def _find_llvm_tool_descending(stem: str, versions: Sequence[str] = ("21", "20", "19", "18")) -> str | None:
    for ver in versions:
        found = shutil.which(f"{stem}-{ver}")
        if found:
            return found
        if _is_posix_host():
            candidate = Path(f"/usr/lib/llvm-{ver}/bin/{stem}")
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return shutil.which(stem)


def _ensure_clang_and_lld() -> tuple[str, str]:
    clang = _find_llvm_tool_descending("clang")
    lld = _find_llvm_tool_descending("ld64.lld") or _find_llvm_tool_descending("lld")
    if clang and lld:
        return clang, lld

    if _is_posix_host() and shutil.which("apt-get"):
        prefix = [] if (hasattr(os, "geteuid") and os.geteuid() == 0) else (
            ["sudo", "-n"] if shutil.which("sudo") else []
        )
        print("[boot-and-test] Installing clang & lld on Linux host for guest boot helper", flush=True)
        subprocess.run([*prefix, "apt-get", "update", "-qq"], check=False)
        subprocess.run(
            [
                *prefix,
                "env",
                "DEBIAN_FRONTEND=noninteractive",
                "apt-get",
                "install",
                "-y",
                "-qq",
                "--no-install-recommends",
                "clang",
                "lld",
            ],
            check=True,
        )
        clang = _find_llvm_tool_descending("clang")
        lld = _find_llvm_tool_descending("ld64.lld") or _find_llvm_tool_descending("lld")

    if (not clang or not lld) and _is_posix_host() and shutil.which("pkg") and os.environ.get("PREFIX", ""):
        subprocess.run(["pkg", "install", "-y", "clang", "lld"], check=False)
        clang = _find_llvm_tool_descending("clang")
        lld = _find_llvm_tool_descending("ld64.lld") or _find_llvm_tool_descending("lld")

    if not clang or not lld:
        raise RuntimeError(
            "Unable to locate clang and lld to compile src/guest_boot_helper.c for guest boot."
        )
    return clang, lld


def _compile_and_install_guest_boot_helper(
    root_dir: Path,
    work_dir: Path,
    *,
    system: str,
    fwprep_path: Path,
    ikernel_path: Path | None = None,
) -> Path:
    """Cross-compile src/guest_boot_helper.c -> /usr/libexec/idroid-installd and register via fwprep job."""
    helper_c = REPO_ROOT / "src" / "guest_boot_helper.c"
    if not helper_c.is_file():
        raise FileNotFoundError(f"Missing guest boot helper source: {helper_c}")

    clang_bin, lld_bin = _ensure_clang_and_lld()
    build_dir = Path(tempfile.mkdtemp(prefix="idroid-helper-"))
    register_scrub_path(build_dir, work_dir=work_dir)
    try:
        stub_dir = build_dir / "sysroot"
        usr_lib = stub_dir / "usr" / "lib"
        usr_lib.mkdir(parents=True, exist_ok=True)
        for base_dir in (stub_dir, usr_lib):
            (base_dir / "libSystem.B.tbd").write_text(_LIBSYSTEM_TBD, encoding="utf-8")
            (base_dir / "libobjc.A.tbd").write_text(_LIBOBJC_TBD, encoding="utf-8")

        if system == "tvos":
            target_triple = "arm64-apple-tvos16.0"
            platform_args = ["-platform_version", "tvos", "16.0", "18.0"]
        elif system == "macos":
            target_triple = "arm64-apple-macos14.0"
            platform_args = ["-platform_version", "macos", "14.0", "15.0"]
        else:
            target_triple = "arm64-apple-ios16.0"
            platform_args = ["-platform_version", "ios", "16.0", "18.0"]

        obj_file = build_dir / "guest_boot_helper.o"
        out_bin = build_dir / "idroid-installd"

        compile_cmd = [
            clang_bin,
            f"--target={target_triple}",
            "-nostdinc",
            "-fno-stack-protector",
            "-O2",
            "-c",
            str(helper_c),
            "-o",
            str(obj_file),
        ]
        lld_prefix = (
            [lld_bin]
            if "ld64" in Path(lld_bin).name.lower()
            else [lld_bin, "-flavor", "darwin"]
        )
        link_cmd = [
            *lld_prefix,
            "-dynamic",
            "-arch",
            "arm64",
            *platform_args,
            "-syslibroot",
            str(stub_dir),
            f"-L{stub_dir}",
            "-lSystem.B",
            "-lobjc.A",
            "-o",
            str(out_bin),
            str(obj_file),
        ]
        print("[boot-and-test] Compiling zero-Xcode guest boot helper (idroid-installd)", flush=True)
        subprocess.run(compile_cmd, check=True)
        subprocess.run(link_cmd, check=True)

        # Combine upstream guest/installer/entitlements.plist with GPS/launch entitlements.
        ent_dict: dict[str, Any] = dict(_DEFAULT_INSTALLER_ENTITLEMENTS)
        upstream_ent = _resolve_installer_entitlements(work_dir, ikernel_path)
        if upstream_ent is not None:
            try:
                loaded = plistlib.loads(upstream_ent.read_bytes())
                if isinstance(loaded, dict):
                    ent_dict.update(loaded)
            except Exception:
                pass
        ent_dict.update(_EXTRA_HELPER_ENTITLEMENTS)

        ent_file = build_dir / "idroid-installd.entitlements.plist"
        ent_file.write_bytes(plistlib.dumps(ent_dict, fmt=plistlib.FMT_XML))

        rcodesign_bin = ensure_rcodesign(work_dir)
        subprocess.run(
            [
                str(rcodesign_bin),
                "sign",
                "--entitlements-xml-path",
                str(ent_file),
                str(out_bin),
            ],
            check=True,
        )

        target_installd = root_dir / "usr" / "libexec" / "idroid-installd"
        target_installd.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_bin, target_installd)
        try:
            os.chmod(target_installd, 0o755)
        except OSError:
            pass

        subprocess.run([str(fwprep_path), "job", "-root", str(root_dir)], check=True)
        return target_installd
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)


UITREE_PROBE_DYLIB_NAME = "idroid-uitree-probe.dylib"
UITREE_PROBE_INSTALL_NAME = f"@executable_path/{UITREE_PROBE_DYLIB_NAME}"
_LC_SEGMENT_64 = 0x19
_LC_CODE_SIGNATURE = 0x1D
_LC_LOAD_DYLIB = 0x0C
_LC_LOAD_WEAK_DYLIB = 0x80000018


def inject_macho_load_weak_dylib(
    macho_path: Path,
    install_name: str = UITREE_PROBE_INSTALL_NAME,
) -> bool:
    """Inject `LC_LOAD_WEAK_DYLIB` into a 64-bit Mach-O executable before `LC_CODE_SIGNATURE`.

    Preserves `LC_CODE_SIGNATURE` as the final load command so `rcodesign sign` re-signs cleanly.
    Returns True if injected (or already present), False if header padding is insufficient.
    """
    raw = bytearray(macho_path.read_bytes())
    if len(raw) < 32:
        return False
    magic, _cpu, _sub, filetype, ncmds, sizeofcmds, _flags, _res = struct.unpack_from("<IIIIIIII", raw, 0)
    if magic != 0xFEEDFACF or filetype != 2:  # 64-bit little-endian MH_EXECUTE
        return False
    if 32 + sizeofcmds > len(raw):
        return False

    name_bytes = install_name.encode("utf-8") + b"\x00"
    new_cmdsize = (24 + len(name_bytes) + 7) & ~7
    padded_name = name_bytes.ljust(new_cmdsize - 24, b"\x00")
    new_cmd_blob = struct.pack("<IIIIII", _LC_LOAD_WEAK_DYLIB, new_cmdsize, 24, 2, 0x00010000, 0x00010000) + padded_name

    min_sec_off = len(raw)
    codesig_off: int | None = None
    codesig_size = 0
    pos = 32
    for _ in range(ncmds):
        if pos + 8 > 32 + sizeofcmds:
            return False
        cmd, cmdsize = struct.unpack_from("<II", raw, pos)
        if cmdsize < 8 or pos + cmdsize > 32 + sizeofcmds:
            return False
        if cmd in (_LC_LOAD_DYLIB, _LC_LOAD_WEAK_DYLIB) and cmdsize >= 24:
            str_off = struct.unpack_from("<I", raw, pos + 8)[0]
            if str_off < cmdsize:
                existing = bytes(raw[pos + str_off : pos + cmdsize]).split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
                if existing == install_name:
                    return True
        elif cmd == _LC_SEGMENT_64 and cmdsize >= 72:
            segname = bytes(raw[pos + 8 : pos + 24]).split(b"\x00", 1)[0]
            nsects = struct.unpack_from("<I", raw, pos + 64)[0]
            for s_idx in range(nsects):
                s_pos = pos + 72 + s_idx * 80
                if s_pos + 80 <= pos + cmdsize:
                    sec_fileoff = struct.unpack_from("<I", raw, s_pos + 48)[0]
                    sec_size = struct.unpack_from("<Q", raw, s_pos + 40)[0]
                    if sec_fileoff > 0 and sec_size > 0 and segname != b"__PAGEZERO":
                        if sec_fileoff < min_sec_off:
                            min_sec_off = sec_fileoff
        elif cmd == _LC_CODE_SIGNATURE:
            codesig_off = pos
            codesig_size = cmdsize
        pos += cmdsize

    end_of_cmds = 32 + sizeofcmds
    if end_of_cmds + new_cmdsize > min_sec_off:
        return False

    # Check that padding region [end_of_cmds : end_of_cmds + new_cmdsize] is zeroed
    if any(b != 0 for b in raw[end_of_cmds : end_of_cmds + new_cmdsize]):
        return False

    if codesig_off is not None and codesig_off + codesig_size == end_of_cmds:
        cs_blob = bytes(raw[codesig_off : codesig_off + codesig_size])
        raw[codesig_off : codesig_off + new_cmdsize] = new_cmd_blob
        raw[codesig_off + new_cmdsize : codesig_off + new_cmdsize + codesig_size] = cs_blob
    else:
        raw[end_of_cmds : end_of_cmds + new_cmdsize] = new_cmd_blob

    struct.pack_into("<II", raw, 16, ncmds + 1, sizeofcmds + new_cmdsize)
    macho_path.write_bytes(bytes(raw))
    return True


def compile_and_inject_guest_uitree_probe(
    staged_app_dir: Path,
    work_dir: Path,
    *,
    system: str = "ios",
) -> dict[str, Any]:
    """Cross-compile `src/guest_uitree_probe.c` -> `idroid-uitree-probe.dylib` and inject into staged `.app`."""
    probe_c = REPO_ROOT / "src" / "guest_uitree_probe.c"
    if not probe_c.is_file():
        raise FileNotFoundError(f"Missing guest UI tree probe source: {probe_c}")

    info = _read_app_info_plist(staged_app_dir)
    exec_name = str(info.get("CFBundleExecutable") or staged_app_dir.stem).strip()
    is_macos_bundle = (staged_app_dir / "Contents" / "MacOS").is_dir()
    if is_macos_bundle:
        exe_dir = staged_app_dir / "Contents" / "MacOS"
    else:
        exe_dir = staged_app_dir
    exe_path = exe_dir / exec_name

    clang_bin, lld_bin = _ensure_clang_and_lld()
    build_dir = Path(tempfile.mkdtemp(prefix="idroid-uiprobe-"))
    register_scrub_path(build_dir, work_dir=work_dir)
    try:
        stub_dir = build_dir / "sysroot"
        usr_lib = stub_dir / "usr" / "lib"
        usr_lib.mkdir(parents=True, exist_ok=True)
        for base_dir in (stub_dir, usr_lib):
            (base_dir / "libSystem.B.tbd").write_text(_LIBSYSTEM_TBD, encoding="utf-8")
            (base_dir / "libobjc.A.tbd").write_text(_LIBOBJC_TBD, encoding="utf-8")

        sys_key = system.strip().lower()
        if sys_key == "tvos":
            target_triple = "arm64-apple-tvos16.0"
            platform_args = ["-platform_version", "tvos", "16.0", "18.0"]
        elif sys_key == "macos":
            target_triple = "arm64-apple-macos14.0"
            platform_args = ["-platform_version", "macos", "14.0", "15.0"]
        else:
            target_triple = "arm64-apple-ios16.0"
            platform_args = ["-platform_version", "ios", "16.0", "18.0"]

        obj_file = build_dir / "guest_uitree_probe.o"
        out_dylib = exe_dir / UITREE_PROBE_DYLIB_NAME
        exe_dir.mkdir(parents=True, exist_ok=True)

        subprocess.run(
            [
                clang_bin,
                f"--target={target_triple}",
                "-nostdinc",
                "-fno-stack-protector",
                "-fPIC",
                "-O2",
                "-c",
                str(probe_c),
                "-o",
                str(obj_file),
            ],
            check=True,
        )
        lld_prefix = (
            [lld_bin]
            if "ld64" in Path(lld_bin).name.lower()
            else [lld_bin, "-flavor", "darwin"]
        )
        subprocess.run(
            [
                *lld_prefix,
                "-dylib",
                "-arch",
                "arm64",
                *platform_args,
                "-install_name",
                UITREE_PROBE_INSTALL_NAME,
                "-syslibroot",
                str(stub_dir),
                f"-L{stub_dir}",
                "-lSystem.B",
                "-lobjc.A",
                "-o",
                str(out_dylib),
                str(obj_file),
            ],
            check=True,
        )
        try:
            os.chmod(out_dylib, 0o755)
        except OSError:
            pass

        rcodesign_bin = ensure_rcodesign(work_dir)
        subprocess.run([str(rcodesign_bin), "sign", str(out_dylib)], check=True)

        lc_injected = False
        if exe_path.is_file():
            lc_injected = inject_macho_load_weak_dylib(exe_path, UITREE_PROBE_INSTALL_NAME)

        return {
            "probe_dylib_host": str(out_dylib),
            "lc_injected": lc_injected,
            "executable_path": str(exe_path),
        }
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)


def _sign_staged_app_for_boot(
    staged_app_dir: Path,
    work_dir: Path,
    *,
    bundle_id: str,
    app_groups: Sequence[str],
) -> None:
    """Always re-sign staged app bottom-up with IDROIDAPPS.<bundle_id> entitlements on POSIX hosts."""
    if not _is_posix_host():
        return

    def _safe_chmod(path: Path, mode: int) -> None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass

    _safe_chmod(staged_app_dir.parent, 0o755)
    _safe_chmod(staged_app_dir, 0o755)

    info = _read_app_info_plist(staged_app_dir)
    exec_name = str(info.get("CFBundleExecutable") or "").strip()
    if exec_name and (staged_app_dir / exec_name).is_file():
        _safe_chmod(staged_app_dir / exec_name, 0o755)

    frameworks_dir = staged_app_dir / "Frameworks"
    if frameworks_dir.is_dir():
        _safe_chmod(frameworks_dir, 0o755)
        for dylib in frameworks_dir.rglob("*.dylib"):
            if not dylib.is_symlink() and dylib.is_file():
                _safe_chmod(dylib, 0o755)
        for fw in sorted(frameworks_dir.glob("*.framework")):
            if fw.is_dir():
                _safe_chmod(fw, 0o755)
                fw_info = _read_app_info_plist(fw)
                fw_exec = str(fw_info.get("CFBundleExecutable") or fw.stem).strip()
                if fw_exec and (fw / fw_exec).is_file():
                    _safe_chmod(fw / fw_exec, 0o755)

    plugins_dir = staged_app_dir / "PlugIns"
    if plugins_dir.is_dir():
        _safe_chmod(plugins_dir, 0o755)
        for appex in sorted(plugins_dir.glob("*.appex")):
            if appex.is_dir():
                _safe_chmod(appex, 0o755)
                ext_info = _read_app_info_plist(appex)
                ext_exec = str(ext_info.get("CFBundleExecutable") or appex.stem).strip()
                if ext_exec and (appex / ext_exec).is_file():
                    _safe_chmod(appex / ext_exec, 0o755)

    clean_groups = [g.strip() for g in app_groups if g.strip()]

    def _build_entitlements(app_bid: str) -> dict[str, Any]:
        ent: dict[str, Any] = {
            "application-identifier": f"IDROIDAPPS.{app_bid}",
            "keychain-access-groups": [f"IDROIDAPPS.{app_bid}"],
        }
        if clean_groups:
            ent["com.apple.security.application-groups"] = list(clean_groups)
        return ent

    rcodesign_bin = ensure_rcodesign(work_dir)
    tmp_ent_dir = Path(tempfile.mkdtemp(prefix="idroid-app-ent-"))
    register_scrub_path(tmp_ent_dir, work_dir=work_dir)
    try:
        # 0. Sign any root or Contents/MacOS helper/probe *.dylib before signing bundle.
        for root_dylib in sorted(staged_app_dir.glob("*.dylib")) + sorted((staged_app_dir / "Contents" / "MacOS").glob("*.dylib")):
            if not root_dylib.is_symlink() and root_dylib.is_file():
                _safe_chmod(root_dylib, 0o755)
                subprocess.run([str(rcodesign_bin), "sign", str(root_dylib)], check=True)

        # 1. Sign nested Frameworks/*.dylib (deepest first).
        if frameworks_dir.is_dir():
            dylibs = sorted(
                (p for p in frameworks_dir.rglob("*.dylib") if not p.is_symlink() and p.is_file()),
                key=lambda p: (len(p.parts), str(p)),
                reverse=True,
            )
            for dylib in dylibs:
                subprocess.run([str(rcodesign_bin), "sign", str(dylib)], check=True)

            # 2. Sign nested Frameworks/*.framework.
            for fw in sorted(frameworks_dir.glob("*.framework")):
                if fw.is_dir():
                    subprocess.run([str(rcodesign_bin), "sign", str(fw)], check=True)

        # 3. Sign PlugIns/*.appex with IDROIDAPPS.<ext_bid> entitlements.
        if plugins_dir.is_dir():
            for appex in sorted(plugins_dir.glob("*.appex")):
                if not appex.is_dir():
                    continue
                ext_info = _read_app_info_plist(appex)
                ext_bid = str(ext_info.get("CFBundleIdentifier") or f"{bundle_id}.{appex.stem}")
                ext_ent = tmp_ent_dir / f"{appex.stem}.entitlements.plist"
                ext_ent.write_bytes(plistlib.dumps(_build_entitlements(ext_bid), fmt=plistlib.FMT_XML))
                subprocess.run(
                    [
                        str(rcodesign_bin),
                        "sign",
                        "--entitlements-xml-path",
                        str(ext_ent),
                        str(appex),
                    ],
                    check=True,
                )

        # 4. Sign main .app with IDROIDAPPS.<bundle_id> entitlements.
        main_ent = tmp_ent_dir / "main.entitlements.plist"
        main_ent.write_bytes(plistlib.dumps(_build_entitlements(bundle_id), fmt=plistlib.FMT_XML))
        subprocess.run(
            [
                str(rcodesign_bin),
                "sign",
                "--entitlements-xml-path",
                str(main_ent),
                str(staged_app_dir),
            ],
            check=True,
        )
    finally:
        shutil.rmtree(tmp_ent_dir, ignore_errors=True)


def stage_boot_guest_plan(
    root_dir: Path,
    work_dir: Path,
    *,
    system: str,
    fwprep_path: Path,
    ikernel_path: Path | None = None,
    app_path: str = "",
    bundle_id: str = "",
    app_groups: Sequence[str] = (),
    gps_lat: str = "",
    gps_lon: str = "",
    clipboard_text: str = "",
    compile_helper: bool | None = None,
    inject_ui_probe: bool | None = None,
) -> dict[str, Any]:
    """Stage app bundle, boot-plan.env, clipboard, and optional idroid-installd helper in root_dir."""
    sys_key = system.strip().lower()
    idroid_var_dir = root_dir / "private" / "var" / "idroid"
    idroid_var_dir.mkdir(parents=True, exist_ok=True)

    # Clear stale readiness markers and diagnostic logs from any previous boot in this rootfs.
    for stale_name in ("boot-ready", "home-ready", "install-diag.log", "ui-tree.json"):
        stale = idroid_var_dir / stale_name
        if stale.exists():
            try:
                stale.unlink()
            except OSError:
                pass

    resolved_bundle_id = bundle_id.strip()
    staged_app_host: Path | None = None
    staged_app_guest = ""
    app_name = ""
    skipped_watchos_ios_app = False
    probe_dylib_guest = ""
    probe_lc_injected = False

    if app_path.strip():
        app_src = Path(app_path.strip()).resolve()
        if not app_src.exists():
            raise FileNotFoundError(f"app-path not found: {app_src}")

        if sys_key == "macos":
            staged_parent = root_dir / "Applications"
            extracted = _extract_app_bundle(app_src, staged_parent)
            staged_app_host = extracted
            app_name = extracted.name
            staged_app_guest = f"/Applications/{app_name}"
        elif sys_key == "watchos":
            probe_dir = Path(tempfile.mkdtemp(prefix="idroid-watch-probe-"))
            try:
                extracted = _extract_app_bundle(app_src, probe_dir)
                info = _read_app_info_plist(extracted)
                if _is_ios_only_bundle_for_watchos(info):
                    print(
                        f"[boot-and-test] Skipping iOS app bundle '{extracted.name}' on watchOS runtime.",
                        flush=True,
                    )
                    skipped_watchos_ios_app = True
                else:
                    dest_dir = idroid_var_dir / "staged"
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    target = dest_dir / extracted.name
                    if target.exists():
                        shutil.rmtree(target)
                    shutil.move(str(extracted), str(target))
                    staged_app_host = target
                    app_name = target.name
                    staged_app_guest = f"/private/var/idroid/staged/{app_name}"
            finally:
                shutil.rmtree(probe_dir, ignore_errors=True)
        else:
            staged_parent = idroid_var_dir / "staged"
            extracted = _extract_app_bundle(app_src, staged_parent)
            staged_app_host = extracted
            app_name = extracted.name
            staged_app_guest = f"/private/var/idroid/staged/{app_name}"

        if staged_app_host is not None:
            info = _read_app_info_plist(staged_app_host)
            if not resolved_bundle_id:
                resolved_bundle_id = str(info.get("CFBundleIdentifier") or "").strip()
            exec_name = str(info.get("CFBundleExecutable") or "").strip()
            if exec_name and (staged_app_host / exec_name).is_file():
                try:
                    os.chmod(staged_app_host / exec_name, 0o755)
                except OSError:
                    pass
            should_probe = (
                inject_ui_probe
                if inject_ui_probe is not None
                else (_is_posix_host() and sys_key in ("ios", "ipados", "tvos", "macos") and (root_dir / "System" / "Library" / "xpc" / "launchd.plist").is_file())
            )
            if should_probe:
                probe_res = compile_and_inject_guest_uitree_probe(
                    staged_app_host,
                    work_dir,
                    system=sys_key,
                )
                probe_lc_injected = bool(probe_res["lc_injected"])
                if sys_key == "macos":
                    probe_dylib_guest = f"{staged_app_guest}/Contents/MacOS/{UITREE_PROBE_DYLIB_NAME}"
                else:
                    probe_dylib_guest = f"{staged_app_guest}/{UITREE_PROBE_DYLIB_NAME}"
            _sign_staged_app_for_boot(
                staged_app_host,
                work_dir,
                bundle_id=resolved_bundle_id or staged_app_host.stem,
                app_groups=app_groups,
            )

    clean_groups = [g.strip() for g in app_groups if g.strip()]
    plan_lines = [
        f"BUNDLE_ID={resolved_bundle_id}",
        f"STAGED_APP={staged_app_guest}",
        f"APP_NAME={app_name}",
        f"APP_GROUPS={','.join(clean_groups)}",
        f"GPS_LAT={gps_lat.strip()}",
        f"GPS_LON={gps_lon.strip()}",
        f"CLIPBOARD_TEXT={clipboard_text.replace(chr(10), ' ').replace(chr(13), ' ')}",
        f"UI_PROBE_DYLIB={probe_dylib_guest}",
    ]
    boot_plan_path = idroid_var_dir / "boot-plan.env"
    boot_plan_path.write_text("\n".join(plan_lines) + "\n", encoding="utf-8", newline="\n")

    clipboard_path: Path | None = None
    if clipboard_text:
        clipboard_path = (
            root_dir / "private" / "var" / "mobile" / "Library" / "Caches" / "idroid-clipboard.txt"
        )
        clipboard_path.parent.mkdir(parents=True, exist_ok=True)
        clipboard_path.write_text(clipboard_text, encoding="utf-8")

    extra_env: dict[str, str] = {}
    if clipboard_text:
        extra_env["IDROID_CLIPBOARD_TEXT"] = clipboard_text
    if gps_lat.strip():
        extra_env["IDROID_GPS_LAT"] = gps_lat.strip()
    if gps_lon.strip():
        extra_env["IDROID_GPS_LON"] = gps_lon.strip()
    if probe_dylib_guest and not probe_lc_injected:
        extra_env["DYLD_INSERT_LIBRARIES"] = probe_dylib_guest

    should_compile = (
        compile_helper
        if compile_helper is not None
        else (
            _is_posix_host()
            and sys_key in ("ios", "ipados", "tvos")
            and (root_dir / "System" / "Library" / "xpc" / "launchd.plist").is_file()
        )
    )

    helper_installed = False
    if should_compile:
        _compile_and_install_guest_boot_helper(
            root_dir,
            work_dir,
            system=sys_key,
            fwprep_path=fwprep_path,
            ikernel_path=ikernel_path,
        )
        helper_installed = True

    return {
        "bundle_id": resolved_bundle_id,
        "staged_app_host": str(staged_app_host) if staged_app_host else "",
        "staged_app_guest": staged_app_guest,
        "app_name": app_name,
        "app_groups": clean_groups,
        "boot_plan_path": str(boot_plan_path),
        "clipboard_path": str(clipboard_path) if clipboard_path else "",
        "extra_env": extra_env,
        "helper_installed": helper_installed,
        "skipped_watchos_ios_app": skipped_watchos_ios_app,
        "ui_probe_dylib_guest": probe_dylib_guest,
        "ui_probe_lc_injected": probe_lc_injected,
    }


def _allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _format_os_log_tail(
    os_log_lines: Sequence[str] | None,
    max_lines: int = 30,
) -> str:
    if not os_log_lines:
        return ""
    tail = "".join(os_log_lines[-max_lines:]).strip()
    if not tail:
        return ""
    return f"\n--- Guest os_log tail (last {min(len(os_log_lines), max_lines)} lines) ---\n{tail}"


def _wait_for_panel_port(
    port: int,
    proc: subprocess.Popen,
    timeout: float,
    *,
    os_log_lines: Sequence[str] | None = None,
) -> None:
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            tail = _format_os_log_tail(os_log_lines)
            raise RuntimeError(
                f"ikernel guest exited prematurely (code {rc}) before panel port {port} became ready.{tail}"
            )
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return
        except OSError:
            time.sleep(0.5)
    tail = _format_os_log_tail(os_log_lines)
    raise TimeoutError(
        f"Timed out waiting for iDroid panel server on 127.0.0.1:{port} after {timeout:.1f}s.{tail}"
    )


def _wait_for_boot_ready(
    root_dir: Path,
    proc: subprocess.Popen,
    timeout: float,
    *,
    os_log_lines: Sequence[str] | None = None,
) -> bool:
    ready_file = root_dir / "private" / "var" / "idroid" / "boot-ready"
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        if ready_file.is_file():
            return True
        rc = proc.poll()
        if rc is not None:
            tail = _format_os_log_tail(os_log_lines)
            raise RuntimeError(
                f"ikernel guest exited prematurely (code {rc}) before guest boot-ready signal.{tail}"
            )
        time.sleep(0.5)
    diag_file = root_dir / "private" / "var" / "idroid" / "install-diag.log"
    diag_suffix = ""
    if diag_file.is_file():
        try:
            diag_text = diag_file.read_text(encoding="utf-8", errors="replace").strip()
            if diag_text:
                diag_suffix = f"\n--- Guest install-diag.log ---\n{diag_text}\n--- End install-diag.log ---"
        except OSError:
            pass
    print(
        f"[boot-and-test] Warning: timed out waiting for {ready_file}; continuing with ui-script.{diag_suffix}",
        flush=True,
    )
    return False


def run_boot_and_test(
    *,
    system: str = "ios",
    device_model: str = "",
    dynamic_island: str = "auto",
    ipsw_url: str = "",
    app_path: str = "",
    bundle_id: str = "",
    app_groups: str = "",
    gpu_record: bool = True,
    gps_lat: str = "",
    gps_lon: str = "",
    clipboard_text: str = "",
    inject_ui_probe: bool = True,
    ui_script: str = "",
    verify_non_blank_screen: bool = False,
    blank_screen_max_dominant: float = 0.985,
    verify_non_silent_audio: bool = False,
    audio_rms_threshold: float = 0.002,
    dsym_path: str = "",
    output_dir: str | Path = "idroid-test-artifacts",
    cache_ikernel: bool = True,
    ikernel_cache_dir: str = "",
    rootfs_cache_read_url: str = "",
    rootfs_cache_write_url: str = "",
    rootfs_cache_headers: str = "",
    free_disk_space: bool = True,
    timeout_minutes: float = 30.0,
    work_dir: str | Path = "/tmp/idroid-work",
    summary_path: str | Path | None = None,
    staged_env: RuntimeEnvironment | None = None,
) -> dict[str, Any]:
    """Boot headless Apple OS in iDroid, stage guest plan, execute UI script, check audio & crashes."""
    sys_key, model, profile = get_system_profile(system, device_model)
    should_enable_dynamic_island(dynamic_island, model)
    actions = parse_ui_script(ui_script) if ui_script.strip() else []
    parsed_groups = parse_app_groups_input(app_groups) if app_groups.strip() else []
    logical_size: tuple[int, int] = tuple(profile.get("logical_size", (390, 844)))
    scale = int(profile.get("scale", 3))

    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    os_log_path = out_dir / "os_log.txt"

    is_real_boot = staged_env is None
    if is_real_boot:
        reclaimed = reclaim_disk_space(enabled=free_disk_space)
        if reclaimed:
            print(
                f"[runtime_testing] Reclaimed runner directories: {', '.join(reclaimed)}",
                flush=True,
            )

    env = staged_env or stage_runtime_rootfs(
        work_dir=work_dir,
        system=sys_key,
        device_model=model,
        ipsw_url=ipsw_url,
        cache_ikernel=cache_ikernel,
        ikernel_cache_dir=ikernel_cache_dir,
        rootfs_cache_read_url=rootfs_cache_read_url,
        rootfs_cache_write_url=rootfs_cache_write_url,
        rootfs_cache_headers=rootfs_cache_headers,
        prune_windowserver=False,
    )

    plan = stage_boot_guest_plan(
        env.root_dir,
        env.work_dir,
        system=sys_key,
        fwprep_path=env.fwprep_path,
        ikernel_path=env.ikernel_path,
        app_path=app_path,
        bundle_id=bundle_id,
        app_groups=parsed_groups,
        gps_lat=gps_lat,
        gps_lon=gps_lon,
        clipboard_text=clipboard_text,
        compile_helper=None if is_real_boot else False,
        inject_ui_probe=inject_ui_probe if is_real_boot else False,
    )

    if gpu_record:
        print(GPU_RECORD_SCOPE_NOTE, flush=True)

    panel_port = _allocate_free_port()
    boot_cmd = build_boot_ikernel_command(
        env.ikernel_path,
        env.root_dir,
        system=sys_key,
        device_model=model,
        dynamic_island=dynamic_island,
        gpu_record=gpu_record,
        panel_port=panel_port,
        proxy_env=env.proxy_env,
        extra_env=plan["extra_env"],
    )

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "bufsize": 1,
    }
    if _is_posix_host():
        popen_kwargs["start_new_session"] = True

    os_log_lines: list[str] = []
    boot_proc = subprocess.Popen(boot_cmd, **popen_kwargs)
    pgid = os.getpgid(boot_proc.pid) if _is_posix_host() else boot_proc.pid
    register_guest_process(pid=boot_proc.pid, pgid=pgid, work_dir=env.work_dir)

    def _pump_os_log() -> None:
        assert boot_proc.stdout is not None
        for line in iter(boot_proc.stdout.readline, ""):
            os_log_lines.append(line)
        boot_proc.stdout.close()

    log_thread = threading.Thread(target=_pump_os_log, daemon=True)
    log_thread.start()

    screenshot_paths: list[str] = []
    audio_paths: list[str] = []
    visual_checks: list[dict[str, Any]] = []
    visual_failed = False
    deadline = time.monotonic() + max(5.0, float(timeout_minutes) * 60.0)
    panel_env = build_panel_env(panel_port)

    try:
        panel_script = (
            env.panel_script
            or _resolve_panel_script(env.work_dir, env.ikernel_path)
            or (env.work_dir / "iDroid-src" / "tools" / "panel.py")
        )

        if is_real_boot:
            remaining = deadline - time.monotonic()
            _wait_for_panel_port(
                panel_port,
                boot_proc,
                timeout=min(180.0, max(5.0, remaining * 0.5)),
                os_log_lines=os_log_lines,
            )
            if plan["helper_installed"]:
                remaining = deadline - time.monotonic()
                _wait_for_boot_ready(
                    env.root_dir,
                    boot_proc,
                    timeout=min(150.0, max(5.0, remaining * 0.6)),
                    os_log_lines=os_log_lines,
                )
            if panel_script.is_file():
                subprocess.run(
                    [sys.executable, str(panel_script), "wake"],
                    env=panel_env,
                    check=False,
                    timeout=min(30.0, max(5.0, deadline - time.monotonic())),
                )

        from src.visual_regression import (
            compare_png_visual_diff,
            expand_type_text_to_keys,
            load_guest_ui_tree,
            resolve_ui_tree_element_center,
            verify_non_blank_png,
        )

        for action in actions:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"boot-and-test exceeded timeout ({timeout_minutes} minutes)")
            if action.kind == "wait":
                time.sleep(min(float(action.args[0]), remaining))
                continue
            if action.kind == "type":
                for key_tok in expand_type_text_to_keys(action.args[0]):
                    key_cmd = build_panel_command(
                        panel_script,
                        UiAction(kind="key", args=(key_tok,), line_number=action.line_number),
                        out_dir,
                        logical_size=logical_size,
                        scale=scale,
                    )
                    subprocess.run(key_cmd, env=panel_env, check=True, timeout=max(2.0, deadline - time.monotonic()))
                continue
            if action.kind == "open-url":
                req_dir = env.root_dir / "private" / "var" / "idroid"
                req_dir.mkdir(parents=True, exist_ok=True)
                tmp_req = req_dir / "cmd-request.env.part"
                tmp_req.write_text(f"OPEN_URL={action.args[0]}\n", encoding="utf-8")
                tmp_req.replace(req_dir / "cmd-request.env")
                time.sleep(min(0.4, remaining))
                continue
            if action.kind == "dump-ui":
                out_name = Path(action.args[0]).name if action.args else "ui-tree.json"
                tree_obj = load_guest_ui_tree(env.root_dir) or {"windows": []}
                (out_dir / out_name).write_text(json.dumps(tree_obj, indent=2) + "\n", encoding="utf-8")
                continue
            if action.kind in ("wait-text", "assert-text", "tap-text"):
                query_str = action.args[0]
                wait_limit = float(action.args[1]) if (action.kind == "wait-text" and len(action.args) == 2) else (
                    10.0 if action.kind == "wait-text" else 0.0
                )
                poll_end = time.monotonic() + min(wait_limit, remaining)
                hit_elem = None
                while True:
                    tree_obj = load_guest_ui_tree(env.root_dir)
                    if tree_obj is not None:
                        hit_elem = resolve_ui_tree_element_center(tree_obj, query_str)
                    if hit_elem is not None or time.monotonic() >= poll_end:
                        break
                    time.sleep(0.25)
                if hit_elem is None:
                    visual_failed = True
                    visual_checks.append(
                        {"kind": action.kind, "query": query_str, "passed": False, "error": f"UI text {query_str!r} not found"}
                    )
                    continue
                visual_checks.append({"kind": action.kind, "query": query_str, "passed": True, "center": [hit_elem[0], hit_elem[1]]})
                if action.kind == "tap-text":
                    tap_cmd = build_panel_command(
                        panel_script,
                        UiAction(kind="tap", args=(str(hit_elem[0]), str(hit_elem[1])), line_number=action.line_number),
                        out_dir,
                        logical_size=logical_size,
                        scale=scale,
                    )
                    subprocess.run(tap_cmd, env=panel_env, check=True, timeout=max(2.0, deadline - time.monotonic()))
                continue
            if action.kind == "assert-non-blank":
                shot_file = out_dir / Path(action.args[0]).name
                if not shot_file.is_file():
                    shot_cmd = build_panel_command(
                        panel_script,
                        UiAction(kind="shot", args=(shot_file.name,), line_number=action.line_number),
                        out_dir,
                        logical_size=logical_size,
                        scale=scale,
                    )
                    subprocess.run(shot_cmd, env=panel_env, check=True, timeout=remaining)
                    screenshot_paths.append(str(shot_file))
                max_dom = float(action.args[1]) if len(action.args) == 2 else blank_screen_max_dominant
                nb_res = verify_non_blank_png(shot_file, max_dominant_ratio=max_dom)
                nb_res["kind"] = "assert-non-blank"
                visual_checks.append(nb_res)
                if not nb_res["passed"]:
                    visual_failed = True
                continue
            if action.kind == "assert-shot":
                act_file = out_dir / Path(action.args[0]).name
                if not act_file.is_file():
                    shot_cmd = build_panel_command(
                        panel_script,
                        UiAction(kind="shot", args=(act_file.name,), line_number=action.line_number),
                        out_dir,
                        logical_size=logical_size,
                        scale=scale,
                    )
                    subprocess.run(shot_cmd, env=panel_env, check=True, timeout=remaining)
                    screenshot_paths.append(str(act_file))
                base_file = Path(action.args[1])
                if not base_file.is_absolute() and not base_file.is_file():
                    base_file = out_dir / base_file.name
                max_diff = float(action.args[2]) if len(action.args) == 3 else 0.02
                diff_png = out_dir / f"{act_file.stem}-diff.png"
                diff_res = compare_png_visual_diff(
                    act_file,
                    base_file,
                    max_diff_ratio=max_diff,
                    diff_out_path=diff_png,
                )
                diff_res["kind"] = "assert-shot"
                visual_checks.append(diff_res)
                if not diff_res["passed"]:
                    visual_failed = True
                continue

            panel_cmd = build_panel_command(
                panel_script,
                action,
                out_dir,
                logical_size=logical_size,
                scale=scale,
            )
            subprocess.run(panel_cmd, env=panel_env, check=True, timeout=remaining)
            if action.kind == "shot":
                screenshot_paths.append(str(out_dir / Path(action.args[0]).name))
            elif action.kind == "listen":
                audio_paths.append(str(out_dir / Path(action.args[1]).name))
    finally:
        _kill_proc_group(boot_proc)
        log_thread.join(timeout=2.0)
        os_log_text = "".join(os_log_lines)
        try:
            os_log_path.write_text(os_log_text, encoding="utf-8")
        except OSError:
            pass
        guest_diag_path = env.root_dir / "private" / "var" / "idroid" / "install-diag.log"
        out_diag_path = out_dir / "install-diag.log"
        if guest_diag_path.is_file():
            try:
                diag_text = guest_diag_path.read_text(encoding="utf-8", errors="replace")
                out_diag_path.write_text(diag_text, encoding="utf-8")
                print(
                    f"--- Guest install-diag.log ---\n{diag_text.rstrip()}\n--- End install-diag.log ---",
                    flush=True,
                )
            except OSError:
                pass

    # Crash detection & symbolication
    guest_crash_text = _collect_guest_crash_logs(env.root_dir)
    crash_detected = bool(guest_crash_text.strip()) or detect_crash_in_text(os_log_text)
    symbolicated_summary = ""
    if crash_detected:
        symbolicated_summary = symbolicate_crash_log(
            guest_crash_text or os_log_text,
            dsym_path=dsym_path.strip() or None,
            idroid_sym_script=env.sym_script,
            summary_path=summary_path,
        )

    # Optional non-silent WAV audio RMS check
    latest_audio = audio_paths[-1] if audio_paths else ""
    audio_check: dict[str, Any] | None = None
    audio_failed = False
    if verify_non_silent_audio:
        if not latest_audio or not Path(latest_audio).is_file():
            audio_failed = True
            audio_check = {
                "passed": False,
                "error": "verify-non-silent-audio is true, but no .wav audio file was captured via 'listen'",
            }
        else:
            audio_check = verify_wav_non_silent(latest_audio, threshold=audio_rms_threshold)
            audio_failed = not audio_check["passed"]

    if verify_non_blank_screen:
        from src.visual_regression import verify_non_blank_png

        latest_shot = screenshot_paths[-1] if screenshot_paths else ""
        if not latest_shot or not Path(latest_shot).is_file():
            visual_failed = True
            visual_checks.append(
                {
                    "kind": "verify-non-blank-screen",
                    "passed": False,
                    "error": "verify-non-blank-screen is true, but no PNG screenshot was captured via 'shot'",
                }
            )
        else:
            nb_auto = verify_non_blank_png(latest_shot, max_dominant_ratio=blank_screen_max_dominant)
            nb_auto["kind"] = "verify-non-blank-screen"
            visual_checks.append(nb_auto)
            if not nb_auto["passed"]:
                visual_failed = True

    exit_code = 0
    if crash_detected:
        sys.stderr.write("[boot-and-test] ERROR: Guest application crash detected.\n")
        exit_code = 1
    if audio_failed:
        sys.stderr.write(
            f"[boot-and-test] ERROR: Audio non-silence check failed: {audio_check}\n"
        )
        exit_code = 1
    if visual_failed:
        sys.stderr.write(
            f"[boot-and-test] ERROR: Visual health / regression check failed: {visual_checks}\n"
        )
        exit_code = 1

    out_diag_path = out_dir / "install-diag.log"
    return {
        "exit_code": exit_code,
        "screenshot_paths": screenshot_paths,
        "audio_path": latest_audio,
        "os_log_path": str(os_log_path),
        "install_diag_path": str(out_diag_path) if out_diag_path.is_file() else "",
        "crash_detected": crash_detected,
        "symbolicated_summary": symbolicated_summary,
        "audio_check": audio_check,
        "visual_checks": visual_checks,
        "boot_plan": plan,
    }


def _enforce_arm64_runtime_host() -> None:
    arch = get_host_arch()
    if arch not in ("aarch64", "arm64"):
        sys.stderr.write(
            f"ERROR: Unsupported host architecture '{arch}'. iDroid executes unmodified "
            "ARM64 Apple binaries directly without CPU emulation.\n"
            "  - In GitHub Actions: set `runs-on: ubuntu-24.04-arm`\n"
            "  - On x86_64 hosts: use `ShintoKosei/apple-cross-action` (`apple-cross`) to cross-compile,\n"
            "    and dispatch real Apple OS testing via `apple-cross remote-test` onto free `ubuntu-24.04-arm` runners.\n"
        )
        raise SystemExit(1)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    mode = args[0].strip().lower() if args else ""
    if mode not in ("test-binary", "boot-and-test"):
        sys.stderr.write("Usage: python3 -m src.runtime_testing <test-binary|boot-and-test>\n")
        return 2

    enforce_apple_license(get_input("accept-apple-license", "false"))
    _enforce_arm64_runtime_host()

    if mode == "test-binary":
        binary_path = get_input("binary-path", "")
        if not binary_path:
            sys.stderr.write("ERROR: 'binary-path' input is required for test-binary.\n")
            return 1
        result = run_test_binary(
            binary_path=binary_path,
            binary_args=get_input("binary-args", ""),
            env_vars=get_input("env-vars", ""),
            dsym_path=get_input("dsym-path", ""),
            system=get_input("system", "macos"),
            ipsw_url=get_input("ipsw-url", ""),
            cache_ikernel=get_bool_input("cache-ikernel", default=True),
            ikernel_cache_dir=get_input("ikernel-cache-dir", ""),
            rootfs_cache_read_url=get_input("rootfs-cache-read-url", ""),
            rootfs_cache_write_url=get_input("rootfs-cache-write-url", ""),
            rootfs_cache_headers=get_input("rootfs-cache-headers", ""),
            free_disk_space=get_bool_input("free-disk-space", default=True),
            nano_rootfs=get_bool_input("nano-rootfs", default=False),
            timeout_minutes=float(get_input("timeout-minutes", "15")),
            work_dir=get_input("work-dir", "/tmp/idroid-work"),
        )
        set_github_output("exit-code", str(result["exit_code"]))
        set_github_output("log-path", str(result["log_path"]))
        set_github_output("symbolicated-summary", str(result["symbolicated_summary"]))
        return int(result["exit_code"])

    result = run_boot_and_test(
        system=get_input("system", "ios"),
        device_model=get_input("device-model", ""),
        dynamic_island=get_input("dynamic-island", "auto"),
        ipsw_url=get_input("ipsw-url", ""),
        app_path=get_input("app-path", ""),
        bundle_id=get_input("bundle-id", ""),
        app_groups=get_input("app-groups", ""),
        gpu_record=get_bool_input("gpu-record", default=True),
        gps_lat=get_input("gps-lat", ""),
        gps_lon=get_input("gps-lon", ""),
        clipboard_text=get_input("clipboard-text", ""),
        inject_ui_probe=get_bool_input("inject-ui-probe", default=True),
        ui_script=get_input("ui-script", ""),
        verify_non_blank_screen=get_bool_input("verify-non-blank-screen", default=False),
        blank_screen_max_dominant=float(get_input("blank-screen-max-dominant", "0.985")),
        verify_non_silent_audio=get_bool_input("verify-non-silent-audio", default=False),
        audio_rms_threshold=float(get_input("audio-rms-threshold", "0.002")),
        dsym_path=get_input("dsym-path", ""),
        output_dir=get_input("output-dir", "idroid-test-artifacts"),
        cache_ikernel=get_bool_input("cache-ikernel", default=True),
        ikernel_cache_dir=get_input("ikernel-cache-dir", ""),
        rootfs_cache_read_url=get_input("rootfs-cache-read-url", ""),
        rootfs_cache_write_url=get_input("rootfs-cache-write-url", ""),
        rootfs_cache_headers=get_input("rootfs-cache-headers", ""),
        free_disk_space=get_bool_input("free-disk-space", default=True),
        timeout_minutes=float(get_input("timeout-minutes", "30")),
        work_dir=get_input("work-dir", "/tmp/idroid-work"),
    )
    set_github_output("screenshot-paths", "\n".join(result["screenshot_paths"]))
    set_github_output("audio-path", str(result["audio_path"]))
    set_github_output("os-log-path", str(result["os_log_path"]))
    set_github_output("crash-detected", "true" if result["crash_detected"] else "false")
    set_github_output("symbolicated-summary", str(result["symbolicated_summary"]))
    set_github_output("visual-checks-json", json.dumps(result["visual_checks"]))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
