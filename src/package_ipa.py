# SPDX-License-Identifier: GPL-3.0-only
"""Linux ARM64 .app code signing (rcodesign / ldid), .ipa/.tipa/.deb packaging, and Mach-O verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import os
import plistlib
import shutil
import stat
import struct
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from src.preflight import (
    get_host_arch,
    register_scrub_path,
    validate_deb_scheme,
    validate_packaging_options,
)

RCODESIGN_VERSION = "0.29.0"
RCODESIGN_RELEASE_URLS = {
    "aarch64": (
        "https://github.com/indygreg/apple-platform-rs/releases/download/"
        "apple-codesign/0.29.0/"
        "apple-codesign-0.29.0-aarch64-unknown-linux-musl.tar.gz"
    ),
    "x86_64": (
        "https://github.com/indygreg/apple-platform-rs/releases/download/"
        "apple-codesign/0.29.0/"
        "apple-codesign-0.29.0-x86_64-unknown-linux-musl.tar.gz"
    ),
}
RCODESIGN_SHA256 = {
    "aarch64": "4af92c87ddf52f5f2d1258a3b4e56c7dcb8f1b2468df744976c5f139e031961f",
    "x86_64": "dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002",
}

MH_MAGIC_64 = 0xFEEDFACF
MH_CIGAM_64 = 0xCFFAEDFE
FAT_MAGIC = 0xCAFEBABE
FAT_CIGAM = 0xBEBAFECA
FAT_MAGIC_64 = 0xCAFEBABF
FAT_CIGAM_64 = 0xBFBAFECA

CPU_TYPE_ARM64 = 0x0100000C
LC_CODE_SIGNATURE = 0x1D
CSMAGIC_EMBEDDED_SIGNATURE = 0xFADE0CC0


@dataclass(frozen=True)
class MachOSliceInfo:
    """Parsed Mach-O 64-bit header and LC_CODE_SIGNATURE metadata."""

    cputype: int
    cpusubtype: int
    filetype: int
    ncmds: int
    has_code_signature: bool
    signature_offset: int
    signature_size: int
    has_superblob: bool


@dataclass(frozen=True)
class MachOInfo:
    """Aggregated verification result for a thin or universal Mach-O binary."""

    is_fat: bool
    slices: tuple[MachOSliceInfo, ...]

    @property
    def has_arm64(self) -> bool:
        return any(s.cputype == CPU_TYPE_ARM64 for s in self.slices)

    @property
    def has_code_signature(self) -> bool:
        return bool(self.slices) and all(s.has_code_signature for s in self.slices)

    @property
    def has_superblob(self) -> bool:
        return bool(self.slices) and all(s.has_superblob for s in self.slices)


@dataclass(frozen=True)
class IpaVerificationResult:
    """Result of verifying a packaged .ipa or .tipa archive."""

    archive_path: Path
    app_bundle_name: str
    bundle_id: str
    executable_name: str
    macho: MachOInfo
    has_embedded_mobileprovision: bool


def _parse_macho_64_slice(data: bytes, offset: int, size: int) -> MachOSliceInfo:
    if size < 32 or offset + size > len(data):
        raise ValueError("Mach-O 64-bit slice is truncated")

    raw_magic = struct.unpack_from("<I", data, offset)[0]
    if raw_magic == MH_MAGIC_64:
        endian = "<"
    elif raw_magic == MH_CIGAM_64:
        endian = ">"
    else:
        raise ValueError(f"Not a 64-bit Mach-O binary (magic=0x{raw_magic:08x})")

    _, cputype, cpusubtype, filetype, ncmds, sizeofcmds, _flags, _reserved = struct.unpack_from(
        f"{endian}IiiIIIII", data, offset
    )
    if 32 + sizeofcmds > size:
        raise ValueError(
            f"Mach-O load commands exceed slice bounds ({32 + sizeofcmds} > {size})"
        )

    pos = offset + 32
    end_cmds = pos + sizeofcmds
    has_sig = False
    sig_off = 0
    sig_size = 0
    has_superblob = False

    for _ in range(ncmds):
        if pos + 8 > end_cmds:
            raise ValueError("Truncated Mach-O load command header")
        cmd, cmdsize = struct.unpack_from(f"{endian}II", data, pos)
        if cmdsize < 8 or pos + cmdsize > end_cmds:
            raise ValueError(f"Invalid Mach-O load command size {cmdsize} for cmd 0x{cmd:x}")
        if cmd == LC_CODE_SIGNATURE:
            if cmdsize < 16:
                raise ValueError("Truncated LC_CODE_SIGNATURE load command")
            sig_off, sig_size = struct.unpack_from(f"{endian}II", data, pos + 8)
            if sig_size == 0 or sig_off + sig_size > size:
                raise ValueError(
                    f"LC_CODE_SIGNATURE points out of bounds (off={sig_off}, size={sig_size}, slice={size})"
                )
            has_sig = True
            if sig_size >= 12:
                blob_magic = struct.unpack_from(">I", data, offset + sig_off)[0]
                has_superblob = blob_magic == CSMAGIC_EMBEDDED_SIGNATURE
        pos += cmdsize

    return MachOSliceInfo(
        cputype=cputype,
        cpusubtype=cpusubtype,
        filetype=filetype,
        ncmds=ncmds,
        has_code_signature=has_sig,
        signature_offset=sig_off,
        signature_size=sig_size,
        has_superblob=has_superblob,
    )


def parse_macho_bytes(data: bytes) -> MachOInfo:
    """Parse a thin 64-bit or fat/universal Mach-O binary from raw bytes."""
    if len(data) < 32:
        raise ValueError(f"Binary too small ({len(data)} bytes) to be a Mach-O file")

    be_magic = struct.unpack_from(">I", data, 0)[0]
    if be_magic in (FAT_MAGIC, FAT_MAGIC_64):
        is_fat64 = be_magic == FAT_MAGIC_64
        nfat = struct.unpack_from(">I", data, 4)[0]
        if nfat == 0:
            raise ValueError("Universal Mach-O header declares zero architectures")
        entry_size = 32 if is_fat64 else 20
        if 8 + nfat * entry_size > len(data):
            raise ValueError("Truncated universal Mach-O fat_arch table")
        slices: list[MachOSliceInfo] = []
        for idx in range(nfat):
            ep = 8 + idx * entry_size
            if is_fat64:
                _cpu, _sub, slice_off, slice_size, _align, _res = struct.unpack_from(
                    ">iiQQII", data, ep
                )
            else:
                _cpu, _sub, slice_off, slice_size, _align = struct.unpack_from(
                    ">iiIII", data, ep
                )
            slices.append(_parse_macho_64_slice(data, slice_off, slice_size))
        return MachOInfo(is_fat=True, slices=tuple(slices))

    return MachOInfo(is_fat=False, slices=(_parse_macho_64_slice(data, 0, len(data)),))


def verify_macho_binary(
    binary_path: str | Path,
    *,
    require_code_signature: bool = True,
    require_arm64: bool = False,
) -> MachOInfo:
    """Verify Mach-O 64-bit structure and optional LC_CODE_SIGNATURE (0x1d)."""
    info = parse_macho_bytes(Path(binary_path).read_bytes())
    if require_arm64 and not info.has_arm64:
        raise ValueError(f"Mach-O binary '{binary_path}' does not contain an arm64 slice")
    if require_code_signature and not info.has_code_signature:
        raise ValueError(
            f"Mach-O binary '{binary_path}' is missing LC_CODE_SIGNATURE (0x1d)"
        )
    return info


def verify_ipa_archive(
    ipa_path: str | Path,
    *,
    require_code_signature: bool = True,
    require_arm64: bool = True,
) -> IpaVerificationResult:
    """Verify .ipa/.tipa Payload/<App>.app structure, Info.plist, and Mach-O signature."""
    archive = Path(ipa_path)
    if not archive.is_file():
        raise FileNotFoundError(f"IPA archive not found: {archive}")

    with zipfile.ZipFile(archive, "r") as zf:
        names = zf.namelist()
        plist_candidates = [
            name
            for name in names
            if name.startswith("Payload/")
            and name.endswith(".app/Info.plist")
            and name.count("/") == 2
        ]
        if not plist_candidates:
            raise ValueError(f"Archive '{archive}' does not contain Payload/<App>.app/Info.plist")

        plist_member = sorted(plist_candidates)[0]
        app_prefix = plist_member[: -len("Info.plist")]
        app_bundle_name = app_prefix.split("/")[1]

        info_plist = plistlib.loads(zf.read(plist_member))
        executable_name = str(info_plist.get("CFBundleExecutable") or "").strip()
        bundle_id = str(info_plist.get("CFBundleIdentifier") or "").strip()
        if not executable_name:
            raise ValueError(f"{plist_member} is missing CFBundleExecutable")

        exec_member = f"{app_prefix}{executable_name}"
        if exec_member not in names:
            raise ValueError(f"Executable '{exec_member}' missing from {archive}")

        macho_info = parse_macho_bytes(zf.read(exec_member))
        if require_arm64 and not macho_info.has_arm64:
            raise ValueError(f"Executable '{exec_member}' lacks an arm64 Mach-O slice")
        if require_code_signature and not macho_info.has_code_signature:
            raise ValueError(
                f"Executable '{exec_member}' in '{archive.name}' lacks LC_CODE_SIGNATURE (0x1d)"
            )

        has_prov = f"{app_prefix}embedded.mobileprovision" in names

    return IpaVerificationResult(
        archive_path=archive,
        app_bundle_name=app_bundle_name,
        bundle_id=bundle_id,
        executable_name=executable_name,
        macho=macho_info,
        has_embedded_mobileprovision=has_prov,
    )


def verify_sha256_file(path: Path, expected_hex: str) -> str:
    """Compute file SHA-256 and assert constant-time match against expected_hex."""
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            hasher.update(chunk)
    actual = hasher.hexdigest().lower()
    expected = expected_hex.strip().lower()
    if not hmac.compare_digest(actual, expected):
        raise RuntimeError(
            f"SHA-256 verification failed for {path.name}: got {actual}, expected {expected}"
        )
    return actual


def ensure_rcodesign(
    work_dir: str | Path,
    *,
    arch: str | None = None,
) -> Path:
    """Locate rcodesign on PATH or download and SHA-256-verify pinned apple-codesign 0.29.0."""
    existing = shutil.which("rcodesign")
    if existing:
        return Path(existing)

    resolved_arch = (arch or get_host_arch()).lower()
    if resolved_arch == "amd64":
        resolved_arch = "x86_64"
    if resolved_arch not in RCODESIGN_RELEASE_URLS:
        raise RuntimeError(
            f"Unsupported architecture '{resolved_arch}' for pinned rcodesign {RCODESIGN_VERSION}"
        )

    bin_dir = Path(work_dir) / "bin"
    cached = bin_dir / "rcodesign"
    if cached.is_file():
        return cached

    url = RCODESIGN_RELEASE_URLS[resolved_arch]
    expected_sha = RCODESIGN_SHA256[resolved_arch]
    bin_dir.mkdir(parents=True, exist_ok=True)
    tarball = bin_dir / f"apple-codesign-{RCODESIGN_VERSION}-{resolved_arch}.tar.gz"

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "xcode-linux-arm-action/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(tarball, "wb") as out_fh:
            shutil.copyfileobj(resp, out_fh)

        verify_sha256_file(tarball, expected_sha)

        with tarfile.open(tarball, "r:gz") as tf:
            target_member = None
            for member in tf.getmembers():
                if member.isfile() and os.path.basename(member.name) == "rcodesign":
                    target_member = member
                    break
            if target_member is None:
                raise RuntimeError(f"'rcodesign' binary not found in {tarball.name}")
            extracted = tf.extractfile(target_member)
            assert extracted is not None
            with open(cached, "wb") as out_fh:
                shutil.copyfileobj(extracted, out_fh)

        os.chmod(cached, 0o755)
        return cached
    finally:
        if tarball.exists():
            try:
                tarball.unlink()
            except OSError:
                pass


def _write_temp_secret_file(
    secret_dir: Path,
    filename: str,
    content: bytes,
    *,
    work_dir: Path | None = None,
) -> Path:
    secret_dir.mkdir(parents=True, exist_ok=True)
    target = secret_dir / filename
    register_scrub_path(target, work_dir=work_dir)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content)
    finally:
        os.close(fd)
    return target


def _collect_nested_sign_targets(app_dir: Path) -> list[Path]:
    """Return nested bundles and dylibs in bottom-up signing order."""
    targets: list[Path] = []
    for subdir_name in ("Frameworks", "PlugIns", "Extensions", "Watch"):
        subdir = app_dir / subdir_name
        if not subdir.is_dir():
            continue
        for item in sorted(subdir.rglob("*")):
            if item.is_file() and item.suffix == ".dylib":
                targets.append(item)
            elif item.is_dir() and item.suffix in (".framework", ".appex", ".app"):
                targets.append(item)

    # Sort deepest paths first so inner components are signed before enclosing bundles.
    targets.sort(key=lambda p: (len(p.parts), str(p)), reverse=True)
    return targets


def _sign_with_rcodesign(
    rcodesign_bin: Path,
    app_dir: Path,
    *,
    p12_path: Path | None = None,
    p12_password_file: Path | None = None,
    entitlements_path: Path | None = None,
) -> None:
    def _build_cmd(target: Path, include_entitlements: bool) -> list[str]:
        cmd = [str(rcodesign_bin), "sign"]
        if p12_path is not None:
            cmd.extend(["--p12-file", str(p12_path)])
            if p12_password_file is not None:
                cmd.extend(["--p12-password-file", str(p12_password_file)])
        if include_entitlements and entitlements_path is not None:
            cmd.extend(["--entitlements-xml-file", str(entitlements_path)])
        cmd.append(str(target))
        return cmd

    for nested in _collect_nested_sign_targets(app_dir):
        subprocess.run(_build_cmd(nested, include_entitlements=False), check=True)

    subprocess.run(_build_cmd(app_dir, include_entitlements=True), check=True)


def _sign_with_ldid(
    app_dir: Path,
    *,
    entitlements_path: Path | None = None,
) -> None:
    ldid_bin = shutil.which("ldid")
    if not ldid_bin:
        raise RuntimeError("signer='ldid' selected, but 'ldid' was not found on PATH")

    ent_flag = f"-S{entitlements_path}" if entitlements_path is not None else "-S"

    for nested in _collect_nested_sign_targets(app_dir):
        if nested.is_file():
            subprocess.run([ldid_bin, "-S", str(nested)], check=True)
        elif nested.is_dir():
            info_plist = nested / "Info.plist"
            if info_plist.is_file():
                exec_name = plistlib.loads(info_plist.read_bytes()).get("CFBundleExecutable")
                if exec_name and (nested / exec_name).is_file():
                    subprocess.run([ldid_bin, "-S", str(nested / exec_name)], check=True)

    app_info = app_dir / "Info.plist"
    if not app_info.is_file():
        raise ValueError(f"App bundle '{app_dir}' is missing Info.plist")
    exec_name = plistlib.loads(app_info.read_bytes()).get("CFBundleExecutable")
    if not exec_name:
        raise ValueError(f"{app_info} is missing CFBundleExecutable")
    subprocess.run([ldid_bin, ent_flag, str(app_dir / exec_name)], check=True)


def bundle_app_to_ipa(app_dir: str | Path, output_path: str | Path) -> Path:
    """Bundle <App>.app into Payload/<App>.app inside a ZIP (.ipa / .tipa) archive."""
    src_app = Path(app_dir).resolve()
    if not src_app.is_dir() or src_app.suffix != ".app":
        raise ValueError(f"Expected an existing .app bundle directory, got: {src_app}")

    out_file = Path(output_path).resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)
    app_name = src_app.name

    with zipfile.ZipFile(out_file, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(src_app, followlinks=False):
            root_path = Path(root)
            rel_dir = root_path.relative_to(src_app)
            arc_dir = Path("Payload") / app_name / rel_dir

            # Preserve symlinks pointing to directories too.
            for dname in list(dirs):
                dpath = root_path / dname
                if dpath.is_symlink():
                    dirs.remove(dname)
                    target = os.readlink(dpath)
                    zi = zipfile.ZipInfo((arc_dir / dname).as_posix())
                    zi.create_system = 3
                    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                    zf.writestr(zi, target)

            for fname in sorted(files):
                fpath = root_path / fname
                arcname = (arc_dir / fname).as_posix()
                if fpath.is_symlink():
                    target = os.readlink(fpath)
                    zi = zipfile.ZipInfo(arcname)
                    zi.create_system = 3
                    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                    zf.writestr(zi, target)
                else:
                    st = fpath.stat()
                    zi = zipfile.ZipInfo.from_file(fpath, arcname)
                    zi.create_system = 3
                    mode = stat.S_IMODE(st.st_mode)
                    # Ensure Mach-O main executables retain +x on Windows hosts too.
                    if rel_dir == Path(".") and fname == src_app.stem:
                        mode |= 0o755
                    zi.external_attr = (stat.S_IFREG | mode) << 16
                    with open(fpath, "rb") as fh:
                        zf.writestr(zi, fh.read(), compress_type=zipfile.ZIP_DEFLATED)

    return out_file


def _ar_entry(name: str, payload: bytes) -> bytes:
    header = (
        f"{name:<16}"
        f"{0:<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{'100644':<8}"
        f"{len(payload):<10}"
        "`\n"
    ).encode("ascii")
    assert len(header) == 60
    pad = b"\n" if len(payload) % 2 == 1 else b""
    return header + payload + pad


_DEB_SCHEME_CONFIG = {
    "rootless": {
        "architecture": "iphoneos-arm64",
        "apps_prefix": "./var/jb/Applications",
        "tag": "role::enduser, compatible::ios, scheme::rootless",
    },
    "roothide": {
        "architecture": "iphoneos-arm64e",
        "apps_prefix": "./Applications",
        "tag": "role::enduser, compatible::ios, scheme::roothide",
    },
    "standard": {
        "architecture": "iphoneos-arm",
        "apps_prefix": "./Applications",
        "tag": "role::enduser, compatible::ios",
    },
}


def bundle_app_to_deb(
    app_dir: str | Path,
    output_path: str | Path,
    *,
    deb_scheme: str = "rootless",
) -> Path:
    """Package <App>.app into an iOS Debian (.deb) package (rootless, roothide, or standard)."""
    scheme = validate_deb_scheme(deb_scheme)
    cfg = _DEB_SCHEME_CONFIG[scheme]

    src_app = Path(app_dir).resolve()
    info_plist = src_app / "Info.plist"
    if not info_plist.is_file():
        raise ValueError(f"App bundle '{src_app}' is missing Info.plist")

    plist = plistlib.loads(info_plist.read_bytes())
    bundle_id = str(plist.get("CFBundleIdentifier") or f"local.{src_app.stem.lower()}").lower()
    pkg_name = "".join(ch if ch.isalnum() or ch in "+-." else "-" for ch in bundle_id)
    version = str(plist.get("CFBundleShortVersionString") or "1.0.0")
    display_name = str(plist.get("CFBundleDisplayName") or plist.get("CFBundleName") or src_app.stem)

    control_text = (
        f"Package: {pkg_name}\n"
        f"Name: {display_name}\n"
        f"Version: {version}\n"
        f"Architecture: {cfg['architecture']}\n"
        "Section: Applications\n"
        "Maintainer: xcode-linux-arm-action\n"
        f"Tag: {cfg['tag']}\n"
        f"Description: {display_name} packaged on Linux ARM64 ({scheme})\n"
    ).encode("utf-8")

    control_buf = io.BytesIO()
    with tarfile.open(fileobj=control_buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("./control")
        ti.size = len(control_text)
        ti.mode = 0o644
        tf.addfile(ti, io.BytesIO(control_text))

    data_buf = io.BytesIO()
    with tarfile.open(fileobj=data_buf, mode="w:gz") as tf:
        tf.add(src_app, arcname=f"{cfg['apps_prefix']}/{src_app.name}")

    out_file = Path(output_path).resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)
    deb_bytes = (
        b"!<arch>\n"
        + _ar_entry("debian-binary", b"2.0\n")
        + _ar_entry("control.tar.gz", control_buf.getvalue())
        + _ar_entry("data.tar.gz", data_buf.getvalue())
    )
    out_file.write_bytes(deb_bytes)
    return out_file


package_deb = bundle_app_to_deb


def package_and_sign_app(
    app_path: str | Path,
    *,
    output_path: str | Path | None = None,
    package_format: str = "ipa",
    signer: str = "rcodesign",
    p12_base64: str = "",
    p12_file: str = "",
    p12_password: str = "",
    mobileprovision_base64: str = "",
    mobileprovision_file: str = "",
    entitlements_path: str = "",
    deb_scheme: str = "rootless",
    audit_ipa: bool = False,
    require_privacy_manifest: bool = True,
    upload_testflight: bool = False,
    asc_key_id: str = "",
    asc_issuer_id: str = "",
    asc_private_key: str = "",
    work_dir: str | Path | None = None,
    verify_signature: bool | None = None,
) -> Path:
    """Embed provisioning profile, sign .app on Linux, package (.ipa/.tipa/.deb), audit, and optionally upload."""
    fmt, sgn = validate_packaging_options(package_format, signer)
    if fmt == "deb":
        validate_deb_scheme(deb_scheme)
    src_app = Path(app_path).resolve()
    if not src_app.is_dir():
        raise FileNotFoundError(f"App bundle not found: {src_app}")

    wd = Path(work_dir).resolve() if work_dir else Path(tempfile.mkdtemp(prefix="xcode-pkg-"))
    secret_dir = wd / "tmp" / "signing-secrets"
    register_scrub_path(secret_dir, work_dir=wd if work_dir else None)

    temp_p12: Path | None = None
    temp_pw: Path | None = None
    temp_prov: Path | None = None

    try:
        # 1. Embed .mobileprovision if supplied.
        prov_src: Path | None = None
        if mobileprovision_file.strip():
            prov_src = Path(mobileprovision_file.strip()).resolve()
            if not prov_src.is_file():
                raise FileNotFoundError(f"mobileprovision-file not found: {prov_src}")
        elif mobileprovision_base64.strip():
            raw_prov = base64.b64decode(mobileprovision_base64.strip(), validate=True)
            temp_prov = _write_temp_secret_file(
                secret_dir, "embedded.mobileprovision", raw_prov, work_dir=wd if work_dir else None
            )
            prov_src = temp_prov

        if prov_src is not None:
            shutil.copyfile(prov_src, src_app / "embedded.mobileprovision")

        # 2. Prepare temporary .p12 & password file if supplied.
        p12_src: Path | None = None
        if p12_file.strip():
            p12_src = Path(p12_file.strip()).resolve()
            if not p12_src.is_file():
                raise FileNotFoundError(f"p12-file not found: {p12_src}")
        elif p12_base64.strip():
            raw_p12 = base64.b64decode(p12_base64.strip(), validate=True)
            temp_p12 = _write_temp_secret_file(
                secret_dir, "signing.p12", raw_p12, work_dir=wd if work_dir else None
            )
            p12_src = temp_p12

        if p12_src is not None and p12_password:
            temp_pw = _write_temp_secret_file(
                secret_dir,
                "p12-password.txt",
                p12_password.encode("utf-8"),
                work_dir=wd if work_dir else None,
            )

        ent_path = Path(entitlements_path.strip()).resolve() if entitlements_path.strip() else None
        if ent_path is not None and not ent_path.is_file():
            raise FileNotFoundError(f"entitlements-path not found: {ent_path}")

        # 3. Code-sign bottom-up on Linux.
        if sgn == "rcodesign":
            rcodesign_bin = ensure_rcodesign(wd)
            _sign_with_rcodesign(
                rcodesign_bin,
                src_app,
                p12_path=p12_src,
                p12_password_file=temp_pw,
                entitlements_path=ent_path,
            )
        elif sgn == "ldid":
            _sign_with_ldid(src_app, entitlements_path=ent_path)

        # 4. Package into requested artifact format.
        if output_path and str(output_path).strip():
            out_file = Path(str(output_path).strip()).resolve()
        else:
            out_file = src_app.parent / f"{src_app.stem}.{fmt}"

        if fmt in ("ipa", "tipa"):
            packaged = bundle_app_to_ipa(src_app, out_file)
            need_sig = (sgn != "none") if verify_signature is None else verify_signature
            verify_ipa_archive(packaged, require_code_signature=need_sig, require_arm64=True)

            if audit_ipa:
                from src.ipa_audit_and_upload import audit_ipa_bundle

                audit_result = audit_ipa_bundle(
                    packaged,
                    mobileprovision_path=prov_src,
                    require_privacy_manifest=require_privacy_manifest,
                )
                if not audit_result.get("passed", False):
                    errors = "; ".join(audit_result.get("errors", []))
                    raise RuntimeError(
                        f"Pre-submission IPA audit failed for {packaged.name}: {errors}"
                    )

            if upload_testflight:
                from src.ipa_audit_and_upload import upload_ipa_to_testflight

                upload_ipa_to_testflight(
                    packaged,
                    key_id=asc_key_id,
                    issuer_id=asc_issuer_id,
                    private_key_input=asc_private_key,
                    work_dir=wd,
                )
            return packaged

        return bundle_app_to_deb(src_app, out_file, deb_scheme=deb_scheme)
    finally:
        for tmp_secret in (temp_p12, temp_pw, temp_prov):
            if tmp_secret is not None and tmp_secret.exists():
                try:
                    tmp_secret.unlink()
                except OSError:
                    pass
        if secret_dir.exists():
            shutil.rmtree(secret_dir, ignore_errors=True)
