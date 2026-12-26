# xcode-linux-arm-action

[![CI](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml/badge.svg)](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ShintoKosei/xcode-linux-arm-action?include_prereleases&sort=semver)](https://github.com/ShintoKosei/xcode-linux-arm-action/releases)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-ubuntu--24.04--arm%20%7C%20ARM64%20Linux%20%2F%20WSL2-purple.svg)](#architecture--ubuntu-2404-arm-requirement)

English | [简体中文](README.zh-CN.md)

Run headless `xcodebuild` on GitHub-hosted **`ubuntu-24.04-arm` (`aarch64`)** runners using [`tiann/iDroid`](https://github.com/tiann/iDroid), and sign & package `.ipa` / `.tipa` / `.deb` artifacts natively on Linux with [`rcodesign`](https://github.com/indygreg/apple-platform-rs) or `ldid` — with **zero macOS runners** and **zero redistributed Apple binaries**.

> **Companion Repository — [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action) (`Apache-2.0`):** Need to cross-compile native macOS `.app`/`.dmg` bundles on `x86_64` `ubuntu-24.04` / WSL2, or pre-link KMP / Compose Multiplatform `iosArm64` `.framework`s at full native JVM speed before handing off to `xcode-linux-arm-action`? Pair this repo with [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action) (see [`examples/kmp-compose-ios-relay.yml`](./examples/kmp-compose-ios-relay.yml)).

---

## Architecture & `ubuntu-24.04-arm` Requirement

`xcode-linux-arm-action` runs Apple's ARM64 Mach-O Xcode toolchain directly on Linux ARM64 via `tiann/iDroid`'s `ikernel` compatibility layer (no QEMU CPU emulation):

```text
GitHub Actions Runner (ubuntu-24.04-arm, aarch64)
 ├── 1. Preflight & Disk Reclamation
 │    ├── Enforce accept-apple-license == "true" (fail-closed)
 │    ├── Enforce aarch64 host (x86_64 is rejected immediately)
 │    └── Reclaim runner disk space (dotnet, android, ghc, CodeQL)
 ├── 2. iDroid ARM64 Runtime & Selective IPSW Staging
 │    ├── Build ikernel + fwprep from pinned tiann/iDroid commit (plus optional guest idroid-dns)
 │    ├── Fetch required macOS rootfs entries via HTTP Range ZIP64
 │    ├── Sync host CA certificates & HTTP(S)_PROXY variables
 │    └── Bind-mount $GITHUB_WORKSPACE -> /work/workspace
 ├── 3. Private Xcode Provisioning (Caller-Supplied Only)
 │    ├── toolchain-mode: "url"     -> Stream caller's private .tar.zst (R2/S3)
 │    └── toolchain-mode: "xcfetch" -> Authenticated download via caller's cookies
 ├── 4. Optional Linux Host Dependency Pre-Staging
 │    └── prepare-swiftpm: "true"   -> Resolve SwiftPM into /work/SourcePackages
 ├── 5. Headless Guest Execution (setsid ikernel)
 │    └── Run xcodebuild with ext4/headless flags & CODE_SIGNING_ALLOWED=NO
 ├── 6. Linux Native Signing, Packaging & Verification
 │    ├── Bundle Payload/<App>.app -> .ipa (or .tipa / .deb)
 │    ├── Embed .mobileprovision & sign bottom-up via rcodesign (or ldid)
 │    └── Verify Mach-O MH_MAGIC_64 & LC_CODE_SIGNATURE (0x1d)
 └── 7. Guaranteed Post Cleanup (dist/post.mjs)
      └── SIGKILL ikernel/launchd process groups & wipe all secrets/work dirs
```

> **Why `ubuntu-24.04-arm` (`aarch64`) is mandatory:** `ikernel` executes ARM64 Darwin binaries natively on Linux ARM64 hardware. Running on `ubuntu-24.04` (`x86_64`) will fail fast during preflight with an explicit diagnostic.

---

## Quick Start

### Option 1: Direct Action Usage

```yaml
jobs:
  build-ios:
    runs-on: ubuntu-24.04-arm
    steps:
      - uses: actions/checkout@v7

      - name: Build & sign iOS IPA on Linux ARM64
        id: ios
        uses: ShintoKosei/xcode-linux-arm-action@v1
        with:
          accept-apple-license: "true"
          toolchain-mode: "url"
          xcode-archive-url: ${{ secrets.XCODE_ARCHIVE_URL }}
          xcode-archive-sha256: ${{ secrets.XCODE_ARCHIVE_SHA256 }}
          xcode-archive-headers: ${{ secrets.XCODE_ARCHIVE_HEADERS }}
          prepare-swiftpm: "true"
          command: |
            xcodebuild \
              -project /work/workspace/MyApp.xcodeproj \
              -scheme MyApp \
              -configuration Release \
              -sdk iphoneos \
              -destination "generic/platform=iOS" \
              -derivedDataPath /work/workspace/.build/DerivedData \
              -clonedSourcePackagesDirPath /work/SourcePackages \
              -disableAutomaticPackageResolution \
              -skipPackageUpdates \
              -skipMacroValidation \
              -skipPackagePluginValidation \
              CODE_SIGNING_ALLOWED=NO \
              CODE_SIGNING_REQUIRED=NO \
              CODE_SIGN_IDENTITY="" \
              build
          app-path: ".build/DerivedData/Build/Products/Release-iphoneos/MyApp.app"
          ipa-output-path: "dist/MyApp.ipa"
          package-format: "ipa"
          signer: "rcodesign"
          p12-base64: ${{ secrets.IOS_P12_BASE64 }}
          p12-password: ${{ secrets.IOS_P12_PASSWORD }}
          mobileprovision-base64: ${{ secrets.IOS_MOBILEPROVISION_BASE64 }}

      - uses: actions/upload-artifact@v7
        with:
          name: ios-ipa
          path: ${{ steps.ios.outputs.ipa-path }}
```

### Option 2: Turnkey Reusable Workflow

```yaml
jobs:
  ios-ipa:
    uses: ShintoKosei/xcode-linux-arm-action/.github/workflows/reusable-ios-ipa.yml@v1
    with:
      accept-apple-license: true
      toolchain-mode: "url"
      project: "MyApp.xcodeproj"
      scheme: "MyApp"
      configuration: "Release"
      prepare-swiftpm: true
      ipa-output-path: "dist/MyApp.ipa"
      signer: "rcodesign"
    secrets:
      XCODE_ARCHIVE_URL: ${{ secrets.XCODE_ARCHIVE_URL }}
      XCODE_ARCHIVE_SHA256: ${{ secrets.XCODE_ARCHIVE_SHA256 }}
      XCODE_ARCHIVE_HEADERS: ${{ secrets.XCODE_ARCHIVE_HEADERS }}
      P12_BASE64: ${{ secrets.IOS_P12_BASE64 }}
      P12_PASSWORD: ${{ secrets.IOS_P12_PASSWORD }}
      MOBILEPROVISION_BASE64: ${{ secrets.IOS_MOBILEPROVISION_BASE64 }}
```

---

## Provisioning Xcode (Zero Apple Redistribution)

This repository **never** hosts, mirrors, or links to public Xcode tarballs or Apple binaries. You must supply Xcode through one of the two supported caller-owned modes:

### Mode A (Recommended): `toolchain-mode: "url"` — Private R2 / S3 Slim Archive

Preparing a slim `.tar.zst` archive once on your own machine and storing it in your own **private** Cloudflare R2, AWS S3, or MinIO bucket gives the fastest and most reliable CI startup (no `.xip` expansion on every run).

1. **Create a slim Xcode archive** using the included helper script:

   ```bash
   # From an installed Xcode.app (or an extracted Xcode .xip)
   bash tools/create-private-xcode-archive.sh \
     --input /Applications/Xcode.app \
     --output xcode-16.2-slim.tar.zst

   # Optional: include Metal.xctoolchain if your app compiles .metal shaders
   bash tools/create-private-xcode-archive.sh \
     --input /Applications/Xcode.app \
     --output xcode-16.2-slim.tar.zst \
     --include-metal
   ```

   You can also validate an extracted Xcode directory layout without packing:

   ```bash
   bash tools/create-private-xcode-archive.sh --validate-only /path/to/Xcode.app
   ```

   The script checks for `Contents/Info.plist`, `Contents/Developer/Toolchains/XcodeDefault.xctoolchain`, `iPhoneOS*.sdk`, and `MacOSX*.sdk`, strips simulator runtimes and unused platforms to dramatically cut size, compresses with `zstd`, and prints the exact SHA-256 digest.

2. **Upload to your private bucket** (Cloudflare R2 / AWS S3 / Backblaze B2):

   ```bash
   aws s3 cp xcode-16.2-slim.tar.zst s3://my-private-ci-bucket/xcode/xcode-16.2-slim.tar.zst
   ```

3. **Configure repository secrets**:
   - `XCODE_ARCHIVE_URL`: Private object URL or pre-signed endpoint.
   - `XCODE_ARCHIVE_SHA256`: SHA-256 printed by `tools/create-private-xcode-archive.sh`.
   - `XCODE_ARCHIVE_HEADERS` *(optional)*: Newline-separated HTTP headers (for example `Authorization: Bearer <token>` or Cloudflare Access service-token headers).

### Mode B: `toolchain-mode: "xcfetch"` — Authenticated Apple Developer Session

If you prefer not to host a private bucket, `toolchain-mode: "xcfetch"` fetches the official `.xip` directly from Apple Developer downloads using your own authenticated session cookies (`lbr77/xcfetch` + `saagarjha/unxip`):

1. Obtain your Apple Developer session `cookies.json` locally using `xcfetch`.
2. Base64-encode it and save it as the `XCFETCH_COOKIES_B64` repository secret:

   ```bash
   base64 -w0 cookies.json
   ```

3. Configure the action with:

   ```yaml
   with:
     accept-apple-license: "true"
     toolchain-mode: "xcfetch"
     xcfetch-cookies-b64: ${{ secrets.XCFETCH_COOKIES_B64 }}
     xcode-version: "16.2"
   ```

`cookies.json` is written only temporarily during staging, deleted immediately after extraction, and registered for guaranteed cleanup in `dist/post.mjs` even if the job fails or is cancelled.

---

## Headless `ext4` & `xcodebuild` Flags Reference

Inside `iDroid` on Linux `ext4`, there is no macOS WindowServer, no Apple Keychain daemon, and no APFS `chflags` / extended-attribute signing semantics. Always pass these flags to `xcodebuild` and delegate final signing to Linux `rcodesign`:

| Flag / Setting | Purpose |
| :--- | :--- |
| `-sdk iphoneos` | Target physical iOS ARM64 SDK instead of simulator. |
| `-destination "generic/platform=iOS"` | Headless generic device destination (avoids looking for attached USB devices or CoreSimulator). |
| `-skipMacroValidation` | Prevents interactive Swift macro trust prompts that hang headless CI builds. |
| `-skipPackagePluginValidation` | Prevents interactive SwiftPM build-tool plugin trust prompts. |
| `CODE_SIGNING_ALLOWED=NO` | Disables Xcode's internal `codesign` invocations, avoiding macOS Keychain & APFS `chflags` errors on Linux `ext4`. |
| `CODE_SIGNING_REQUIRED=NO` | Prevents `xcodebuild` from failing when no macOS provisioning identity exists in guest Keychain. |
| `CODE_SIGN_IDENTITY=""` | Clears any default Apple Development signing identity from the project settings. |
| `-clonedSourcePackagesDirPath /work/SourcePackages` | Uses SwiftPM packages pre-resolved on the Linux host when `prepare-swiftpm: "true"`. |
| `-disableAutomaticPackageResolution -skipPackageUpdates` | Keeps `xcodebuild` strictly offline for SwiftPM resolution so `ikernel` avoids heavy package-manifest execution. |

### Linux Native Code Signing (`rcodesign` / `ldid`)

Once `xcodebuild` produces `<App>.app`, `src/package_ipa.py` runs on the **Linux ARM64 host**:

- Embeds `mobileprovision-base64` / `mobileprovision-file` as `<App>.app/embedded.mobileprovision`.
- Signs nested `.dylib`, `.framework`, `.appex`, and the main app bundle **bottom-up** using SHA-256-verified `rcodesign` (`apple-codesign/0.29.0`, `aarch64-unknown-linux-musl`) — supporting both ad-hoc signing (default when no `.p12` is supplied) and Apple Developer / Distribution `.p12` + `entitlements-path`.
- Packages `Payload/<App>.app` into `.ipa`, `.tipa` (TrollStore IPA), or `.deb`.
- Runs a built-in Mach-O verifier asserting `MH_MAGIC_64` and an intact `LC_CODE_SIGNATURE` (`0x1d`) load command on the packaged executable.

---

## Neoverse-N2, `MAP_JIT` APRR & Multi-Framework Relay Workflows

GitHub's `ubuntu-24.04-arm` runners use ARM Neoverse-N2 CPUs, which **do not implement Apple Silicon's proprietary `MAP_JIT` APRR (`S3_6_C15_C1_5`) registers**. Darwin processes that execute W^X JIT toggles via APRR — notably **JVM / Gradle**, **Node/V8 JIT**, and **heavy SwiftPM manifest evaluation** — can trigger `SIGILL` inside `ikernel`.

This action solves that cleanly in two ways:

1. **SwiftUI / Native iOS (`prepare-swiftpm: "true"`):** Pre-resolves SwiftPM repositories and binary `.xcframework` dependencies natively on the Linux ARM64 host into `/work/SourcePackages`, then runs `xcodebuild` offline inside `iDroid`. See [`examples/swiftui-ios.yml`](./examples/swiftui-ios.yml).
2. **KMP / Compose Multiplatform 2-Job Relay (`macos-cross-action` + `xcode-linux-arm-action`):**
   - **Job 1 (`ubuntu-24.04`, `x86_64`):** Uses `ShintoKosei/macos-cross-action/actions/setup@v1` (`iPhoneOS.sdk`) and `ShintoKosei/macos-cross-action/actions/setup-kotlin-native@v1` (`targets: "ios_arm64"`) to compile and link `ComposeApp.framework` on native Linux JVM + LLVM `ld64.lld` at full speed.
   - **Job 2 (`ubuntu-24.04-arm`, `aarch64`):** Downloads the pre-linked `.framework`, builds `iosApp.xcodeproj` in `iDroid` with `SKIP_GRADLE_BUILD=YES` (never launching a JVM inside `ikernel`), and signs the `.ipa` on Linux with `rcodesign`.
   - Ready-to-copy workflow: [`examples/kmp-compose-ios-relay.yml`](./examples/kmp-compose-ios-relay.yml).
3. **Flutter 2-Job Relay:** Resolves Dart/Pub packages and builds release assets on native Linux in Job 1, then archives `Runner.app` in `iDroid` and signs `Runner.ipa` on Linux in Job 2. See [`examples/flutter-ios-relay.yml`](./examples/flutter-ios-relay.yml).

---

## Local Build on Windows (WSL2) & Linux

`tiann/iDroid`'s `ikernel` executes ARM64 Darwin binaries directly on the Linux kernel without CPU emulation, so local execution depends on your host CPU architecture:

### Standard x86_64 Windows (WSL2) & x86_64 Linux

`ikernel` **cannot** execute on `x86_64` hardware (preflight fails closed with a diagnostic). On standard `x86_64` Windows WSL2 or `x86_64` Linux workstations:

- Use [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action) (`bin/macos-cross`) locally in Ubuntu 24.04 WSL2 to build native macOS `.app`/`.dmg` bundles directly, or to pre-compile and link KMP / Compose Multiplatform `iosArm64` `.framework` binaries on your local machine at full JVM speed.
- Hand off the final `xcodebuild` and iOS `.ipa` packaging step to free cloud GitHub-hosted **`ubuntu-24.04-arm`** runners using [`examples/kmp-compose-ios-relay.yml`](./examples/kmp-compose-ios-relay.yml).

### Windows on ARM (ARM64 WSL2) & Local ARM64 Linux Hosts (`aarch64`)

On **Windows on ARM** (e.g. Snapdragon X Elite running ARM64 Ubuntu 24.04 WSL2 with `CONFIG_SECCOMP_FILTER` enabled in the WSL2 kernel) or **native ARM64 Linux hosts** (`aarch64`), you can run the full `xcode-linux-arm-action` pipeline (`ikernel` + `fwprep` + headless `xcodebuild` + `rcodesign`) locally:

- **Always use a native Linux `ext4` partition** (such as `~/work` and `/tmp/idroid-work`) for the `iDroid` rootfs, Xcode extraction, and build workspace — **never `/mnt/*` (DrvFS / 9p)**, because Windows NTFS/DrvFS breaks macOS case sensitivity, Apple `.framework/Versions/Current` symlinks, and bind-mount/chroot semantics.
- Verify `uname -m` returns `aarch64` and kernel seccomp filter support is active (`grep -E '^Seccomp:' /proc/self/status` or `zgrep CONFIG_SECCOMP_FILTER /proc/config.gz`), then compile `ikernel` + `fwprep` via:

  ```bash
  bash src/build_idroid.sh --work-dir "$HOME/.cache/idroid-work" --out-dir "$HOME/.cache/idroid-work/bin"
  ```

- Once the `.ipa` is signed and verified by `rcodesign` on `ext4`, you may copy only the finished `.ipa` artifact to a Windows mount path (e.g. `/mnt/c/...`).

---

## Action Reference

### Inputs

| Input | Default | Description |
| :--- | :--- | :--- |
| `accept-apple-license` | `"false"` | **Required (`"true"`).** Confirms acceptance of Apple's macOS and Xcode SLAs; fails closed otherwise. |
| `toolchain-mode` | `"url"` | Provisioning mode: `"url"` (private `.tar.zst`) or `"xcfetch"` (Apple ID cookies). |
| `xcode-archive-url` | `""` | Private URL to slim Xcode `.tar.zst` (`toolchain-mode: "url"`). |
| `xcode-archive-sha256` | `""` | Optional SHA-256 hex digest to verify the downloaded Xcode archive. |
| `xcode-archive-headers` | `""` | Optional newline-separated HTTP headers (`Header: Value`) for `xcode-archive-url`. |
| `xcfetch-cookies-b64` | `""` | Base64-encoded `xcfetch` `cookies.json` (`toolchain-mode: "xcfetch"`). |
| `xcode-version` | `""` | Optional Xcode version selector for `xcfetch` mode (e.g. `"16.2"`). |
| `ipsw-url` | `""` | Optional override URL for Apple's official macOS Restore `.ipsw`. |
| `free-disk-space` | `"true"` | Reclaim runner disk space before staging. |
| `prepare-swiftpm` | `"false"` | Pre-resolve SwiftPM packages on the Linux ARM64 host into `/work/SourcePackages`. |
| `swiftpm-project-dir` | `"."` | Directory containing `Package.swift` or `.xcodeproj` for host SwiftPM staging. |
| `command` | `""` | Shell command executed inside the headless `iDroid` guest environment. |
| `timeout-minutes` | `"60"` | Timeout in minutes for guest command execution. |
| `work-dir` | `"/tmp/idroid-work"` | Host directory used to stage `iDroid`, guest rootfs, and temporary files. |
| `app-path` | `""` | Path to compiled `.app` bundle (host path or workspace-relative) to sign & package. |
| `ipa-output-path` | `""` | Output path for packaged `.ipa`, `.tipa`, or `.deb`. |
| `package-format` | `"ipa"` | Output package format: `"ipa"`, `"tipa"`, or `"deb"`. |
| `signer` | `"rcodesign"` | Linux signing backend: `"rcodesign"`, `"ldid"`, or `"none"`. |
| `p12-base64` | `""` | Base64-encoded PKCS#12 (`.p12`) signing certificate. |
| `p12-file` | `""` | Path to a local `.p12` signing certificate file. |
| `p12-password` | `""` | Password for the `.p12` certificate. |
| `mobileprovision-base64` | `""` | Base64-encoded `.mobileprovision` provisioning profile. |
| `mobileprovision-file` | `""` | Path to a local `.mobileprovision` file. |
| `entitlements-path` | `""` | Optional path to an entitlements `.plist` for signing. |

### Outputs

| Output | Description |
| :--- | :--- |
| `root` | Path to the staged `iDroid` guest root filesystem. |
| `ikernel` | Path to the compiled ARM64 Linux `ikernel` binary. |
| `runner` | Path to the generated reusable guest command runner script. |
| `guest-workspace` | Workspace mount point inside the guest (`/work/workspace`). |
| `ipa-path` | Path to the signed, verified `.ipa`, `.tipa`, or `.deb` artifact. |

### Guaranteed Cleanup (`dist/post.mjs`)

Whether the workflow succeeds, fails, or is cancelled, `dist/post.mjs` automatically terminates lingering `ikernel`/`launchd` process groups and recursively deletes temporary work directories, staged Apple rootfs/Xcode files, `.p12` certificates, `.mobileprovision` files, password files, and `xcfetch` `cookies.json`.

---

## Legal, License & Attribution

- **License:** This project is licensed under **GNU General Public License v3.0 only (`GPL-3.0-only`)** — see [`LICENSE`](./LICENSE).
- **Upstream Attribution:** Built on top of [`tiann/iDroid`](https://github.com/tiann/iDroid) (`GPL-3.0-or-later`), with Linux code signing powered by [`indygreg/apple-platform-rs`](https://github.com/indygreg/apple-platform-rs) (`rcodesign`, `MPL-2.0`).
- **Zero Apple Redistribution / DMCA Compliance:** This repository contains **zero** Apple proprietary software, SDKs, macOS rootfs archives, or Xcode binaries. Users must independently acquire Apple software under their own Apple Developer account or private storage.
- **Apple Software License Agreements:** Running macOS system components and Xcode is subject to Apple's macOS and Xcode Software License Agreements (which include Apple-branded hardware restrictions). Setting `accept-apple-license: "true"` confirms that you have reviewed and accept responsibility for compliance with Apple's SLAs in your deployment environment.
