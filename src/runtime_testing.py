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
from src.preflight import (
    enforce_apple_license,
    get_bool_input,
    get_host_arch,
    get_input,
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
    build_idroid_binaries,
    collect_proxy_env,
    parse_headers_input,
    prune_headless_launchd_plist,
    sync_host_certificates_and_network,
    unpack_macos_rootfs,
)

SUPPORTED_TEST_BINARY_SYSTEMS = ("macos", "ios")
SUPPORTED_BOOT_SYSTEMS = ("ios", "ipados", "watchos", "tvos", "macos")
ALLOWED_DYNAMIC_ISLAND_MODES = ("auto", "always", "never")

SYSTEM_PROFILES: dict[str, dict[str, Any]] = {
    "ios": {
        "default_device_model": "iPhone14,7",
        "os_label": "iOS",
        "approx_image_gb": 7.5,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "ipados": {
        "default_device_model": "iPad13,18",
        "os_label": "iPadOS",
        "approx_image_gb": 8.0,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "watchos": {
        "default_device_model": "Watch7,1",
        "os_label": "watchOS",
        "approx_image_gb": 5.0,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "tvos": {
        "default_device_model": "AppleTV14,1",
        "os_label": "tvOS",
        "approx_image_gb": 5.5,
        "ipsw_catalog_url": "https://api.ipsw.me/v4/device/{model}?type=ipsw",
        "headless_prune_windowserver": False,
    },
    "macos": {
        "default_device_model": DEFAULT_MACOS_DEVICE,
        "os_label": "macOS",
        "approx_image_gb": 13.5,
        "default_ipsw_url": DEFAULT_MACOS_IPSW_URL,
        "default_ipsw_members": DEFAULT_MACOS_IPSW_MEMBERS,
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
    "[boot-and-test] --gpu-record enabled: iDroid virtual Metal command stubbing "
    "runs UI/CoreAnimation rendering via CPU software rasterization on headless "
    "Linux ARM64 cloud runners (hardware GPU Metal shaders are stubbed)."
)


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


def get_system_profile(system: str, device_model: str = "") -> tuple[str, str, dict[str, Any]]:
    """Validate target Apple OS system and resolve effective device model."""
    sys_key = system.strip().lower()
    if sys_key not in SYSTEM_PROFILES:
        raise ValueError(
            f"Unsupported system '{system}'. Allowed: {', '.join(SUPPORTED_BOOT_SYSTEMS)}."
        )
    profile = SYSTEM_PROFILES[sys_key]
    model = device_model.strip() or str(profile["default_device_model"])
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
    """Resolve an official Apple CDN Restore IPSW URL for the requested system/device."""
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


def _default_ikernel_cache_dir() -> Path | None:
    tool_cache = os.environ.get("RUNNER_TOOL_CACHE", "").strip()
    if not tool_cache:
        return None
    return Path(tool_cache) / "idroid" / IDROID_COMMIT / "aarch64"


def resolve_or_build_idroid(
    work_dir: Path,
    *,
    cache_ikernel: bool = True,
    ikernel_cache_dir: str = "",
) -> tuple[Path, Path]:
    """Reuse cached GPL-3.0 ikernel/fwprep binaries when present, else build natively."""
    cache_dir: Path | None = None
    if ikernel_cache_dir.strip():
        cache_dir = Path(ikernel_cache_dir.strip()).resolve()
    elif cache_ikernel:
        cache_dir = _default_ikernel_cache_dir()

    if cache_dir is not None:
        cached_ikernel = cache_dir / "ikernel"
        cached_fwprep = cache_dir / "fwprep"
        if cached_ikernel.is_file() and cached_fwprep.is_file():
            print(
                f"[runtime_testing] Reusing cached GPL-3.0 iDroid binaries from {cache_dir}",
                flush=True,
            )
            return cached_ikernel, cached_fwprep

    ikernel_path, fwprep_path = build_idroid_binaries(work_dir)

    if cache_ikernel and cache_dir is not None:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ikernel_path, cache_dir / "ikernel")
            shutil.copy2(fwprep_path, cache_dir / "fwprep")
        except OSError:
            pass

    return ikernel_path, fwprep_path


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
                tf.extractall(path=root_dir, filter="data")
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


def _resolve_panel_script(work_dir: Path) -> Path | None:
    """Probe upstream iDroid tools/panel.py first, falling back to scripts/panel.py."""
    for rel in (
        Path("iDroid-src") / "tools" / "panel.py",
        Path("iDroid-src") / "scripts" / "panel.py",
    ):
        candidate = work_dir / rel
        if candidate.is_file():
            return candidate
    return None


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
) -> RuntimeEnvironment:
    """Stage minimal Apple runtime rootfs via HTTP Range IPSW (NO Xcode archive needed)."""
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
        except Exception as exc:
            print(
                f"[runtime_testing] Rootfs cache restore missed/failed ({exc}); falling back to Range IPSW",
                flush=True,
            )
            restored = False

    if not restored:
        resolved_url = resolve_ipsw_url(sys_key, model, explicit_ipsw_url=ipsw_url)
        fw_dir = wd / "firmware"
        fw_dir.mkdir(parents=True, exist_ok=True)
        remote = RemoteZip64(resolved_url)
        entries = remote.list_entries()
        requested = (
            profile.get("default_ipsw_members")
            if sys_key == "macos" and not ipsw_url.strip() and model == DEFAULT_MACOS_DEVICE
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
    if profile.get("headless_prune_windowserver"):
        prune_headless_launchd_plist(root_dir)

    panel_candidate = _resolve_panel_script(wd)
    sym_candidate = wd / "iDroid-src" / "scripts" / "sym.sh"

    return RuntimeEnvironment(
        work_dir=wd,
        root_dir=root_dir,
        ikernel_path=ikernel_path,
        fwprep_path=fwprep_path,
        system=sys_key,
        device_model=model,
        panel_script=panel_candidate,
        sym_script=sym_candidate if sym_candidate.is_file() else None,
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
    if os.name == "posix":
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
            if item.is_file() and item.suffix.lower() in (".ips", ".crash", ".log"):
                try:
                    chunks.append(item.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
    return "\n\n".join(chunks)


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

    env = staged_env or stage_runtime_rootfs(
        work_dir=work_dir,
        system=sys_key,
        ipsw_url=ipsw_url,
        cache_ikernel=cache_ikernel,
        ikernel_cache_dir=ikernel_cache_dir,
        rootfs_cache_read_url=rootfs_cache_read_url,
        rootfs_cache_write_url=rootfs_cache_write_url,
        rootfs_cache_headers=rootfs_cache_headers,
    )

    guest_bin_host = env.root_dir / "private" / "tmp" / "test-bin"
    guest_bin_host.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_bin, guest_bin_host)
    try:
        os.chmod(guest_bin_host, 0o755)
    except OSError:
        pass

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
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    output_lines: list[str] = []
    proc = subprocess.Popen(cmd, **popen_kwargs)
    pgid = os.getpgid(proc.pid) if os.name == "posix" else proc.pid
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
    """Parse multiline declarative ui-script commands for iDroid panel.py."""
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
                    f"ui-script line {line_no}: 'swipe' requires 4 or 5 args (X1 Y1 X2 Y2 [MS])"
                )
            for val in args:
                float(val)
        elif cmd == "hold":
            if len(args) != 3:
                raise ValueError(f"ui-script line {line_no}: 'hold' requires 3 args (X Y MS)")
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
        else:
            raise ValueError(
                f"ui-script line {line_no}: unsupported command '{cmd}'. "
                "Allowed: tap, swipe, hold, key, crown, wait, shot, listen."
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
    ]
    if gpu_record:
        rec_path = (
            Path(gpu_record_path)
            if gpu_record_path is not None and str(gpu_record_path).strip()
            else (root_dir.parent / "gpu-record.bin")
        )
        cmd.extend(["--gpu-record", str(rec_path)])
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


def build_install_app_command(
    fwprep_path: Path,
    root_dir: Path,
    app_or_ipa_path: Path,
    *,
    app_groups: Sequence[str] = (),
) -> list[str]:
    """Construct fwprep/guest app install command supporting --app-group shared containers."""
    cmd = [
        str(fwprep_path),
        "install-app",
        "-root",
        str(root_dir),
        "-app",
        str(app_or_ipa_path),
    ]
    for group in app_groups:
        cleaned = group.strip()
        if cleaned:
            cmd.extend(["--app-group", cleaned])
    return cmd


def build_panel_command(
    panel_script: Path,
    panel_port: int,
    action: UiAction,
    output_dir: Path,
    *,
    python_bin: str = sys.executable,
) -> list[str]:
    """Build exact panel.py CLI command for a declarative UiAction."""
    base = [python_bin, str(panel_script), "--port", str(panel_port)]
    if action.kind == "tap":
        return [*base, "tap", action.args[0], action.args[1]]
    if action.kind == "swipe":
        return [*base, "swipe", *action.args]
    if action.kind == "hold":
        return [*base, "hold", action.args[0], action.args[1], action.args[2]]
    if action.kind == "key":
        return [*base, "key", action.args[0]]
    if action.kind == "crown":
        return [*base, "crown", action.args[0]]
    if action.kind == "shot":
        out_file = output_dir / Path(action.args[0]).name
        return [*base, "shot", str(out_file)]
    if action.kind == "listen":
        out_file = output_dir / Path(action.args[1]).name
        return [*base, "listen", action.args[0], str(out_file)]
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


def _detect_bundle_id(app_or_ipa: Path) -> str:
    if app_or_ipa.is_dir():
        info_plist = app_or_ipa / "Info.plist"
        if info_plist.is_file():
            data = plistlib.loads(info_plist.read_bytes())
            return str(data.get("CFBundleIdentifier") or "").strip()
        return ""

    if app_or_ipa.is_file() and app_or_ipa.suffix.lower() in (".ipa", ".tipa", ".zip"):
        with zipfile.ZipFile(app_or_ipa, "r") as zf:
            for name in zf.namelist():
                if name.startswith("Payload/") and name.endswith(".app/Info.plist") and name.count("/") == 2:
                    data = plistlib.loads(zf.read(name))
                    return str(data.get("CFBundleIdentifier") or "").strip()
    return ""


def _allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
    ui_script: str = "",
    verify_non_silent_audio: bool = False,
    audio_rms_threshold: float = 0.002,
    dsym_path: str = "",
    output_dir: str | Path = "idroid-test-artifacts",
    cache_ikernel: bool = True,
    ikernel_cache_dir: str = "",
    rootfs_cache_read_url: str = "",
    rootfs_cache_write_url: str = "",
    rootfs_cache_headers: str = "",
    timeout_minutes: float = 30.0,
    work_dir: str | Path = "/tmp/idroid-work",
    summary_path: str | Path | None = None,
    staged_env: RuntimeEnvironment | None = None,
) -> dict[str, Any]:
    """Boot headless Apple OS in iDroid, install/launch app, execute UI script, check audio & crashes."""
    sys_key, model, _ = get_system_profile(system, device_model)
    should_enable_dynamic_island(dynamic_island, model)
    actions = parse_ui_script(ui_script) if ui_script.strip() else []
    parsed_groups = parse_app_groups_input(app_groups) if app_groups.strip() else []

    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    os_log_path = out_dir / "os_log.txt"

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
    )

    resolved_bundle_id = bundle_id.strip()
    if app_path.strip():
        app_src = Path(app_path.strip()).resolve()
        if not app_src.exists():
            raise FileNotFoundError(f"app-path not found: {app_src}")
        if not resolved_bundle_id:
            resolved_bundle_id = _detect_bundle_id(app_src)
        install_cmd = build_install_app_command(
            env.fwprep_path,
            env.root_dir,
            app_src,
            app_groups=parsed_groups,
        )
        print(f"[boot-and-test] Installing app into guest rootfs: {app_src.name}", flush=True)
        subprocess.run(install_cmd, check=True)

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
    )

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "bufsize": 1,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    os_log_lines: list[str] = []
    boot_proc = subprocess.Popen(boot_cmd, **popen_kwargs)
    pgid = os.getpgid(boot_proc.pid) if os.name == "posix" else boot_proc.pid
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
    deadline = time.monotonic() + max(5.0, float(timeout_minutes) * 60.0)

    try:
        panel_script = (
            env.panel_script
            or _resolve_panel_script(env.work_dir)
            or (env.work_dir / "iDroid-src" / "tools" / "panel.py")
        )

        if resolved_bundle_id and panel_script.is_file():
            subprocess.run(
                [sys.executable, str(panel_script), "--port", str(panel_port), "launch", resolved_bundle_id],
                check=True,
                timeout=max(5.0, deadline - time.monotonic()),
            )

        if gps_lat.strip() and gps_lon.strip() and panel_script.is_file():
            subprocess.run(
                [
                    sys.executable,
                    str(panel_script),
                    "--port",
                    str(panel_port),
                    "gps",
                    gps_lat.strip(),
                    gps_lon.strip(),
                ],
                check=True,
                timeout=max(5.0, deadline - time.monotonic()),
            )

        if clipboard_text and panel_script.is_file():
            subprocess.run(
                [
                    sys.executable,
                    str(panel_script),
                    "--port",
                    str(panel_port),
                    "clipboard",
                    clipboard_text,
                ],
                check=True,
                timeout=max(5.0, deadline - time.monotonic()),
            )

        for action in actions:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"boot-and-test exceeded timeout ({timeout_minutes} minutes)")
            if action.kind == "wait":
                time.sleep(min(float(action.args[0]), remaining))
                continue
            panel_cmd = build_panel_command(panel_script, panel_port, action, out_dir)
            subprocess.run(panel_cmd, check=True, timeout=remaining)
            if action.kind == "shot":
                screenshot_paths.append(str(out_dir / Path(action.args[0]).name))
            elif action.kind == "listen":
                audio_paths.append(str(out_dir / Path(action.args[1]).name))
    finally:
        _kill_proc_group(boot_proc)
        log_thread.join(timeout=2.0)

    os_log_text = "".join(os_log_lines)
    os_log_path.write_text(os_log_text, encoding="utf-8")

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

    exit_code = 0
    if crash_detected:
        sys.stderr.write("[boot-and-test] ERROR: Guest application crash detected.\n")
        exit_code = 1
    if audio_failed:
        sys.stderr.write(
            f"[boot-and-test] ERROR: Audio non-silence check failed: {audio_check}\n"
        )
        exit_code = 1

    return {
        "exit_code": exit_code,
        "screenshot_paths": screenshot_paths,
        "audio_path": latest_audio,
        "os_log_path": str(os_log_path),
        "crash_detected": crash_detected,
        "symbolicated_summary": symbolicated_summary,
        "audio_check": audio_check,
    }


def _enforce_arm64_runtime_host() -> None:
    arch = get_host_arch()
    if arch not in ("aarch64", "arm64"):
        sys.stderr.write(
            f"ERROR: Unsupported host architecture '{arch}'. iDroid executes unmodified "
            "ARM64 Apple binaries directly without CPU emulation.\n"
            "  - In GitHub Actions: set `runs-on: ubuntu-24.04-arm`\n"
            "  - On x86_64 hosts: use `ShintoKosei/macos-cross-action` (`macos-cross`) to cross-compile,\n"
            "    and dispatch real Apple OS testing via `macos-cross remote-test` onto free `ubuntu-24.04-arm` runners.\n"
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
        ui_script=get_input("ui-script", ""),
        verify_non_silent_audio=get_bool_input("verify-non-silent-audio", default=False),
        audio_rms_threshold=float(get_input("audio-rms-threshold", "0.002")),
        dsym_path=get_input("dsym-path", ""),
        output_dir=get_input("output-dir", "idroid-test-artifacts"),
        cache_ikernel=get_bool_input("cache-ikernel", default=True),
        ikernel_cache_dir=get_input("ikernel-cache-dir", ""),
        rootfs_cache_read_url=get_input("rootfs-cache-read-url", ""),
        rootfs_cache_write_url=get_input("rootfs-cache-write-url", ""),
        rootfs_cache_headers=get_input("rootfs-cache-headers", ""),
        timeout_minutes=float(get_input("timeout-minutes", "30")),
        work_dir=get_input("work-dir", "/tmp/idroid-work"),
    )
    set_github_output("screenshot-paths", "\n".join(result["screenshot_paths"]))
    set_github_output("audio-path", str(result["audio_path"]))
    set_github_output("os-log-path", str(result["os_log_path"]))
    set_github_output("crash-detected", "true" if result["crash_detected"] else "false")
    set_github_output("symbolicated-summary", str(result["symbolicated_summary"]))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
