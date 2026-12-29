# SPDX-License-Identifier: GPL-3.0-only
"""Local ARM64 Linux & Windows-on-ARM WSL2 CLI for xcode-linux-arm-action."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Mapping, Sequence

from src.ipa_audit_and_upload import audit_ipa_bundle, upload_ipa_to_testflight
from src.preflight import enforce_apple_license, get_host_arch
from src.run_guest import run_guest_command
from src.runtime_testing import run_boot_and_test, run_test_binary, stage_runtime_rootfs
from src.stage_rootfs import GUEST_WORKSPACE_PATH, stage_environment

DEFAULT_LOCAL_WORK_DIR = Path.home() / ".cache" / "xcode-linux-arm" / "work"
_WSL_DRVFS_PATH_RE = re.compile(r"^/mnt/[a-zA-Z](?:/|$)")
_ANDROID_FUSE_PATH_RE = re.compile(r"^/(?:sdcard|storage/emulated|storage/self)(?:/|$)")


def is_termux_environment(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return bool(env.get("TERMUX_VERSION") or "com.termux" in env.get("PREFIX", ""))
_DISALLOWED_ROOTFS_FSTYPES = frozenset(
    {
        "9p",
        "drvfs",
        "fuse.drvfs",
        "cifs",
        "smb3",
        "vfat",
        "ntfs",
        "ntfs3",
        "exfat",
    }
)


def format_x86_64_signpost(arch: str, subcommand: str) -> str:
    """Return structured Companion Signposting guidance for non-ARM64 (x86_64) hosts."""
    return (
        f"[xcode-linux-arm] Host architecture '{arch}' cannot execute native ARM64 Apple "
        f"binaries via iDroid ('{subcommand}' requires aarch64 Linux, Windows on ARM WSL2, "
        "or rooted Android aarch64 Termux).\n"
        "\n"
        "Apple Toolchain Alternative Signposting (Recommended for x86_64 Linux & Windows):\n"
        "  1. Zero-Mac 5-OS cross-compilation & Swift 100% macros (Linux, WSL2, Pure Native Windows --native, Android Termux):\n"
        "     -> ShintoKosei/apple-cross-action (`apple-cross` CLI / `bin/apple-cross.ps1 --native`)\n"
        "        https://github.com/ShintoKosei/apple-cross-action\n"
        "  2. Real Apple OS runtime testing, visual regression & audio E2E from your x86_64 machine:\n"
        "     -> `apple-cross remote-test` dispatches your binary or .ipa onto free GitHub Actions\n"
        "        `ubuntu-24.04-arm` runners powered by `ShintoKosei/xcode-linux-arm-action`\n"
        "        and downloads PNG screenshots, visual diff images, .wav audio, and symbolicated logs!\n"
    )


def enforce_local_arm64_or_signpost(subcommand: str) -> bool:
    """Return True on ARM64 hosts, else print Companion Signposting and return False."""
    arch = get_host_arch()
    if arch in ("aarch64", "arm64"):
        return True
    sys.stderr.write(format_x86_64_signpost(arch, subcommand))
    return False


def _detect_mount_fstype(target_path: str, mountinfo_text: str) -> str | None:
    """Resolve the filesystem type for target_path using longest-prefix match in mountinfo."""
    norm_target = target_path.rstrip("/") or "/"
    best_len = -1
    best_fstype: str | None = None

    for line in mountinfo_text.splitlines():
        if " - " not in line:
            continue
        left, right = line.split(" - ", 1)
        left_fields = left.split(" ")
        right_fields = right.split(" ")
        if len(left_fields) < 5 or not right_fields:
            continue
        mount_point = left_fields[4].replace("\\040", " ").rstrip("/") or "/"
        fstype = right_fields[0].strip().lower()
        if norm_target == mount_point or (
            mount_point == "/" or norm_target.startswith(mount_point + "/")
        ):
            if len(mount_point) > best_len:
                best_len = len(mount_point)
                best_fstype = fstype
    return best_fstype


def validate_rootfs_filesystem(
    work_or_rootfs_dir: str | Path,
    *,
    mountinfo_text: str | None = None,
) -> Path:
    """Enforce native ext4 (non-DrvFS/9p) storage for iDroid rootfs/work directories.

    Note: /mnt/* Windows paths remain fully supported for input projects, binaries, .ipa
    files, and output artifact directories; ONLY the iDroid rootfs/work-dir requires ext4.
    """
    raw_str = str(work_or_rootfs_dir).replace("\\", "/")
    if _ANDROID_FUSE_PATH_RE.match(raw_str):
        raise ValueError(
            f"Refusing Android FUSE/sdcardfs path '{work_or_rootfs_dir}' for iDroid rootfs/work-dir. "
            "Use a native Android ext4/f2fs path such as '/data/local/tmp/xcode-linux-arm' or "
            "'~/.cache/xcode-linux-arm/work'."
        )
    if _WSL_DRVFS_PATH_RE.match(raw_str):
        raise ValueError(
            f"Refusing DrvFS/Windows mount path '{work_or_rootfs_dir}' for iDroid rootfs/work-dir. "
            "Apple guest rootfs requires native Linux ext4 symlinks/xattrs/flock semantics. "
            "Use a native WSL2 ext4 path such as '~/.cache/xcode-linux-arm/work' "
            "(input projects and output .ipa/screenshots/.wav may stay on /mnt/*)."
        )

    info_text = mountinfo_text
    if info_text is None and os.name == "posix":
        mi_path = Path("/proc/self/mountinfo")
        if mi_path.is_file():
            info_text = mi_path.read_text(encoding="utf-8", errors="ignore")

    if info_text is not None:
        check_path = raw_str if raw_str.startswith("/") else str(Path(work_or_rootfs_dir).resolve())
        fstype = _detect_mount_fstype(check_path, info_text)
        if fstype in _DISALLOWED_ROOTFS_FSTYPES:
            raise ValueError(
                f"Refusing unsupported rootfs filesystem '{fstype}' for '{work_or_rootfs_dir}'. "
                "Place --work-dir on native Linux ext4 (for example '~/.cache/xcode-linux-arm/work')."
            )

    return Path(work_or_rootfs_dir).expanduser().resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xcode-linux-arm",
        description=(
            "Local ARM64 Linux & Windows-on-ARM WSL2 CLI for headless iDroid Apple OS "
            "staging, runtime testing, pre-submission .ipa auditing, and TestFlight upload."
        ),
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # 1. stage
    p_stage = sub.add_parser("stage", help="Stage headless iDroid runtime (and optional Xcode) on ext4.")
    p_stage.add_argument("--accept-apple-license", action="store_true", help="Accept Apple OS/Xcode SLA.")
    p_stage.add_argument("--work-dir", default=str(DEFAULT_LOCAL_WORK_DIR), help="Native ext4 work directory.")
    p_stage.add_argument("--system", default="macos", choices=("ios", "ipados", "watchos", "tvos", "macos"))
    p_stage.add_argument("--device-model", default="")
    p_stage.add_argument("--ipsw-url", default="")
    p_stage.add_argument("--toolchain-mode", default="", choices=("", "url", "xcfetch", "cache"))
    p_stage.add_argument("--xcode-archive-url", default="")
    p_stage.add_argument("--xcode-archive-path", default="")
    p_stage.add_argument("--xcode-archive-sha256", default="")
    p_stage.add_argument("--xcode-archive-headers", default="")
    p_stage.add_argument("--xcfetch-cookies-b64", default="")
    p_stage.add_argument("--xcode-version", default="")
    p_stage.add_argument("--project-dir", default=".", help="Host project dir (may reside on /mnt/*).")
    p_stage.add_argument("--ikernel-cache-dir", default="")
    p_stage.add_argument("--rootfs-cache-read-url", default="")
    p_stage.add_argument("--rootfs-cache-write-url", default="")
    p_stage.add_argument("--rootfs-cache-headers", default="")

    # 2. run
    p_run = sub.add_parser("run", help="Execute a shell command inside a staged iDroid guest.")
    p_run.add_argument("--work-dir", default=str(DEFAULT_LOCAL_WORK_DIR), help="Native ext4 work directory.")
    p_run.add_argument("--timeout-minutes", type=float, default=60.0)
    p_run.add_argument("--guest-workspace", default=GUEST_WORKSPACE_PATH)
    p_run.add_argument("command", nargs=argparse.REMAINDER, help="Guest shell command to execute.")

    # 3. test-binary
    p_tb = sub.add_parser("test-binary", help="Run an ARM64 macOS/iOS test binary with zero Xcode secrets.")
    p_tb.add_argument("--accept-apple-license", action="store_true")
    p_tb.add_argument("--binary-path", required=True, help="ARM64 binary path (may reside on /mnt/*).")
    p_tb.add_argument("--binary-args", default="")
    p_tb.add_argument("--env-vars", default="")
    p_tb.add_argument("--dsym-path", default="")
    p_tb.add_argument("--system", default="macos", choices=("macos", "ios"))
    p_tb.add_argument("--ipsw-url", default="")
    p_tb.add_argument("--ikernel-cache-dir", default="")
    p_tb.add_argument("--rootfs-cache-read-url", default="")
    p_tb.add_argument("--rootfs-cache-write-url", default="")
    p_tb.add_argument("--rootfs-cache-headers", default="")
    p_tb.add_argument("--nano-rootfs", action="store_true", help="Prune non-CLI media/assets for minimal CLI test rootfs.")
    p_tb.add_argument("--timeout-minutes", type=float, default=15.0)
    p_tb.add_argument("--work-dir", default=str(DEFAULT_LOCAL_WORK_DIR))

    # 4. boot-and-test
    p_bt = sub.add_parser("boot-and-test", help="Boot headless Apple OS, run UI script, verify audio & crashes.")
    p_bt.add_argument("--accept-apple-license", action="store_true")
    p_bt.add_argument("--system", default="ios", choices=("ios", "ipados", "watchos", "tvos", "macos"))
    p_bt.add_argument("--device-model", default="")
    p_bt.add_argument("--dynamic-island", default="auto", choices=("auto", "always", "never"))
    p_bt.add_argument("--ipsw-url", default="")
    p_bt.add_argument("--app-path", default="", help="Path to .ipa or .app (may reside on /mnt/*).")
    p_bt.add_argument("--bundle-id", default="")
    p_bt.add_argument("--app-groups", default="")
    p_bt.add_argument("--no-gpu-record", action="store_true", help="Disable --gpu-record virtual Metal stub.")
    p_bt.add_argument("--no-inject-ui-probe", action="store_true", help="Disable in-process UI tree probe dylib injection.")
    p_bt.add_argument("--gps-lat", default="")
    p_bt.add_argument("--gps-lon", default="")
    p_bt.add_argument("--clipboard-text", default="")
    p_bt.add_argument("--ui-script", default="", help="Inline multiline UI script.")
    p_bt.add_argument("--ui-script-file", default="", help="Path to file containing declarative UI script.")
    p_bt.add_argument("--verify-non-blank-screen", action="store_true", help="Fail if screenshot is a blank black/white/solid screen.")
    p_bt.add_argument("--blank-screen-max-dominant", type=float, default=0.985)
    p_bt.add_argument("--verify-non-silent-audio", action="store_true")
    p_bt.add_argument("--audio-rms-threshold", type=float, default=0.002)
    p_bt.add_argument("--dsym-path", default="")
    p_bt.add_argument("--output-dir", default="idroid-test-artifacts", help="Output dir (may reside on /mnt/*).")
    p_bt.add_argument("--ikernel-cache-dir", default="")
    p_bt.add_argument("--rootfs-cache-read-url", default="")
    p_bt.add_argument("--rootfs-cache-write-url", default="")
    p_bt.add_argument("--rootfs-cache-headers", default="")
    p_bt.add_argument("--timeout-minutes", type=float, default=30.0)
    p_bt.add_argument("--work-dir", default=str(DEFAULT_LOCAL_WORK_DIR))

    # 5. audit-ipa
    p_audit = sub.add_parser("audit-ipa", help="Pre-submission App Store audit of a packaged .ipa/.tipa.")
    p_audit.add_argument("ipa_path", help="Path to .ipa or .tipa archive (may reside on /mnt/*).")
    p_audit.add_argument("--mobileprovision", default="", help="Optional external .mobileprovision file.")
    p_audit.add_argument("--allow-missing-privacy-manifest", action="store_true")
    p_audit.add_argument("--json", action="store_true", dest="as_json", help="Print structured JSON output.")

    # 6. upload-testflight
    p_tf = sub.add_parser("upload-testflight", help="Upload a signed .ipa directly to TestFlight via ASC API v1.")
    p_tf.add_argument("ipa_path", help="Path to signed .ipa archive (may reside on /mnt/*).")
    p_tf.add_argument("--key-id", required=True, help="App Store Connect API Key ID.")
    p_tf.add_argument("--issuer-id", required=True, help="App Store Connect Issuer ID.")
    p_tf.add_argument("--private-key", required=True, help="Raw PEM, base64 .p8, or path to AuthKey_*.p8.")
    p_tf.add_argument("--app-id", default="", help="Optional App Store Connect numeric App ID.")
    p_tf.add_argument("--platform", default="IOS", help="Target Apple platform (IOS, MAC_OS, TV_OS, VISION_OS).")
    p_tf.add_argument("--work-dir", default="", help="Optional temporary scratch directory.")

    # 7. visual-diff (works on all host architectures)
    p_vd = sub.add_parser("visual-diff", help="Run zero-dep PNG blank-screen & baseline visual regression diff.")
    p_vd.add_argument("actual_png", help="Captured PNG screenshot path.")
    p_vd.add_argument("--baseline", default="", help="Optional baseline PNG for pixel regression diff.")
    p_vd.add_argument("--diff-out", default="", help="Optional output path for red-diff highlight PNG.")
    p_vd.add_argument("--max-diff-ratio", type=float, default=0.02)
    p_vd.add_argument("--max-dominant-ratio", type=float, default=0.985)

    # 8. extract-ipsw-tbd (works on all host architectures)
    p_et = sub.add_parser("extract-ipsw-tbd", help="Synthesize zero-secret iPhoneOS.sdk .tbd v4 stubs from dyld_shared_cache.")
    p_et.add_argument("--dyld-cache", required=True, help="Path to primary dyld_shared_cache file.")
    p_et.add_argument("--sdk-out", required=True, help="Output iPhoneOS.sdk directory.")
    p_et.add_argument("--framework", action="append", default=[], help="Optional framework filter (repeatable).")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.subcommand

    # Pure-Python host utilities work on every architecture (Linux/WSL/Windows/macOS).
    if cmd == "audit-ipa":
        result = audit_ipa_bundle(
            args.ipa_path,
            mobileprovision_path=args.mobileprovision or None,
            require_privacy_manifest=not args.allow_missing_privacy_manifest,
        )
        if args.as_json:
            print(json.dumps(result, indent=2))
        return 0 if result["passed"] else 1

    if cmd == "upload-testflight":
        res = upload_ipa_to_testflight(
            args.ipa_path,
            key_id=args.key_id,
            issuer_id=args.issuer_id,
            private_key_input=args.private_key,
            work_dir=args.work_dir or None,
            app_id=args.app_id,
            platform_name=args.platform,
        )
        print(json.dumps(res, indent=2))
        return 0

    if cmd == "visual-diff":
        from src.visual_regression import compare_png_visual_diff, verify_non_blank_png

        nb = verify_non_blank_png(args.actual_png, max_dominant_ratio=args.max_dominant_ratio)
        payload: dict[str, object] = {"non_blank": nb}
        ok = bool(nb["passed"])
        if args.baseline:
            diff_res = compare_png_visual_diff(
                args.actual_png,
                args.baseline,
                max_diff_ratio=args.max_diff_ratio,
                diff_out_path=args.diff_out or None,
            )
            payload["diff"] = diff_res
            ok = ok and bool(diff_res["passed"])
        print(json.dumps(payload, indent=2))
        return 0 if ok else 1

    if cmd == "extract-ipsw-tbd":
        from src.ipsw_tbd_extractor import stage_sdk_tbds_from_dyld_cache

        out = stage_sdk_tbds_from_dyld_cache(args.dyld_cache, args.sdk_out, frameworks=args.framework)
        print(json.dumps(out, indent=2))
        return 0

    # Native iDroid commands require ARM64 Linux (or Windows on ARM64 WSL2 / Rooted Android Termux).
    if not enforce_local_arm64_or_signpost(cmd):
        return 1

    try:
        validated_work_dir = validate_rootfs_filesystem(args.work_dir)
    except ValueError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1

    if cmd == "stage":
        enforce_apple_license(args.accept_apple_license)
        if args.toolchain_mode:
            staged = stage_environment(
                work_dir=validated_work_dir,
                toolchain_mode=args.toolchain_mode,
                xcode_archive_url=args.xcode_archive_url,
                xcode_archive_path=args.xcode_archive_path,
                xcode_archive_sha256=args.xcode_archive_sha256,
                xcode_archive_headers=args.xcode_archive_headers,
                xcfetch_cookies_b64=args.xcfetch_cookies_b64,
                xcode_version=args.xcode_version,
                ipsw_url=args.ipsw_url,
                host_workspace=Path(args.project_dir).resolve(),
            )
            print(f"[stage] Ready: root={staged.root_dir} ikernel={staged.ikernel_path}")
        else:
            env = stage_runtime_rootfs(
                work_dir=validated_work_dir,
                system=args.system,
                device_model=args.device_model,
                ipsw_url=args.ipsw_url,
                ikernel_cache_dir=args.ikernel_cache_dir,
                rootfs_cache_read_url=args.rootfs_cache_read_url,
                rootfs_cache_write_url=args.rootfs_cache_write_url,
                rootfs_cache_headers=args.rootfs_cache_headers,
            )
            print(f"[stage] Ready ({env.system}/{env.device_model}): root={env.root_dir} ikernel={env.ikernel_path}")
        return 0

    if cmd == "run":
        raw_cmd = list(args.command)
        if raw_cmd and raw_cmd[0] == "--":
            raw_cmd = raw_cmd[1:]
        if not raw_cmd:
            sys.stderr.write("ERROR: 'run' requires a guest command (for example: run -- xcodebuild -version)\n")
            return 2
        ikernel_path = validated_work_dir / "bin" / "ikernel"
        root_dir = validated_work_dir / "root"
        if not ikernel_path.is_file() or not root_dir.is_dir():
            sys.stderr.write(
                f"ERROR: Staged environment not found in '{validated_work_dir}'. Run 'xcode-linux-arm stage' first.\n"
            )
            return 1
        return run_guest_command(
            ikernel_path=ikernel_path,
            root_dir=root_dir,
            work_dir=validated_work_dir,
            command=" ".join(raw_cmd),
            timeout_minutes=args.timeout_minutes,
            guest_workspace=args.guest_workspace,
        )

    if cmd == "test-binary":
        enforce_apple_license(args.accept_apple_license)
        res = run_test_binary(
            binary_path=args.binary_path,
            binary_args=args.binary_args,
            env_vars=args.env_vars,
            dsym_path=args.dsym_path,
            system=args.system,
            ipsw_url=args.ipsw_url,
            ikernel_cache_dir=args.ikernel_cache_dir,
            rootfs_cache_read_url=args.rootfs_cache_read_url,
            rootfs_cache_write_url=args.rootfs_cache_write_url,
            rootfs_cache_headers=args.rootfs_cache_headers,
            nano_rootfs=bool(args.nano_rootfs),
            timeout_minutes=args.timeout_minutes,
            work_dir=validated_work_dir,
        )
        return int(res["exit_code"])

    if cmd == "boot-and-test":
        enforce_apple_license(args.accept_apple_license)
        ui_script_text = args.ui_script
        if args.ui_script_file:
            ui_script_text = Path(args.ui_script_file).read_text(encoding="utf-8")
        res = run_boot_and_test(
            system=args.system,
            device_model=args.device_model,
            dynamic_island=args.dynamic_island,
            ipsw_url=args.ipsw_url,
            app_path=args.app_path,
            bundle_id=args.bundle_id,
            app_groups=args.app_groups,
            gpu_record=not args.no_gpu_record,
            inject_ui_probe=not args.no_inject_ui_probe,
            gps_lat=args.gps_lat,
            gps_lon=args.gps_lon,
            clipboard_text=args.clipboard_text,
            ui_script=ui_script_text,
            verify_non_blank_screen=bool(args.verify_non_blank_screen),
            blank_screen_max_dominant=args.blank_screen_max_dominant,
            verify_non_silent_audio=args.verify_non_silent_audio,
            audio_rms_threshold=args.audio_rms_threshold,
            dsym_path=args.dsym_path,
            output_dir=args.output_dir,
            ikernel_cache_dir=args.ikernel_cache_dir,
            rootfs_cache_read_url=args.rootfs_cache_read_url,
            rootfs_cache_write_url=args.rootfs_cache_write_url,
            rootfs_cache_headers=args.rootfs_cache_headers,
            timeout_minutes=args.timeout_minutes,
            work_dir=validated_work_dir,
        )
        return int(res["exit_code"])

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
