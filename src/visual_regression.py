#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Zero-dependency pure-Python PNG visual health, regression diffing, and semantic UI tree resolver.

Operates on cloud ARM64 Linux runners, Windows on ARM WSL2, x86_64 workstations, and rooted
Android Termux using only the Python standard library (`zlib`, `struct`, `math`, `json`):
  - Decodes 8-bit Grayscale, RGB, Grayscale+Alpha, and RGBA PNG images across all 5 RFC 2083
    scanline filters (`None`, `Sub`, `Up`, `Average`, `Paeth`).
  - `verify_non_blank_png`: detects black-screen launch hangs, white-screen freezes, and solid-color
    Metal/SpringBoard stalls via quantized dominant-color ratio, luminance standard deviation, and
    Shannon entropy.
  - `compare_png_visual_diff`: pixel-level baseline comparison with per-channel anti-aliasing
    tolerance, PSNR (dB), and automatic red-highlight visual diff PNG generation.
  - `resolve_ui_tree_element_center` & `expand_type_text_to_keys`: backs semantic `ui-script`
    commands (`wait-text`, `tap-text`, `assert-text`, `type`, `dump-ui`).
"""

from __future__ import annotations

import json
import math
import struct
import zlib
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def encode_rgba_png(width: int, height: int, rgba_bytes: bytes | bytearray) -> bytes:
    """Encode a flat row-major 8-bit RGBA buffer (`width * height * 4` bytes) into a valid PNG."""
    expected = width * height * 4
    if len(rgba_bytes) != expected:
        raise ValueError(f"Expected {expected} RGBA bytes for {width}x{height}, got {len(rgba_bytes)}")

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    stride = width * 4
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # Filter 0 (None)
        start = y * stride
        raw_rows.extend(rgba_bytes[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return PNG_SIGNATURE + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def decode_png_to_rgba(png_path_or_bytes: str | Path | bytes) -> tuple[int, int, bytes]:
    """Decode an 8-bit non-interlaced PNG into `(width, height, rgba_bytes)` using stdlib only."""
    data = (
        png_path_or_bytes
        if isinstance(png_path_or_bytes, (bytes, bytearray))
        else Path(png_path_or_bytes).read_bytes()
    )
    if len(data) < 33 or data[:8] != PNG_SIGNATURE:
        raise ValueError("Invalid PNG signature")

    pos = 8
    width = 0
    height = 0
    bit_depth = 0
    color_type = 0
    interlace = 0
    palette: bytes = b""
    idat_chunks: list[bytes] = []

    while pos + 8 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        tag = data[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end + 4 > len(data):
            raise ValueError(f"Truncated PNG chunk {tag!r}")
        payload = data[chunk_start:chunk_end]
        pos = chunk_end + 4

        if tag == b"IHDR":
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", payload[:13]
            )
            if comp != 0 or filt != 0:
                raise ValueError("Unsupported PNG compression/filter method")
        elif tag == b"PLTE":
            palette = payload
        elif tag == b"IDAT":
            idat_chunks.append(payload)
        elif tag == b"IEND":
            break

    if width <= 0 or height <= 0:
        raise ValueError("PNG missing valid IHDR dimensions")
    if interlace != 0:
        raise ValueError("Adam7 interlaced PNGs are not supported by headless framebuffer reader")
    if bit_depth != 8:
        raise ValueError(f"Expected 8-bit PNG framebuffer capture, got bit_depth={bit_depth}")

    channels_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    if color_type not in channels_map:
        raise ValueError(f"Unsupported PNG color_type={color_type}")
    bpp = channels_map[color_type]
    stride = width * bpp

    decompressed = zlib.decompress(b"".join(idat_chunks))
    expected_raw = height * (1 + stride)
    if len(decompressed) < expected_raw:
        raise ValueError(
            f"Decompressed PNG IDAT too short ({len(decompressed)} < {expected_raw})"
        )

    recon = bytearray(height * stride)
    src_off = 0
    for y in range(height):
        ftype = decompressed[src_off]
        src_off += 1
        row_out = y * stride
        prev_out = (y - 1) * stride

        if ftype == 0:  # None
            recon[row_out : row_out + stride] = decompressed[src_off : src_off + stride]
        elif ftype == 1:  # Sub
            for x in range(stride):
                left = recon[row_out + x - bpp] if x >= bpp else 0
                recon[row_out + x] = (decompressed[src_off + x] + left) & 0xFF
        elif ftype == 2:  # Up
            for x in range(stride):
                up = recon[prev_out + x] if y > 0 else 0
                recon[row_out + x] = (decompressed[src_off + x] + up) & 0xFF
        elif ftype == 3:  # Average
            for x in range(stride):
                left = recon[row_out + x - bpp] if x >= bpp else 0
                up = recon[prev_out + x] if y > 0 else 0
                recon[row_out + x] = (decompressed[src_off + x] + ((left + up) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for x in range(stride):
                left = recon[row_out + x - bpp] if x >= bpp else 0
                up = recon[prev_out + x] if y > 0 else 0
                up_left = recon[prev_out + x - bpp] if (y > 0 and x >= bpp) else 0
                recon[row_out + x] = (
                    decompressed[src_off + x] + _paeth_predictor(left, up, up_left)
                ) & 0xFF
        else:
            raise ValueError(f"Invalid PNG scanline filter {ftype} at row {y}")
        src_off += stride

    if color_type == 6:
        return width, height, bytes(recon)

    rgba = bytearray(width * height * 4)
    if color_type == 2:  # RGB
        px_count = width * height
        for idx in range(px_count):
            s = idx * 3
            d = idx * 4
            rgba[d] = recon[s]
            rgba[d + 1] = recon[s + 1]
            rgba[d + 2] = recon[s + 2]
            rgba[d + 3] = 255
    elif color_type == 0:  # Grayscale
        for idx, g in enumerate(recon):
            d = idx * 4
            rgba[d] = g
            rgba[d + 1] = g
            rgba[d + 2] = g
            rgba[d + 3] = 255
    elif color_type == 4:  # Grayscale + Alpha
        px_count = width * height
        for idx in range(px_count):
            g = recon[idx * 2]
            a = recon[idx * 2 + 1]
            d = idx * 4
            rgba[d] = g
            rgba[d + 1] = g
            rgba[d + 2] = g
            rgba[d + 3] = a
    elif color_type == 3:  # Indexed palette
        for idx, pal_idx in enumerate(recon):
            p_off = pal_idx * 3
            r = palette[p_off] if p_off + 2 < len(palette) else 0
            g = palette[p_off + 1] if p_off + 2 < len(palette) else 0
            b = palette[p_off + 2] if p_off + 2 < len(palette) else 0
            d = idx * 4
            rgba[d] = r
            rgba[d + 1] = g
            rgba[d + 2] = b
            rgba[d + 3] = 255

    return width, height, bytes(rgba)


def verify_non_blank_png(
    png_path: str | Path,
    *,
    max_dominant_ratio: float = 0.985,
    min_luma_stddev: float = 2.0,
) -> dict[str, Any]:
    """Inspect a captured PNG screenshot for black-screen, white-screen, or solid-color hangs."""
    p = Path(png_path).resolve()
    width, height, rgba = decode_png_to_rgba(p)
    total_pixels = width * height

    # Sample up to ~65,536 pixels evenly for instant O(1)-like analysis on 3x Retina screenshots
    step = max(1, total_pixels // 65536)
    sampled = 0
    buckets: Counter[tuple[int, int, int]] = Counter()
    luma_sum = 0.0
    luma_sq_sum = 0.0

    for px in range(0, total_pixels, step):
        off = px * 4
        r, g, b = rgba[off], rgba[off + 1], rgba[off + 2]
        # Quantize to 4-bit per channel so slight dithering on a blank screen still clusters cleanly
        buckets[(r >> 4, g >> 4, b >> 4)] += 1
        luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
        luma_sum += luma
        luma_sq_sum += luma * luma
        sampled += 1

    mean_luma = luma_sum / max(1, sampled)
    variance = max(0.0, (luma_sq_sum / max(1, sampled)) - (mean_luma * mean_luma))
    luma_stddev = math.sqrt(variance)

    dominant_bucket, dominant_count = buckets.most_common(1)[0]
    dominant_ratio = dominant_count / float(max(1, sampled))

    entropy = 0.0
    for cnt in buckets.values():
        prob = cnt / float(sampled)
        if prob > 0.0:
            entropy -= prob * math.log2(prob)

    is_blank = (dominant_ratio > float(max_dominant_ratio)) and (luma_stddev < float(min_luma_stddev))
    kind = "healthy"
    if is_blank:
        if mean_luma < 16.0:
            kind = "blank-black"
        elif mean_luma > 239.0:
            kind = "blank-white"
        else:
            kind = "blank-solid"

    return {
        "path": str(p),
        "width": width,
        "height": height,
        "sampled_pixels": sampled,
        "unique_color_buckets": len(buckets),
        "dominant_bucket_4bit": list(dominant_bucket),
        "dominant_ratio": round(dominant_ratio, 6),
        "max_dominant_ratio": float(max_dominant_ratio),
        "mean_luma": round(mean_luma, 3),
        "luma_stddev": round(luma_stddev, 3),
        "min_luma_stddev": float(min_luma_stddev),
        "color_entropy_bits": round(entropy, 4),
        "classification": kind,
        "passed": not is_blank,
    }


def compare_png_visual_diff(
    actual_path: str | Path,
    baseline_path: str | Path,
    *,
    max_diff_ratio: float = 0.02,
    channel_tolerance: int = 12,
    diff_out_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compare `actual_path` against `baseline_path` and optionally emit a red-diff highlight PNG."""
    act_p = Path(actual_path).resolve()
    base_p = Path(baseline_path).resolve()
    w1, h1, rgba1 = decode_png_to_rgba(act_p)
    w2, h2, rgba2 = decode_png_to_rgba(base_p)

    if (w1, h1) != (w2, h2):
        return {
            "passed": False,
            "actual_path": str(act_p),
            "baseline_path": str(base_p),
            "error": f"Dimension mismatch: actual={w1}x{h1} vs baseline={w2}x{h2}",
            "diff_ratio": 1.0,
            "max_diff_ratio": float(max_diff_ratio),
            "diff_image_path": "",
        }

    total_pixels = w1 * h1
    tol = max(0, int(channel_tolerance))
    diff_pixels = 0
    abs_err_sum = 0
    sq_err_sum = 0.0
    need_diff_img = diff_out_path is not None
    diff_buf = bytearray(total_pixels * 4) if need_diff_img else bytearray()

    for px in range(total_pixels):
        off = px * 4
        r1, g1, b1, a1 = rgba1[off], rgba1[off + 1], rgba1[off + 2], rgba1[off + 3]
        r2, g2, b2, a2 = rgba2[off], rgba2[off + 1], rgba2[off + 2], rgba2[off + 3]
        dr = abs(r1 - r2)
        dg = abs(g1 - g2)
        db = abs(b1 - b2)
        da = abs(a1 - a2)
        abs_err_sum += dr + dg + db
        sq_err_sum += float(dr * dr + dg * dg + db * db)

        is_diff = (dr > tol) or (dg > tol) or (db > tol) or (da > tol)
        if is_diff:
            diff_pixels += 1
            if need_diff_img:
                diff_buf[off] = 255
                diff_buf[off + 1] = 32
                diff_buf[off + 2] = 64
                diff_buf[off + 3] = 255
        elif need_diff_img:
            gray = int((0.2126 * r2 + 0.7152 * g2 + 0.0722 * b2) * 0.45)
            diff_buf[off] = gray
            diff_buf[off + 1] = gray
            diff_buf[off + 2] = gray
            diff_buf[off + 3] = 255

    diff_ratio = diff_pixels / float(max(1, total_pixels))
    mse = sq_err_sum / float(max(1, total_pixels * 3))
    psnr = 99.0 if mse == 0.0 else (10.0 * math.log10((255.0 * 255.0) / mse))
    passed = diff_ratio <= float(max_diff_ratio)

    saved_diff = ""
    if diff_out_path is not None:
        out_p = Path(diff_out_path).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(encode_rgba_png(w1, h1, diff_buf))
        saved_diff = str(out_p)

    return {
        "passed": passed,
        "actual_path": str(act_p),
        "baseline_path": str(base_p),
        "width": w1,
        "height": h1,
        "diff_pixels": diff_pixels,
        "total_pixels": total_pixels,
        "diff_ratio": round(diff_ratio, 6),
        "max_diff_ratio": float(max_diff_ratio),
        "channel_tolerance": tol,
        "mean_abs_error": round(abs_err_sum / float(max(1, total_pixels * 3)), 4),
        "psnr_db": round(psnr, 2),
        "diff_image_path": saved_diff,
    }


def _iter_ui_nodes(node: Any) -> list[Mapping[str, Any]]:
    out: list[Mapping[str, Any]] = []
    if isinstance(node, Mapping):
        out.append(node)
        for key in ("children", "subviews", "elements", "nodes", "windows"):
            child_list = node.get(key)
            if isinstance(child_list, Sequence) and not isinstance(child_list, (str, bytes)):
                for item in child_list:
                    out.extend(_iter_ui_nodes(item))
    elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        for item in node:
            out.extend(_iter_ui_nodes(item))
    return out


def resolve_ui_tree_element_center(
    ui_tree_data: Any,
    query_text: str,
) -> tuple[float, float, dict[str, Any]] | None:
    """Locate the first visible UI element matching `query_text` (exact first, then case-insensitive substring).

    Supports `/private/var/idroid/ui-tree.json` payloads containing `{label, text, title, value,
    identifier, frame: {x, y, width, height}}` or `{frame: [x, y, w, h]}`.
    """
    needle = query_text.strip()
    if not needle:
        return None
    needle_low = needle.lower()
    nodes = _iter_ui_nodes(ui_tree_data)

    def _extract_frame(n: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
        fr = n.get("frame") or n.get("bounds")
        if isinstance(fr, Mapping):
            try:
                return (
                    float(fr.get("x", 0.0)),
                    float(fr.get("y", 0.0)),
                    float(fr.get("width", fr.get("w", 0.0))),
                    float(fr.get("height", fr.get("h", 0.0))),
                )
            except (TypeError, ValueError):
                return None
        if isinstance(fr, Sequence) and not isinstance(fr, (str, bytes)) and len(fr) == 4:
            try:
                return (float(fr[0]), float(fr[1]), float(fr[2]), float(fr[3]))
            except (TypeError, ValueError):
                return None
        return None

    def _texts(n: Mapping[str, Any]) -> list[str]:
        vals: list[str] = []
        for k in ("label", "accessibilityLabel", "text", "title", "value", "identifier", "accessibilityIdentifier"):
            v = n.get(k)
            if isinstance(v, str) and v.strip():
                vals.append(v.strip())
        return vals

    exact_match: tuple[float, float, dict[str, Any]] | None = None
    partial_match: tuple[float, float, dict[str, Any]] | None = None

    for n in nodes:
        if n.get("hidden") is True or n.get("isHidden") is True:
            continue
        texts = _texts(n)
        if not texts:
            continue
        fr = _extract_frame(n) or (0.0, 0.0, 0.0, 0.0)
        cx = fr[0] + fr[2] * 0.5
        cy = fr[1] + fr[3] * 0.5
        if any(t == needle for t in texts):
            exact_match = (cx, cy, dict(n))
            break
        if partial_match is None and any(needle_low in t.lower() for t in texts):
            partial_match = (cx, cy, dict(n))

    return exact_match or partial_match


def load_guest_ui_tree(root_dir: Path) -> Any | None:
    """Read `/private/var/idroid/ui-tree.json` from the guest rootfs if available."""
    candidates = (
        root_dir / "private" / "var" / "idroid" / "ui-tree.json",
        root_dir / "private" / "var" / "mobile" / "Library" / "Caches" / "idroid-ui-tree.json",
    )
    for cand in candidates:
        if cand.is_file():
            try:
                return json.loads(cand.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
    return None


_CHAR_KEY_MAP: dict[str, str] = {
    " ": "space",
    "\n": "enter",
    "\r": "enter",
    "\t": "tab",
    "-": "minus",
    "=": "equal",
    "[": "leftbracket",
    "]": "rightbracket",
    "\\": "backslash",
    ";": "semicolon",
    "'": "quote",
    "`": "grave",
    ",": "comma",
    ".": "period",
    "/": "slash",
}


def expand_type_text_to_keys(text: str) -> list[str]:
    """Translate a typed string into sequential `panel.py key <NAME>` arguments."""
    keys: list[str] = []
    for ch in text:
        if ch in _CHAR_KEY_MAP:
            keys.append(_CHAR_KEY_MAP[ch])
        elif ch.isalnum():
            keys.append(ch.lower())
        else:
            keys.append(ch)
    return keys
