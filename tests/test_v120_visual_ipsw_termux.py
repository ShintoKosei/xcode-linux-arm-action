# SPDX-License-Identifier: GPL-3.0-only
"""End-to-end unit & live toolchain tests for xcode-linux-arm-action v1.2.0:
  - Zero-dep PNG decoder/encoder (filters 0..4), blank-screen detection, and red-diff visual regression
  - Semantic UI automation (`wait-text`, `tap-text`, `assert-text`, `type`, `open-url`, `dump-ui`)
  - Live `guest_boot_helper.c` (`idroid-installd` IPC poller) ARM64 Mach-O cross-compilation + signing
  - Zero-secret `dyld_shared_cache` -> `.tbd` v4 extraction & live `clang` + `ld64.lld` linking
  - Nano-Rootfs pruning & Rooted Android 16 / Termux host guards
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from src.ipsw_tbd_extractor import (
    CPU_SUBTYPE_ARM64E,
    CPU_TYPE_ARM64,
    EXPORT_SYMBOL_FLAGS_WEAK_DEFINITION,
    LC_BUILD_VERSION,
    LC_DYLD_EXPORTS_TRIE,
    LC_ID_DYLIB,
    MH_MAGIC_64,
    DyldSharedCacheParser,
)
from src.local_cli import (
    format_x86_64_signpost,
    is_termux_environment,
    main as cli_main,
    validate_rootfs_filesystem,
)
from src.runtime_testing import (
    RuntimeEnvironment,
    _compile_and_install_guest_boot_helper,
    parse_ui_script,
    prune_nano_rootfs,
    run_boot_and_test,
)
from src.stage_ios_sdk import stage_ios_sdk
from src.stage_rootfs import sync_host_certificates_and_network
from src.visual_regression import (
    compare_png_visual_diff,
    decode_png_to_rgba,
    encode_rgba_png,
    expand_type_text_to_keys,
    load_guest_ui_tree,
    resolve_ui_tree_element_center,
    verify_non_blank_png,
)


def _encode_png_with_filter(width: int, height: int, rgba: bytes, filter_type: int) -> bytes:
    """Build a valid 8-bit RGBA PNG using an explicit scanline filter (0..4) to test all PNG decoders."""
    stride = width * 4
    bpp = 4

    def paeth(a: int, b: int, c: int) -> int:
        p = a + b - c
        pa = abs(p - a)
        pb = abs(p - b)
        pc = abs(p - c)
        if pa <= pb and pa <= pc:
            return a
        if pb <= pc:
            return b
        return c

    raw = bytearray()
    prev = bytes(stride)
    for y in range(height):
        cur = rgba[y * stride : (y + 1) * stride]
        raw.append(filter_type)
        for i in range(stride):
            x = cur[i]
            a = cur[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if filter_type == 0:
                raw.append(x)
            elif filter_type == 1:
                raw.append((x - a) & 0xFF)
            elif filter_type == 2:
                raw.append((x - b) & 0xFF)
            elif filter_type == 3:
                raw.append((x - ((a + b) >> 1)) & 0xFF)
            elif filter_type == 4:
                raw.append((x - paeth(a, b, c)) & 0xFF)
        prev = cur

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def _render_ui_scene_rgba(width: int = 64, height: int = 64, *, accent_shift: int = 0) -> bytes:
    buf = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            idx = (y * width + x) * 4
            if 8 <= y < 22 and 6 <= x < width - 6:
                buf[idx : idx + 4] = bytes(((40 + accent_shift) & 0xFF, 120, 235, 255))
            elif 28 <= y < 48 and 10 <= x < width - 10:
                buf[idx : idx + 4] = bytes((245, 165, 36, 255))
            else:
                g = (18 + (y * 2)) & 0xFF
                buf[idx : idx + 4] = bytes((18, g, 34, 255))
    return bytes(buf)


def test_png_all_five_filters_roundtrip(tmp_path: Path) -> None:
    w, h = 17, 13
    expected = _render_ui_scene_rgba(w, h)
    for filt in range(5):
        p = tmp_path / f"f{filt}.png"
        p.write_bytes(_encode_png_with_filter(w, h, expected, filt))
        dw, dh, actual = decode_png_to_rgba(p)
        assert (dw, dh) == (w, h)
        assert actual == expected


def test_verify_non_blank_and_visual_diff_red_highlight(tmp_path: Path) -> None:
    healthy_png = tmp_path / "healthy.png"
    healthy_png.write_bytes(encode_rgba_png(64, 64, _render_ui_scene_rgba(64, 64)))
    res_ok = verify_non_blank_png(healthy_png)
    assert res_ok["passed"] is True
    assert res_ok["dominant_ratio"] < 0.80

    # Pure black hang screen
    black_png = tmp_path / "black.png"
    black_png.write_bytes(encode_rgba_png(64, 64, b"\x00\x00\x00\xff" * (64 * 64)))
    res_black = verify_non_blank_png(black_png)
    assert res_black["passed"] is False
    assert res_black["dominant_ratio"] == 1.0
    assert res_black["classification"] == "blank-black"

    # Pure white freeze screen
    white_png = tmp_path / "white.png"
    white_png.write_bytes(encode_rgba_png(64, 64, b"\xff\xff\xff\xff" * (64 * 64)))
    res_white = verify_non_blank_png(white_png)
    assert res_white["passed"] is False
    assert res_white["classification"] == "blank-white"

    # Minor anti-aliased jitter passes visual regression
    jitter_png = tmp_path / "jitter.png"
    jitter_png.write_bytes(encode_rgba_png(64, 64, _render_ui_scene_rgba(64, 64, accent_shift=3)))
    diff_pass = compare_png_visual_diff(jitter_png, healthy_png, max_diff_ratio=0.01, channel_tolerance=8)
    assert diff_pass["passed"] is True
    assert diff_pass["diff_pixels"] == 0

    # Regression shift fails and emits red-diff highlight PNG
    regressed_png = tmp_path / "regressed.png"
    regressed_png.write_bytes(encode_rgba_png(64, 64, _render_ui_scene_rgba(64, 64, accent_shift=140)))
    diff_out = tmp_path / "regressed-diff.png"
    diff_fail = compare_png_visual_diff(
        regressed_png,
        healthy_png,
        max_diff_ratio=0.02,
        diff_out_path=diff_out,
    )
    assert diff_fail["passed"] is False
    assert diff_fail["diff_ratio"] > 0.10
    assert diff_out.is_file()
    dw, dh, diff_rgba = decode_png_to_rgba(diff_out)
    assert (dw, dh) == (64, 64)
    # Row 12, Col 12 is inside the shifted top banner -> must be bright red (255, 32, 64, 255)
    px_off = (12 * 64 + 12) * 4
    assert diff_rgba[px_off : px_off + 4] == bytes((255, 32, 64, 255))

    # CLI visual-diff subcommand works on any host architecture (including x86_64)
    assert cli_main(["visual-diff", str(healthy_png), "--baseline", str(jitter_png)]) == 0
    assert cli_main(["visual-diff", str(black_png)]) == 1


def test_semantic_ui_tree_lookup_and_key_expansion(tmp_path: Path) -> None:
    root = tmp_path / "root"
    ui_dir = root / "private" / "var" / "idroid"
    ui_dir.mkdir(parents=True)
    tree = {
        "windows": [
            {
                "children": [
                    {"label": "Welcome Header", "frame": {"x": 20, "y": 60, "width": 200, "height": 40}},
                    {
                        "identifier": "primary_cta",
                        "title": "Continue to Studio",
                        "frame": [40, 300, 220, 50],
                    },
                ]
            }
        ]
    }
    (ui_dir / "ui-tree.json").write_text(json.dumps(tree), encoding="utf-8")
    loaded = load_guest_ui_tree(root)
    assert loaded is not None
    hit1 = resolve_ui_tree_element_center(loaded, "Continue")
    assert hit1 is not None and (hit1[0], hit1[1]) == (150.0, 325.0)
    hit2 = resolve_ui_tree_element_center(loaded, "primary_cta")
    assert hit2 is not None and (hit2[0], hit2[1]) == (150.0, 325.0)
    assert resolve_ui_tree_element_center(loaded, "NonExistentButton") is None

    keys = expand_type_text_to_keys("Hi 7\n")
    assert keys == ["h", "i", "space", "7", "enter"]


def test_parse_ui_script_v120_commands() -> None:
    script = """
    wait-text "Continue to Studio" 5
    tap-text "Continue to Studio"
    type "hello world"
    open-url "opuix://gallery/cards"
    dump-ui ui-dump.json
    shot home.png
    assert-non-blank home.png 0.95
    assert-shot home.png baseline.png 0.03
    assert-text "Welcome Header"
    """
    actions = parse_ui_script(script)
    assert [a.kind for a in actions] == [
        "wait-text",
        "tap-text",
        "type",
        "open-url",
        "dump-ui",
        "shot",
        "assert-non-blank",
        "assert-shot",
        "assert-text",
    ]
    with pytest.raises(ValueError, match="MAX_DOMINANT_RATIO"):
        parse_ui_script("assert-non-blank a.png 1.5")
    with pytest.raises(ValueError, match="MAX_DIFF_RATIO"):
        parse_ui_script("assert-shot a.png b.png -0.1")


def test_live_guest_boot_helper_compile_and_boot_and_test_semantic_flow(tmp_path: Path) -> None:
    if not shutil.which("rcodesign"):
        pytest.skip("rcodesign not on PATH")

    work_dir = tmp_path / "work"
    root_dir = work_dir / "rootfs" / "ios-iPhone14,7"
    (root_dir / "private" / "var" / "idroid").mkdir(parents=True)
    (root_dir / "System" / "Library" / "PreinstalledAssetsV2").mkdir(parents=True)
    (root_dir / "Library" / "Wallpaper").mkdir(parents=True)

    # Test Nano-Rootfs pruning
    pruned = prune_nano_rootfs(root_dir)
    assert "System/Library/PreinstalledAssetsV2" in pruned
    assert "Library/Wallpaper" in pruned
    assert not (root_dir / "Library" / "Wallpaper").exists()

    # Prepare mock fwprep + ikernel + panel scripts
    bin_dir = work_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    fwprep_mock = bin_dir / "fwprep"
    fwprep_mock.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fwprep_mock.chmod(0o755)
    ikernel_mock = bin_dir / "ikernel"
    ikernel_mock.write_text(
        "#!/usr/bin/env bash\n"
        "ROOT=''\n"
        "while [[ $# -gt 0 ]]; do\n"
        "  if [[ \"$1\" == \"-root\" || \"$1\" == \"--root\" ]]; then ROOT=\"$2\"; shift 2; else shift; fi\n"
        "done\n"
        "mkdir -p \"$ROOT/private/var/idroid\"\n"
        "cat > \"$ROOT/private/var/idroid/ui-tree.json\" <<'JSON'\n"
        "{\"windows\":[{\"children\":[{\"label\":\"Launch Gallery\",\"frame\":[50,200,180,44]}]}]}\n"
        "JSON\n"
        "echo ok > \"$ROOT/private/var/idroid/boot-ready\"\n"
        "echo 'guest booted cleanly'\n"
        "sleep 30\n",
        encoding="utf-8",
    )
    ikernel_mock.chmod(0o755)

    # Live compile upgraded src/guest_boot_helper.c (including resident cmd-request.env IPC loop)
    helper_bin = _compile_and_install_guest_boot_helper(
        root_dir,
        work_dir,
        system="ios",
        fwprep_path=fwprep_mock,
        ikernel_path=ikernel_mock,
    )
    assert helper_bin.is_file()
    magic = struct.unpack_from("<I", helper_bin.read_bytes(), 0)[0]
    assert magic == MH_MAGIC_64

    healthy_scene_png = tmp_path / "scene_template.png"
    healthy_scene_png.write_bytes(encode_rgba_png(64, 64, _render_ui_scene_rgba(64, 64)))
    panel_log = tmp_path / "panel-events.log"
    panel_mock = bin_dir / "panel.py"
    panel_mock.write_text(
        "#!/usr/bin/env python3\n"
        "import shutil, sys\n"
        f"with open({str(panel_log)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "if len(sys.argv) >= 3 and sys.argv[1] == 'shot':\n"
        f"    shutil.copyfile({str(healthy_scene_png)!r}, sys.argv[2])\n",
        encoding="utf-8",
    )
    panel_mock.chmod(0o755)

    # Minimal .app bundle
    app_dir = tmp_path / "Demo.app"
    app_dir.mkdir()
    (app_dir / "Info.plist").write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
        b'<plist version="1.0"><dict>'
        b"<key>CFBundleIdentifier</key><string>com.example.demo</string>"
        b"<key>CFBundleExecutable</key><string>Demo</string>"
        b"</dict></plist>"
    )
    (app_dir / "Demo").write_bytes(helper_bin.read_bytes())

    staged = RuntimeEnvironment(
        work_dir=work_dir,
        root_dir=root_dir,
        ikernel_path=ikernel_mock,
        fwprep_path=fwprep_mock,
        system="ios",
        device_model="iPhone14,7",
        panel_script=panel_mock,
        sym_script=None,
        proxy_env={},
    )

    out_dir = tmp_path / "artifacts"
    res = run_boot_and_test(
        system="ios",
        device_model="iPhone14,7",
        app_path=str(app_dir),
        ui_script=(
            'wait-text "Launch Gallery" 3\n'
            'tap-text "Launch Gallery"\n'
            'type "ok"\n'
            'open-url "demo://open"\n'
            "dump-ui tree-copy.json\n"
            "shot screen.png\n"
            f"assert-shot screen.png {healthy_scene_png} 0.01\n"
        ),
        verify_non_blank_screen=True,
        output_dir=out_dir,
        work_dir=work_dir,
        staged_env=staged,
    )
    assert res["exit_code"] == 0, res
    assert (out_dir / "tree-copy.json").is_file()
    assert (root_dir / "private" / "var" / "idroid" / "cmd-request.env").read_text(encoding="utf-8") == "OPEN_URL=demo://open\n"
    logged = panel_log.read_text(encoding="utf-8")
    # Logical center of [50, 200, 180, 44] is (140, 222); normalized on iPhone14,7 (390x844) -> 0.358974 0.263033
    assert "tap 0.358974 0.263033" in logged
    assert "key o" in logged and "key k" in logged
    kinds = [c["kind"] for c in res["visual_checks"]]
    assert "wait-text" in kinds and "assert-shot" in kinds and "verify-non-blank-screen" in kinds


def _uleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _build_flat_export_trie(exports: list[tuple[str, int]]) -> bytes:
    """Build a valid 2-level Mach-O export trie (root -> full symbol edge -> terminal node)."""
    children_blobs: list[tuple[bytes, bytes]] = []
    for sym, flags in exports:
        term_info = _uleb128(flags) + _uleb128(0x1000)
        leaf = _uleb128(len(term_info)) + term_info + b"\x00"
        children_blobs.append((sym.encode("utf-8") + b"\x00", leaf))

    offset = 32
    for _ in range(4):
        edges = bytearray()
        edge_len_est = sum(len(edge) + len(_uleb128(offset)) for edge, _ in children_blobs)
        root_size = 2 + edge_len_est
        cur = root_size
        for edge, leaf in children_blobs:
            edges.extend(edge)
            edges.extend(_uleb128(cur))
            cur += len(leaf)
        if 2 + len(edges) == root_size:
            root = bytes([0, len(children_blobs)]) + bytes(edges)
            return root + b"".join(leaf for _, leaf in children_blobs)
        offset = cur
    raise AssertionError("Trie offset convergence failed")


def _build_synthetic_macho_dylib(
    install_name: str,
    trie_file_offset: int,
    trie_size: int,
) -> bytes:
    name_bytes = install_name.encode("utf-8") + b"\x00"
    id_len = (24 + len(name_bytes) + 7) & ~7
    lc_id = struct.pack("<IIIIII", LC_ID_DYLIB, id_len, 24, 0, 0x10000, 0x10000) + name_bytes
    lc_id = lc_id.ljust(id_len, b"\x00")
    lc_bv = struct.pack("<IIIIII", LC_BUILD_VERSION, 24, 2, 0x00110000, 0x001B0200, 0)
    lc_tr = struct.pack("<IIII", LC_DYLD_EXPORTS_TRIE, 16, trie_file_offset, trie_size)
    cmds = lc_id + lc_bv + lc_tr
    hdr = struct.pack(
        "<IIIIIIII",
        MH_MAGIC_64,
        CPU_TYPE_ARM64,
        CPU_SUBTYPE_ARM64E,
        6,
        3,
        len(cmds),
        0,
        0,
    )
    return hdr + cmds


def _build_synthetic_dyld_shared_cache(cache_path: Path) -> None:
    """Create a synthetic `dyld_v1  arm64e` shared cache with libSystem.B + ARKit.framework."""
    trie1 = _build_flat_export_trie([("___System_BVersionNumber", 0), ("_puts", 0)])
    trie2 = _build_flat_export_trie(
        [
            ("_ARSessionCreate", 0),
            ("_AROptionalWeakSymbol", EXPORT_SYMBOL_FLAGS_WEAK_DEFINITION),
            ("_OBJC_CLASS_$_ARSession", 0),
            ("_OBJC_METACLASS_$_ARSession", 0),
        ]
    )

    blob = bytearray(0x1000)
    blob[0:16] = b"dyld_v1  arm64e\x00"
    map_off = 0x100
    img_off = 0x140
    struct.pack_into("<IIII", blob, 16, map_off, 1, img_off, 2)
    struct.pack_into("<QQQII", blob, map_off, 0x180000000, 0x1000, 0, 5, 5)

    p1 = b"/usr/lib/libSystem.B.dylib\x00"
    p2 = b"/System/Library/Frameworks/ARKit.framework/ARKit\x00"
    blob[0x200 : 0x200 + len(p1)] = p1
    blob[0x240 : 0x240 + len(p2)] = p2

    struct.pack_into("<QQQII", blob, img_off, 0x180000400, 0, 0, 0x200, 0)
    struct.pack_into("<QQQII", blob, img_off + 32, 0x180000800, 0, 0, 0x240, 0)

    m1 = _build_synthetic_macho_dylib("/usr/lib/libSystem.B.dylib", 0x0600, len(trie1))
    m2 = _build_synthetic_macho_dylib("/System/Library/Frameworks/ARKit.framework/ARKit", 0x0A00, len(trie2))
    blob[0x0400 : 0x0400 + len(m1)] = m1
    blob[0x0600 : 0x0600 + len(trie1)] = trie1
    blob[0x0800 : 0x0800 + len(m2)] = m2
    blob[0x0A00 : 0x0A00 + len(trie2)] = trie2
    cache_path.write_bytes(bytes(blob))


def test_dyld_shared_cache_tbd_v4_extraction_and_live_lld_link(tmp_path: Path) -> None:
    cache_file = tmp_path / "dyld_shared_cache_arm64e"
    _build_synthetic_dyld_shared_cache(cache_file)

    parser = DyldSharedCacheParser(cache_file)
    assert len(parser.images) == 2

    stage_out = tmp_path / "staged-sdk"
    res = stage_ios_sdk(
        dyld_cache_path=str(cache_file),
        frameworks="ARKit",
        stage_dir=stage_out,
    )
    sdk_dir = Path(res["ios-sdk-path"])
    arkit_tbd = sdk_dir / "System" / "Library" / "Frameworks" / "ARKit.framework" / "ARKit.tbd"
    libsys_tbd = sdk_dir / "usr" / "lib" / "libSystem.tbd"
    assert arkit_tbd.is_file()
    assert libsys_tbd.is_file()
    tbd_text = arkit_tbd.read_text(encoding="utf-8")
    assert "!tapi-tbd" in tbd_text
    assert "tbd-version:     4" in tbd_text
    assert "_ARSessionCreate" in tbd_text
    assert "weak-symbols:" in tbd_text and "_AROptionalWeakSymbol" in tbd_text
    assert "objc-classes:" in tbd_text and "ARSession" in tbd_text

    # Also test CLI extract-ipsw-tbd subcommand
    cli_sdk = tmp_path / "cli-sdk"
    assert cli_main(["extract-ipsw-tbd", "--dyld-cache", str(cache_file), "--sdk-out", str(cli_sdk), "--framework", "ARKit"]) == 0
    assert (cli_sdk / "System" / "Library" / "Frameworks" / "ARKit.framework" / "ARKit.tbd").is_file()

    # Live link an arm64 iOS Mach-O executable against our extracted .tbd v4 stubs using clang + ld64.lld!
    clang_bin = shutil.which("clang-19") or shutil.which("clang")
    lld_bin = shutil.which("ld64.lld-19") or shutil.which("ld64.lld")
    if clang_bin and lld_bin:
        c_src = tmp_path / "ar_probe.c"
        c_src.write_text(
            "extern void *ARSessionCreate(void);\n"
            "extern int puts(const char *);\n"
            "int main(void) {\n"
            "    void *s = ARSessionCreate();\n"
            "    return s ? puts(\"ok\") : 0;\n"
            "}\n",
            encoding="utf-8",
        )
        obj_out = tmp_path / "ar_probe.o"
        exe_out = tmp_path / "ar_probe_ios"
        subprocess.run(
            [clang_bin, "-target", "arm64-apple-ios17.0", "-c", str(c_src), "-o", str(obj_out)],
            check=True,
        )
        subprocess.run(
            [
                lld_bin,
                "-arch",
                "arm64",
                "-platform_version",
                "ios",
                "17.0",
                "27.2",
                "-syslibroot",
                str(sdk_dir),
                "-F",
                str(sdk_dir / "System" / "Library" / "Frameworks"),
                "-L",
                str(sdk_dir / "usr" / "lib"),
                "-lSystem",
                "-framework",
                "ARKit",
                str(obj_out),
                "-o",
                str(exe_out),
            ],
            check=True,
        )
        assert struct.unpack_from("<I", exe_out.read_bytes(), 0)[0] == MH_MAGIC_64


def test_termux_ca_sync_fuse_guard_and_signposting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_prefix = tmp_path / "data" / "data" / "com.termux" / "files" / "usr"
    cert_pem = fake_prefix / "etc" / "tls" / "cert.pem"
    cert_pem.parent.mkdir(parents=True)
    cert_pem.write_text("-----BEGIN CERTIFICATE-----\nTERMUX\n-----END CERTIFICATE-----\n", encoding="utf-8")
    monkeypatch.setenv("PREFIX", str(fake_prefix))
    assert is_termux_environment() is True

    guest_root = tmp_path / "guest_root"
    sync_host_certificates_and_network(guest_root)
    assert (guest_root / "private" / "etc" / "ssl" / "cert.pem").read_text(encoding="utf-8").find("TERMUX") != -1

    with pytest.raises(ValueError, match="Android FUSE/sdcardfs"):
        validate_rootfs_filesystem("/sdcard/Download/idroid-work")
    with pytest.raises(ValueError, match="Android FUSE/sdcardfs"):
        validate_rootfs_filesystem("/storage/emulated/0/idroid-work")

    msg = format_x86_64_signpost("x86_64", "boot-and-test")
    assert "ShintoKosei/apple-cross-action" in msg
    assert "--native" in msg
    assert "apple-cross remote-test" in msg
    assert "macos-cross remote-test" not in msg
