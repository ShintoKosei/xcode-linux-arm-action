#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Zero-Secret Apple IPSW / `dyld_shared_cache` & Mach-O -> TAPI `.tbd` v4 SDK synthesizer.

Allows `actions/stage-ios-sdk` (and local `xcode-linux-arm extract-ipsw-tbd`) to synthesize
pure-iOS hardware framework `.tbd` v4 stubs (`ARKit`, `ActivityKit`, `HealthKit`, `CoreNFC`,
`CallKit`, `UIKit`, `Foundation`, `libSystem.B`, etc.) directly from a local `dyld_shared_cache`
or public Apple CDN IPSW image without requiring a private `Xcode.xip` archive.
"""

from __future__ import annotations

import json
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF

CPU_TYPE_X86_64 = 0x01000007
CPU_TYPE_ARM64 = 0x0100000C
CPU_SUBTYPE_ARM64E = 2

LC_REQ_DYLD = 0x80000000
LC_SYMTAB = 0x02
LC_ID_DYLIB = 0x0D
LC_REEXPORT_DYLIB = 0x1F | LC_REQ_DYLD
LC_DYLD_INFO = 0x22
LC_DYLD_INFO_ONLY = 0x22 | LC_REQ_DYLD
LC_BUILD_VERSION = 0x32
LC_DYLD_EXPORTS_TRIE = 0x33 | LC_REQ_DYLD

EXPORT_SYMBOL_FLAGS_WEAK_DEFINITION = 0x04
EXPORT_SYMBOL_FLAGS_REEXPORT = 0x08

N_STAB = 0xE0
N_EXT = 0x01
N_TYPE = 0x0E
N_SECT = 0x0E
N_WEAK_DEF = 0x0080

PLATFORM_ID_TO_TAPI: dict[int, str] = {
    1: "macos",
    2: "ios",
    3: "tvos",
    4: "watchos",
    6: "maccatalyst",
    7: "ios-simulator",
    8: "tvos-simulator",
    9: "watchos-simulator",
    11: "xros",
    12: "xros-simulator",
}


@dataclass
class DylibExportSet:
    install_name: str
    targets: list[str] = field(default_factory=list)
    reexports: list[str] = field(default_factory=list)
    symbols: set[str] = field(default_factory=set)
    weak_symbols: set[str] = field(default_factory=set)
    objc_classes: set[str] = field(default_factory=set)
    objc_eh_types: set[str] = field(default_factory=set)
    objc_ivars: set[str] = field(default_factory=set)


def _read_uleb128(buf: bytes | memoryview, pos: int, end: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while pos < end:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return val, pos
        shift += 7
        if shift > 70:
            raise ValueError("Malformed ULEB128 in export trie")
    raise ValueError("Truncated ULEB128 in export trie")


def _read_cstring(buf: bytes | memoryview, pos: int, end: int) -> tuple[str, int]:
    cur = pos
    while cur < end and buf[cur] != 0:
        cur += 1
    return bytes(buf[pos:cur]).decode("utf-8", errors="replace"), min(cur + 1, end)


def walk_export_trie(trie_bytes: bytes | memoryview) -> list[tuple[str, int]]:
    end = len(trie_bytes)
    if end == 0:
        return []
    out: list[tuple[str, int]] = []
    visited: set[int] = set()
    stack: list[tuple[int, str]] = [(0, "")]
    while stack:
        off, prefix = stack.pop()
        if off < 0 or off >= end or off in visited:
            continue
        visited.add(off)
        term_sz, cur = _read_uleb128(trie_bytes, off, end)
        child_pos = cur + term_sz
        if term_sz > 0 and child_pos <= end:
            flags, fpos = _read_uleb128(trie_bytes, cur, child_pos)
            if flags & EXPORT_SYMBOL_FLAGS_REEXPORT:
                _ord, fpos = _read_uleb128(trie_bytes, fpos, child_pos)
                imp, _ = _read_cstring(trie_bytes, fpos, child_pos)
                out.append((prefix or imp, flags))
            else:
                out.append((prefix, flags))
        if child_pos >= end:
            continue
        count = trie_bytes[child_pos]
        epos = child_pos + 1
        edges: list[tuple[int, str]] = []
        for _ in range(count):
            if epos >= end:
                break
            label, epos = _read_cstring(trie_bytes, epos, end)
            next_off, epos = _read_uleb128(trie_bytes, epos, end)
            edges.append((next_off, prefix + label))
        for item in reversed(edges):
            stack.append(item)
    return out


def _classify_export(sym: str, flags: int, out: DylibExportSet) -> None:
    if not sym or sym == "__mh_dylib_header":
        return
    if sym.startswith("_OBJC_CLASS_$_"):
        out.objc_classes.add(sym[len("_OBJC_CLASS_$_") :])
    elif sym.startswith("_OBJC_METACLASS_$_"):
        out.objc_classes.add(sym[len("_OBJC_METACLASS_$_") :])
    elif sym.startswith("_OBJC_EHTYPE_$_"):
        out.objc_eh_types.add(sym[len("_OBJC_EHTYPE_$_") :])
    elif sym.startswith("_OBJC_IVAR_$_"):
        out.objc_ivars.add(sym[len("_OBJC_IVAR_$_") :])
    elif flags & EXPORT_SYMBOL_FLAGS_WEAK_DEFINITION:
        out.weak_symbols.add(sym)
    else:
        out.symbols.add(sym)


def _quote_yaml_sym(sym: str) -> str:
    if not sym:
        return "''"
    if sym[0] in ("$", "@", "*", "!", "%", "&", "?", "-", ":") or any(
        c in sym for c in (" ", ",", "[", "]", "{", "}", "'", '"', "#")
    ):
        return "'" + sym.replace("'", "''") + "'"
    return sym


def _flow_list(items: Iterable[str]) -> str:
    toks = [_quote_yaml_sym(x) for x in sorted(set(items)) if x]
    return f"[ {', '.join(toks)} ]" if toks else "[]"


def render_tbd_v4(exports: DylibExportSet, *, extra_targets: Sequence[str] = ()) -> str:
    targets: list[str] = []
    for t in [*exports.targets, *extra_targets]:
        if t and t not in targets:
            targets.append(t)
    if "arm64e-ios" in targets and "arm64-ios" not in targets:
        targets.insert(0, "arm64-ios")
    if not targets:
        targets = ["arm64-ios", "arm64e-ios", "arm64-ios-simulator"]

    t_flow = f"[ {', '.join(targets)} ]"
    lines = [
        "--- !tapi-tbd",
        "tbd-version:     4",
        f"targets:         {t_flow}",
        f"install-name:    '{exports.install_name}'",
    ]
    if any((exports.reexports, exports.symbols, exports.weak_symbols, exports.objc_classes, exports.objc_eh_types, exports.objc_ivars)):
        lines.append("exports:")
        lines.append(f"  - targets:         {t_flow}")
        if exports.reexports:
            lines.append(f"    re-exports:      {_flow_list(exports.reexports)}")
        if exports.symbols:
            lines.append(f"    symbols:         {_flow_list(exports.symbols)}")
        if exports.weak_symbols:
            lines.append(f"    weak-symbols:    {_flow_list(exports.weak_symbols)}")
        if exports.objc_classes:
            lines.append(f"    objc-classes:    {_flow_list(exports.objc_classes)}")
        if exports.objc_eh_types:
            lines.append(f"    objc-eh-types:   {_flow_list(exports.objc_eh_types)}")
        if exports.objc_ivars:
            lines.append(f"    objc-ivars:      {_flow_list(exports.objc_ivars)}")
    lines.append("...")
    return "\n".join(lines) + "\n"


@dataclass
class _CacheMap:
    address: int
    size: int
    file_offset: int
    blob: bytes


class DyldSharedCacheParser:
    """Pure-Python Apple `dyld_shared_cache` v1 image & subcache parser."""

    def __init__(self, primary_cache: str | Path) -> None:
        self.primary_path = Path(primary_cache)
        self.mappings: list[_CacheMap] = []
        self.images: list[tuple[str, int]] = []
        self._load()

    def _add_blob(self, blob: bytes, *, primary: bool) -> None:
        if len(blob) < 64 or not blob[:8].startswith(b"dyld_v1"):
            raise ValueError("Invalid dyld_shared_cache magic (expected 'dyld_v1...')")
        map_off, map_cnt, img_off_old, img_cnt_old = struct.unpack_from("<IIII", blob, 16)
        for idx in range(map_cnt):
            pos = map_off + idx * 32
            if pos + 32 > len(blob):
                break
            addr, sz, f_off, _mp, _ip = struct.unpack_from("<QQQII", blob, pos)
            if sz > 0 and f_off + sz <= len(blob):
                self.mappings.append(_CacheMap(addr, sz, f_off, blob))

        if not primary:
            return
        img_off, img_cnt = img_off_old, img_cnt_old
        if img_cnt == 0 and map_off >= 0x1C8 and len(blob) >= 0x1C8:
            c_off, c_cnt = struct.unpack_from("<II", blob, 0x1C0)
            if c_cnt > 0 and c_off + c_cnt * 32 <= len(blob):
                img_off, img_cnt = c_off, c_cnt

        for idx in range(img_cnt):
            pos = img_off + idx * 32
            if pos + 32 > len(blob):
                break
            addr, _mt, _ino, p_off, _pad = struct.unpack_from("<QQQII", blob, pos)
            if 0 < p_off < len(blob):
                p_str, _ = _read_cstring(blob, p_off, len(blob))
                if p_str:
                    self.images.append((p_str, addr))

    def _load(self) -> None:
        self._add_blob(self.primary_path.read_bytes(), primary=True)
        for sub in sorted(self.primary_path.parent.glob(f"{self.primary_path.name}.*")):
            if sub.is_file() and sub != self.primary_path:
                try:
                    raw = sub.read_bytes()
                    if raw[:8].startswith(b"dyld_v1"):
                        self._add_blob(raw, primary=False)
                except OSError:
                    continue

    def _read_linkedit(self, file_off: int, size: int) -> memoryview | None:
        for m in self.mappings:
            if m.file_offset <= file_off and file_off + size <= m.file_offset + m.size:
                return memoryview(m.blob)[file_off : file_off + size]
        return None

    def parse_image(self, install_name: str, vm_addr: int) -> DylibExportSet:
        untagged = vm_addr & 0x0000FFFFFFFFFFFF
        hit: tuple[_CacheMap, int] | None = None
        for cand in (vm_addr, untagged):
            for m in self.mappings:
                if m.address <= cand < m.address + m.size:
                    hit = (m, m.file_offset + (cand - m.address))
                    break
            if hit:
                break
        if hit is None:
            raise ValueError(f"Unmapped VM address 0x{vm_addr:x} for {install_name}")

        mp, off = hit
        buf = memoryview(mp.blob)[off:]
        return _parse_macho64_slice(buf, default_install_name=install_name, cache=self)


def _parse_macho64_slice(
    buf: bytes | memoryview,
    *,
    default_install_name: str = "",
    cache: DyldSharedCacheParser | None = None,
) -> DylibExportSet:
    if len(buf) < 32:
        raise ValueError("Mach-O header truncated")
    magic, cpu, sub, _ft, ncmds, sizeofcmds, _fl, _r = struct.unpack_from("<IIIIIIII", buf, 0)
    if magic != MH_MAGIC_64:
        raise ValueError(f"Expected MH_MAGIC_64, got 0x{magic:08x}")

    arch = "arm64e" if (cpu == CPU_TYPE_ARM64 and (sub & 0xFF) == CPU_SUBTYPE_ARM64E) else (
        "arm64" if cpu == CPU_TYPE_ARM64 else "x86_64"
    )
    plat_id = 2
    install_name = default_install_name
    reexports: list[str] = []
    trie_off = 0
    trie_sz = 0
    symoff = 0
    nsyms = 0
    stroff = 0
    strsize = 0

    pos = 32
    end = min(len(buf), 32 + sizeofcmds)
    for _ in range(ncmds):
        if pos + 8 > end:
            break
        cmd, cmdsize = struct.unpack_from("<II", buf, pos)
        if cmdsize < 8 or pos + cmdsize > end:
            break
        if cmd == LC_ID_DYLIB and cmdsize >= 24:
            s_off = struct.unpack_from("<I", buf, pos + 8)[0]
            if 8 <= s_off < cmdsize:
                install_name, _ = _read_cstring(buf, pos + s_off, pos + cmdsize)
        elif cmd in (LC_REEXPORT_DYLIB, 0x1F) and cmdsize >= 24:
            s_off = struct.unpack_from("<I", buf, pos + 8)[0]
            if 8 <= s_off < cmdsize:
                re_p, _ = _read_cstring(buf, pos + s_off, pos + cmdsize)
                if re_p and re_p not in reexports:
                    reexports.append(re_p)
        elif cmd == LC_BUILD_VERSION and cmdsize >= 24:
            plat_id = struct.unpack_from("<I", buf, pos + 8)[0]
        elif cmd == LC_DYLD_EXPORTS_TRIE and cmdsize >= 16:
            trie_off, trie_sz = struct.unpack_from("<II", buf, pos + 8)
        elif cmd in (LC_DYLD_INFO, LC_DYLD_INFO_ONLY) and cmdsize >= 48 and trie_sz == 0:
            trie_off, trie_sz = struct.unpack_from("<II", buf, pos + 40)
        elif cmd == LC_SYMTAB and cmdsize >= 24:
            symoff, nsyms, stroff, strsize = struct.unpack_from("<IIII", buf, pos + 8)
        pos += cmdsize

    tapi_os = PLATFORM_ID_TO_TAPI.get(plat_id, "ios")
    out = DylibExportSet(
        install_name=install_name or default_install_name or "/usr/lib/libunknown.dylib",
        targets=[f"{arch}-{tapi_os}"],
        reexports=reexports,
    )

    def _get_slice(o: int, s: int) -> bytes | memoryview:
        if s <= 0:
            return b""
        if cache is not None:
            got = cache._read_linkedit(o, s)
            if got is not None:
                return got
        if 0 <= o and o + s <= len(buf):
            return buf[o : o + s]
        return b""

    if trie_sz > 0:
        tb = _get_slice(trie_off, trie_sz)
        if tb:
            for sym, fl in walk_export_trie(tb):
                _classify_export(sym, fl, out)

    if nsyms > 0 and strsize > 0 and not (out.symbols or out.objc_classes or out.weak_symbols):
        sb = _get_slice(symoff, nsyms * 16)
        stb = _get_slice(stroff, strsize)
        if len(sb) == nsyms * 16 and len(stb) == strsize:
            for i in range(nsyms):
                n_strx, n_type, _sect, n_desc, _val = struct.unpack_from("<IBBHQ", sb, i * 16)
                if (n_type & N_STAB) == 0 and (n_type & N_EXT) != 0 and (n_type & N_TYPE) == N_SECT:
                    if 0 < n_strx < strsize:
                        sname, _ = _read_cstring(stb, n_strx, strsize)
                        wf = EXPORT_SYMBOL_FLAGS_WEAK_DEFINITION if (n_desc & N_WEAK_DEF) else 0
                        _classify_export(sname, wf, out)

    return out


def extract_tbd_from_macho_file(
    macho_path: str | Path,
    *,
    extra_targets: Sequence[str] = (),
) -> str:
    raw = Path(macho_path).read_bytes()
    be = struct.unpack_from(">I", raw, 0)[0]
    if be in (FAT_MAGIC, FAT_MAGIC_64):
        is64 = be == FAT_MAGIC_64
        nfat = struct.unpack_from(">I", raw, 4)[0]
        esz = 32 if is64 else 20
        merged: DylibExportSet | None = None
        for idx in range(nfat):
            off = 8 + idx * esz
            s_off, s_sz = (
                struct.unpack_from(">QQ", raw, off + 8)
                if is64
                else struct.unpack_from(">II", raw, off + 8)
            )
            cur = _parse_macho64_slice(memoryview(raw)[s_off : s_off + s_sz])
            if merged is None:
                merged = cur
            else:
                for t in cur.targets:
                    if t not in merged.targets:
                        merged.targets.append(t)
                merged.symbols.update(cur.symbols)
                merged.weak_symbols.update(cur.weak_symbols)
                merged.objc_classes.update(cur.objc_classes)
        assert merged is not None
        return render_tbd_v4(merged, extra_targets=extra_targets)
    return render_tbd_v4(_parse_macho64_slice(raw), extra_targets=extra_targets)


def stage_sdk_tbds_from_dyld_cache(
    dyld_cache_path: str | Path,
    sdk_dir: str | Path,
    *,
    ios_version: str = "27.2",
    frameworks: Sequence[str] = (),
) -> dict[str, str]:
    """Populate `<sdk_dir>` (`SDKSettings.json` + `.framework/*.tbd` + `usr/lib/*.tbd`) from a `dyld_shared_cache`."""
    parser = DyldSharedCacheParser(dyld_cache_path)
    out_sdk = Path(sdk_dir)
    out_sdk.mkdir(parents=True, exist_ok=True)
    wanted = {f.strip().removesuffix(".framework") for f in frameworks if f.strip()}

    count = 0
    for inst_name, vm_addr in parser.images:
        dst_rel: Path | None = None
        if inst_name.startswith("/System/Library/Frameworks/"):
            parts = [p for p in inst_name.replace("\\", "/").split("/") if p]
            if len(parts) >= 5 and parts[3].endswith(".framework"):
                stem = parts[3][: -len(".framework")]
                if wanted and stem not in wanted:
                    continue
                if parts[-1] == stem:
                    dst_rel = Path("System/Library/Frameworks") / parts[3] / f"{stem}.tbd"
        elif inst_name.startswith("/usr/lib/"):
            sub = inst_name[len("/usr/lib/") :]
            if sub.endswith(".dylib") and (not wanted or sub in ("libSystem.B.dylib", "libobjc.A.dylib")):
                dst_rel = Path("usr/lib") / (sub[: -len(".dylib")] + ".tbd")

        if dst_rel is None:
            continue
        exp = parser.parse_image(inst_name, vm_addr)
        tbd_txt = render_tbd_v4(exp, extra_targets=("arm64-ios-simulator",))
        dst = out_sdk / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(tbd_txt, encoding="utf-8", newline="\n")
        if dst.name == "libSystem.B.tbd":
            (dst.parent / "libSystem.tbd").write_text(tbd_txt, encoding="utf-8", newline="\n")
        elif dst.name == "libobjc.A.tbd":
            (dst.parent / "libobjc.tbd").write_text(tbd_txt, encoding="utf-8", newline="\n")
        count += 1

    settings_path = out_sdk / "SDKSettings.json"
    if not settings_path.is_file():
        settings = {
            "CanonicalName": f"iphoneos{ios_version}",
            "DisplayName": f"iOS {ios_version}",
            "IsBaseSDK": "YES",
            "Version": ios_version,
            "DefaultProperties": {
                "PLATFORM_NAME": "iphoneos",
                "IPHONEOS_DEPLOYMENT_TARGET": "16.0",
            },
        }
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8", newline="\n")

    return {
        "ios-sdk-path": str(out_sdk),
        "tbd-count": str(count),
    }
