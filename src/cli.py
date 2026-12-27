# SPDX-License-Identifier: GPL-3.0-only
"""CLI entrypoint invoked by dist/main.mjs for xcode-linux-arm-action."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from src.package_ipa import package_and_sign_app
from src.preflight import (
    enforce_apple_license,
    enforce_arm64_host,
    get_bool_input,
    get_input,
    reclaim_disk_space,
    set_github_output,
    validate_deb_scheme,
    validate_packaging_options,
    validate_toolchain_mode,
)
from src.prepare_host_deps import (
    DEFAULT_XCODEGEN_VERSION,
    GUEST_SOURCE_PACKAGES_PATH,
    prepare_cocoapods,
    prepare_swiftpm_dependencies,
    prepare_xcodegen,
)
from src.run_guest import run_guest_command, write_runner_script
from src.stage_rootfs import GUEST_WORKSPACE_PATH, stage_environment


def resolve_app_path(raw_app_path: str, host_workspace: Path, root_dir: Path) -> Path:
    """Resolve an app-path provided either as a guest /work/workspace path or host path."""
    cleaned = raw_app_path.strip()
    if cleaned.startswith(GUEST_WORKSPACE_PATH + "/"):
        rel = cleaned[len(GUEST_WORKSPACE_PATH) + 1 :]
        return (host_workspace / rel).resolve()
    if cleaned.startswith("/") and not Path(cleaned).exists():
        guest_mapped = root_dir / cleaned.lstrip("/")
        if guest_mapped.exists():
            return guest_mapped.resolve()
    candidate = Path(cleaned)
    if candidate.is_absolute():
        return candidate
    return (host_workspace / candidate).resolve()


def main() -> int:
    # 1. Preflight fail-closed checks.
    enforce_apple_license(get_input("accept-apple-license", "false"))
    enforce_arm64_host()

    toolchain_mode = get_input("toolchain-mode", "url")
    xcode_archive_url = get_input("xcode-archive-url", "")
    xcode_archive_path = get_input("xcode-archive-path", "")
    xcode_archive_sha256 = get_input("xcode-archive-sha256", "")
    xcode_archive_headers = get_input("xcode-archive-headers", "")
    xcfetch_cookies_b64 = get_input("xcfetch-cookies-b64", "")
    xcode_version = get_input("xcode-version", "")
    ipsw_url = get_input("ipsw-url", "")
    cache_ikernel = get_bool_input("cache-ikernel", default=True)
    ikernel_cache_dir = get_input("ikernel-cache-dir", "")
    rootfs_cache_read_url = get_input("rootfs-cache-read-url", "")
    rootfs_cache_write_url = get_input("rootfs-cache-write-url", "")
    rootfs_cache_headers = get_input("rootfs-cache-headers", "")
    free_disk = get_bool_input("free-disk-space", default=True)
    prepare_swiftpm = get_bool_input("prepare-swiftpm", default=False)
    swiftpm_project_dir = get_input("swiftpm-project-dir", ".")
    run_prepare_cocoapods = get_bool_input("prepare-cocoapods", default=False)
    run_prepare_xcodegen = get_bool_input("prepare-xcodegen", default=False)
    xcodegen_version = get_input("xcodegen-version", DEFAULT_XCODEGEN_VERSION)
    command = get_input("command", "")
    timeout_minutes = float(get_input("timeout-minutes", "60"))
    work_dir = get_input("work-dir", "/tmp/idroid-work")
    app_path = get_input("app-path", "")
    ipa_output_path = get_input("ipa-output-path", "")
    package_format = get_input("package-format", "ipa")
    signer = get_input("signer", "rcodesign")
    p12_base64 = get_input("p12-base64", "")
    p12_file = get_input("p12-file", "")
    p12_password = get_input("p12-password", "")
    mobileprovision_base64 = get_input("mobileprovision-base64", "")
    mobileprovision_file = get_input("mobileprovision-file", "")
    entitlements_path = get_input("entitlements-path", "")
    deb_scheme = get_input("deb-scheme", "rootless")
    audit_ipa = get_bool_input("audit-ipa", default=True)
    dsym_path = get_input("dsym-path", "")
    upload_testflight = get_bool_input("upload-testflight", default=False)
    asc_key_id = get_input("asc-key-id", "")
    asc_issuer_id = get_input("asc-issuer-id", "")
    asc_private_key = get_input("asc-private-key", "")

    try:
        validate_toolchain_mode(
            toolchain_mode,
            xcode_archive_url=xcode_archive_url,
            xcfetch_cookies_b64=xcfetch_cookies_b64,
            xcode_archive_path=xcode_archive_path,
            require_credentials=True,
        )
        validate_packaging_options(package_format, signer)
        validate_deb_scheme(deb_scheme)
        if upload_testflight and not (asc_key_id and asc_issuer_id and asc_private_key):
            raise ValueError(
                "upload-testflight='true' requires 'asc-key-id', 'asc-issuer-id', "
                "and 'asc-private-key'."
            )
    except ValueError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1

    # 2. Reclaim runner disk space before downloading IPSW / Xcode.
    reclaimed = reclaim_disk_space(enabled=free_disk)
    if reclaimed:
        print(f"[preflight] Reclaimed runner directories: {', '.join(reclaimed)}", flush=True)

    # 3. Stage iDroid, macOS rootfs, CA/proxy/workspace mount, and Xcode.
    host_workspace = Path(os.environ.get("GITHUB_WORKSPACE") or os.getcwd()).resolve()
    staged = stage_environment(
        work_dir=work_dir,
        toolchain_mode=toolchain_mode,
        xcode_archive_url=xcode_archive_url,
        xcode_archive_sha256=xcode_archive_sha256,
        xcode_archive_headers=xcode_archive_headers,
        xcfetch_cookies_b64=xcfetch_cookies_b64,
        xcode_version=xcode_version,
        xcode_archive_path=xcode_archive_path,
        ipsw_url=ipsw_url,
        host_workspace=host_workspace,
        cache_ikernel=cache_ikernel,
        ikernel_cache_dir=ikernel_cache_dir,
        rootfs_cache_read_url=rootfs_cache_read_url,
        rootfs_cache_write_url=rootfs_cache_write_url,
        rootfs_cache_headers=rootfs_cache_headers,
    )

    # 4. Optional Linux host pre-generators (XcodeGen -> CocoaPods -> SwiftPM).
    proj_path = (host_workspace / swiftpm_project_dir).resolve()
    if run_prepare_xcodegen:
        prepare_xcodegen(proj_path, version=xcodegen_version, work_dir=staged.work_dir)
    if run_prepare_cocoapods:
        prepare_cocoapods(proj_path)

    extra_xcodebuild_flags: tuple[str, ...] = ()
    if prepare_swiftpm:
        sp_host = staged.root_dir / "work" / "SourcePackages"
        prep = prepare_swiftpm_dependencies(
            proj_path,
            sp_host,
            guest_source_packages=GUEST_SOURCE_PACKAGES_PATH,
        )
        extra_xcodebuild_flags = prep.xcodebuild_flags

    # 5. Write reusable guest runner script and export base outputs.
    runner_script = write_runner_script(
        staged.work_dir / "bin" / "idroid-run.sh",
        ikernel_path=staged.ikernel_path,
        root_dir=staged.root_dir,
        work_dir=staged.work_dir,
        guest_workspace=staged.guest_workspace,
        proxy_env=staged.proxy_env,
        extra_xcodebuild_flags=extra_xcodebuild_flags,
    )
    set_github_output("root", str(staged.root_dir))
    set_github_output("ikernel", str(staged.ikernel_path))
    set_github_output("runner", str(runner_script))
    set_github_output("guest-workspace", staged.guest_workspace)

    # 6. Execute user guest command when provided (symbolicating crashes on non-zero exit).
    if command:
        guest_log_path = staged.work_dir / "tmp" / "guest-command.log"
        exit_code = run_guest_command(
            ikernel_path=staged.ikernel_path,
            root_dir=staged.root_dir,
            work_dir=staged.work_dir,
            command=command,
            timeout_minutes=timeout_minutes,
            guest_workspace=staged.guest_workspace,
            proxy_env=staged.proxy_env,
            extra_xcodebuild_flags=extra_xcodebuild_flags,
            log_output_path=guest_log_path,
        )
        if exit_code != 0:
            if guest_log_path.is_file():
                try:
                    from src.ipa_audit_and_upload import symbolicate_crash_log

                    sym_script = staged.work_dir / "iDroid-src" / "scripts" / "sym.sh"
                    symbolicate_crash_log(
                        guest_log_path.read_text(encoding="utf-8", errors="replace"),
                        dsym_path=dsym_path or None,
                        idroid_sym_script=sym_script if sym_script.is_file() else None,
                        summary_path=os.environ.get("GITHUB_STEP_SUMMARY") or None,
                    )
                except Exception as exc:
                    sys.stderr.write(f"[cli] Crash symbolication skipped: {exc}\n")
            return exit_code

    # 7. Sign, package, audit, and optionally upload .ipa / .tipa / .deb on Linux.
    ipa_out = ""
    if app_path:
        resolved_app = resolve_app_path(app_path, host_workspace, staged.root_dir)
        packaged = package_and_sign_app(
            resolved_app,
            output_path=ipa_output_path or None,
            package_format=package_format,
            signer=signer,
            p12_base64=p12_base64,
            p12_file=p12_file,
            p12_password=p12_password,
            mobileprovision_base64=mobileprovision_base64,
            mobileprovision_file=mobileprovision_file,
            entitlements_path=entitlements_path,
            deb_scheme=deb_scheme,
            audit_ipa=audit_ipa,
            upload_testflight=upload_testflight,
            asc_key_id=asc_key_id,
            asc_issuer_id=asc_issuer_id,
            asc_private_key=asc_private_key,
            work_dir=staged.work_dir,
        )
        ipa_out = str(packaged)
        print(f"[package_ipa] Packaged and verified artifact: {ipa_out}", flush=True)

    set_github_output("ipa-path", ipa_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
