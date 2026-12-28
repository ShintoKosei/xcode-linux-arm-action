# SPDX-License-Identifier: GPL-3.0-only
"""Stage iDroid ARM64 Linux binaries, macOS rootfs via HTTP Range IPSW, and Xcode."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import plistlib
import shutil
import subprocess
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from src.preflight import (
    register_mount_point,
    register_scrub_path,
    validate_toolchain_mode,
)
from src.range_zip64 import (
    DEFAULT_MACOS_DEVICE,
    DEFAULT_MACOS_IPSW_MEMBERS,
    DEFAULT_MACOS_IPSW_URL,
    RemoteZip64,
    select_ipsw_members,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
IDROID_COMMIT = "1a7bdada05131e92e64c99215f5cbeb6381c6528"
GUEST_WORKSPACE_PATH = "/work/workspace"
HOST_CA_CANDIDATES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
    "/data/data/com.termux/files/usr/etc/tls/cert.pem",
    "/data/data/com.termux/files/usr/etc/ssl/cert.pem",
)
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)


@dataclass(frozen=True)
class StagedEnvironment:
    """Resolved paths for a fully staged headless iDroid + Xcode environment."""

    work_dir: Path
    root_dir: Path
    ikernel_path: Path
    fwprep_path: Path
    xcode_app_host: Path
    guest_workspace: str
    proxy_env: dict[str, str]


def parse_headers_input(raw_headers: str) -> dict[str, str]:
    """Parse newline-separated 'Header: Value' lines into a dictionary."""
    headers: dict[str, str] = {}
    for line in raw_headers.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            raise ValueError(f"Malformed HTTP header line (expected 'Name: Value'): {stripped!r}")
        key, val = stripped.split(":", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Empty HTTP header name in line: {stripped!r}")
        headers[key] = val.strip()
    return headers


def collect_proxy_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Collect active HTTP(S) proxy environment variables from the host."""
    env = os.environ if environ is None else environ
    result: dict[str, str] = {}
    for key in PROXY_ENV_KEYS:
        val = env.get(key)
        if val:
            result[key] = val
    return result


ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def resolve_ikernel_cache_dir(
    ikernel_cache_dir: str | Path = "",
    *,
    cache_ikernel: bool = True,
) -> Path | None:
    """Resolve persistent cache directory for GPL-3.0 ikernel/fwprep binaries.

    Never registered for post.mjs deletion because ikernel and fwprep contain
    zero Apple software.
    """
    explicit = str(ikernel_cache_dir).strip() if ikernel_cache_dir else ""
    if explicit:
        return Path(explicit).resolve()
    if not cache_ikernel:
        return None
    tool_cache = os.environ.get("RUNNER_TOOL_CACHE", "").strip()
    if tool_cache:
        return Path(tool_cache).resolve() / "idroid" / IDROID_COMMIT / "aarch64"
    return None


def _is_executable_binary(path: Path) -> bool:
    if not path.is_file():
        return False
    if os.name == "posix":
        return os.access(path, os.X_OK)
    return True


def build_idroid_binaries(
    work_dir: Path,
    *,
    skip_fwprep: bool = False,
    no_apt: bool = False,
    cache_ikernel: bool = True,
    ikernel_cache_dir: str | Path = "",
    require_panel: bool = False,
) -> tuple[Path, Path]:
    """Build or 0s-reuse upstream tiann/iDroid ikernel and fwprep natively for Linux ARM64."""
    cache_dir = resolve_ikernel_cache_dir(ikernel_cache_dir, cache_ikernel=cache_ikernel)
    if cache_dir is not None:
        cached_ikernel = cache_dir / "ikernel"
        cached_fwprep = cache_dir / "fwprep"
        panel_ok = (not require_panel) or (cache_dir / "tools" / "panel.py").is_file()
        if (
            _is_executable_binary(cached_ikernel)
            and (skip_fwprep or _is_executable_binary(cached_fwprep))
            and panel_ok
        ):
            print(
                f"[stage_rootfs] Reusing cached GPL-3.0 iDroid binaries from {cache_dir} (0s cold start)",
                flush=True,
            )
            return cached_ikernel, cached_fwprep

    out_dir = cache_dir if cache_dir is not None else (work_dir / "bin")
    ikernel_path = out_dir / "ikernel"
    fwprep_path = out_dir / "fwprep"

    out_panel_ok = (not require_panel) or (out_dir / "tools" / "panel.py").is_file()
    if (
        _is_executable_binary(ikernel_path)
        and (skip_fwprep or _is_executable_binary(fwprep_path))
        and out_panel_ok
    ):
        return ikernel_path, fwprep_path

    out_dir.mkdir(parents=True, exist_ok=True)
    script = REPO_ROOT / "src" / "build_idroid.sh"
    cmd = ["bash", str(script), "--work-dir", str(work_dir), "--out-dir", str(out_dir)]
    if skip_fwprep:
        cmd.append("--skip-fwprep")
    if no_apt:
        cmd.append("--no-apt")

    subprocess.run(cmd, check=True)
    if not ikernel_path.is_file():
        raise RuntimeError(f"build_idroid.sh did not produce expected binary: {ikernel_path}")
    if not skip_fwprep and not fwprep_path.is_file():
        raise RuntimeError(f"build_idroid.sh did not produce expected binary: {fwprep_path}")

    # Persist upstream GPL-3.0 helper scripts & entitlements alongside cached binaries so 0s
    # cache hits work without re-cloning iDroid-src.
    if cache_dir is not None:
        idroid_src = work_dir / "iDroid-src"
        src_dns_dir = idroid_src / "guest" / "dns"
        if (src_dns_dir / "idroid-dns.c").is_file() and (
            src_dns_dir / "idroid-dns.entitlements"
        ).is_file():
            cached_dns_dir = cache_dir / "guest" / "dns"
            cached_dns_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_dns_dir / "idroid-dns.c", cached_dns_dir / "idroid-dns.c")
            shutil.copyfile(
                src_dns_dir / "idroid-dns.entitlements",
                cached_dns_dir / "idroid-dns.entitlements",
            )

        for rel_path in (
            Path("tools") / "panel.py",
            Path("scripts") / "sym.sh",
            Path("guest") / "installer" / "entitlements.plist",
            Path("gpu") / "record" / "adreno840.igdv",
        ):
            src_asset = idroid_src / rel_path
            if src_asset.is_file():
                dst_asset = cache_dir / rel_path
                dst_asset.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_asset, dst_asset)

    return ikernel_path, fwprep_path


def restore_private_rootfs_cache(
    read_url: str,
    root_dir: Path,
    work_dir: Path,
    *,
    headers_raw: str = "",
) -> bool:
    """Download and extract a user's private zstd macOS base rootfs snapshot.

    Returns True when restored, or False on HTTP 404 cold cache miss so staging
    falls back seamlessly to IPSW unpack. Local root_dir stays inside work_dir
    and is unconditionally scrubbed by dist/post.mjs.
    """
    headers = parse_headers_input(headers_raw) if headers_raw.strip() else {}
    req_headers = {"User-Agent": "xcode-linux-arm-action/1.0"}
    req_headers.update(headers)

    tmp_archive = work_dir / "tmp" / "private-rootfs-cache.tar.zst"
    tmp_archive.parent.mkdir(parents=True, exist_ok=True)
    register_scrub_path(tmp_archive, work_dir=work_dir)

    try:
        print(f"[stage_rootfs] Attempting private rootfs cache restore from {read_url}", flush=True)
        req = urllib.request.Request(read_url, headers=req_headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=300) as resp, open(tmp_archive, "wb") as out_fh:
                shutil.copyfileobj(resp, out_fh, length=1 << 20)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                print(
                    "[stage_rootfs] Private rootfs cache returned HTTP 404 (cold miss); "
                    "falling back to IPSW unpack.",
                    flush=True,
                )
                return False
            raise

        root_dir.mkdir(parents=True, exist_ok=True)
        with open(tmp_archive, "rb") as magic_fh:
            magic = magic_fh.read(4)
        if magic == ZSTD_MAGIC:
            if not (shutil.which("zstd") and shutil.which("tar")):
                raise RuntimeError(
                    "Restoring zstd rootfs snapshot requires 'zstd' and 'tar' on PATH."
                )
            subprocess.run(
                ["tar", "--use-compress-program=zstd -T0", "-xf", str(tmp_archive), "-C", str(root_dir)],
                check=True,
            )
        elif tarfile.is_tarfile(tmp_archive):
            with tarfile.open(tmp_archive, "r:*") as tf:
                from src.xcode_cache import safe_tar_extractall

                safe_tar_extractall(tf, root_dir)
        else:
            raise RuntimeError(f"Private rootfs cache archive from {read_url} is not a valid tar/zstd stream")

        print(f"[stage_rootfs] Restored private rootfs snapshot into {root_dir}", flush=True)
        return True
    finally:
        if tmp_archive.exists():
            try:
                tmp_archive.unlink()
            except OSError:
                pass


def upload_private_rootfs_cache(
    write_url: str,
    root_dir: Path,
    work_dir: Path,
    *,
    headers_raw: str = "",
) -> int:
    """Pack root_dir with zstd -T0 (or tar.gz fallback) and HTTP PUT to private presigned URL."""
    headers = parse_headers_input(headers_raw) if headers_raw.strip() else {}
    tmp_archive = work_dir / "tmp" / "private-rootfs-upload.tar.zst"
    tmp_archive.parent.mkdir(parents=True, exist_ok=True)
    register_scrub_path(tmp_archive, work_dir=work_dir)

    try:
        use_zstd = bool(shutil.which("zstd") and shutil.which("tar"))
        if use_zstd:
            print(f"[stage_rootfs] Packing base rootfs snapshot with zstd -T0 from {root_dir}", flush=True)
            subprocess.run(
                [
                    "tar",
                    "--use-compress-program=zstd -T0",
                    "-cf",
                    str(tmp_archive),
                    "-C",
                    str(root_dir),
                    ".",
                ],
                check=True,
            )
            content_type = "application/zstd"
        else:
            with tarfile.open(tmp_archive, "w:gz") as tf:
                tf.add(root_dir, arcname=".")
            content_type = "application/gzip"

        file_size = tmp_archive.stat().st_size
        req_headers = {
            "User-Agent": "xcode-linux-arm-action/1.0",
            "Content-Type": content_type,
            "Content-Length": str(file_size),
        }
        req_headers.update(headers)
        with open(tmp_archive, "rb") as body_fh:
            req = urllib.request.Request(
                write_url, data=body_fh, headers=req_headers, method="PUT"
            )
            with urllib.request.urlopen(req, timeout=600) as resp:
                status = getattr(resp, "status", resp.getcode())
                if status < 200 or status >= 300:
                    raise RuntimeError(f"Private rootfs cache upload failed with HTTP {status}")
        print(
            f"[stage_rootfs] Uploaded private rootfs snapshot ({file_size:,} bytes) to {write_url}",
            flush=True,
        )
        return file_size
    finally:
        if tmp_archive.exists():
            try:
                tmp_archive.unlink()
            except OSError:
                pass


def stage_ipsw_firmware(
    work_dir: Path,
    *,
    ipsw_url: str = "",
) -> Path:
    """Download ONLY required macOS Restore IPSW members via HTTP Range ZIP64."""
    url = ipsw_url.strip() or DEFAULT_MACOS_IPSW_URL
    fw_dir = work_dir / "firmware"
    fw_dir.mkdir(parents=True, exist_ok=True)

    remote = RemoteZip64(url)
    entries = remote.list_entries()
    requested = DEFAULT_MACOS_IPSW_MEMBERS if not ipsw_url.strip() else None
    members = select_ipsw_members(entries, requested=requested)

    print(
        f"[stage_rootfs] Selected {len(members)} IPSW members from {url} "
        f"(ZIP64={remote.is_zip64}, total_archive={remote.total_size})",
        flush=True,
    )
    remote.extract_members(members, fw_dir, flatten=True, verify_crc=True)
    print(
        f"[stage_rootfs] Selective Range download complete ({remote.bytes_downloaded:,} bytes transferred)",
        flush=True,
    )
    return fw_dir


def unpack_macos_rootfs(
    fwprep_path: Path,
    ikernel_path: Path,
    fw_dir: Path,
    root_dir: Path,
    *,
    device: str = DEFAULT_MACOS_DEVICE,
) -> Path:
    """Unpack and prepare headless macOS guest rootfs via upstream fwprep."""
    system_marker = root_dir / ".system-volume"
    data_marker = root_dir / "private" / "var" / ".data-volume"

    if not system_marker.exists() or not data_marker.exists():
        print(f"[stage_rootfs] Running fwprep install for {device} into {root_dir}", flush=True)
        subprocess.run(
            [
                str(fwprep_path),
                "install",
                "-firmware",
                str(fw_dir),
                "-root",
                str(root_dir),
                "-ikernel",
                str(ikernel_path),
                "-device",
                device,
            ],
            check=True,
        )

    # Refresh macOS/iOS Data volume state (fwprep job runs later after Xcode & guest daemons).
    subprocess.run(
        [
            str(fwprep_path),
            "data",
            "-root",
            str(root_dir),
            "-ikernel",
            str(ikernel_path),
        ],
        check=True,
    )
    root_dir.mkdir(parents=True, exist_ok=True)
    (root_dir / ".idroid-device").write_text(f"{device}\n", encoding="utf-8")
    return root_dir


def sync_host_certificates_and_network(
    root_dir: Path,
    *,
    proxy_env: Mapping[str, str] | None = None,
    host_ca_path: str | Path | None = None,
) -> dict[str, str]:
    """Sync Linux host CA trust bundle, DNS resolvers, and proxy env into guest rootfs."""
    ca_src: Path | None = None
    if host_ca_path:
        candidate = Path(host_ca_path)
        if candidate.is_file():
            ca_src = candidate
    else:
        termux_prefix = os.environ.get("PREFIX", "").strip()
        dyn_candidates = (
            [f"{termux_prefix}/etc/tls/cert.pem", f"{termux_prefix}/etc/ssl/cert.pem"]
            if termux_prefix
            else []
        )
        for candidate_str in [*dyn_candidates, *HOST_CA_CANDIDATES]:
            candidate = Path(candidate_str)
            if candidate.is_file():
                ca_src = candidate
                break

    if ca_src is not None:
        ca_targets = (
            root_dir / "private" / "etc" / "ssl" / "cert.pem",
            root_dir / "private" / "etc" / "ssl" / "certs" / "ca-certificates.crt",
        )
        for target in ca_targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ca_src, target)

    # Sync host IPv4 nameservers for iDroid's macOS network helper (network-dns)
    # and guest /private/etc/resolv.conf.
    host_resolv = Path("/etc/resolv.conf")
    if host_resolv.is_file():
        resolv_text = host_resolv.read_text(encoding="utf-8", errors="ignore")
        guest_resolv = root_dir / "private" / "etc" / "resolv.conf"
        guest_resolv.parent.mkdir(parents=True, exist_ok=True)
        guest_resolv.write_text(resolv_text, encoding="utf-8")

        nameservers = []
        for line in resolv_text.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[0] == "nameserver":
                nameservers.append(parts[1])
        if nameservers:
            (root_dir.parent / "network-dns").write_text(
                "\n".join(nameservers) + "\n", encoding="utf-8"
            )

    resolved_proxy = dict(proxy_env) if proxy_env is not None else collect_proxy_env()
    profile_dir = root_dir / "private" / "etc" / "profile.d"
    profile_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "export SSL_CERT_FILE=/private/etc/ssl/cert.pem",
        "export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer",
    ]
    for key, val in sorted(resolved_proxy.items()):
        escaped = val.replace("'", "'\\''")
        lines.append(f"export {key}='{escaped}'")
    (profile_dir / "xcode-linux-arm-env.sh").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return resolved_proxy


def mount_guest_workspace(
    root_dir: Path,
    host_workspace: Path,
    *,
    work_dir: Path,
) -> Path:
    """Bind-mount host $GITHUB_WORKSPACE at <root>/work/workspace."""
    mount_target = root_dir / "work" / "workspace"
    mount_target.mkdir(parents=True, exist_ok=True)

    # Record mount point BEFORE mounting so post.mjs always unmounts before cleanup.
    register_mount_point(mount_target, work_dir=work_dir)

    if os.name != "posix":
        return mount_target

    # Check if already mounted.
    mountinfo = Path("/proc/self/mountinfo")
    resolved_target = str(mount_target.resolve())
    if mountinfo.is_file():
        for line in mountinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            fields = line.split(" ")
            if len(fields) >= 5 and fields[4].replace("\\040", " ") == resolved_target:
                return mount_target

    mount_cmds = [
        ["mount", "--bind", str(host_workspace), str(mount_target)],
        ["sudo", "-n", "mount", "--bind", str(host_workspace), str(mount_target)],
    ]
    last_err = ""
    for cmd in mount_cmds:
        if not shutil.which(cmd[0]):
            continue
        res = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if res.returncode == 0:
            return mount_target
        last_err = res.stderr.strip()

    raise RuntimeError(
        f"Failed to bind-mount host workspace '{host_workspace}' to '{mount_target}': {last_err}"
    )


def _download_with_sha256(
    url: str,
    dest: Path,
    *,
    headers: Mapping[str, str] | None = None,
    expected_sha256: str = "",
) -> str:
    req_headers = {"User-Agent": "xcode-linux-arm-action/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    hasher = hashlib.sha256()
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, open(part, "wb") as out_fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out_fh.write(chunk)
                hasher.update(chunk)
        digest = hasher.hexdigest().lower()
        if expected_sha256.strip():
            expected = expected_sha256.strip().lower()
            if not hmac.compare_digest(digest, expected):
                raise RuntimeError(
                    f"SHA-256 mismatch for {url}: got {digest}, expected {expected}"
                )
        os.replace(part, dest)
        return digest
    except Exception:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        raise


def _extract_xcode_tar_zst(archive_path: Path, apps_dir: Path) -> Path:
    apps_dir.mkdir(parents=True, exist_ok=True)
    xcode_app = apps_dir / "Xcode.app"

    # Detect whether top-level archive member is 'Xcode.app/...' or 'Contents/...'.
    extract_dir = apps_dir
    if shutil.which("zstd") and shutil.which("tar"):
        probe = subprocess.run(
            ["tar", "--use-compress-program=zstd", "-tf", str(archive_path)],
            check=False,
            capture_output=True,
            text=True,
        )
        first_entries = [line.strip().lstrip("./") for line in probe.stdout.splitlines()[:10] if line.strip()]
        if first_entries and all(e.startswith("Contents/") or e == "Contents" for e in first_entries):
            xcode_app.mkdir(parents=True, exist_ok=True)
            extract_dir = xcode_app
        subprocess.run(
            ["tar", "--use-compress-program=zstd", "-xf", str(archive_path), "-C", str(extract_dir)],
            check=True,
        )
    elif tarfile.is_tarfile(archive_path):
        with tarfile.open(archive_path, "r:*") as tf:
            names = [m.name.lstrip("./") for m in tf.getmembers()[:10]]
            if names and all(n.startswith("Contents/") or n == "Contents" for n in names):
                xcode_app.mkdir(parents=True, exist_ok=True)
                extract_dir = xcode_app
            from src.xcode_cache import safe_tar_extractall

            safe_tar_extractall(tf, extract_dir)
    else:
        raise RuntimeError(
            "Unable to extract Xcode .tar.zst archive: 'zstd' and 'tar' must be installed on PATH."
        )

    if not (xcode_app / "Contents" / "Info.plist").is_file():
        # Support custom archive folder name like Xcode_16.2.app -> rename to Xcode.app.
        candidates = sorted(apps_dir.glob("Xcode*.app"))
        for candidate in candidates:
            if (candidate / "Contents" / "Info.plist").is_file():
                if candidate != xcode_app:
                    if xcode_app.exists():
                        shutil.rmtree(xcode_app)
                    candidate.rename(xcode_app)
                break

    if not (xcode_app / "Contents" / "Info.plist").is_file():
        raise RuntimeError(
            f"Extracted Xcode archive did not yield valid {xcode_app}/Contents/Info.plist"
        )
    return xcode_app


def _provision_xcode_from_url(
    root_dir: Path,
    work_dir: Path,
    *,
    xcode_archive_url: str,
    xcode_archive_sha256: str = "",
    xcode_archive_headers: str = "",
) -> Path:
    headers = parse_headers_input(xcode_archive_headers) if xcode_archive_headers.strip() else {}
    tmp_archive = work_dir / "tmp" / "xcode-slim.tar.zst"
    register_scrub_path(tmp_archive, work_dir=work_dir)
    try:
        print(f"[stage_rootfs] Downloading private Xcode archive from {xcode_archive_url}", flush=True)
        digest = _download_with_sha256(
            xcode_archive_url,
            tmp_archive,
            headers=headers,
            expected_sha256=xcode_archive_sha256,
        )
        print(f"[stage_rootfs] Xcode archive SHA-256: {digest}", flush=True)
        return _extract_xcode_tar_zst(tmp_archive, root_dir / "Applications")
    finally:
        if tmp_archive.exists():
            try:
                tmp_archive.unlink()
            except OSError:
                pass


def _resolve_cache_expected_sha256(archive_path: Path, explicit: str = "") -> str:
    if explicit.strip():
        return explicit.strip().lower()
    env_sha = os.environ.get("XCODE_CACHE_ARCHIVE_SHA256", "").strip()
    if env_sha:
        return env_sha.lower()
    manifest = archive_path.parent / "manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        if isinstance(data, dict):
            return str(data.get("sha256") or "").strip().lower()
    return ""


def _file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _provision_xcode_from_cache(
    root_dir: Path,
    work_dir: Path,
    *,
    xcode_archive_path: str = "",
    xcode_archive_sha256: str = "",
) -> Path:
    """Extract a slim Xcode archive restored by actions/restore-xcode-cache."""
    raw = xcode_archive_path.strip() or os.environ.get("XCODE_CACHE_ARCHIVE_PATH", "").strip()
    archive = Path(raw) if raw else None
    if archive is None or not archive.is_file():
        raise FileNotFoundError(
            "toolchain-mode 'cache': archive not found; run actions/restore-xcode-cache first "
            f"or pass xcode-archive-path (got {raw or '<unset>'})"
        )
    archive_dir = archive.parent
    expected = _resolve_cache_expected_sha256(archive, xcode_archive_sha256)
    register_scrub_path(archive_dir, work_dir=work_dir)
    if expected:
        actual = _file_sha256(archive)
        if not hmac.compare_digest(actual, expected):
            raise RuntimeError(
                f"SHA-256 mismatch for cached Xcode archive: got {actual}, expected {expected}"
            )
    try:
        return _extract_xcode_tar_zst(archive, root_dir / "Applications")
    finally:
        # Free disk immediately: ARM runners have little headroom.
        try:
            archive.unlink()
        except OSError:
            pass


def _provision_xcode_from_xcfetch(
    root_dir: Path,
    work_dir: Path,
    *,
    xcfetch_cookies_b64: str,
    xcode_version: str = "",
) -> Path:
    home_dir = Path(os.environ.get("HOME") or os.environ.get("USERPROFILE") or Path.home())
    cookies_path = home_dir / ".config" / "xcfetch" / "cookies.json"
    cookies_path.parent.mkdir(parents=True, exist_ok=True)

    # Register cookies.json BEFORE writing secret material so dist/post.mjs wipes it
    # even on crash, timeout, or SIGTERM cancellation.
    register_scrub_path(cookies_path, work_dir=work_dir)

    raw_cookies = base64.b64decode(xcfetch_cookies_b64.strip(), validate=True)
    xip_dir = work_dir / "tmp" / "xcfetch-download"
    xip_dir.mkdir(parents=True, exist_ok=True)
    register_scrub_path(xip_dir, work_dir=work_dir)

    try:
        fd = os.open(cookies_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, raw_cookies)
        finally:
            os.close(fd)

        xcfetch_bin = shutil.which("xcfetch")
        if not xcfetch_bin:
            raise RuntimeError(
                "toolchain-mode 'xcfetch' requires 'xcfetch' (lbr77/xcfetch) on PATH."
            )
        unxip_bin = shutil.which("unxip")
        if not unxip_bin:
            raise RuntimeError(
                "toolchain-mode 'xcfetch' requires 'unxip' (saagarjha/unxip) on PATH."
            )

        fetch_cmd = [xcfetch_bin, "download"]
        if xcode_version.strip():
            fetch_cmd.extend(["--version", xcode_version.strip()])
        fetch_cmd.extend(["--output-dir", str(xip_dir)])
        subprocess.run(fetch_cmd, check=True)

        xips = sorted(xip_dir.glob("*.xip"))
        if not xips:
            raise RuntimeError(f"xcfetch completed but no .xip file was found in {xip_dir}")
        xip_file = xips[0]

        apps_dir = root_dir / "Applications"
        apps_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([unxip_bin, str(xip_file), str(apps_dir)], check=True)

        xcode_app = apps_dir / "Xcode.app"
        if not (xcode_app / "Contents" / "Info.plist").is_file():
            candidates = sorted(apps_dir.glob("Xcode*.app"))
            for candidate in candidates:
                if (candidate / "Contents" / "Info.plist").is_file():
                    candidate.rename(xcode_app)
                    break
        if not (xcode_app / "Contents" / "Info.plist").is_file():
            raise RuntimeError(f"unxip did not produce a valid {xcode_app}")
        return xcode_app
    finally:
        # Delete cookies and downloaded .xip immediately right after extraction.
        if cookies_path.exists():
            try:
                cookies_path.unlink()
            except OSError:
                pass
        if xip_dir.exists():
            shutil.rmtree(xip_dir, ignore_errors=True)


def provision_xcode(
    root_dir: Path,
    work_dir: Path,
    *,
    toolchain_mode: str,
    xcode_archive_url: str = "",
    xcode_archive_sha256: str = "",
    xcode_archive_headers: str = "",
    xcfetch_cookies_b64: str = "",
    xcode_version: str = "",
    xcode_archive_path: str = "",
) -> Path:
    """Provision Xcode.app strictly via 'url', 'xcfetch', or 'cache'."""
    xcode_app = root_dir / "Applications" / "Xcode.app"
    if (xcode_app / "Contents" / "Info.plist").is_file():
        return xcode_app
    mode = validate_toolchain_mode(
        toolchain_mode,
        xcode_archive_url=xcode_archive_url,
        xcfetch_cookies_b64=xcfetch_cookies_b64,
        xcode_archive_path=xcode_archive_path,
        require_credentials=True,
    )

    if mode == "cache":
        return _provision_xcode_from_cache(
            root_dir,
            work_dir,
            xcode_archive_path=xcode_archive_path,
            xcode_archive_sha256=xcode_archive_sha256,
        )
    if mode == "url":
        return _provision_xcode_from_url(
            root_dir,
            work_dir,
            xcode_archive_url=xcode_archive_url,
            xcode_archive_sha256=xcode_archive_sha256,
            xcode_archive_headers=xcode_archive_headers,
        )
    return _provision_xcode_from_xcfetch(
        root_dir,
        work_dir,
        xcfetch_cookies_b64=xcfetch_cookies_b64,
        xcode_version=xcode_version,
    )


GUEST_IDROID_DNS_BUILD_CMD = (
    "set -eu; "
    "export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer "
    "PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin; "
    "/usr/bin/xcrun --sdk macosx clang -arch arm64 -mmacosx-version-min=15.0 -O1 -fblocks "
    "-framework CoreFoundation -framework SystemConfiguration "
    "/private/tmp/idroid-dns-build/idroid-dns.c -o /usr/libexec/idroid-dns && "
    "/usr/bin/codesign -f -s - --entitlements /private/tmp/idroid-dns-build/idroid-dns.entitlements "
    "/usr/libexec/idroid-dns && "
    "chmod 0755 /usr/libexec/idroid-dns"
)


def stage_optional_guest_dns(work_dir: Path, root_dir: Path) -> Path | None:
    """Install a prebuilt Darwin idroid-dns-mac binary if explicitly provided."""
    candidates = [
        work_dir / "guest" / "idroid-dns-mac",
        work_dir / "guest" / "idroid-dns",
        Path("/opt/idroid/guest/idroid-dns-mac"),
        Path("/opt/idroid/guest/idroid-dns"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            target = root_dir / "usr" / "libexec" / "idroid-dns"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, target)
            os.chmod(target, 0o755)
            return target
    return None


def compile_and_stage_guest_idroid_dns(
    work_dir: Path,
    root_dir: Path,
    ikernel_path: Path,
) -> Path:
    """Compile and ad-hoc sign idroid-dns inside the macOS guest after Xcode is provisioned."""
    prebuilt = stage_optional_guest_dns(work_dir, root_dir)
    if prebuilt is not None:
        return prebuilt

    dns_candidates = [
        work_dir / "iDroid-src" / "guest" / "dns",
        ikernel_path.parent / "guest" / "dns",
    ]
    dns_dir = next(
        (
            d
            for d in dns_candidates
            if (d / "idroid-dns.c").is_file() and (d / "idroid-dns.entitlements").is_file()
        ),
        dns_candidates[0],
    )
    src_c = dns_dir / "idroid-dns.c"
    src_ent = dns_dir / "idroid-dns.entitlements"
    if not src_c.is_file():
        raise FileNotFoundError(f"Missing upstream guest DNS source: {src_c}")
    if not src_ent.is_file():
        raise FileNotFoundError(f"Missing upstream guest DNS entitlements: {src_ent}")

    build_tmp = root_dir / "private" / "tmp" / "idroid-dns-build"
    libexec_dir = root_dir / "usr" / "libexec"
    target_bin = libexec_dir / "idroid-dns"

    build_tmp.mkdir(parents=True, exist_ok=True)
    libexec_dir.mkdir(parents=True, exist_ok=True)

    try:
        shutil.copyfile(src_c, build_tmp / "idroid-dns.c")
        shutil.copyfile(src_ent, build_tmp / "idroid-dns.entitlements")
        print("[stage_rootfs] Compiling & signing guest /usr/libexec/idroid-dns via Xcode", flush=True)
        subprocess.run(
            [
                str(ikernel_path),
                "--root",
                str(root_dir),
                "--panel-port",
                "0",
                "/bin/sh",
                "-c",
                GUEST_IDROID_DNS_BUILD_CMD,
            ],
            check=True,
        )
    finally:
        if build_tmp.exists():
            shutil.rmtree(build_tmp, ignore_errors=True)

    if not target_bin.is_file():
        raise RuntimeError(f"Guest idroid-dns build did not produce {target_bin}")
    return target_bin


def run_fwprep_job(fwprep_path: Path, root_dir: Path) -> None:
    """Register staged guest daemons (including idroid-dns) via fwprep job."""
    subprocess.run(
        [str(fwprep_path), "job", "-root", str(root_dir)],
        check=True,
    )


def _is_preserved_headless_job(key: str, job: object) -> bool:
    key_lower = key.lower()
    if "idroid" in key_lower or "runner" in key_lower:
        return True
    if not isinstance(job, dict):
        return False

    label = str(job.get("Label") or "").lower()
    if "idroid" in label or "runner" in label:
        return True

    program = job.get("Program")
    if isinstance(program, str):
        prog_lower = program.lower()
        if program == "/usr/libexec/idroid-dns" or "idroid" in prog_lower or "runner" in prog_lower:
            return True

    prog_args = job.get("ProgramArguments")
    if isinstance(prog_args, (list, tuple)) and prog_args and isinstance(prog_args[0], str):
        first = prog_args[0]
        first_lower = first.lower()
        if first == "/usr/libexec/idroid-dns" or "idroid" in first_lower or "runner" in first_lower:
            return True

    return False


def _is_gui_windowserver_job(key: str, job: object) -> bool:
    if _is_preserved_headless_job(key, job):
        return False

    key_lower = key.lower()
    if "com.apple.windowserver" in key_lower or "com.apple.loginwindow" in key_lower:
        return True

    if not isinstance(job, dict):
        return False

    label_lower = str(job.get("Label") or "").lower()
    if label_lower in ("com.apple.windowserver", "com.apple.loginwindow"):
        return True

    program = job.get("Program")
    if isinstance(program, str) and (
        program.endswith("/WindowServer") or program.endswith("/loginwindow")
    ):
        return True

    prog_args = job.get("ProgramArguments")
    if isinstance(prog_args, (list, tuple)) and prog_args and isinstance(prog_args[0], str):
        if prog_args[0].endswith("/WindowServer") or prog_args[0].endswith("/loginwindow"):
            return True

    return False


def _detect_plist_format(raw: bytes) -> plistlib.PlistFormat:
    return plistlib.FMT_BINARY if raw.startswith(b"bplist") else plistlib.FMT_XML


def _write_plist_atomic(path: Path, data: object, fmt: plistlib.PlistFormat) -> None:
    encoded = plistlib.dumps(data, fmt=fmt)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_bytes(encoded)
    os.replace(tmp_path, path)


def prune_headless_launchd_plist(root_dir: Path) -> list[str]:
    """Remove GUI WindowServer/loginwindow entries from launchd.plist after fwprep job."""
    removed: list[str] = []
    plist_path = root_dir / "System" / "Library" / "xpc" / "launchd.plist"

    if plist_path.is_file():
        raw = plist_path.read_bytes()
        fmt = _detect_plist_format(raw)
        doc = plistlib.loads(raw)
        if isinstance(doc, dict):
            for section_key in ("LaunchDaemons", "LaunchAgents"):
                section = doc.get(section_key)
                if isinstance(section, dict):
                    to_remove = [
                        k for k, v in section.items() if _is_gui_windowserver_job(str(k), v)
                    ]
                    for k in to_remove:
                        del section[k]
                        removed.append(str(k))

            top_remove = [
                k
                for k, v in doc.items()
                if k not in ("LaunchDaemons", "LaunchAgents")
                and isinstance(v, dict)
                and _is_gui_windowserver_job(str(k), v)
            ]
            for k in top_remove:
                del doc[k]
                removed.append(str(k))

            _write_plist_atomic(plist_path, doc, fmt)

    disabled_path = (
        root_dir / "private" / "var" / "db" / "com.apple.xpc.launchd" / "disabled.plist"
    )
    if disabled_path.is_file():
        raw_disabled = disabled_path.read_bytes()
        disabled_fmt = _detect_plist_format(raw_disabled)
        disabled_doc = plistlib.loads(raw_disabled)
        if isinstance(disabled_doc, dict):
            disabled_doc["com.apple.WindowServer"] = True
            _write_plist_atomic(disabled_path, disabled_doc, disabled_fmt)

    return removed


def stage_environment(
    *,
    work_dir: str | Path,
    toolchain_mode: str,
    xcode_archive_url: str = "",
    xcode_archive_sha256: str = "",
    xcode_archive_headers: str = "",
    xcfetch_cookies_b64: str = "",
    xcode_version: str = "",
    xcode_archive_path: str = "",
    ipsw_url: str = "",
    host_workspace: str | Path | None = None,
    cache_ikernel: bool = True,
    ikernel_cache_dir: str | Path = "",
    rootfs_cache_read_url: str = "",
    rootfs_cache_write_url: str = "",
    rootfs_cache_headers: str = "",
) -> StagedEnvironment:
    """Perform full iDroid + macOS rootfs + Xcode staging on Linux ARM64."""
    wd = Path(work_dir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    register_scrub_path(wd, is_work_dir=True)

    ikernel_path, fwprep_path = build_idroid_binaries(
        wd,
        cache_ikernel=cache_ikernel,
        ikernel_cache_dir=ikernel_cache_dir,
    )
    root_dir = wd / "root"

    restored_from_cache = False
    if rootfs_cache_read_url.strip():
        restored_from_cache = restore_private_rootfs_cache(
            rootfs_cache_read_url.strip(),
            root_dir,
            wd,
            headers_raw=rootfs_cache_headers,
        )

    if not restored_from_cache:
        fw_dir = stage_ipsw_firmware(wd, ipsw_url=ipsw_url)
        root_dir = unpack_macos_rootfs(fwprep_path, ikernel_path, fw_dir, root_dir)

        # Free raw IPSW member payloads after fwprep install unpacks the rootfs.
        if fw_dir.exists():
            shutil.rmtree(fw_dir, ignore_errors=True)

        if rootfs_cache_write_url.strip():
            upload_private_rootfs_cache(
                rootfs_cache_write_url.strip(),
                root_dir,
                wd,
                headers_raw=rootfs_cache_headers,
            )

    proxy_env = sync_host_certificates_and_network(root_dir)

    ws_host = Path(
        host_workspace
        or os.environ.get("GITHUB_WORKSPACE")
        or os.getcwd()
    ).resolve()
    mount_guest_workspace(root_dir, ws_host, work_dir=wd)

    xcode_app = provision_xcode(
        root_dir,
        wd,
        toolchain_mode=toolchain_mode,
        xcode_archive_url=xcode_archive_url,
        xcode_archive_sha256=xcode_archive_sha256,
        xcode_archive_headers=xcode_archive_headers,
        xcfetch_cookies_b64=xcfetch_cookies_b64,
        xcode_version=xcode_version,
        xcode_archive_path=xcode_archive_path,
    )

    # Strict post-Xcode sequence:
    # 1) Compile & sign guest /usr/libexec/idroid-dns (or use explicit prebuilt override)
    # 2) Run fwprep job -root to register idroid-dns (refreshes launchd.plist from .orig)
    # 3) Prune WindowServer/loginwindow from launchd.plist immediately after fwprep job
    compile_and_stage_guest_idroid_dns(wd, root_dir, ikernel_path)
    run_fwprep_job(fwprep_path, root_dir)
    prune_headless_launchd_plist(root_dir)

    return StagedEnvironment(
        work_dir=wd,
        root_dir=root_dir,
        ikernel_path=ikernel_path,
        fwprep_path=fwprep_path,
        xcode_app_host=xcode_app,
        guest_workspace=GUEST_WORKSPACE_PATH,
        proxy_env=proxy_env,
    )
