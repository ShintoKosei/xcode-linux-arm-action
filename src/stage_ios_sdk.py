# SPDX-License-Identifier: GPL-3.0-only
"""Zero-Mac Linux iPhoneOS SDK stager (dedicated archive URL or streaming Xcode .tar.zst).

Usage: python3 -m src.stage_ios_sdk

Supports:
  1. Dedicated `ios-sdk-archive-url` (~75-90 MB from create-private-xcode-archive.sh --emit-ios-sdk)
  2. Streaming `xcode-archive-url` fallback (`curl/HTTP -> zstd -dc -> tar` selective extraction
     of ONLY iPhoneOS*.sdk, usr/lib/swift/iphoneos, and libclang_rt.ios*.a / libclang_rt.osx.a)

Every staged path and bridged runtime copy is registered for unconditional removal by dist/post.mjs.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import BinaryIO, Mapping, Sequence

from src.preflight import (
    append_github_env,
    enforce_apple_license,
    get_input,
    register_scrub_path,
    set_github_output,
)
from src.stage_rootfs import ZSTD_MAGIC, _download_with_sha256, parse_headers_input
from src.xcode_cache import _append_extra_scrub_manifest, bridge_clang_rt, extract_archive

_XCODE_PREFIX_RE = re.compile(r"^(?:\./)?(?:Xcode[^/]*\.app/)?", re.IGNORECASE)
_IOS_SDK_PREFIX = "Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/"
_SWIFT_IOS_PREFIX = "Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/iphoneos"
_CLANG_RT_RE = re.compile(
    r"^Contents/Developer/Toolchains/XcodeDefault\.xctoolchain/usr/lib/clang/[^/]+/lib/darwin/"
    r"(libclang_rt\.ios.*\.a|libclang_rt\.osx\.a)$"
)


class StageIosSdkError(RuntimeError):
    """Raised for actionable stage-ios-sdk failures."""


class _HashingReader(io.RawIOBase):
    """Wrap a streaming response (plus pre-read magic prefix) and hash all bytes read."""

    def __init__(self, prefix: bytes, stream: BinaryIO, hasher: "hashlib._Hash") -> None:
        self._buf = prefix
        self._stream = stream
        self._hasher = hasher
        if prefix:
            self._hasher.update(prefix)

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if self._buf:
            if size is None or size < 0 or size >= len(self._buf):
                chunk = self._buf
                self._buf = b""
                return chunk
            chunk = self._buf[:size]
            self._buf = self._buf[size:]
            return chunk
        data = self._stream.read(size if size is not None and size > 0 else (1 << 20))
        if data:
            self._hasher.update(data)
        return data


def _strip_xcode_prefix(raw_name: str) -> str:
    cleaned = raw_name.replace("\\", "/")
    cleaned = _XCODE_PREFIX_RE.sub("", cleaned, count=1)
    return cleaned.lstrip("/")


def _is_safe_rel_path(rel: str) -> bool:
    if not rel or rel.startswith("/"):
        return False
    norm = posixpath.normpath(rel)
    if norm in ("", ".") or norm.startswith("..") or norm.startswith("/"):
        return False
    return True


def _resolve_member_dest(stage_dir: Path, member_name: str) -> tuple[Path, str] | None:
    """Map an Xcode archive member to (destination_path, subtree_kind) or None to skip."""
    rel = _strip_xcode_prefix(member_name)
    if rel.startswith(_IOS_SDK_PREFIX):
        sub = rel[len(_IOS_SDK_PREFIX) :]
        if not sub or sub == ".":
            return None
        if not _is_safe_rel_path(sub):
            raise StageIosSdkError(f"Unsafe path in Xcode archive SDK member: {member_name!r}")
        return stage_dir / "_raw_sdks" / sub, "sdk"

    if rel == _SWIFT_IOS_PREFIX or rel.startswith(_SWIFT_IOS_PREFIX + "/"):
        sub = rel[len(_SWIFT_IOS_PREFIX) :].lstrip("/")
        if not sub:
            return stage_dir / "usr" / "lib" / "swift" / "iphoneos", "swift"
        if not _is_safe_rel_path(sub):
            raise StageIosSdkError(f"Unsafe path in Xcode archive Swift member: {member_name!r}")
        return stage_dir / "usr" / "lib" / "swift" / "iphoneos" / sub, "swift"

    rt_match = _CLANG_RT_RE.match(rel)
    if rt_match:
        return stage_dir / "clang-rt" / rt_match.group(1), "clang-rt"

    return None


def _is_safe_link_target(dest: Path, link_root: Path, linkname: str) -> bool:
    if not linkname or linkname.startswith("/"):
        return False
    resolved_root = link_root.resolve()
    try:
        candidate = (dest.parent / linkname).resolve()
        candidate.relative_to(resolved_root)
        return True
    except ValueError:
        return False


def _extract_selected_tar_members(
    tf: tarfile.TarFile,
    stage_dir: Path,
) -> None:
    for member in tf:
        mapped = _resolve_member_dest(stage_dir, member.name)
        if mapped is None:
            continue
        dest, kind = mapped
        link_root = (
            stage_dir / "_raw_sdks"
            if kind == "sdk"
            else stage_dir / "usr" / "lib" / "swift" / "iphoneos"
        )
        if member.isdir():
            dest.mkdir(parents=True, exist_ok=True)
        elif member.isfile():
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, open(dest, "wb") as out_fh:
                shutil.copyfileobj(src, out_fh, length=1 << 20)
            if member.mode:
                try:
                    os.chmod(dest, member.mode & 0o777)
                except OSError:
                    pass
        elif member.issym():
            if not _is_safe_link_target(dest, link_root, member.linkname):
                raise StageIosSdkError(
                    f"Unsafe symlink target in Xcode archive: {member.name!r} -> {member.linkname!r}"
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or dest.is_symlink():
                dest.unlink()
            try:
                os.symlink(member.linkname, dest)
            except OSError:
                # Windows runners without symlink privilege skip symlinks cleanly.
                pass


def _normalize_extracted_sdk_dir(stage_dir: Path) -> None:
    raw_sdks = stage_dir / "_raw_sdks"
    if not raw_sdks.is_dir():
        return
    target = stage_dir / "iPhoneOS.sdk"
    if target.exists() or target.is_symlink():
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()

    direct = raw_sdks / "iPhoneOS.sdk"
    src: Path | None = None
    if direct.is_symlink():
        link_dest = os.readlink(direct)
        candidate = (direct.parent / link_dest).resolve()
        try:
            candidate.relative_to(raw_sdks.resolve())
        except ValueError as exc:
            raise StageIosSdkError(f"iPhoneOS.sdk symlink escapes SDK directory: {link_dest!r}") from exc
        if candidate.is_dir():
            src = candidate
    elif direct.is_dir():
        src = direct

    if src is None:
        candidates = sorted(p for p in raw_sdks.glob("iPhoneOS*.sdk") if p.is_dir() and not p.is_symlink())
        if candidates:
            src = candidates[0]

    if src is None:
        raise StageIosSdkError("Streaming Xcode archive did not contain an iPhoneOS*.sdk directory")

    shutil.move(str(src), str(target))
    shutil.rmtree(raw_sdks, ignore_errors=True)


def _stream_extract_from_xcode_url(
    url: str,
    stage_dir: Path,
    *,
    headers: Mapping[str, str],
    expected_sha256: str = "",
) -> str:
    req_headers = {"User-Agent": "xcode-linux-arm-action/1.1"}
    req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    hasher = hashlib.sha256()

    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            first_chunk = resp.read(65536)
            if not first_chunk:
                raise StageIosSdkError(f"Empty response stream from {url}")

            if first_chunk.startswith(ZSTD_MAGIC):
                zstd_bin = shutil.which("zstd")
                if not zstd_bin:
                    raise StageIosSdkError(
                        "Streaming a .tar.zst Xcode archive requires 'zstd' on PATH."
                    )
                writer_errors: list[BaseException] = []
                proc = subprocess.Popen(
                    [zstd_bin, "-dc"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )

                def _pump() -> None:
                    assert proc.stdin is not None
                    try:
                        hasher.update(first_chunk)
                        proc.stdin.write(first_chunk)
                        while True:
                            chunk = resp.read(1 << 20)
                            if not chunk:
                                break
                            hasher.update(chunk)
                            proc.stdin.write(chunk)
                    except BaseException as exc:
                        writer_errors.append(exc)
                    finally:
                        try:
                            proc.stdin.close()
                        except OSError:
                            pass

                pump_thread = threading.Thread(target=_pump, daemon=True)
                pump_thread.start()
                try:
                    assert proc.stdout is not None
                    with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
                        _extract_selected_tar_members(tf, stage_dir)
                    # Drain any trailing bytes so zstd exits cleanly and full SHA-256 is computed.
                    while proc.stdout.read(1 << 20):
                        pass
                finally:
                    pump_thread.join(timeout=60)
                    stderr_bytes = proc.stderr.read() if proc.stderr is not None else b""
                    rc = proc.wait(timeout=60)
                if writer_errors:
                    raise StageIosSdkError(
                        f"Failed while streaming Xcode archive from {url}: {writer_errors[0]}"
                    ) from writer_errors[0]
                if rc != 0:
                    err = stderr_bytes.decode("utf-8", errors="replace").strip()
                    raise StageIosSdkError(f"zstd decompression failed (rc={rc}): {err}")
            else:
                reader = _HashingReader(first_chunk, resp, hasher)
                with tarfile.open(fileobj=reader, mode="r|*") as tf:
                    _extract_selected_tar_members(tf, stage_dir)
                # Ensure EOF is reached for accurate full-stream SHA-256.
                while reader.read(1 << 20):
                    pass

        digest = hasher.hexdigest().lower()
        if expected_sha256.strip():
            expected = expected_sha256.strip().lower()
            if not hmac.compare_digest(digest, expected):
                raise StageIosSdkError(
                    f"SHA-256 mismatch for streamed Xcode archive: got {digest}, expected {expected}"
                )
        _normalize_extracted_sdk_dir(stage_dir)
        return digest
    except StageIosSdkError:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise StageIosSdkError(f"Streaming iOS SDK extraction failed: {exc}") from exc


def resolve_stage_dir(stage_dir: str | Path = "") -> Path:
    explicit = str(stage_dir).strip() or os.environ.get("STAGE_DIR", "").strip()
    if explicit:
        return Path(explicit).resolve()
    base = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    return (base / ".xcode-linux-arm-ios-sdk").resolve()


def stage_ios_sdk(
    *,
    ios_sdk_archive_url: str = "",
    ios_sdk_archive_sha256: str = "",
    xcode_archive_url: str = "",
    xcode_archive_sha256: str = "",
    archive_headers: str = "",
    dyld_cache_path: str = "",
    frameworks: str = "",
    stage_dir: str | Path = "",
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Stage iPhoneOS.sdk and libclang_rt.ios*.a on Linux with zero macOS runners."""
    env = os.environ if environ is None else environ
    sdk_url = ios_sdk_archive_url.strip()
    xcode_url = xcode_archive_url.strip()
    dyld_cache = dyld_cache_path.strip()
    if not sdk_url and not xcode_url and not dyld_cache:
        raise StageIosSdkError(
            "Provide 'ios-sdk-archive-url' (~75-90 MB archive), 'xcode-archive-url' "
            "(streaming selective extraction), or 'dyld-cache-path' (zero-secret .tbd v4 extraction)."
        )

    headers = parse_headers_input(archive_headers) if archive_headers.strip() else {}
    target_dir = resolve_stage_dir(stage_dir)
    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    register_scrub_path(target_dir)
    _append_extra_scrub_manifest([target_dir])

    if sdk_url:
        tmp_archive = target_dir / "_tmp_iphoneos-sdk.tar.zst"
        register_scrub_path(tmp_archive)
        try:
            digest = _download_with_sha256(
                sdk_url,
                tmp_archive,
                headers=headers,
                expected_sha256=ios_sdk_archive_sha256,
            )
            extract_archive(tmp_archive, target_dir)
        except Exception as exc:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise StageIosSdkError(f"Failed to stage iphoneos-sdk archive: {exc}") from exc
        finally:
            if tmp_archive.exists():
                try:
                    tmp_archive.unlink()
                except OSError:
                    pass
    elif xcode_url:
        digest = _stream_extract_from_xcode_url(
            xcode_url,
            target_dir,
            headers=headers,
            expected_sha256=xcode_archive_sha256,
        )
    else:
        from src.ipsw_tbd_extractor import stage_sdk_tbds_from_dyld_cache

        fw_list = [f.strip() for f in frameworks.replace(",", "\n").splitlines() if f.strip()]
        stage_sdk_tbds_from_dyld_cache(
            dyld_cache,
            target_dir / "iPhoneOS.sdk",
            frameworks=fw_list,
        )
        digest = hashlib.sha256(Path(dyld_cache).read_bytes()[:65536]).hexdigest()

    sdk_path = target_dir / "iPhoneOS.sdk"
    if not ((sdk_path / "SDKSettings.json").is_file() or (sdk_path / "SDKSettings.plist").is_file()):
        raise StageIosSdkError(
            f"Staged iPhoneOS.sdk is missing SDKSettings.json/plist: {sdk_path}"
        )

    outputs: dict[str, str] = {
        "ios-sdk-path": str(sdk_path),
        "clang-rt-ios-path": "",
        "sha256": digest,
    }
    append_github_env("IPHONEOS_SDKROOT", str(sdk_path))

    rt_path = target_dir / "clang-rt" / "libclang_rt.ios.a"
    if rt_path.is_file():
        outputs["clang-rt-ios-path"] = str(rt_path)
        append_github_env("APPLE_CLANG_RT_IOS", str(rt_path))

    bridged = bridge_clang_rt(target_dir, env)
    if bridged:
        for bridged_file in bridged:
            register_scrub_path(bridged_file)
        _append_extra_scrub_manifest([Path(p) for p in bridged])
        print(
            f"[stage_ios_sdk] Bridged iOS clang runtime next to APPLE_CLANG_RT_OSX: {bridged}",
            flush=True,
        )

    for key, value in outputs.items():
        set_github_output(key, value)
    return outputs


def main() -> int:
    enforce_apple_license(get_input("accept-apple-license", "false"))
    try:
        stage_ios_sdk(
            ios_sdk_archive_url=get_input("ios-sdk-archive-url", ""),
            ios_sdk_archive_sha256=get_input("ios-sdk-archive-sha256", ""),
            xcode_archive_url=get_input("xcode-archive-url", ""),
            xcode_archive_sha256=get_input("xcode-archive-sha256", ""),
            archive_headers=get_input("archive-headers", ""),
            dyld_cache_path=get_input("dyld-cache-path", ""),
            frameworks=get_input("frameworks", ""),
        )
        return 0
    except (StageIosSdkError, ValueError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
