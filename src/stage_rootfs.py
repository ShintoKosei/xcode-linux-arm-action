# SPDX-License-Identifier: GPL-3.0-only
"""Stage iDroid ARM64 Linux binaries, macOS rootfs via HTTP Range IPSW, and Xcode."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import shutil
import subprocess
import tarfile
import tempfile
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


def build_idroid_binaries(
    work_dir: Path,
    *,
    skip_fwprep: bool = False,
    no_apt: bool = False,
) -> tuple[Path, Path]:
    """Build upstream tiann/iDroid ikernel and fwprep natively for Linux ARM64."""
    bin_dir = work_dir / "bin"
    ikernel_path = bin_dir / "ikernel"
    fwprep_path = bin_dir / "fwprep"

    if ikernel_path.is_file() and (skip_fwprep or fwprep_path.is_file()):
        return ikernel_path, fwprep_path

    script = REPO_ROOT / "src" / "build_idroid.sh"
    cmd = ["bash", str(script), "--work-dir", str(work_dir), "--out-dir", str(bin_dir)]
    if skip_fwprep:
        cmd.append("--skip-fwprep")
    if no_apt:
        cmd.append("--no-apt")

    subprocess.run(cmd, check=True)
    if not ikernel_path.is_file():
        raise RuntimeError(f"build_idroid.sh did not produce expected binary: {ikernel_path}")
    if not skip_fwprep and not fwprep_path.is_file():
        raise RuntimeError(f"build_idroid.sh did not produce expected binary: {fwprep_path}")
    return ikernel_path, fwprep_path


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

    # Refresh macOS Data volume state and headless launchd pruning/cache patches.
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
    subprocess.run(
        [str(fwprep_path), "job", "-root", str(root_dir)],
        check=True,
    )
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
        for candidate_str in HOST_CA_CANDIDATES:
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
            tf.extractall(path=extract_dir, filter="data")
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
) -> Path:
    """Provision Xcode.app strictly via 'url' or 'xcfetch'."""
    mode = validate_toolchain_mode(
        toolchain_mode,
        xcode_archive_url=xcode_archive_url,
        xcfetch_cookies_b64=xcfetch_cookies_b64,
        require_credentials=True,
    )
    xcode_app = root_dir / "Applications" / "Xcode.app"
    if (xcode_app / "Contents" / "Info.plist").is_file():
        return xcode_app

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


def stage_optional_guest_dns(work_dir: Path, root_dir: Path) -> Path | None:
    """Install a prebuilt Darwin idroid-dns-mac binary if provided by the environment."""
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


def stage_environment(
    *,
    work_dir: str | Path,
    toolchain_mode: str,
    xcode_archive_url: str = "",
    xcode_archive_sha256: str = "",
    xcode_archive_headers: str = "",
    xcfetch_cookies_b64: str = "",
    xcode_version: str = "",
    ipsw_url: str = "",
    host_workspace: str | Path | None = None,
) -> StagedEnvironment:
    """Perform full iDroid + macOS rootfs + Xcode staging on Linux ARM64."""
    wd = Path(work_dir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    register_scrub_path(wd, is_work_dir=True)

    ikernel_path, fwprep_path = build_idroid_binaries(wd)
    fw_dir = stage_ipsw_firmware(wd, ipsw_url=ipsw_url)
    root_dir = unpack_macos_rootfs(fwprep_path, ikernel_path, fw_dir, wd / "root")

    # Free raw IPSW member payloads after fwprep install unpacks the rootfs.
    if fw_dir.exists():
        shutil.rmtree(fw_dir, ignore_errors=True)

    stage_optional_guest_dns(wd, root_dir)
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
    )

    return StagedEnvironment(
        work_dir=wd,
        root_dir=root_dir,
        ikernel_path=ikernel_path,
        fwprep_path=fwprep_path,
        xcode_app_host=xcode_app,
        guest_workspace=GUEST_WORKSPACE_PATH,
        proxy_env=proxy_env,
    )
