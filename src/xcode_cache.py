# SPDX-License-Identifier: GPL-3.0-only
"""Private-repo actions/cache Xcode provisioning helpers (seed on macOS, restore on Linux).

Usage: python3 -m src.xcode_cache <check-license|seed-keys|seed-prepare|restore-finalize>

All archives live only inside the caller's own repository-scoped Actions cache; nothing
is uploaded to any external endpoint and every staged path is registered for unconditional
removal by dist/post.mjs.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from src.preflight import (
    append_github_env,
    enforce_apple_license,
    get_input,
    register_scrub_path,
    set_github_output,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_KEY_PREFIX = "xcode-linux-arm-v1"
DEFAULT_STAGING_DIRNAME = ".xcode-linux-arm-cache"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
COMPONENT_KINDS = {"xcode-slim": "slim", "iphoneos-sdk": "ios-sdk"}
ARCHIVE_NAMES = {"slim": "xcode-slim.tar.zst", "ios-sdk": "iphoneos-sdk.tar.zst"}
CREATE_ARCHIVE_SCRIPT = REPO_ROOT / "tools" / "create-private-xcode-archive.sh"


class XcodeCacheError(RuntimeError):
    """Raised for actionable seed/restore failures."""


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def verify_sha256(path: Path, expected: str) -> str:
    actual = sha256_file(path)
    if not hmac.compare_digest(actual, expected.strip().lower()):
        raise XcodeCacheError(
            f"SHA-256 mismatch for cached archive {path.name}: got {actual}, expected {expected.strip().lower()}"
        )
    return actual


def staging_root(staging_dir: str = "") -> Path:
    """Absolute staging root (workspace-relative default keeps the cache version stable across OSes)."""
    base = Path(os.environ.get("GITHUB_WORKSPACE") or os.getcwd())
    raw = staging_dir.strip() or DEFAULT_STAGING_DIRNAME
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else (base / candidate).resolve()


def compute_cache_keys(prefix: str, xcode_version: str, build_version: str) -> dict[str, str]:
    pfx = prefix.strip() or DEFAULT_CACHE_KEY_PREFIX
    return {
        "slim-cache-key": f"{pfx}-slim-{xcode_version}-{build_version}",
        "ios-sdk-cache-key": f"{pfx}-ios-sdk-{xcode_version}-{build_version}",
    }


def read_xcode_identity(xcode_app: Path) -> tuple[str, str]:
    """Return (marketing version, product build version) from the Xcode bundle plists."""
    info = xcode_app / "Contents" / "Info.plist"
    ver_plist = xcode_app / "Contents" / "version.plist"
    if not info.is_file():
        raise XcodeCacheError(f"Not an Xcode bundle (missing Contents/Info.plist): {xcode_app}")
    info_data = plistlib.loads(info.read_bytes())
    version = str(info_data.get("CFBundleShortVersionString") or "").strip()
    build = ""
    if ver_plist.is_file():
        ver_data = plistlib.loads(ver_plist.read_bytes())
        build = str(ver_data.get("ProductBuildVersion") or ver_data.get("BuildVersion") or "").strip()
    if not version or not build:
        raise XcodeCacheError(f"Unable to read Xcode version/build from {xcode_app}")
    return version, build


def locate_xcode(
    xcode_path: str = "",
    xcode_version: str = "",
    *,
    applications_dir: Path = Path("/Applications"),
    run: Callable[..., Any] = subprocess.run,
) -> Path:
    """Resolve the host Xcode.app from an explicit path, a version selector, or xcode-select."""
    if xcode_path.strip():
        app = Path(xcode_path.strip())
        if not (app / "Contents" / "Info.plist").is_file():
            raise XcodeCacheError(f"xcode-path is not a valid Xcode.app: {app}")
        return app

    if xcode_version.strip():
        ver = xcode_version.strip()
        matches = sorted(applications_dir.glob(f"Xcode_{ver}*.app"))
        if matches:
            return matches[0]
        for candidate in sorted(applications_dir.glob("Xcode*.app")):
            try:
                if read_xcode_identity(candidate)[0] == ver:
                    return candidate
            except XcodeCacheError:
                continue
        raise XcodeCacheError(f"No Xcode matching version '{ver}' found under {applications_dir}")

    proc = run(["xcode-select", "-p"], check=False, capture_output=True, text=True)
    dev_dir = (proc.stdout or "").strip()
    if proc.returncode != 0 or not dev_dir:
        raise XcodeCacheError("xcode-select -p failed; pass xcode-path or xcode-version")
    # <app>/Contents/Developer -> <app>
    app = Path(dev_dir).parent.parent
    if app.suffix != ".app":
        raise XcodeCacheError(f"xcode-select reported a non-bundle developer dir: {dev_dir}")
    return app


def verify_xcode_signature(
    xcode_app: Path, *, run: Callable[..., Any] = subprocess.run
) -> None:
    """Fail unless the host Xcode.app still carries an intact Apple signature."""
    verify = run(
        ["/usr/bin/codesign", "--verify", "--verbose=2", str(xcode_app)],
        check=False,
        capture_output=True,
        text=True,
    )
    if verify.returncode != 0:
        raise XcodeCacheError(
            f"codesign --verify failed for {xcode_app}: {(verify.stderr or verify.stdout or '').strip()}"
        )
    detail = run(
        ["/usr/bin/codesign", "-dv", "--verbose=2", str(xcode_app)],
        check=False,
        capture_output=True,
        text=True,
    )
    text = f"{detail.stdout or ''}\n{detail.stderr or ''}"
    if "Authority=Software Signing" not in text and "Apple" not in text:
        assess = run(
            ["/usr/sbin/spctl", "--assess", "--type", "execute", "-vv", str(xcode_app)],
            check=False,
            capture_output=True,
            text=True,
        )
        if assess.returncode != 0:
            raise XcodeCacheError(
                f"{xcode_app} does not present an Apple signing authority (spctl rejected it)"
            )


def write_manifest(
    path: Path,
    *,
    component: str,
    xcode_version: str,
    build_version: str,
    archive: Path,
    thin_arm64: bool,
) -> dict[str, Any]:
    manifest = {
        "component": component,
        "xcode_version": xcode_version,
        "build_version": build_version,
        "sha256": sha256_file(archive),
        "size_bytes": archive.stat().st_size,
        "thin_arm64": bool(thin_arm64),
    }
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


def _enforce_seed_environment(
    platform: str | None = None,
    event_name: str | None = None,
) -> None:
    if (platform or sys.platform) != "darwin":
        raise XcodeCacheError("seed-xcode-cache must run on a macOS runner (sys.platform != 'darwin').")
    event = event_name if event_name is not None else os.environ.get("GITHUB_EVENT_NAME", "")
    if event in ("pull_request", "pull_request_target"):
        raise XcodeCacheError(
            "Refusing to seed the Xcode cache from a pull_request event (cache poisoning guard). "
            "Run seed-xcode-cache from workflow_dispatch on the default branch."
        )


def seed_keys(
    *,
    xcode_path: str = "",
    xcode_version: str = "",
    cache_key_prefix: str = DEFAULT_CACHE_KEY_PREFIX,
    platform: str | None = None,
    event_name: str | None = None,
    run: Callable[..., Any] = subprocess.run,
    applications_dir: Path = Path("/Applications"),
) -> dict[str, str]:
    _enforce_seed_environment(platform=platform, event_name=event_name)
    app = locate_xcode(xcode_path, xcode_version, applications_dir=applications_dir, run=run)
    version, build = read_xcode_identity(app)
    keys = compute_cache_keys(cache_key_prefix, version, build)
    return {**keys, "xcode-version": version, "xcode-build": build, "xcode-app": str(app)}


def seed_prepare(
    *,
    xcode_path: str = "",
    xcode_version: str = "",
    thin_arm64: bool = True,
    include_metal: bool = False,
    emit_ios_sdk: bool = True,
    build_slim: bool = True,
    build_ios_sdk: bool = True,
    cache_key_prefix: str = DEFAULT_CACHE_KEY_PREFIX,
    staging_dir: str = "",
    platform: str | None = None,
    event_name: str | None = None,
    run: Callable[..., Any] = subprocess.run,
    applications_dir: Path = Path("/Applications"),
) -> dict[str, str]:
    """Verify the host Xcode signature and package slim + iphoneos-sdk archives (macOS only)."""
    _enforce_seed_environment(platform=platform, event_name=event_name)

    app = locate_xcode(xcode_path, xcode_version, applications_dir=applications_dir, run=run)
    verify_xcode_signature(app, run=run)
    version, build = read_xcode_identity(app)
    keys = compute_cache_keys(cache_key_prefix, version, build)

    root = staging_root(staging_dir)
    register_scrub_path(root)
    outputs: dict[str, str] = {
        **keys,
        "xcode-version": version,
        "xcode-build": build,
    }

    want_sdk = bool(emit_ios_sdk and build_ios_sdk)
    slim_archive = root / "slim" / ARCHIVE_NAMES["slim"]
    sdk_archive = root / "ios-sdk" / ARCHIVE_NAMES["ios-sdk"]
    if not (build_slim or want_sdk):
        return outputs

    # Invoke the archive tool once, skipping the slim pack when only iphoneos-sdk is missing.
    cmd = ["bash", str(CREATE_ARCHIVE_SCRIPT), "--input", str(app)]
    if build_slim:
        (root / "slim").mkdir(parents=True, exist_ok=True)
        cmd.extend(["--output", str(slim_archive)])
        if thin_arm64:
            cmd.append("--thin-arm64")
        if include_metal:
            cmd.append("--include-metal")
    if want_sdk:
        (root / "ios-sdk").mkdir(parents=True, exist_ok=True)
        cmd.extend(["--emit-ios-sdk", str(sdk_archive)])
    run(cmd, check=True)

    if build_slim:
        if not slim_archive.is_file():
            raise XcodeCacheError(f"Archive tool did not produce {slim_archive}")
        manifest = write_manifest(
            slim_archive.parent / "manifest.json",
            component="xcode-slim",
            xcode_version=version,
            build_version=build,
            archive=slim_archive,
            thin_arm64=thin_arm64,
        )
        outputs["slim-dir"] = str(slim_archive.parent)
        outputs["slim-sha256"] = manifest["sha256"]
    elif slim_archive.exists():
        shutil.rmtree(slim_archive.parent, ignore_errors=True)

    if want_sdk:
        if not sdk_archive.is_file():
            raise XcodeCacheError(f"Archive tool did not produce {sdk_archive}")
        manifest = write_manifest(
            sdk_archive.parent / "manifest.json",
            component="iphoneos-sdk",
            xcode_version=version,
            build_version=build,
            archive=sdk_archive,
            thin_arm64=thin_arm64,
        )
        outputs["ios-sdk-dir"] = str(sdk_archive.parent)
        outputs["ios-sdk-sha256"] = manifest["sha256"]

    return outputs


def safe_tar_extractall(tf: tarfile.TarFile, dest: Path) -> None:
    """Extract tar members safely across Python 3.10-3.13+ (with or without PEP 706 `data_filter`)."""
    dest_resolved = dest.resolve()
    if hasattr(tarfile, "data_filter"):
        tf.extractall(path=dest, filter="data")
        return
    for member in tf.getmembers():
        if member.isdev():
            raise XcodeCacheError(f"Refusing device node in tar archive: {member.name!r}")
        norm = member.name.replace("\\", "/")
        if norm.startswith("/") or ".." in norm.split("/"):
            raise XcodeCacheError(f"Unsafe tar member path: {member.name!r}")
        target = (dest_resolved / norm).resolve()
        if target != dest_resolved and not str(target).startswith(str(dest_resolved) + os.sep):
            raise XcodeCacheError(f"Tar member escapes destination: {member.name!r}")
        if member.issym() or member.islnk():
            link_norm = member.linkname.replace("\\", "/")
            if link_norm.startswith("/") or ".." in link_norm.split("/"):
                raise XcodeCacheError(f"Unsafe tar link target: {member.linkname!r}")
    tf.extractall(path=dest)


def extract_archive(archive: Path, dest: Path) -> None:
    """Extract a .tar.zst (or plain/gz tar) archive into dest."""
    dest.mkdir(parents=True, exist_ok=True)
    with open(archive, "rb") as fh:
        magic = fh.read(4)
    if magic == ZSTD_MAGIC:
        if not (shutil.which("zstd") and shutil.which("tar")):
            raise XcodeCacheError("Extracting a zstd archive requires 'zstd' and 'tar' on PATH.")
        subprocess.run(
            ["tar", "--use-compress-program=zstd", "-xf", str(archive), "-C", str(dest)],
            check=True,
        )
    elif tarfile.is_tarfile(archive):
        with tarfile.open(archive, "r:*") as tf:
            safe_tar_extractall(tf, dest)
    else:
        raise XcodeCacheError(f"{archive.name} is not a valid tar/zstd archive")


def bridge_clang_rt(extract_dir: Path, environ: Mapping[str, str]) -> list[str]:
    """Copy libclang_rt.ios*.a next to APPLE_CLANG_RT_OSX so ios_arm64 links resolve with zero config."""
    osx = environ.get("APPLE_CLANG_RT_OSX", "").strip()
    if not osx:
        return []
    target_dir = Path(osx).parent
    if not target_dir.is_dir() or not os.access(target_dir, os.W_OK):
        return []
    copied: list[str] = []
    for lib in sorted((extract_dir / "clang-rt").glob("libclang_rt.ios*.a")):
        dest = target_dir / lib.name
        shutil.copy2(lib, dest)
        copied.append(str(dest))
    return copied


def _append_extra_scrub_manifest(paths: Sequence[Path]) -> None:
    """Also record scrub paths in a macos-cross manifest when one is advertised."""
    extra = os.environ.get("MACOS_CROSS_SCRUB_MANIFEST", "").strip()
    if not extra:
        return
    manifest = Path(extra)
    state: dict[str, list[str]] = {}
    if manifest.is_file():
        try:
            loaded = json.loads(manifest.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = {k: list(v) for k, v in loaded.items() if isinstance(v, list)}
        except (OSError, ValueError):
            state = {}
    scrub = state.setdefault("scrub_paths", [])
    for p in paths:
        if str(p) not in scrub:
            scrub.append(str(p))
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(state, indent=2), encoding="utf-8")


def restore_finalize(
    *,
    component: str = "xcode-slim",
    fail_on_cache_miss: bool = True,
    staging_dir: str = "",
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Validate a restored cache entry, export env/outputs, and register everything for scrubbing."""
    env = os.environ if environ is None else environ
    kind = COMPONENT_KINDS.get(component.strip())
    if kind is None:
        raise XcodeCacheError(
            f"Unsupported component '{component}'. Allowed: {', '.join(COMPONENT_KINDS)}."
        )

    root = staging_root(staging_dir)
    cache_dir = root / kind
    register_scrub_path(root)
    manifest_path = cache_dir / "manifest.json"
    archive = cache_dir / ARCHIVE_NAMES[kind]

    if not (manifest_path.is_file() and archive.is_file()):
        message = (
            f"No cached '{component}' found. Run the seed-xcode-cache workflow once on the default "
            "branch (Actions > workflow_dispatch) so repository-scoped caches exist, then retry."
        )
        if fail_on_cache_miss:
            raise XcodeCacheError(message)
        print(f"[xcode_cache] {message}", flush=True)
        set_github_output("cache-hit", "false")
        return {"cache-hit": "false"}

    _append_extra_scrub_manifest([root, cache_dir])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = str(manifest.get("sha256") or "").strip()
    if not expected:
        raise XcodeCacheError(f"{manifest_path} is missing the 'sha256' field")
    digest = verify_sha256(archive, expected)
    version = str(manifest.get("xcode_version") or "")

    outputs: dict[str, str] = {"cache-hit": "true", "sha256": digest, "xcode-version": version}

    if kind == "slim":
        outputs["archive-path"] = str(archive)
        append_github_env("XCODE_CACHE_ARCHIVE_PATH", str(archive))
        append_github_env("XCODE_CACHE_ARCHIVE_SHA256", digest)
    else:
        extract_dir = root / "ios-sdk-extracted"
        register_scrub_path(extract_dir)
        extract_archive(archive, extract_dir)
        archive.unlink()
        sdk = extract_dir / "iPhoneOS.sdk"
        if not ((sdk / "SDKSettings.json").is_file() or (sdk / "SDKSettings.plist").is_file()):
            raise XcodeCacheError(f"Extracted iPhoneOS.sdk is missing SDKSettings.json/plist: {sdk}")
        outputs["ios-sdk-path"] = str(sdk)
        append_github_env("IPHONEOS_SDKROOT", str(sdk))
        rt = extract_dir / "clang-rt" / "libclang_rt.ios.a"
        if rt.is_file():
            outputs["clang-rt-ios-path"] = str(rt)
            append_github_env("APPLE_CLANG_RT_IOS", str(rt))
        bridged = bridge_clang_rt(extract_dir, env)
        if bridged:
            for bridged_path in bridged:
                register_scrub_path(bridged_path)
            _append_extra_scrub_manifest([Path(p) for p in bridged])
            print(f"[xcode_cache] Bridged iOS clang runtime next to APPLE_CLANG_RT_OSX: {bridged}", flush=True)

    for key, value in outputs.items():
        set_github_output(key, value)
    return outputs


def _flag(name: str, default: bool) -> bool:
    return get_input(name, "true" if default else "false").strip().lower() == "true"


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else ""
    try:
        if cmd == "check-license":
            enforce_apple_license(get_input("accept-apple-license", "false"))
            return 0
        if cmd == "seed-keys":
            enforce_apple_license(get_input("accept-apple-license", "false"))
            res = seed_keys(
                xcode_path=get_input("xcode-path", ""),
                xcode_version=get_input("xcode-version", ""),
                cache_key_prefix=get_input("cache-key-prefix", DEFAULT_CACHE_KEY_PREFIX),
            )
            for key, value in res.items():
                set_github_output(key, value)
            return 0
        if cmd == "seed-prepare":
            enforce_apple_license(get_input("accept-apple-license", "false"))
            res = seed_prepare(
                xcode_path=get_input("xcode-path", ""),
                xcode_version=get_input("xcode-version", ""),
                thin_arm64=_flag("thin-arm64", True),
                include_metal=_flag("include-metal", False),
                emit_ios_sdk=_flag("emit-ios-sdk", True),
                build_slim=_flag("build-slim", True),
                build_ios_sdk=_flag("build-ios-sdk", True),
                cache_key_prefix=get_input("cache-key-prefix", DEFAULT_CACHE_KEY_PREFIX),
                staging_dir=get_input("staging-dir", ""),
            )
            for key, value in res.items():
                set_github_output(key, value)
            return 0
        if cmd == "restore-finalize":
            enforce_apple_license(get_input("accept-apple-license", "false"))
            restore_finalize(
                component=get_input("component", "xcode-slim"),
                fail_on_cache_miss=_flag("fail-on-cache-miss", True),
                staging_dir=get_input("staging-dir", ""),
            )
            return 0
    except XcodeCacheError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1
    sys.stderr.write("Usage: python3 -m src.xcode_cache <check-license|seed-keys|seed-prepare|restore-finalize>\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
