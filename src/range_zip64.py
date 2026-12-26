# SPDX-License-Identifier: GPL-3.0-only
"""Pure-stdlib HTTP Range ZIP32 & ZIP64 central-directory parser and selective extractor.

Fetches only the ZIP central directory and requested member byte ranges via HTTP 206
Partial Content, enabling selective extraction from Apple's multi-gigabyte official
macOS Restore .ipsw archives without downloading the full file.
"""

from __future__ import annotations

import os
import re
import struct
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Sequence

EOCD_SIG = b"PK\x05\x06"
ZIP64_LOC_SIG = b"PK\x06\x07"
ZIP64_EOCD_SIG = b"PK\x06\x06"
CD_ENTRY_SIG = b"PK\x01\x02"
LFH_SIG = b"PK\x03\x04"

METHOD_STORED = 0
METHOD_DEFLATED = 8

RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})
CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$")

# Upstream tiann/iDroid (commit 1a7bdada05131e92e64c99215f5cbeb6381c6528) MacBookAir10,1
# official Apple CDN macOS Restore IPSW metadata (Device.java / tools/fwprep/install.go).
DEFAULT_MACOS_DEVICE = "MacBookAir10,1"
DEFAULT_MACOS_IPSW_URL = (
    "https://updates.cdn-apple.com/2026FallFCS/"
    "c202a724-db7e-4d56-917b-110aa0226507/"
    "UniversalMac_27.2.1_26B131_Restore.ipsw"
)
DEFAULT_MACOS_IPSW_MEMBERS = (
    "Firmware/all_flash/DeviceTree.j313ap.im4p",
    "141-12233-179.dmg",
    "141-12293-176.dmg.aea",
    "141-12228-174.dmg.aea",
)


@dataclass(frozen=True)
class ZipMember:
    """Metadata for a single entry parsed from a ZIP32/ZIP64 central directory."""

    filename: str
    compress_type: int
    crc32: int
    compress_size: int
    file_size: int
    local_header_offset: int
    flags: int = 0


def parse_content_range(header_value: str) -> tuple[int, int, int | None]:
    """Parse an HTTP Content-Range header of the form 'bytes start-end/total'."""
    match = CONTENT_RANGE_RE.match(header_value.strip())
    if not match:
        raise RuntimeError(f"Missing or malformed Content-Range header: {header_value!r}")
    start = int(match.group(1))
    end = int(match.group(2))
    total = None if match.group(3) == "*" else int(match.group(3))
    if end < start:
        raise RuntimeError(f"Malformed Content-Range bounds: {header_value!r}")
    return start, end, total


class HttpRangeClient:
    """HTTP Range client with strict HTTP 206 enforcement and exponential backoff."""

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
        max_retries: int = 5,
        backoff_base: float = 0.5,
        backoff_cap: float = 16.0,
    ) -> None:
        self.url = url
        self.headers = {"User-Agent": "xcode-linux-arm-action/1.0"}
        if headers:
            self.headers.update(headers)
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.bytes_downloaded = 0
        self.request_count = 0

    def _sleep_backoff(self, attempt: int) -> None:
        delay = min(self.backoff_cap, self.backoff_base * (2**attempt))
        if delay > 0:
            time.sleep(delay)

    def _open_with_retry(self, request: urllib.request.Request):
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.request_count += 1
            try:
                return urllib.request.urlopen(request, timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code in RETRYABLE_HTTP_STATUS and attempt < self.max_retries:
                    try:
                        exc.close()
                    except Exception:
                        pass
                    self._sleep_backoff(attempt)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    self._sleep_backoff(attempt)
                    continue
                raise
        assert last_err is not None
        raise last_err

    def head_content_length(self) -> int | None:
        """Issue an HTTP HEAD request and return Content-Length if advertised."""
        req = urllib.request.Request(self.url, headers=dict(self.headers), method="HEAD")
        try:
            with self._open_with_retry(req) as resp:
                raw_len = resp.headers.get("Content-Length")
                if raw_len is not None and raw_len.strip().isdigit():
                    return int(raw_len.strip())
                return None
        except urllib.error.HTTPError as exc:
            # Some origins disallow HEAD (405/403) while supporting Range GET.
            if exc.code in (403, 405, 501):
                return None
            raise

    def fetch_range(self, start: int, end: int) -> bytes:
        """Fetch an exact inclusive byte range [start, end] requiring HTTP 206."""
        if start < 0 or end < start:
            raise ValueError(f"Invalid byte range: {start}-{end}")
        expected_len = end - start + 1
        req_headers = dict(self.headers)
        req_headers["Range"] = f"bytes={start}-{end}"

        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(self.url, headers=req_headers, method="GET")
            try:
                with self._open_with_retry(req) as resp:
                    status = getattr(resp, "status", resp.getcode())
                    if status != 206:
                        raise RuntimeError(
                            f"Server ignored Range request (HTTP {status}, expected 206)"
                        )
                    r_start, r_end, _ = parse_content_range(
                        resp.headers.get("Content-Range", "")
                    )
                    if r_start != start or r_end != end:
                        raise RuntimeError(
                            f"Unexpected Content-Range {r_start}-{r_end}, expected {start}-{end}"
                        )
                    buf = bytearray()
                    while len(buf) < expected_len:
                        chunk = resp.read(min(65536, expected_len - len(buf)))
                        if not chunk:
                            break
                        buf.extend(chunk)
                        self.bytes_downloaded += len(chunk)
                    if len(buf) != expected_len:
                        raise IOError(
                            f"Truncated range response: got {len(buf)} bytes, expected {expected_len}"
                        )
                    return bytes(buf)
            except (IOError, TimeoutError, urllib.error.URLError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    self._sleep_backoff(attempt)
                    continue
                raise
        assert last_err is not None
        raise last_err

    def fetch_tail(self, tail_bytes: int = 65557) -> tuple[bytes, int, int]:
        """Fetch the trailing bytes of the resource. Returns (data, range_start, total_size)."""
        total = self.head_content_length()
        if total is not None:
            if total == 0:
                raise RuntimeError("Remote archive is empty (Content-Length: 0)")
            start = max(0, total - tail_bytes)
            end = total - 1
            data = self.fetch_range(start, end)
            return data, start, total

        req_headers = dict(self.headers)
        req_headers["Range"] = f"bytes=-{tail_bytes}"
        req = urllib.request.Request(self.url, headers=req_headers, method="GET")
        with self._open_with_retry(req) as resp:
            status = getattr(resp, "status", resp.getcode())
            if status != 206:
                raise RuntimeError(
                    f"Server ignored tail Range request (HTTP {status}, expected 206)"
                )
            r_start, r_end, r_total = parse_content_range(
                resp.headers.get("Content-Range", "")
            )
            if r_total is None:
                r_total = r_end + 1
            expected_len = r_end - r_start + 1
            buf = bytearray()
            while len(buf) < expected_len:
                chunk = resp.read(min(65536, expected_len - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
                self.bytes_downloaded += len(chunk)
            if len(buf) != expected_len:
                raise IOError(
                    f"Truncated tail response: got {len(buf)} bytes, expected {expected_len}"
                )
            return bytes(buf), r_start, r_total

    def stream_range(
        self,
        start: int,
        end: int,
        *,
        chunk_size: int = 1 << 20,
    ) -> Iterator[bytes]:
        """Stream an exact inclusive byte range [start, end], resuming on transient drops."""
        if start < 0 or end < start:
            raise ValueError(f"Invalid byte range: {start}-{end}")
        cursor = start
        retries_used = 0

        while cursor <= end:
            req_headers = dict(self.headers)
            req_headers["Range"] = f"bytes={cursor}-{end}"
            req = urllib.request.Request(self.url, headers=req_headers, method="GET")
            try:
                with self._open_with_retry(req) as resp:
                    status = getattr(resp, "status", resp.getcode())
                    if status != 206:
                        raise RuntimeError(
                            f"Server ignored Range request (HTTP {status}, expected 206)"
                        )
                    r_start, r_end, _ = parse_content_range(
                        resp.headers.get("Content-Range", "")
                    )
                    if r_start != cursor or r_end != end:
                        raise RuntimeError(
                            f"Unexpected Content-Range {r_start}-{r_end}, expected {cursor}-{end}"
                        )
                    while cursor <= end:
                        remaining = end - cursor + 1
                        chunk = resp.read(min(chunk_size, remaining))
                        if not chunk:
                            break
                        cursor += len(chunk)
                        self.bytes_downloaded += len(chunk)
                        yield chunk
                if cursor <= end:
                    raise IOError(
                        f"Premature EOF while streaming range at offset {cursor}/{end}"
                    )
            except (IOError, TimeoutError, urllib.error.URLError):
                if retries_used >= self.max_retries:
                    raise
                self._sleep_backoff(retries_used)
                retries_used += 1


def _locate_eocd(tail: bytes) -> int:
    """Locate valid EOCD signature inside tail buffer, validating comment length."""
    search_end = len(tail)
    while True:
        pos = tail.rfind(EOCD_SIG, 0, search_end)
        if pos < 0:
            raise RuntimeError("ZIP End of Central Directory (0x06054b50) not found")
        if pos + 22 <= len(tail):
            comment_len = struct.unpack_from("<H", tail, pos + 20)[0]
            if pos + 22 + comment_len == len(tail):
                return pos
        search_end = pos


def _parse_central_directory(cd_bytes: bytes) -> list[ZipMember]:
    """Parse all ZIP32/ZIP64 central directory records (0x02014b50)."""
    members: list[ZipMember] = []
    pos = 0
    total = len(cd_bytes)

    while pos + 46 <= total and cd_bytes[pos : pos + 4] == CD_ENTRY_SIG:
        flags, compress_type = struct.unpack_from("<HH", cd_bytes, pos + 8)
        crc32_val, compress_size, file_size = struct.unpack_from("<III", cd_bytes, pos + 16)
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", cd_bytes, pos + 28)
        local_header_offset = struct.unpack_from("<I", cd_bytes, pos + 42)[0]

        name_start = pos + 46
        name_end = name_start + name_len
        extra_end = name_end + extra_len
        next_pos = extra_end + comment_len
        if next_pos > total:
            raise RuntimeError("Truncated central directory entry")

        encoding = "utf-8" if (flags & 0x800) else "cp437"
        filename = cd_bytes[name_start:name_end].decode(encoding, errors="replace")

        # Parse ZIP64 Extended Information Extra Field (Header ID 0x0001).
        ep = name_end
        while ep + 4 <= extra_end:
            header_id, data_size = struct.unpack_from("<HH", cd_bytes, ep)
            ep += 4
            field_end = min(ep + data_size, extra_end)
            if header_id == 0x0001:
                fp = ep
                if file_size == 0xFFFFFFFF and fp + 8 <= field_end:
                    file_size = struct.unpack_from("<Q", cd_bytes, fp)[0]
                    fp += 8
                if compress_size == 0xFFFFFFFF and fp + 8 <= field_end:
                    compress_size = struct.unpack_from("<Q", cd_bytes, fp)[0]
                    fp += 8
                if local_header_offset == 0xFFFFFFFF and fp + 8 <= field_end:
                    local_header_offset = struct.unpack_from("<Q", cd_bytes, fp)[0]
                    fp += 8
            ep = field_end

        members.append(
            ZipMember(
                filename=filename,
                compress_type=compress_type,
                crc32=crc32_val,
                compress_size=compress_size,
                file_size=file_size,
                local_header_offset=local_header_offset,
                flags=flags,
            )
        )
        pos = next_pos

    return members


class RemoteZip64:
    """Selective ZIP32 / ZIP64 reader over HTTP Range requests."""

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
        max_retries: int = 5,
        backoff_base: float = 0.5,
        max_cd_bytes: int = 64 << 20,
    ) -> None:
        self.client = HttpRangeClient(
            url,
            headers=headers,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base=backoff_base,
        )
        self.max_cd_bytes = max_cd_bytes
        self.total_size: int | None = None
        self.is_zip64: bool = False
        self._entries: dict[str, ZipMember] | None = None

    @property
    def bytes_downloaded(self) -> int:
        return self.client.bytes_downloaded

    def _load_central_directory(self) -> dict[str, ZipMember]:
        if self._entries is not None:
            return self._entries

        # 65535 max comment + 22 EOCD + 20 ZIP64 locator + 56 ZIP64 EOCD = 65633.
        tail, tail_start, total_size = self.client.fetch_tail(65664)
        self.total_size = total_size

        eocd_pos = _locate_eocd(tail)
        eocd_abs = tail_start + eocd_pos
        disk_no, cd_disk, disk_entries, total_entries, cd_size, cd_offset = struct.unpack_from(
            "<HHHHII", tail, eocd_pos + 4
        )

        # Check for ZIP64 End of Central Directory Locator immediately preceding EOCD.
        needs_zip64 = (
            cd_size == 0xFFFFFFFF
            or cd_offset == 0xFFFFFFFF
            or total_entries == 0xFFFF
            or disk_entries == 0xFFFF
            or disk_no == 0xFFFF
            or cd_disk == 0xFFFF
        )

        loc_bytes: bytes | None = None
        if eocd_pos >= 20 and tail[eocd_pos - 20 : eocd_pos - 16] == ZIP64_LOC_SIG:
            loc_bytes = tail[eocd_pos - 20 : eocd_pos]
        elif needs_zip64 and eocd_abs >= 20:
            candidate = self.client.fetch_range(eocd_abs - 20, eocd_abs - 1)
            if candidate[:4] == ZIP64_LOC_SIG:
                loc_bytes = candidate

        if loc_bytes is not None:
            self.is_zip64 = True
            zip64_eocd_offset = struct.unpack_from("<Q", loc_bytes, 8)[0]
            if (
                zip64_eocd_offset >= tail_start
                and zip64_eocd_offset + 56 <= tail_start + len(tail)
            ):
                rel = zip64_eocd_offset - tail_start
                z64_rec = tail[rel : rel + 56]
            else:
                z64_rec = self.client.fetch_range(zip64_eocd_offset, zip64_eocd_offset + 55)
            if z64_rec[:4] != ZIP64_EOCD_SIG:
                raise RuntimeError("Invalid ZIP64 End of Central Directory signature (0x06064b50)")
            cd_size, cd_offset = struct.unpack_from("<QQ", z64_rec, 40)
        elif needs_zip64:
            raise RuntimeError("ZIP64 markers present in EOCD, but ZIP64 locator (0x07064b50) not found")

        if cd_size > self.max_cd_bytes:
            raise RuntimeError(f"Central directory size {cd_size} exceeds safety cap {self.max_cd_bytes}")

        if cd_size == 0:
            cd_bytes = b""
        elif cd_offset >= tail_start and cd_offset + cd_size <= tail_start + len(tail):
            rel = cd_offset - tail_start
            cd_bytes = tail[rel : rel + cd_size]
        else:
            cd_bytes = self.client.fetch_range(cd_offset, cd_offset + cd_size - 1)

        parsed = _parse_central_directory(cd_bytes)
        self._entries = {member.filename: member for member in parsed}
        return self._entries

    def list_entries(self) -> list[ZipMember]:
        """Return all entries present in the remote ZIP archive."""
        return list(self._load_central_directory().values())

    def get_member(self, name: str) -> ZipMember:
        """Return metadata for a specific archive member."""
        entries = self._load_central_directory()
        if name not in entries:
            raise KeyError(f"Member not found in remote ZIP archive: {name}")
        return entries[name]

    def extract_member(
        self,
        member_or_name: ZipMember | str,
        dest_path: str | Path,
        *,
        verify_crc: bool = True,
        chunk_size: int = 1 << 20,
    ) -> Path:
        """Download and extract ONLY the requested member via HTTP Range requests."""
        member = (
            self.get_member(member_or_name)
            if isinstance(member_or_name, str)
            else member_or_name
        )
        if member.compress_type not in (METHOD_STORED, METHOD_DEFLATED):
            raise NotImplementedError(
                f"Unsupported ZIP compression method {member.compress_type} for {member.filename}"
            )

        lh = self.client.fetch_range(
            member.local_header_offset, member.local_header_offset + 29
        )
        if lh[:4] != LFH_SIG:
            raise RuntimeError(
                f"Invalid Local File Header signature (0x04034b50) for {member.filename}"
            )
        lnlen, lelen = struct.unpack_from("<HH", lh, 26)
        data_start = member.local_header_offset + 30 + lnlen + lelen
        data_end = data_start + member.compress_size - 1

        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")

        crc = 0
        written = 0
        try:
            with open(part, "wb") as out_fh:
                if member.compress_size > 0:
                    if member.compress_type == METHOD_STORED:
                        for chunk in self.client.stream_range(
                            data_start, data_end, chunk_size=chunk_size
                        ):
                            out_fh.write(chunk)
                            crc = zlib.crc32(chunk, crc)
                            written += len(chunk)
                    else:
                        decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                        for chunk in self.client.stream_range(
                            data_start, data_end, chunk_size=chunk_size
                        ):
                            plain = decomp.decompress(chunk)
                            if plain:
                                out_fh.write(plain)
                                crc = zlib.crc32(plain, crc)
                                written += len(plain)
                        tail_plain = decomp.flush()
                        if tail_plain:
                            out_fh.write(tail_plain)
                            crc = zlib.crc32(tail_plain, crc)
                            written += len(tail_plain)

            if written != member.file_size:
                raise RuntimeError(
                    f"Size mismatch for {member.filename}: wrote {written}, expected {member.file_size}"
                )
            if verify_crc and (crc & 0xFFFFFFFF) != member.crc32:
                raise RuntimeError(
                    f"CRC-32 mismatch for {member.filename}: "
                    f"got 0x{crc & 0xFFFFFFFF:08x}, expected 0x{member.crc32:08x}"
                )
            os.replace(part, dest)
        except Exception:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
            raise

        return dest

    def extract_members(
        self,
        member_names: Sequence[str],
        dest_dir: str | Path,
        *,
        flatten: bool = True,
        verify_crc: bool = True,
    ) -> dict[str, Path]:
        """Selectively extract a list of members, smallest first."""
        out_root = Path(dest_dir)
        out_root.mkdir(parents=True, exist_ok=True)

        selected = [self.get_member(name) for name in member_names]
        selected.sort(key=lambda m: m.compress_size)

        extracted: dict[str, Path] = {}
        for member in selected:
            rel_out = os.path.basename(member.filename) if flatten else member.filename
            target = out_root / rel_out
            if target.exists() and target.stat().st_size == member.file_size:
                extracted[member.filename] = target
                continue
            extracted[member.filename] = self.extract_member(
                member, target, verify_crc=verify_crc
            )
        return extracted


def select_ipsw_members(
    entries: Iterable[ZipMember],
    requested: Sequence[str] | None = None,
) -> list[str]:
    """Resolve required system image / DeviceTree members inside an Apple IPSW."""
    entry_list = list(entries)
    by_name = {entry.filename: entry for entry in entry_list}

    if requested:
        missing = [name for name in requested if name not in by_name]
        if not missing:
            return list(requested)

    # Fallback heuristic for custom macOS IPSW overrides:
    # Select J313AP (or first Mac) DeviceTree + root/cryptex .dmg.aea and AppOS .dmg images.
    selected: list[str] = []
    dt_candidates = [
        e.filename
        for e in entry_list
        if e.filename.startswith("Firmware/all_flash/DeviceTree.") and e.filename.endswith(".im4p")
    ]
    j313 = [d for d in dt_candidates if "j313ap" in d.lower()]
    if j313:
        selected.append(j313[0])
    elif dt_candidates:
        selected.append(dt_candidates[0])

    aea_images = sorted(
        (e for e in entry_list if "/" not in e.filename and e.filename.endswith(".dmg.aea")),
        key=lambda e: e.file_size,
        reverse=True,
    )
    for img in aea_images[:2]:
        selected.append(img.filename)

    app_dmgs = [
        e
        for e in entry_list
        if "/" not in e.filename
        and e.filename.endswith(".dmg")
        and e.file_size >= 8 << 20
    ]
    app_dmgs.sort(key=lambda e: e.file_size)
    if app_dmgs:
        selected.append(app_dmgs[0].filename)

    if not selected:
        raise RuntimeError("No recognizable IPSW firmware members found in remote ZIP archive")
    return selected
