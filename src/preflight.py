# SPDX-License-Identifier: GPL-3.0-only
"""Preflight validation, environment helpers, and runner disk reclamation."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Iterable

APPLE_XCODE_SLA_URL = "https://www.apple.com/legal/sla/docs/xcode.pdf"
APPLE_MACOS_SLA_URL = "https://www.apple.com/legal/sla/"

ALLOWED_TOOLCHAIN_MODES = ("url", "xcfetch", "cache")
ALLOWED_PACKAGE_FORMATS = ("ipa", "tipa", "deb")
ALLOWED_SIGNERS = ("rcodesign", "ldid", "none")
ALLOWED_DEB_SCHEMES = ("rootless", "roothide", "standard")

DEFAULT_RECLAIM_PATHS = (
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
)


def get_host_arch() -> str:
    """Return normalized host machine architecture without calling os.uname()."""
    return platform.machine().lower()


def get_input(name: str, default: str = "") -> str:
    """Read a GitHub Actions input supporting both underscore and hyphen env forms."""
    upper_underscore = f"INPUT_{name.upper().replace('-', '_')}"
    upper_hyphen = f"INPUT_{name.upper()}"
    value = os.environ.get(upper_underscore)
    if value is None:
        value = os.environ.get(upper_hyphen)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def get_bool_input(name: str, default: bool = False) -> bool:
    """Parse a boolean GitHub Actions input."""
    raw = get_input(name, "true" if default else "false").lower()
    return raw == "true"


def _write_github_file(env_var: str, key: str, value: str) -> None:
    target = os.environ.get(env_var)
    if not target:
        return
    delimiter = f"EOF_{uuid.uuid4().hex}"
    block = f"{key}<<{delimiter}\n{value}\n{delimiter}\n"
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(block)


def set_github_output(name: str, value: str) -> None:
    """Export an action output via GITHUB_OUTPUT."""
    _write_github_file("GITHUB_OUTPUT", name, value)


def append_github_env(name: str, value: str) -> None:
    """Export an environment variable via GITHUB_ENV."""
    _write_github_file("GITHUB_ENV", name, value)


def append_github_state(name: str, value: str) -> None:
    """Persist a state value for dist/post.mjs via GITHUB_STATE."""
    _write_github_file("GITHUB_STATE", name, value)


def get_scrub_manifest_path() -> Path:
    """Return the JSON manifest path shared with dist/post.mjs."""
    explicit = os.environ.get("XCODE_ACTION_SCRUB_MANIFEST")
    if explicit:
        return Path(explicit)
    base = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    return Path(base) / ".xcode-linux-arm-scrub.json"


def _update_manifest(
    manifest_path: Path,
    *,
    work_dir: str | None = None,
    mount_point: str | None = None,
    scrub_path: str | None = None,
    pid: int | None = None,
    pgid: int | None = None,
) -> None:
    state: dict[str, list] = {
        "work_dirs": [],
        "mount_points": [],
        "scrub_paths": [],
        "pids": [],
        "pgids": [],
    }
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for key in state:
                    if isinstance(loaded.get(key), list):
                        state[key] = list(loaded[key])
        except (OSError, ValueError):
            pass

    if work_dir and work_dir not in state["work_dirs"]:
        state["work_dirs"].append(work_dir)
    if mount_point and mount_point not in state["mount_points"]:
        state["mount_points"].append(mount_point)
    if scrub_path and scrub_path not in state["scrub_paths"]:
        state["scrub_paths"].append(scrub_path)
    if pid is not None and pid > 1 and pid not in state["pids"]:
        state["pids"].append(pid)
    if pgid is not None and pgid > 1 and pgid not in state["pgids"]:
        state["pgids"].append(pgid)

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, manifest_path)


def register_mount_point(
    mount_point: str | Path,
    *,
    work_dir: str | Path | None = None,
) -> None:
    """Record a bind mount so dist/post.mjs unmounts it before deleting work-dir."""
    resolved = str(mount_point)
    manifest = get_scrub_manifest_path()
    _update_manifest(
        manifest,
        work_dir=str(work_dir) if work_dir else None,
        mount_point=resolved,
    )
    if work_dir:
        wd_path = Path(work_dir)
        if wd_path.exists():
            _update_manifest(
                wd_path / ".idroid-state.json",
                work_dir=str(wd_path),
                mount_point=resolved,
            )
    append_github_state("MOUNT_POINTS", resolved)


def register_scrub_path(
    target: str | Path,
    *,
    work_dir: str | Path | None = None,
    is_work_dir: bool = False,
) -> None:
    """Register a temporary file or directory for unconditional post-job removal."""
    resolved = str(target)
    manifest = get_scrub_manifest_path()
    _update_manifest(
        manifest,
        work_dir=resolved if is_work_dir else (str(work_dir) if work_dir else None),
        scrub_path=None if is_work_dir else resolved,
    )
    if work_dir:
        wd_path = Path(work_dir)
        if wd_path.exists():
            _update_manifest(
                wd_path / ".idroid-state.json",
                work_dir=str(wd_path),
                scrub_path=None if is_work_dir else resolved,
            )
    if is_work_dir:
        append_github_state("WORK_DIR", resolved)
    else:
        existing = os.environ.get("XCODE_ACTION_RECORDED_SCRUB_PATHS", "")
        entries = [line for line in existing.splitlines() if line.strip()]
        if resolved not in entries:
            entries.append(resolved)
        os.environ["XCODE_ACTION_RECORDED_SCRUB_PATHS"] = "\n".join(entries)
        append_github_state("SCRUB_PATHS", "\n".join(entries))


def register_guest_process(
    *,
    pid: int | None = None,
    pgid: int | None = None,
    work_dir: str | Path | None = None,
) -> None:
    """Record a guest process PID/PGID so dist/post.mjs kills any lingering tree."""
    manifest = get_scrub_manifest_path()
    _update_manifest(
        manifest,
        work_dir=str(work_dir) if work_dir else None,
        pid=pid,
        pgid=pgid,
    )
    if work_dir:
        wd_path = Path(work_dir)
        wd_path.mkdir(parents=True, exist_ok=True)
        _update_manifest(
            wd_path / ".idroid-state.json",
            work_dir=str(wd_path),
            pid=pid,
            pgid=pgid,
        )
    if pid is not None and pid > 1:
        append_github_state("GUEST_PIDS", str(pid))
    if pgid is not None and pgid > 1:
        append_github_state("GUEST_PGIDS", str(pgid))


def enforce_apple_license(accept_value: str | bool | None = None) -> None:
    """Fail closed unless accept-apple-license is explicitly 'true'."""
    if accept_value is None:
        accept_value = get_input("accept-apple-license", "false")
    accepted = (
        accept_value is True
        or (isinstance(accept_value, str) and accept_value.strip().lower() == "true")
    )
    if not accepted:
        sys.stderr.write(
            "ERROR: 'accept-apple-license' must be set to 'true' before downloading or "
            "staging Apple macOS/Xcode software.\n"
            f"  Apple Xcode SLA: {APPLE_XCODE_SLA_URL}\n"
            f"  Apple macOS SLA: {APPLE_MACOS_SLA_URL}\n"
            "Set `accept-apple-license: 'true'` after reviewing and accepting these terms.\n"
        )
        raise SystemExit(1)


def enforce_arm64_host() -> str:
    """Require an ARM64 Linux host (ubuntu-24.04-arm) and fail fast on x86_64."""
    arch = get_host_arch()
    if arch != "aarch64":
        sys.stderr.write(
            f"ERROR: Unsupported host architecture '{arch}'. iDroid executes unmodified "
            "ARM64 Apple binaries directly without CPU emulation and requires an aarch64 "
            "Linux runner.\n"
            "Update your GitHub Actions workflow job to use:\n"
            "  runs-on: ubuntu-24.04-arm\n"
        )
        raise SystemExit(1)
    return arch


def validate_toolchain_mode(
    mode: str | None = None,
    *,
    xcode_archive_url: str | None = None,
    xcfetch_cookies_b64: str | None = None,
    xcode_archive_path: str | None = None,
    require_credentials: bool = True,
) -> str:
    """Allow ONLY 'url', 'xcfetch', or 'cache' and verify mode-specific required inputs."""
    resolved_mode = (
        get_input("toolchain-mode", "url") if mode is None else mode.strip()
    ).lower()
    if resolved_mode not in ALLOWED_TOOLCHAIN_MODES:
        raise ValueError(
            f"Unsupported toolchain-mode '{resolved_mode}'. "
            f"Allowed values are strictly: {', '.join(ALLOWED_TOOLCHAIN_MODES)}."
        )

    if require_credentials:
        if resolved_mode == "cache":
            raw_path = (
                get_input("xcode-archive-path", "")
                if xcode_archive_path is None
                else xcode_archive_path.strip()
            )
            resolved_path = raw_path or os.environ.get("XCODE_CACHE_ARCHIVE_PATH", "").strip()
            if not resolved_path or not Path(resolved_path).is_file():
                raise ValueError(
                    "toolchain-mode 'cache' requires a local slim Xcode archive: run "
                    "ShintoKosei/xcode-linux-arm-action/actions/restore-xcode-cache@v1 first "
                    "(after running the seed-xcode-cache workflow once on the default branch), "
                    "or pass 'xcode-archive-path' explicitly. "
                    f"Archive not found: {resolved_path or '<unset>'}"
                )
        elif resolved_mode == "url":
            url = (
                get_input("xcode-archive-url", "")
                if xcode_archive_url is None
                else xcode_archive_url.strip()
            )
            if not url:
                raise ValueError(
                    "toolchain-mode 'url' requires a non-empty 'xcode-archive-url' "
                    "pointing to your private slim Xcode .tar.zst archive."
                )
        elif resolved_mode == "xcfetch":
            cookies = (
                get_input("xcfetch-cookies-b64", "")
                if xcfetch_cookies_b64 is None
                else xcfetch_cookies_b64.strip()
            )
            if not cookies:
                raise ValueError(
                    "toolchain-mode 'xcfetch' requires a non-empty 'xcfetch-cookies-b64' "
                    "secret containing base64-encoded xcfetch cookies.json."
                )
    return resolved_mode


def validate_packaging_options(
    package_format: str | None = None,
    signer: str | None = None,
) -> tuple[str, str]:
    """Validate package-format and signer inputs."""
    fmt = (
        get_input("package-format", "ipa") if package_format is None else package_format.strip()
    ).lower()
    if fmt not in ALLOWED_PACKAGE_FORMATS:
        raise ValueError(
            f"Unsupported package-format '{fmt}'. Allowed: {', '.join(ALLOWED_PACKAGE_FORMATS)}."
        )
    sgn = (get_input("signer", "rcodesign") if signer is None else signer.strip()).lower()
    if sgn not in ALLOWED_SIGNERS:
        raise ValueError(
            f"Unsupported signer '{sgn}'. Allowed: {', '.join(ALLOWED_SIGNERS)}."
        )
    return fmt, sgn


def validate_deb_scheme(deb_scheme: str | None = None) -> str:
    """Validate Debian package layout scheme ('rootless', 'roothide', or 'standard')."""
    scheme = (
        get_input("deb-scheme", "rootless") if deb_scheme is None else deb_scheme.strip()
    ).lower()
    if scheme not in ALLOWED_DEB_SCHEMES:
        raise ValueError(
            f"Unsupported deb-scheme '{scheme}'. Allowed: {', '.join(ALLOWED_DEB_SCHEMES)}."
        )
    return scheme


def reclaim_disk_space(
    enabled: bool | str = True,
    paths: Iterable[str | Path] | None = None,
) -> list[str]:
    """Remove bulky preinstalled runner toolchains when free-disk-space is true."""
    should_run = (
        enabled is True
        or (isinstance(enabled, str) and enabled.strip().lower() == "true")
    )
    if not should_run:
        return []

    target_paths = list(paths) if paths is not None else list(DEFAULT_RECLAIM_PATHS)
    removed: list[str] = []
    before_free: int | None = None
    if os.name == "posix" and paths is None:
        try:
            before_free = shutil.disk_usage("/").free
        except OSError:
            before_free = None

    for raw_path in target_paths:
        path = Path(raw_path)
        if not path.exists() and not path.is_symlink():
            continue
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            else:
                shutil.rmtree(path)
            removed.append(str(path))
        except PermissionError:
            if os.name == "posix" and shutil.which("sudo"):
                proc = subprocess.run(
                    ["sudo", "rm", "-rf", str(path)],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if proc.returncode == 0 and not path.exists():
                    removed.append(str(path))
        except OSError:
            continue

    if removed and before_free is not None:
        try:
            after_free = shutil.disk_usage("/").free
            before_gib = before_free / (1024.0**3)
            after_gib = after_free / (1024.0**3)
            delta_gib = max(0.0, after_gib - before_gib)
            print(
                f"[preflight] Disk free on /: {before_gib:.2f} GiB -> {after_gib:.2f} GiB "
                f"(+{delta_gib:.2f} GiB reclaimed)",
                flush=True,
            )
        except OSError:
            pass

    return removed
