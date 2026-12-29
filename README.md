# xcode-linux-arm-action

**The ARM64 Runtime, Visual Regression & Headless Xcode Engine of the Open-Source Apple Toolchain Alternative (`ubuntu-24.04-arm`, Windows on ARM WSL2 & Rooted Android 16 Termux)**

**English** · [简体中文](README.zh-CN.md)

Run headless `xcodebuild`, execute real Apple OS unit/UI/audio E2E tests (across **iOS, iPadOS, watchOS, tvOS, and macOS**), audit &amp; symbolicate builds, and sign/package/upload `.ipa` / `.tipa` / Rootless `.deb` bundles to TestFlight directly on GitHub-hosted **`ubuntu-24.04-arm` (`aarch64`)** runners via [`tiann/iDroid`](https://github.com/tiann/iDroid) and [`rcodesign`](https://github.com/indygreg/apple-platform-rs) — with **zero macOS runners**, **zero redistributed Apple binaries**, and guaranteed `dist/post.mjs` cleanup. For fast zero-Xcode macOS `.dmg`/`.pkg` and iOS `.ipa`/`.tipa` cross-compilation across **5 non-Mac host platforms** and **14 languages** powered by pure-Rust/WASI **`apple-cross-core`**, pair with [`ShintoKosei/apple-cross-action`](https://github.com/ShintoKosei/apple-cross-action) (`@v2`, production-proven by [`ShintoKosei/Opuix`](https://github.com/ShintoKosei/Opuix), shrinking its signed macOS `.dmg` from **`67.41 MiB`** to **`10.89 MiB`** / verified **`11.06 MiB`** `.dmg` + **`12.12 MiB`** `.ipa` at zero macOS CI cost).

[![CI](https://img.shields.io/github/actions/workflow/status/ShintoKosei/xcode-linux-arm-action/ci.yml?branch=main&logo=githubactions&logoColor=white&label=CI)](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml)
[![Marketplace](https://img.shields.io/badge/Marketplace-xcode--linux--arm--action-7C3AED?logo=githubactions&logoColor=white)](https://github.com/marketplace/actions/xcode-headless-ios-builder-on-arm64-linux-idroid)
[![Release](https://img.shields.io/github/v/release/ShintoKosei/xcode-linux-arm-action?display_name=tag&include_prereleases&sort=semver&logo=github&logoColor=white&label=Release)](https://github.com/ShintoKosei/xcode-linux-arm-action/releases)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0--only-2563EB?logo=gnu&logoColor=white)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-ubuntu--24.04--arm%20%7C%20ARM64%20Linux-E95420?logo=ubuntu&logoColor=white)](#quickstart)
[![Targets](https://img.shields.io/badge/Targets-iOS%20%7C%20iPadOS%20%7C%20watchOS%20%7C%20tvOS%20%7C%20macOS-111827?logo=apple&logoColor=white)](#supported-targets)

---

## Supported Targets

![iOS](https://img.shields.io/badge/iOS-Runtime%20%26%20xcodebuild-111827?logo=apple&logoColor=white)
![iPadOS](https://img.shields.io/badge/iPadOS-Boot%20%26%20Screenshot%20E2E-111827?logo=apple&logoColor=white)
![watchOS](https://img.shields.io/badge/watchOS-Runtime%20E2E-111827?logo=apple&logoColor=white)
![tvOS](https://img.shields.io/badge/tvOS-Runtime%20E2E-111827?logo=apple&logoColor=white)
![macOS](https://img.shields.io/badge/macOS-Native%20Tests-111827?logo=apple&logoColor=white)
![ARM64 Linux](https://img.shields.io/badge/ARM64%20Linux-ubuntu--24.04--arm%20%2F%20WSL2-E95420?logo=ubuntu&logoColor=white)

### Companion Repository Split

| Workload | Recommended Repository | Runner / Host | License | Xcode Secret? |
| --- | --- | --- | --- | --- |
| Zero-Xcode 5-OS cross-compilation (`macOS`, `iOS`, `watchOS`, `tvOS`, `visionOS`) across **14 languages**, pure-Rust/WASI **`apple-cross-core`** (`codesign`/`asc-jwt`/`UDZO`), Swift macros + **SwiftData `@Model`/`@Query`** + Swift 6 **`Testing`**, Storyboard/XIB/CoreData/Metal/CoreML/`Assets.car`/`.appex`, `.dmg`/`.pkg`/`.ipa`/`.tipa` &amp; zero-keychain ASC provisioning | [**`ShintoKosei/apple-cross-action`**](https://github.com/ShintoKosei/apple-cross-action) (`@v2`) | **5 Non-Mac Host Platforms**: Linux, Windows (Native NTFS &amp; WSL2), Android Termux, **HarmonyOS 7** &amp; **`📱 iOS/iPadOS a-Shell`** | `Apache-2.0` | **No** |
| Headless `xcodebuild` (SwiftUI/UIKit/CocoaPods/XcodeGen/Flutter/Unity/RN/Tauri/NSH) -> `.ipa` &amp; TestFlight | [**`ShintoKosei/xcode-linux-arm-action`**](https://github.com/ShintoKosei/xcode-linux-arm-action) (root `@v1`) | `ubuntu-24.04-arm` (`aarch64`) &amp; ARM64 Linux/WSL2 | `GPL-3.0-only` | **Yes** (`url` recommended, `xcfetch`, or fallback `cache`) |
| Real Apple OS unit tests (`nano-rootfs`), **visual non-blank &amp; red-diff regression** (`assert-non-blank`, `assert-shot`), **zero-code-change `.ipa`/`.tipa` in-process UI tree probing** (`idroid-uitree-probe.dylib` via `LC_LOAD_WEAK_DYLIB` powering `wait-text`, `tap-text`, `assert-text`, `dump-ui`), `type`/`open-url`, &amp; zero-secret `dyld_shared_cache` `.tbd` v4 extraction | [**`ShintoKosei/xcode-linux-arm-action`**](https://github.com/ShintoKosei/xcode-linux-arm-action) (sub-actions `@v1`) | `ubuntu-24.04-arm`, ARM64 WSL2 &amp; **Rooted Android 16 Termux** | `GPL-3.0-only` | **No** (Apple CDN IPSW) |

---

## Quickstart

```yaml
jobs:
  build-ios:
    runs-on: ubuntu-24.04-arm
    steps:
      - uses: actions/checkout@v7
      - id: ios
        uses: ShintoKosei/xcode-linux-arm-action@v1
        with:
          accept-apple-license: "true"
          toolchain-mode: "url"   # recommended (0 macOS runners); see Provisioning below
          xcode-archive-url: ${{ secrets.XCODE_ARCHIVE_URL }}
          xcode-archive-sha256: ${{ secrets.XCODE_ARCHIVE_SHA256 }}
          command: |
            xcodebuild -project /work/workspace/MyApp.xcodeproj -scheme MyApp -sdk iphoneos \
              -destination "generic/platform=iOS" -skipMacroValidation -skipPackagePluginValidation \
              -derivedDataPath /work/workspace/.build/DerivedData CODE_SIGNING_ALLOWED=NO build
          app-path: .build/DerivedData/Build/Products/Release-iphoneos/MyApp.app
          ipa-output-path: dist/MyApp.ipa
      - uses: actions/upload-artifact@v7
        with: { name: ios-ipa, path: "${{ steps.ios.outputs.ipa-path }}" }
```

---

## Architecture, Templates & Reference

<details><summary><b>Architecture, ubuntu-24.04-arm Requirement, Caching &amp; MAP_JIT Mitigation</b></summary>

`ikernel` executes ARM64 Darwin Mach-O binaries natively on Linux ARM64 without QEMU (`ubuntu-24.04` `x86_64` fails closed during preflight and signposts to `ShintoKosei/apple-cross-action`).

| Stage | Behavior |
| --- | --- |
| **1. Preflight &amp; Disk** | Enforces `accept-apple-license == "true"` and `aarch64`, reclaims runner disk (`dotnet`, `android`, `ghc`, CodeQL). |
| **2. Runtime &amp; Rootfs Caching** | Reuses cached pure GPL-3.0 `ikernel` + `fwprep` in 0s (`cache-ikernel` + `ikernel-cache-dir`, never wiped by `post.mjs`). Streams optional caller-owned private `zstd -T0` rootfs snapshot (`rootfs-cache-read-url` / `rootfs-cache-write-url` / `rootfs-cache-headers`) or fetches Apple Restore IPSW entries via stdlib HTTP Range ZIP64. |
| **3. Private Xcode (Root Only)** | Streams caller's `.tar.zst` (`url`, recommended), uses `xcfetch` cookies, or restores fallback `actions/cache` (`cache`); compiles guest `idroid-dns` -> `fwprep job` -> prunes `launchd.plist` headless. Skipped by `test-binary` &amp; `boot-and-test`. |
| **4. Linux Host Pre-Generators** | `prepare-swiftpm`, `prepare-cocoapods`, and `prepare-xcodegen` (`2.49.1`) run natively on Linux ARM64 to avoid Neoverse-N2 `MAP_JIT` APRR (`S3_6_C15_C1_5`) `SIGILL` inside `ikernel`. |
| **5. Guest Run &amp; Linux Signing** | Runs `setsid ikernel` with `ext4` flags (`CODE_SIGNING_ALLOWED=NO`), signs bottom-up via SHA-256-verified `rcodesign 0.29.0` (or `ldid`), verifies `MH_MAGIC_64` + `LC_CODE_SIGNATURE`, audits `.ipa`, symbolicates crashes via `llvm-symbolizer` (`21 -> 18`), and optionally uploads to TestFlight. |
| **6. Guaranteed Cleanup** | `dist/post.mjs` SIGKILLs lingering `ikernel`/`launchd` PGIDs, unmounts bind mounts, and wipes rootfs, Xcode, `.p12`, `.p8`, `.mobileprovision`, and `cookies.json`. |

</details>

<details><summary><b>9-Workflow Zero-Mac Relay Gallery (8 Frameworks) &amp; Turnkey Reusable Workflow</b></summary>

All templates use Node 24 Actions (`@v6`/`@v7`/`@v8`), **Gradle `9.9.4`**, **Kotlin `2.5.0`**, **CMP `1.13.0`**, **AGP `9.5.3`**, **JDK `21`/`25`**, **Rust `edition = "2024"`** (`dtolnay/rust-toolchain@stable`), and **XcodeGen `2.49.1`**.

| Framework | Full Example Workflow | Strategy |
| --- | --- | --- |
| **Zero-Secret Full-Stack SwiftUI + Visual E2E** | [`examples/zero-secret-fullstack-swiftui-e2e.yml`](examples/zero-secret-fullstack-swiftui-e2e.yml) | Job 1 `apple-cross-action@v2` Swift 100% `.ipa` -> Job 2 `boot-and-test@v1` iOS 27.2.1 `verify-non-blank-screen` |
| **SwiftUI / Native iOS (`xcodebuild`)** | [`examples/swiftui-ios.yml`](examples/swiftui-ios.yml) | Single-job `ubuntu-24.04-arm` + `prepare-swiftpm: "true"` + `audit-ipa` |
| **KMP / Compose Multiplatform** | [`examples/kmp-compose-ios-relay.yml`](examples/kmp-compose-ios-relay.yml) | Job 1 `ubuntu-24.04` (`stage-ios-sdk@v1` + `apple-cross-action@v2` + Gradle `9.9.4` / Kotlin `2.5.0` / CMP `1.13.0`) -> Job 2 `iDroid` `.ipa` |
| **Flutter iOS** | [`examples/flutter-ios-relay.yml`](examples/flutter-ios-relay.yml) | Job 1 Linux `flutter build bundle` -> Job 2 `iDroid` `Runner.app` -> `rcodesign` `.ipa` |
| **Flutter macOS Desktop** | [`examples/flutter-macos-desktop.yml`](examples/flutter-macos-desktop.yml) | Job 1 `iDroid` `macos/Runner.app` -> Job 2 `apple-cross-action/actions/setup@v2` (`skip-sdk: "true"`) + `apple-cross-action/actions/package@v2` `.dmg` |
| **Unity iOS** | [`examples/unity-ios-relay.yml`](examples/unity-ios-relay.yml) | Job 1 Linux `game-ci/unity-builder@v4` -> Job 2 `iDroid` `Unity-iPhone` -> `.ipa` |
| **React Native iOS** | [`examples/react-native-ios-relay.yml`](examples/react-native-ios-relay.yml) | Job 1 Linux Node 24 Metro bundle -> Job 2 `prepare-cocoapods: "true"` + `iDroid` -> `.ipa` |
| **Tauri v2 iOS** | [`examples/tauri-v2-ios-relay.yml`](examples/tauri-v2-ios-relay.yml) | Job 1 Linux Rust `edition = "2024"` `aarch64-apple-ios` -> Job 2 `prepare-xcodegen: "true"` (`2.49.1`) -> `.ipa` |
| **Native Shell (`nsh.dev`) iOS + E2E** | [`examples/nsh-ios-relay.yml`](examples/nsh-ios-relay.yml) | Job 1 Linux `apple-cross-action@v2` (`install-nsh: "true"`) -> Job 2 `iDroid` `.ipa` + `boot-and-test@v1` PNG &amp; `.wav` E2E |

```yaml
# Turnkey reusable workflow (.github/workflows/reusable-ios-ipa.yml@v1):
jobs:
  ios-ipa:
    uses: ShintoKosei/xcode-linux-arm-action/.github/workflows/reusable-ios-ipa.yml@v1
    with:
      accept-apple-license: true
      toolchain-mode: "url"
      project: "MyApp.xcodeproj"
      scheme: "MyApp"
      prepare-swiftpm: true
      ipa-output-path: "dist/MyApp.ipa"
    secrets:
      XCODE_ARCHIVE_URL: ${{ secrets.XCODE_ARCHIVE_URL }}
      XCODE_ARCHIVE_SHA256: ${{ secrets.XCODE_ARCHIVE_SHA256 }}
      P12_BASE64: ${{ secrets.IOS_P12_BASE64 }}
      P12_PASSWORD: ${{ secrets.IOS_P12_PASSWORD }}
      MOBILEPROVISION_BASE64: ${{ secrets.IOS_MOBILEPROVISION_BASE64 }}
```

</details>

<details><summary><b>Zero-Xcode-Secret Runtime Testing (actions/test-binary &amp; actions/boot-and-test — 5 Apple OSes)</b></summary>

Neither sub-action requires an Xcode archive or Apple ID cookies — both stream official Apple CDN Restore IPSW runtimes via HTTP Range. Supports **5 OSes**: `ios` (`iPhone14,7`, `dynamic-island`, `--app-group`, GPS, clipboard), `ipados` (`iPad14,1`), `watchos` (`Watch7,1`, ~5 GB, `crown DELTA`), `tvos` (`AppleTV14,1`, `key`), and `macos` (`MacBookAir10,1`). Declarative line-oriented `ui-script` DSL commands (16 total): low-level `tap X Y`, `swipe X1 Y1 X2 Y2`, `hold X Y MS`, `key NAME`, `crown DELTA`, `wait SEC`, `shot NAME.png`, `listen SEC OUT.wav`; visual &amp; semantic `assert-non-blank`, `assert-shot`, `wait-text`, `tap-text`, `assert-text`, `type`, `open-url`, `dump-ui`. Setting `gpu-record: "true"` stubs Metal on headless cloud runners for UIKit/SwiftUI/CoreAnimation layout &amp; screenshot checks (heavy hardware 3D shaders are stubbed).

```yaml
# 1. Real Apple OS unit-test runner (Rust, KMP macosArm64Test, Go, C++, Swift):
- uses: ShintoKosei/xcode-linux-arm-action/actions/test-binary@v1
  with:
    accept-apple-license: "true"
    system: "macos"
    binary-path: "target/aarch64-apple-darwin/debug/deps/my_crate-tests"
    binary-args: "--nocapture"
    dsym-path: "target/aarch64-apple-darwin/debug/deps/my_crate-tests.dSYM"
```

```yaml
# 2. Multi-OS visual UI, audio RMS & os_log E2E runner:
- uses: ShintoKosei/xcode-linux-arm-action/actions/boot-and-test@v1
  with:
    accept-apple-license: "true"
    system: "ios"
    device-model: "iPhone14,7"
    app-path: "dist/MyApp.ipa"
    bundle-id: "org.example.myapp"
    app-groups: "group.org.example.shared"
    verify-non-silent-audio: "true"
    dsym-path: "dist/MyApp.app.dSYM"
    output-dir: "idroid-test-artifacts"
    ui-script: |
      wait 3
      shot 01-launch.png
      assert-non-blank
      wait-text "Welcome"
      tap-text "Continue"
      type "hello@example.com"
      dump-ui ui-tree.json
      listen 2 03-audio.wav
```

</details>

<details><summary><b>Provisioning Xcode (Mode A url [Recommended] / Mode B xcfetch / Mode C cache [Fallback]) &amp; Headless ext4 Flags</b></summary>

This repo never hosts or links Apple binaries. Supply Xcode for root `xcodebuild` through exactly one of three caller-owned modes:

| Mode | `toolchain-mode` | Storage | Apple ID cookie? | External bucket? | Best for |
| --- | --- | --- | --- | --- | --- |
| **A (Recommended)** | `"url"` | Your own private S3 / Cloudflare R2 `.tar.zst` (`--thin-arm64` ~1.4 GB, zero R2 egress, never expires, shared across repos, **0 macOS runners**) | **No** | Yes | **Production &amp; true 100% Zero-Mac CI** |
| **B** | `"xcfetch"` | Fetched directly from Apple on Linux with your Apple ID cookies (`xcfetch-cookies-b64`, auto-scrubbed) | Yes | No | Pure Linux when you have no bucket |
| **C (Not Recommended)** | `"cache"` | Repository-scoped GitHub `actions/cache` seeded via `actions/seed-xcode-cache` on a `macos-*` runner | No | No | Temporary fallback only when you have no bucket |

> [!WARNING]
> **Why Mode C (`toolchain-mode: "cache"`) is NOT recommended for production or low-frequency repos:** seeding still waits in congested GitHub `macos-*` runner queues (defeating the Zero-Mac goal), and GitHub `actions/cache` automatically evicts entries after **7 days without access** or when hitting the **10 GB repository cache limit** — forcing repeated `macos-*` re-seeding. Configuring a permanent Cloudflare R2 / S3 private URL (**Mode A: `"url"`**) once is far faster, cheaper, and 100% macOS-runner-free.

**Mode A (Recommended — 100% Zero-Mac)** using `actions/stage-ios-sdk@v1` for Linux `x86_64` cross-linking and `toolchain-mode: "url"` for `ubuntu-24.04-arm`:

```bash
# Pack once on your own macOS machine (add --include-metal for .metal shaders).
# --thin-arm64 lipo-thins host tools on a COPY of Xcode (SDKs and clang runtimes are never touched);
# --emit-ios-sdk writes the standalone ~75-90 MB iphoneos-sdk.tar.zst for Linux cross-link jobs.
bash tools/create-private-xcode-archive.sh \
  --input /Applications/Xcode.app \
  --output xcode-16.2-slim.tar.zst --include-metal --thin-arm64 \
  --emit-ios-sdk iphoneos-sdk.tar.zst
# Validate structure only:
bash tools/create-private-xcode-archive.sh --validate-only /path/to/Xcode.app
```

```yaml
# Linux x86_64 KMP/Rust/C cross-link job (streams dedicated iphoneos-sdk.tar.zst OR falls back to streaming xcode-archive-url):
link:
  runs-on: ubuntu-24.04
  steps:
    - uses: ShintoKosei/xcode-linux-arm-action/actions/stage-ios-sdk@v1
      with:
        accept-apple-license: "true"
        ios-sdk-archive-url: ${{ secrets.IOS_SDK_ARCHIVE_URL }}
        ios-sdk-archive-sha256: ${{ secrets.IOS_SDK_ARCHIVE_SHA256 }}
        xcode-archive-url: ${{ secrets.XCODE_ARCHIVE_URL }}
        xcode-archive-sha256: ${{ secrets.XCODE_ARCHIVE_SHA256 }}
# Linux ARM64 headless xcodebuild job:
build:
  runs-on: ubuntu-24.04-arm
  steps:
    - uses: actions/checkout@v7
    - uses: ShintoKosei/xcode-linux-arm-action@v1
      with:
        accept-apple-license: "true"
        toolchain-mode: "url"
        xcode-archive-url: ${{ secrets.XCODE_ARCHIVE_URL }}
        xcode-archive-sha256: ${{ secrets.XCODE_ARCHIVE_SHA256 }}
        command: xcodebuild -project /work/workspace/MyApp.xcodeproj -scheme MyApp -sdk iphoneos CODE_SIGNING_ALLOWED=NO build
```

**Mode C (Fallback only — subject to `macos-*` seeding queues &amp; 7-day cache eviction)**: `actions/seed-xcode-cache@v1` (manual `workflow_dispatch` on default branch, refuses `pull_request` events) and `actions/restore-xcode-cache@v1` remain available for backward compatibility.

> **Security &amp; compliance boundaries.** Caches and staged archives are never published, attached to Releases (`assets: []`), or shared cross-repo by this action. Xcode and Apple SDK content remain subject to Apple's Xcode and SDK license agreements; `accept-apple-license: "true"` is mandatory for every action and fails closed otherwise. Every temporary archive, extracted SDK, and staging directory is registered for unconditional removal by `dist/post.mjs`, including when `stage-ios-sdk` or `restore-xcode-cache` runs alone on `ubuntu-24.04`.

| Required Headless `ext4` Flag | Purpose |
| --- | --- |
| `-sdk iphoneos -destination "generic/platform=iOS"` | Target physical ARM64 iOS SDK without USB/CoreSimulator lookups. |
| `-skipMacroValidation -skipPackagePluginValidation` | Prevent interactive Swift macro / build-plugin prompts from hanging CI. |
| `CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=""` | Avoid Keychain &amp; APFS `chflags` failures on Linux `ext4`; delegate signing to `rcodesign`. |
| `-clonedSourcePackagesDirPath /work/SourcePackages -disableAutomaticPackageResolution -skipPackageUpdates` | Consume Linux host pre-resolved SwiftPM packages (`prepare-swiftpm: "true"`). |

</details>

<details><summary><b>Pre-Submission .ipa Audit, Crash Symbolication, TestFlight Upload &amp; .tipa / .deb Packaging</b></summary>

- **`audit-ipa: "true"`**: Validates `Info.plist` keys, `PrivacyInfo.xcprivacy`, AppIcon PNG dimensions (`>= 120px`), `PlugIns/*.appex` bundle-id prefixes, and entitlements vs `.mobileprovision` into `$GITHUB_STEP_SUMMARY`.
- **`dsym-path`**: Symbolicates Darwin crash traces &amp; `.ips` frames via descending `llvm-symbolizer` (`21 -> 18`) into `$GITHUB_STEP_SUMMARY`.
- **`upload-testflight: "true"`**: Direct Linux upload via App Store Connect `.p8` key (`asc-key-id`, `asc-issuer-id`, `asc-private-key`, auto-scrubbed in `finally` &amp; `post.mjs`).
- **`package-format`**: `"ipa"` (App Store/Ad-Hoc), `"tipa"` (TrollStore), or `"deb"` with `deb-scheme`: `"rootless"` (`/var/jb/Applications`, default), `"roothide"`, or `"standard"` (`/Applications`).

```yaml
- uses: ShintoKosei/xcode-linux-arm-action@v1
  with:
    accept-apple-license: "true"
    xcode-archive-url: ${{ secrets.XCODE_ARCHIVE_URL }}
    command: xcodebuild -project /work/workspace/MyApp.xcodeproj -scheme MyApp -sdk iphoneos -destination "generic/platform=iOS" CODE_SIGNING_ALLOWED=NO build
    app-path: ".build/DerivedData/Build/Products/Release-iphoneos/MyApp.app"
    ipa-output-path: "dist/MyApp.ipa"
    package-format: "ipa" # or "tipa" / "deb" (deb-scheme: "rootless"|"roothide"|"standard")
    audit-ipa: "true"
    dsym-path: "dist/MyApp.app.dSYM"
    p12-base64: ${{ secrets.IOS_P12_BASE64 }}
    p12-password: ${{ secrets.IOS_P12_PASSWORD }}
    mobileprovision-base64: ${{ secrets.IOS_MOBILEPROVISION_BASE64 }}
    upload-testflight: "true"
    asc-key-id: ${{ secrets.ASC_KEY_ID }}
    asc-issuer-id: ${{ secrets.ASC_ISSUER_ID }}
    asc-private-key: ${{ secrets.ASC_PRIVATE_KEY_P8 }}
```

</details>

<details><summary><b>Local CLI (`bin/xcode-linux-arm` &amp; `bin/xcode-arm.ps1`) — ARM64 Linux, Windows on ARM WSL2 &amp; Rooted Android 16 Termux</b></summary>

- **Standard `x86_64` Windows / Linux**: `ikernel` requires `aarch64` (`audit-ipa`, `upload-testflight`, `visual-diff`, and `extract-ipsw-tbd` run natively on every architecture). For builds, use [`ShintoKosei/apple-cross-action`](https://github.com/ShintoKosei/apple-cross-action) (`apple-cross` / `apple-cross.ps1 --native`) locally and dispatch real Apple OS runs via `apple-cross remote-test`.
- **ARM64 Linux, Windows on ARM (ARM64 WSL2 with `CONFIG_SECCOMP_FILTER`) &amp; Rooted Android 16 Termux**: Pin `--work-dir` to native `ext4`/`f2fs` (e.g., `~/.cache/xcode-linux-arm/work` or `/data/local/tmp/xcode-linux-arm` on Termux — never `/mnt/*` DrvFS or `/sdcard` FUSE; input `.ipa`/binaries and output PNG/`.wav` may stay anywhere).

| Subcommand | Arch | Key Flags &amp; Role |
| --- | --- | --- |
| `stage` | `aarch64` | Stage headless iDroid runtime (&amp; optional Xcode) on `ext4`: `--accept-apple-license`, `--system`, `--device-model`, `--toolchain-mode`, `--work-dir` |
| `run` | `aarch64` | Execute a guest command inside a staged iDroid rootfs: `--work-dir`, `--timeout-minutes`, `-- <cmd...>` |
| `test-binary` | `aarch64` | Run ARM64 macOS/iOS unit-test binaries with zero Xcode secrets: `--binary-path`, `--system`, `--nano-rootfs`, `--dsym-path` |
| `boot-and-test` | `aarch64` | Boot 5 Apple OSes, run 16-command `ui-script`, verify visuals &amp; audio: `--app-path`, `--ui-script-file`, `--no-inject-ui-probe`, `--verify-non-blank-screen`, `--verify-non-silent-audio` |
| `audit-ipa` | All | Pre-submission App Store `.ipa`/`.tipa` audit: `<ipa_path>`, `--mobileprovision`, `--json` |
| `upload-testflight` | All | Direct App Store Connect API v1 `.ipa` upload: `<ipa_path>`, `--key-id`, `--issuer-id`, `--private-key`, `--platform` |
| `visual-diff` | All | Zero-dep PNG blank-screen &amp; PSNR/entropy/pixel-diff regression check: `<actual_png>`, `--baseline`, `--diff-out`, `--max-diff-ratio` |
| `extract-ipsw-tbd` | All | Zero-secret `dyld_shared_cache` `.tbd` v4 stub synthesizer: `--dyld-cache`, `--sdk-out`, `--framework` |

```bash
# ARM64 Linux / ARM64 WSL2 (8 subcommands via bin/xcode-linux-arm):
./bin/xcode-linux-arm stage --accept-apple-license --system ios --work-dir "$HOME/.cache/xcode-linux-arm/work"
./bin/xcode-linux-arm run --work-dir "$HOME/.cache/xcode-linux-arm/work" -- uname -a
./bin/xcode-linux-arm test-binary --accept-apple-license --system macos --nano-rootfs --binary-path ./my_tests
./bin/xcode-linux-arm boot-and-test --accept-apple-license --system ios --app-path ./dist/MyApp.ipa --verify-non-blank-screen --no-inject-ui-probe
./bin/xcode-linux-arm audit-ipa ./dist/MyApp.ipa --json
./bin/xcode-linux-arm upload-testflight ./dist/MyApp.ipa --key-id "$ASC_KEY_ID" --issuer-id "$ASC_ISSUER_ID" --private-key ./AuthKey.p8
./bin/xcode-linux-arm visual-diff ./shot.png --baseline ./golden.png --diff-out ./diff.png
./bin/xcode-linux-arm extract-ipsw-tbd --dyld-cache ./dyld_shared_cache_arm64e --sdk-out ./iPhoneOS.sdk --framework UIKit

# Rooted Android 16 Termux (use ext4/f2fs /data/local/tmp, never /sdcard FUSE):
su -c './bin/xcode-linux-arm boot-and-test --accept-apple-license --system ios --work-dir /data/local/tmp/xcode-linux-arm --app-path /sdcard/Download/MyApp.ipa --verify-non-blank-screen'
```

```powershell
# Windows on ARM PowerShell (translates paths via wslpath, pins rootfs to WSL2 ext4, signposts on x86_64):
.\bin\xcode-arm.ps1 boot-and-test --accept-apple-license --system ios --app-path .\dist\MyApp.ipa --verify-non-blank-screen
.\bin\xcode-arm.ps1 audit-ipa .\dist\MyApp.ipa --json
```

</details>

<details><summary><b>Full Inputs &amp; Outputs Reference (Root Action &amp; Runtime Sub-Actions)</b></summary>

| Entrypoint | Key Inputs (`default`) | Outputs |
| --- | --- | --- |
| **`ShintoKosei/xcode-linux-arm-action@v1`** (Root) | `accept-apple-license` (`"false"`, **required `"true"`**), `toolchain-mode` (`"url"`\|`"xcfetch"`\|`"cache"`), `xcode-archive-url`, `xcode-archive-path` (cache mode; falls back to `XCODE_CACHE_ARCHIVE_PATH`), `xcode-archive-sha256` (falls back to `XCODE_CACHE_ARCHIVE_SHA256` / `manifest.json`), `xcode-archive-headers`, `xcfetch-cookies-b64`, `xcode-version`, `ipsw-url`, `cache-ikernel` (`"true"`), `ikernel-cache-dir`, `rootfs-cache-read-url`, `rootfs-cache-write-url`, `rootfs-cache-headers`, `free-disk-space` (`"true"`), `prepare-swiftpm` (`"false"`), `swiftpm-project-dir` (`"."`), `prepare-cocoapods` (`"false"`), `prepare-xcodegen` (`"false"`), `xcodegen-version` (`"2.49.1"`), `command`, `timeout-minutes` (`"60"`), `work-dir` (`"/tmp/idroid-work"`), `app-path`, `ipa-output-path`, `package-format` (`"ipa"`\|`"tipa"`\|`"deb"`), `deb-scheme` (`"rootless"`\|`"roothide"`\|`"standard"`), `signer` (`"rcodesign"`\|`"ldid"`\|`"none"`), `audit-ipa` (`"true"`), `dsym-path`, `p12-{base64,file,password}`, `mobileprovision-{base64,file}`, `entitlements-path`, `upload-testflight` (`"false"`), `asc-{key-id,issuer-id,private-key}` | `root`, `ikernel`, `runner`, `guest-workspace`, `ipa-path` |
| **`actions/stage-ios-sdk@v1`** (Recommended, Linux `x86_64` or `aarch64`, 0 macOS runners) | `accept-apple-license`, `ios-sdk-archive-url`, `ios-sdk-archive-sha256`, `xcode-archive-url` (streaming fallback), `xcode-archive-sha256`, `archive-headers`, `dyld-cache-path`, `frameworks` | `ios-sdk-path`, `clang-rt-ios-path`, `sha256` |
| **`actions/seed-xcode-cache@v1`** (Mode C fallback, *not recommended*) | `accept-apple-license`, `xcode-path`, `xcode-version`, `thin-arm64` (`"true"`), `include-metal` (`"false"`), `emit-ios-sdk` (`"true"`), `cache-key-prefix` (`"xcode-linux-arm-v1"`) | `slim-cache-key`, `ios-sdk-cache-key`, `xcode-version`, `xcode-build`, `slim-sha256`, `ios-sdk-sha256` |
| **`actions/restore-xcode-cache@v1`** (Mode C fallback, *not recommended*) | `accept-apple-license`, `component` (`"xcode-slim"`\|`"iphoneos-sdk"`), `cache-key-prefix`, `xcode-key-suffix`, `fail-on-cache-miss` (`"true"`), `staging-dir` | `cache-hit`, `archive-path`, `ios-sdk-path`, `clang-rt-ios-path`, `sha256`, `xcode-version` |
| **`actions/test-binary@v1`** | `accept-apple-license`, `binary-path` *(required)*, `binary-args`, `env-vars`, `dsym-path`, `system` (`"macos"`\|`"ios"`), `ipsw-url`, `free-disk-space` (`"true"`), `nano-rootfs` (`"false"`), `cache-ikernel`, `ikernel-cache-dir`, `rootfs-cache-{read-url,write-url,headers}`, `timeout-minutes` (`"15"`), `work-dir` | `exit-code`, `log-path`, `symbolicated-summary` |
| **`actions/boot-and-test@v1`** | `accept-apple-license`, `system` (`"ios"`\|`"ipados"`\|`"watchos"`\|`"tvos"`\|`"macos"`), `device-model`, `dynamic-island` (`"auto"`\|`"always"`\|`"never"`), `ipsw-url`, `free-disk-space` (`"true"`), `app-path`, `bundle-id`, `app-groups`, `gpu-record` (`"true"`), `gps-lat`, `gps-lon`, `clipboard-text`, `inject-ui-probe` (`"true"`), `ui-script`, `verify-non-blank-screen` (`"false"`), `blank-screen-max-dominant` (`"0.985"`), `verify-non-silent-audio` (`"false"`), `audio-rms-threshold` (`"0.002"`), `dsym-path`, `output-dir` (`"idroid-test-artifacts"`), `cache-ikernel`, `ikernel-cache-dir`, `rootfs-cache-{read-url,write-url,headers}`, `timeout-minutes` (`"30"`), `work-dir` | `screenshot-paths`, `audio-path`, `os-log-path`, `crash-detected`, `symbolicated-summary`, `visual-checks-json` |
| **`actions/cleanup-hook@v1`** | `accept-apple-license` (`"false"`), `scrub-paths` (`""`) | — *(registers unconditional `dist/post.mjs` removal)* |

</details>

---

## License & Compliance

Licensed under [`GPL-3.0-only`](LICENSE) (upstream [`tiann/iDroid`](https://github.com/tiann/iDroid) `GPL-3.0-or-later`, signing via [`indygreg/apple-platform-rs`](https://github.com/indygreg/apple-platform-rs) `MPL-2.0`). Zero Apple binaries are hosted or redistributed (Releases always ship `assets: []`); setting `accept-apple-license: "true"` confirms compliance with Apple's macOS/iOS/Xcode SLAs, and `dist/post.mjs` unconditionally wipes staged rootfs, Xcode, restored cache archives, extracted SDKs, and signing secrets at job teardown.
