# SPDX-License-Identifier: GPL-3.0-only
"""Tests for pure-stdlib HTTP Range ZIP32 & ZIP64 parser and selective member extractor."""

from __future__ import annotations

import http.server
import re
import socketserver
import struct
import sys
import threading
import zipfile
import zlib
from pathlib import Path

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.range_zip64 import (
    CD_ENTRY_SIG,
    EOCD_SIG,
    LFH_SIG,
    METHOD_DEFLATED,
    METHOD_STORED,
    ZIP64_EOCD_SIG,
    ZIP64_LOC_SIG,
    RemoteZip64,
    select_ipsw_members,
)

RANGE_HEADER_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class _BackingStore:
    """File or sparse virtual >4 GiB byte store for HTTP 206 Range testing."""

    def __init__(self, total_size: int, chunks: list[tuple[int, bytes]]) -> None:
        self.total_size = total_size
        self.chunks = sorted(chunks, key=lambda item: item[0])

    @classmethod
    def from_bytes(cls, data: bytes) -> "_BackingStore":
        return cls(len(data), [(0, data)])

    def read_range(self, start: int, end: int) -> bytes:
        length = end - start + 1
        out = bytearray(length)
        for chunk_off, chunk_data in self.chunks:
            chunk_end = chunk_off + len(chunk_data) - 1
            if chunk_end < start or chunk_off > end:
                continue
            ov_start = max(start, chunk_off)
            ov_end = min(end, chunk_end)
            out_off = ov_start - start
            src_off = ov_start - chunk_off
            out[out_off : out_off + (ov_end - ov_start + 1)] = chunk_data[
                src_off : src_off + (ov_end - ov_start + 1)
            ]
        return bytes(out)


class _RangeHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(
        self,
        store: _BackingStore,
        *,
        fail_503_count: int = 0,
        ignore_range_200: bool = False,
    ) -> None:
        self.store = store
        self.fail_503_remaining = fail_503_count
        self.ignore_range_200 = ignore_range_200
        self.bytes_sent = 0
        self.requests_seen = 0
        self._lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _RangeRequestHandler)


class _RangeRequestHandler(http.server.BaseHTTPRequestHandler):
    server: _RangeHTTPServer

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _maybe_inject_503(self) -> bool:
        with self.server._lock:
            self.server.requests_seen += 1
            if self.server.fail_503_remaining > 0:
                self.server.fail_503_remaining -= 1
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return True
        return False

    def do_HEAD(self) -> None:  # noqa: N802
        if self._maybe_inject_503():
            return
        self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(self.server.store.total_size))
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self._maybe_inject_503():
            return

        total = self.server.store.total_size
        range_hdr = self.headers.get("Range")
        if self.server.ignore_range_200 or not range_hdr:
            body = self.server.store.read_range(0, min(total - 1, 65535))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            with self.server._lock:
                self.server.bytes_sent += len(body)
            return

        match = RANGE_HEADER_RE.match(range_hdr.strip())
        if not match:
            self.send_error(416, "Invalid Range")
            return

        raw_start, raw_end = match.group(1), match.group(2)
        if raw_start == "" and raw_end != "":
            suffix = int(raw_end)
            start = max(0, total - suffix)
            end = total - 1
        else:
            start = int(raw_start)
            end = int(raw_end) if raw_end else total - 1

        if start < 0 or end >= total or start > end:
            self.send_error(416, "Range Not Satisfiable")
            return

        payload = self.server.store.read_range(start, end)
        self.send_response(206)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        with self.server._lock:
            self.server.bytes_sent += len(payload)


def _serve_store(
    store: _BackingStore,
    *,
    fail_503_count: int = 0,
    ignore_range_200: bool = False,
):
    server = _RangeHTTPServer(
        store, fail_503_count=fail_503_count, ignore_range_200=ignore_range_200
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/MacRestore.ipsw"
    return server, thread, url


def _build_zip64_sparse_archive(
    *,
    virtual_total_size: int,
    high_member_offset: int,
    stored_payload: bytes,
    deflated_payload: bytes,
) -> _BackingStore:
    """Build a genuine ZIP64 archive with real >4 GiB 64-bit offsets without allocating gigabytes."""
    chunks: list[tuple[int, bytes]] = []
    cd_records: list[bytes] = []

    def add_member(
        name: str,
        raw_data: bytes,
        offset: int,
        method: int,
    ) -> int:
        name_bytes = name.encode("utf-8")
        crc = zlib.crc32(raw_data) & 0xFFFFFFFF
        if method == METHOD_STORED:
            comp = raw_data
        elif method == METHOD_DEFLATED:
            comp_obj = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=-zlib.MAX_WBITS)
            comp = comp_obj.compress(raw_data) + comp_obj.flush()
        else:
            raise ValueError(method)

        # Force ZIP64 extra fields in Central Directory whenever offset/sizes exceed 32-bit or always.
        lfh = (
            LFH_SIG
            + struct.pack(
                "<HHHHHIIIHH",
                45,  # version needed (4.5 for ZIP64)
                0x0800,  # UTF-8 flag
                method,
                0,
                0,
                crc,
                len(comp),
                len(raw_data),
                len(name_bytes),
                0,
            )
            + name_bytes
            + comp
        )
        chunks.append((offset, lfh))

        z64_vals: list[int] = []
        cd_usize = len(raw_data)
        cd_csize = len(comp)
        cd_off = offset
        if cd_usize >= 0xFFFFFFFF:
            z64_vals.append(cd_usize)
            cd_usize = 0xFFFFFFFF
        if cd_csize >= 0xFFFFFFFF:
            z64_vals.append(cd_csize)
            cd_csize = 0xFFFFFFFF
        if cd_off >= 0xFFFFFFFF:
            z64_vals.append(cd_off)
            cd_off = 0xFFFFFFFF

        extra = b""
        if z64_vals:
            payload_z64 = struct.pack("<" + "Q" * len(z64_vals), *z64_vals)
            extra = struct.pack("<HH", 0x0001, len(payload_z64)) + payload_z64

        cd = (
            CD_ENTRY_SIG
            + struct.pack(
                "<HHHHHHIIIHHHHHII",
                45,
                45,
                0x0800,
                method,
                0,
                0,
                crc,
                cd_csize,
                cd_usize,
                len(name_bytes),
                len(extra),
                0,
                0,
                0,
                0,
                cd_off,
            )
            + name_bytes
            + extra
        )
        cd_records.append(cd)
        return offset + len(lfh)

    # Member 1: huge dummy blob sitting near offset 0 (never downloaded).
    dummy_len = 512 * 1024
    add_member("unused-huge-image.dmg.aea", b"X" * dummy_len, 0, METHOD_STORED)

    # Member 2: STORED member placed above 4 GiB (offset > 0xFFFFFFFF).
    next_off = add_member(
        "Firmware/all_flash/DeviceTree.j313ap.im4p",
        stored_payload,
        high_member_offset,
        METHOD_STORED,
    )

    # Member 3: DEFLATED member placed immediately after Member 2 (also > 4 GiB).
    add_member(
        "141-12233-179.dmg",
        deflated_payload,
        next_off + 64,
        METHOD_DEFLATED,
    )

    cd_blob = b"".join(cd_records)
    cd_size = len(cd_blob)

    # Place Central Directory + ZIP64 EOCD (56B) + ZIP64 Locator (20B) + EOCD (22B) at exact end.
    trailer_size = cd_size + 56 + 20 + 22
    cd_offset = virtual_total_size - trailer_size
    z64_eocd_offset = cd_offset + cd_size

    z64_eocd = (
        ZIP64_EOCD_SIG
        + struct.pack(
            "<QHHIIQQQQ",
            44,  # size of remaining ZIP64 EOCD record
            45,
            45,
            0,
            0,
            len(cd_records),
            len(cd_records),
            cd_size,
            cd_offset,
        )
    )
    z64_loc = ZIP64_LOC_SIG + struct.pack("<IQI", 0, z64_eocd_offset, 1)
    eocd = EOCD_SIG + struct.pack(
        "<HHHHIIH",
        0,
        0,
        len(cd_records),
        len(cd_records),
        0xFFFFFFFF,
        0xFFFFFFFF,
        0,
    )
    chunks.append((cd_offset, cd_blob + z64_eocd + z64_loc + eocd))
    return _BackingStore(virtual_total_size, chunks)


def test_range_zip32_selective_extraction_transfers_fraction_of_archive(tmp_path: Path) -> None:
    archive_path = tmp_path / "sample-zip32.ipsw"
    stored_target = b"IM4P-DEVICETREE-J313AP-" + bytes(range(256)) * 12
    deflated_target = (b"macOS-restore-manifest-entry=1\n" * 400)
    huge_unused = bytes((i * 31) & 0xFF for i in range(1_500_000))

    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("unused-large-payload.bin", huge_unused, compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "Firmware/all_flash/DeviceTree.j313ap.im4p",
            stored_target,
            compress_type=zipfile.ZIP_STORED,
        )
        zf.writestr(
            "BuildManifest.plist",
            deflated_target,
            compress_type=zipfile.ZIP_DEFLATED,
        )

    raw_bytes = archive_path.read_bytes()
    server, thread, url = _serve_store(_BackingStore.from_bytes(raw_bytes))
    try:
        remote = RemoteZip64(url, backoff_base=0.01)
        entries = remote.list_entries()
        assert remote.is_zip64 is False
        names = {e.filename for e in entries}
        assert "Firmware/all_flash/DeviceTree.j313ap.im4p" in names
        assert "BuildManifest.plist" in names
        assert "unused-large-payload.bin" in names

        out_dir = tmp_path / "extracted"
        result = remote.extract_members(
            ["Firmware/all_flash/DeviceTree.j313ap.im4p", "BuildManifest.plist"],
            out_dir,
            flatten=True,
        )
        assert result["Firmware/all_flash/DeviceTree.j313ap.im4p"].read_bytes() == stored_target
        assert result["BuildManifest.plist"].read_bytes() == deflated_target

        # Verify we transferred only a tiny fraction of the ~1.5 MB archive.
        assert server.bytes_sent < len(raw_bytes) * 0.15
        assert remote.bytes_downloaded == server.bytes_sent
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_range_zip64_over_4gib_offsets_and_selective_extraction(tmp_path: Path) -> None:
    virtual_size = 6 * 1024 * 1024 * 1024  # 6 GiB (> 0xFFFFFFFF)
    high_offset = 5 * 1024 * 1024 * 1024  # 5 GiB (> 4 GiB boundary)
    stored_data = b"ZIP64-STORED-DEVICETREE-" + (b"\xAB\xCD\xEF\x01" * 1024)
    deflated_data = (b"Apple-APFS-Cryptex-Block-0123456789\n" * 1000)

    store = _build_zip64_sparse_archive(
        virtual_total_size=virtual_size,
        high_member_offset=high_offset,
        stored_payload=stored_data,
        deflated_payload=deflated_data,
    )
    server, thread, url = _serve_store(store)
    try:
        remote = RemoteZip64(url, backoff_base=0.01)
        entries = remote.list_entries()
        assert remote.is_zip64 is True
        assert remote.total_size == virtual_size

        dt = remote.get_member("Firmware/all_flash/DeviceTree.j313ap.im4p")
        dmg = remote.get_member("141-12233-179.dmg")
        assert dt.local_header_offset == high_offset
        assert dt.local_header_offset > 0xFFFFFFFF
        assert dmg.local_header_offset > high_offset

        out_dir = tmp_path / "zip64-out"
        extracted = remote.extract_members(
            ["Firmware/all_flash/DeviceTree.j313ap.im4p", "141-12233-179.dmg"],
            out_dir,
            flatten=True,
        )
        assert extracted["Firmware/all_flash/DeviceTree.j313ap.im4p"].read_bytes() == stored_data
        assert extracted["141-12233-179.dmg"].read_bytes() == deflated_data

        # Must transfer only tens of KiB out of a 6 GiB virtual archive!
        assert server.bytes_sent < 128 * 1024
        selected = select_ipsw_members(entries)
        assert "Firmware/all_flash/DeviceTree.j313ap.im4p" in selected
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_range_zip64_retries_transient_503(tmp_path: Path) -> None:
    archive_path = tmp_path / "retry.zip"
    payload = b"retry-verified-payload-" * 200
    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("target.bin", payload, compress_type=zipfile.ZIP_DEFLATED)

    server, thread, url = _serve_store(
        _BackingStore.from_bytes(archive_path.read_bytes()),
        fail_503_count=2,
    )
    try:
        remote = RemoteZip64(url, max_retries=4, backoff_base=0.01)
        dest = tmp_path / "target.bin"
        remote.extract_member("target.bin", dest)
        assert dest.read_bytes() == payload
        assert server.fail_503_remaining == 0
        assert server.requests_seen >= 4
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_range_zip64_rejects_server_ignoring_range_200(tmp_path: Path) -> None:
    archive_path = tmp_path / "no-range.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("a.txt", b"hello")

    server, thread, url = _serve_store(
        _BackingStore.from_bytes(archive_path.read_bytes()),
        ignore_range_200=True,
    )
    try:
        remote = RemoteZip64(url, max_retries=0, backoff_base=0.0)
        with pytest.raises(RuntimeError, match="expected 206"):
            remote.list_entries()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
