# SPDX-License-Identifier: GPL-3.0-only
"""Host-side SwiftPM pre-resolution and pre-linked KMP/Flutter framework staging.

ARM Neoverse-N2 CI runners lack Apple Silicon MAP_JIT APRR hardware registers, so
JIT-intensive workloads (JVM/Gradle and complex SwiftPM manifest/plugin evaluation)
can hit SIGILL inside ikernel. Pre-resolving SwiftPM dependencies and pre-linking
KMP iosArm64 / Flutter AOT frameworks natively on Linux avoids guest MAP_JIT traps.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_XCODEGEN_VERSION = "2.49.1"
XCODEGEN_REPO_URL = "https://github.com/yonaskolb/XcodeGen.git"
GUEST_SOURCE_PACKAGES_PATH = "/work/SourcePackages"
OFFLINE_XCODEBUILD_SWIFTPM_FLAGS = (
    "-clonedSourcePackagesDirPath",
    GUEST_SOURCE_PACKAGES_PATH,
    "-disableAutomaticPackageResolution",
    "-skipPackageUpdates",
)

MACHO_MAGICS = frozenset({
    0xFEEDFACF,  # MH_MAGIC_64
    0xCFFAEDFE,  # MH_CIGAM_64
    0xFEEDFACE,  # MH_MAGIC
    0xCEFAEDFE,  # MH_CIGAM
    0xCAFEBABE,  # FAT_MAGIC
    0xBEBAFECA,  # FAT_CIGAM
    0xCAFEBABF,  # FAT_MAGIC_64
    0xBFBAFECA,  # FAT_CIGAM_64
})


@dataclass(frozen=True)
class SwiftPMPrepResult:
    """Result of host-side SwiftPM pre-resolution."""

    host_source_packages: Path
    guest_source_packages: str
    resolved_pins: list[str]
    xcodebuild_flags: tuple[str, ...]


@dataclass(frozen=True)
class StagedFramework:
    """Metadata for a validated KMP or Flutter framework staged for Xcode."""

    name: str
    kind: str  # "framework" or "xcframework"
    source_path: Path
    staged_path: Path


@dataclass(frozen=True)
class CocoapodsPrepResult:
    """Result of host-side CocoaPods pre-installation."""

    podfile_path: Path | None
    pods_dir: Path | None
    executed: bool
    command: tuple[str, ...]


@dataclass(frozen=True)
class XcodeGenPrepResult:
    """Result of host-side XcodeGen project generation."""

    spec_path: Path | None
    executed: bool
    xcodegen_bin: Path | None
    version: str
    command: tuple[str, ...]


def _is_macho_or_static_archive(binary_path: Path) -> bool:
    """Return True if binary_path starts with a valid Mach-O or Unix ar static archive magic."""
    if not binary_path.is_file() or binary_path.stat().st_size < 8:
        return False
    header = binary_path.read_bytes()[:8]
    if header[:7] == b"!<arch>":
        return True
    magic_le = struct.unpack_from("<I", header, 0)[0]
    magic_be = struct.unpack_from(">I", header, 0)[0]
    return magic_le in MACHO_MAGICS or magic_be in MACHO_MAGICS


def find_package_resolved(project_dir: Path) -> Path | None:
    """Locate Package.resolved inside a SwiftPM package or Xcode project."""
    direct = project_dir / "Package.resolved"
    if direct.is_file():
        return direct
    for pattern in (
        "*.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved",
        "*.xcworkspace/xcshareddata/swiftpm/Package.resolved",
    ):
        matches = sorted(project_dir.glob(pattern))
        if matches:
            return matches[0]
    return None


def parse_package_resolved(resolved_path: Path) -> list[dict[str, str]]:
    """Parse SwiftPM Package.resolved (v1, v2, and v3 schemas)."""
    data = json.loads(resolved_path.read_text(encoding="utf-8"))
    version = data.get("version", 1)
    pins_raw = data.get("pins", []) if version >= 2 else data.get("object", {}).get("pins", [])
    pins: list[dict[str, str]] = []
    for entry in pins_raw:
        identity = entry.get("identity") or entry.get("package") or ""
        location = entry.get("location") or entry.get("repositoryURL") or ""
        state = entry.get("state") or {}
        revision = state.get("revision") or ""
        tag = state.get("version") or state.get("branch") or ""
        if identity and location:
            pins.append(
                {
                    "identity": str(identity),
                    "location": str(location),
                    "revision": str(revision),
                    "ref": str(tag),
                }
            )
    return pins


def _checkout_resolved_pins(pins: list[dict[str, str]], checkouts_dir: Path) -> list[str]:
    """Check out pinned SwiftPM git repositories on the Linux host into checkouts_dir."""
    checkouts_dir.mkdir(parents=True, exist_ok=True)
    checked_out: list[str] = []
    git_bin = shutil.which("git")
    if not git_bin:
        return checked_out

    for pin in pins:
        identity = pin["identity"]
        location = pin["location"]
        revision = pin["revision"]
        target = checkouts_dir / identity
        if (target / ".git").exists():
            checked_out.append(identity)
            continue

        target.mkdir(parents=True, exist_ok=True)
        subprocess.run([git_bin, "init", "-q", str(target)], check=True)
        subprocess.run([git_bin, "-C", str(target), "remote", "add", "origin", location], check=True)
        if revision:
            subprocess.run(
                [git_bin, "-C", str(target), "fetch", "--depth", "1", "origin", revision],
                check=True,
            )
            subprocess.run([git_bin, "-C", str(target), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
        else:
            ref = pin.get("ref") or "HEAD"
            subprocess.run(
                [git_bin, "-C", str(target), "fetch", "--depth", "1", "origin", ref],
                check=True,
            )
            subprocess.run([git_bin, "-C", str(target), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
        checked_out.append(identity)
    return checked_out


def prepare_swiftpm_dependencies(
    project_dir: str | Path,
    source_packages_dir: str | Path,
    *,
    guest_source_packages: str = GUEST_SOURCE_PACKAGES_PATH,
) -> SwiftPMPrepResult:
    """Pre-resolve SwiftPM packages & binary xcframeworks on Linux ARM64 host."""
    proj = Path(project_dir).resolve()
    sp_dir = Path(source_packages_dir).resolve()
    sp_dir.mkdir(parents=True, exist_ok=True)
    (sp_dir / "checkouts").mkdir(parents=True, exist_ok=True)
    (sp_dir / "artifacts").mkdir(parents=True, exist_ok=True)

    resolved_pins: list[str] = []
    package_swift = proj / "Package.swift"
    swift_bin = shutil.which("swift")

    if package_swift.is_file() and swift_bin:
        print(
            f"[prepare_host_deps] Resolving SwiftPM packages on host Linux for {proj} -> {sp_dir}",
            flush=True,
        )
        subprocess.run(
            [
                swift_bin,
                "package",
                "--package-path",
                str(proj),
                "--scratch-path",
                str(sp_dir),
                "resolve",
            ],
            check=True,
        )

    resolved_file = find_package_resolved(proj)
    if resolved_file is not None:
        pins = parse_package_resolved(resolved_file)
        resolved_pins = [p["identity"] for p in pins]
        if not (package_swift.is_file() and swift_bin):
            _checkout_resolved_pins(pins, sp_dir / "checkouts")

    flags = (
        "-clonedSourcePackagesDirPath",
        guest_source_packages,
        "-disableAutomaticPackageResolution",
        "-skipPackageUpdates",
    )
    return SwiftPMPrepResult(
        host_source_packages=sp_dir,
        guest_source_packages=guest_source_packages,
        resolved_pins=resolved_pins,
        xcodebuild_flags=flags,
    )


def validate_framework_bundle(bundle_path: Path) -> None:
    """Validate that a .framework or .xcframework contains intact Mach-O/static slices."""
    if not bundle_path.is_dir():
        raise ValueError(f"Framework path does not exist or is not a directory: {bundle_path}")

    if bundle_path.suffix == ".framework":
        info_plist = bundle_path / "Info.plist"
        exec_name = bundle_path.stem
        if info_plist.is_file():
            with open(info_plist, "rb") as fh:
                plist = plistlib.load(fh)
            exec_name = str(plist.get("CFBundleExecutable") or exec_name)
        binary = bundle_path / exec_name
        if not _is_macho_or_static_archive(binary):
            raise ValueError(
                f"Framework '{bundle_path.name}' binary '{binary}' is missing or not a valid Mach-O/archive"
            )
        return

    if bundle_path.suffix == ".xcframework":
        info_plist = bundle_path / "Info.plist"
        if not info_plist.is_file():
            raise ValueError(f"XCFramework '{bundle_path.name}' is missing Info.plist")
        with open(info_plist, "rb") as fh:
            plist = plistlib.load(fh)
        libraries = plist.get("AvailableLibraries") or []
        if not libraries:
            raise ValueError(f"XCFramework '{bundle_path.name}' declares no AvailableLibraries")
        for lib in libraries:
            lib_id = lib.get("LibraryIdentifier")
            lib_path = lib.get("LibraryPath")
            if not lib_id or not lib_path:
                raise ValueError(f"Malformed AvailableLibraries entry in {info_plist}")
            slice_path = bundle_path / str(lib_id) / str(lib_path)
            if slice_path.suffix == ".framework":
                validate_framework_bundle(slice_path)
            elif not _is_macho_or_static_archive(slice_path):
                raise ValueError(
                    f"XCFramework slice '{slice_path}' is missing or not a valid Mach-O/archive"
                )
        return

    raise ValueError(f"Unsupported framework bundle type: {bundle_path}")


def stage_prebuilt_frameworks(
    search_dirs: Iterable[str | Path],
    dest_dir: str | Path,
) -> list[StagedFramework]:
    """Validate and stage pre-linked KMP iosArm64 or Flutter AOT frameworks for Xcode."""
    out_dir = Path(dest_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    staged: list[StagedFramework] = []

    for raw_dir in search_dirs:
        base = Path(raw_dir)
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            if entry.suffix not in (".framework", ".xcframework") or not entry.is_dir():
                continue
            validate_framework_bundle(entry)
            target = out_dir / entry.name
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(entry, target, symlinks=True)
            staged.append(
                StagedFramework(
                    name=entry.name,
                    kind=entry.suffix.lstrip("."),
                    source_path=entry.resolve(),
                    staged_path=target,
                )
            )
    return staged


def find_podfile(project_dir: Path) -> Path | None:
    """Locate a Podfile in project_dir or standard mobile subdirectories (ios/)."""
    for candidate in (project_dir / "Podfile", project_dir / "ios" / "Podfile"):
        if candidate.is_file():
            return candidate
    return None


def prepare_cocoapods(project_dir: str | Path) -> CocoapodsPrepResult:
    """Run bundle exec pod install or pod install natively on the Linux ARM64 host."""
    proj = Path(project_dir).resolve()
    podfile = find_podfile(proj)
    if podfile is None:
        return CocoapodsPrepResult(
            podfile_path=None, pods_dir=None, executed=False, command=()
        )

    pod_dir = podfile.parent
    bundle_bin = shutil.which("bundle")
    pod_bin = shutil.which("pod")

    has_gemfile = (pod_dir / "Gemfile").is_file() or (proj / "Gemfile").is_file()
    if has_gemfile and bundle_bin:
        cmd = [bundle_bin, "exec", "pod", "install"]
    elif pod_bin:
        cmd = [pod_bin, "install"]
    else:
        raise RuntimeError(
            "prepare-cocoapods enabled and Podfile found, but neither 'bundle' nor 'pod' "
            "was found on PATH on the Linux host."
        )

    env = os.environ.copy()
    env.setdefault("LANG", "en_US.UTF-8")
    env.setdefault("LC_ALL", "en_US.UTF-8")

    print(f"[prepare_host_deps] Running CocoaPods on host Linux in {pod_dir}: {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(pod_dir), env=env, check=True)
    return CocoapodsPrepResult(
        podfile_path=podfile,
        pods_dir=pod_dir / "Pods",
        executed=True,
        command=tuple(cmd),
    )


def find_xcodegen_spec(project_dir: Path) -> Path | None:
    """Locate project.yml / project.yaml in project_dir or common iOS/Tauri paths."""
    candidates = (
        project_dir / "project.yml",
        project_dir / "project.yaml",
        project_dir / "ios" / "project.yml",
        project_dir / "src-tauri" / "gen" / "apple" / "project.yml",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def ensure_xcodegen(
    version: str = DEFAULT_XCODEGEN_VERSION,
    *,
    work_dir: str | Path | None = None,
) -> Path:
    """Locate xcodegen on PATH/cache or build yonaskolb/XcodeGen on Linux ARM64."""
    existing = shutil.which("xcodegen")
    if existing:
        return Path(existing)

    tool_cache = os.environ.get("RUNNER_TOOL_CACHE", "").strip()
    cache_candidates: list[Path] = []
    if tool_cache:
        cache_candidates.append(
            Path(tool_cache).resolve() / "xcodegen" / version / "aarch64" / "xcodegen"
        )
    if work_dir:
        cache_candidates.append(Path(work_dir).resolve() / "bin" / "xcodegen")

    for candidate in cache_candidates:
        if candidate.is_file():
            return candidate

    swift_bin = shutil.which("swift")
    git_bin = shutil.which("git")
    if not (swift_bin and git_bin):
        raise RuntimeError(
            f"prepare-xcodegen enabled (version {version}), but 'xcodegen' was not found on PATH "
            "and 'swift'/'git' are unavailable to build yonaskolb/XcodeGen natively on Linux."
        )

    out_bin = cache_candidates[0] if cache_candidates else (Path.cwd() / ".xcodegen" / "xcodegen")
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    build_root = (
        Path(work_dir).resolve() / f"xcodegen-src-{version}"
        if work_dir
        else out_bin.parent / f"src-{version}"
    )

    try:
        if build_root.exists():
            shutil.rmtree(build_root)
        subprocess.run(
            [git_bin, "clone", "--depth", "1", "--branch", version, XCODEGEN_REPO_URL, str(build_root)],
            check=True,
        )
        subprocess.run(
            [swift_bin, "build", "-c", "release", "--product", "xcodegen"],
            cwd=str(build_root),
            check=True,
        )
        built_bin = build_root / ".build" / "release" / "xcodegen"
        if not built_bin.is_file():
            raise RuntimeError(f"swift build did not produce {built_bin}")
        shutil.copy2(built_bin, out_bin)
        os.chmod(out_bin, 0o755)
        return out_bin
    finally:
        if build_root.exists():
            shutil.rmtree(build_root, ignore_errors=True)


def prepare_xcodegen(
    project_dir: str | Path,
    *,
    version: str = DEFAULT_XCODEGEN_VERSION,
    work_dir: str | Path | None = None,
) -> XcodeGenPrepResult:
    """Run Linux ARM64 xcodegen generate when project.yml is present before launching ikernel."""
    proj = Path(project_dir).resolve()
    spec = find_xcodegen_spec(proj)
    if spec is None:
        return XcodeGenPrepResult(
            spec_path=None,
            executed=False,
            xcodegen_bin=None,
            version=version,
            command=(),
        )

    xcodegen_bin = ensure_xcodegen(version=version, work_dir=work_dir)
    cmd = [str(xcodegen_bin), "generate", "--spec", str(spec)]
    print(
        f"[prepare_host_deps] Running XcodeGen {version} on host Linux in {spec.parent}: {' '.join(cmd)}",
        flush=True,
    )
    subprocess.run(cmd, cwd=str(spec.parent), check=True)
    return XcodeGenPrepResult(
        spec_path=spec,
        executed=True,
        xcodegen_bin=xcodegen_bin,
        version=version,
        command=tuple(cmd),
    )
