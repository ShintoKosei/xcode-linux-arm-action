# xcode-linux-arm-action

[![CI](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml/badge.svg)](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/ShintoKosei/xcode-linux-arm-action?include_prereleases&sort=semver)](https://github.com/ShintoKosei/xcode-linux-arm-action/releases) [![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE) [![Platform](https://img.shields.io/badge/Platform-ubuntu--24.04--arm%20%7C%20ARM64%20Linux%20%2F%20WSL2-purple.svg)](#quickstart)

**English** | [简体中文](README.zh-CN.md)

Run headless `xcodebuild`, execute real Apple OS unit/UI/audio E2E tests (across **iOS, iPadOS, watchOS, tvOS, and macOS**), audit &amp; symbolicate builds, and sign/package/upload `.ipa` / `.tipa` / Rootless `.deb` bundles to TestFlight directly on GitHub-hosted **`ubuntu-24.04-arm` (`aarch64`)** runners via [`tiann/iDroid`](https://github.com/tiann/iDroid) and [`rcodesign`](https://github.com/indygreg/apple-platform-rs) — with **zero macOS runners**, **zero redistributed Apple binaries**, and guaranteed `dist/post.mjs` cleanup. For fast macOS cross-compilation and KMP `iosArm64` `.framework` pre-linking on `ubuntu-24.04` (`x86_64`), pair with [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action) (production-proven by [`ShintoKosei/Opuix`](https://github.com/ShintoKosei/Opuix), shrinking its signed macOS `.dmg` from **`67.41 MiB`** to **`10.89 MiB`** at zero macOS CI cost).

| Workload | Recommended Repository | Runner / Host | License | Xcode Secret? |
| --- | --- | --- | --- | --- |
| Native macOS apps (`.app`/`.dmg`/`.pkg`/`.xcframework`), KMP `iosArm64` `.framework`, Rust/Go/Zig/.NET/NSH | [**`ShintoKosei/macos-cross-action`**](https://github.com/ShintoKosei/macos-cross-action) | `ubuntu-24.04` (`x86_64`) &amp; Windows WSL2 | `Apache-2.0` | **No** |
| Headless `xcodebuild` (SwiftUI/UIKit/CocoaPods/XcodeGen/Flutter/Unity/RN/Tauri/NSH) -> `.ipa` &amp; TestFlight | [**`ShintoKosei/xcode-linux-arm-action`**](https://github.com/ShintoKosei/xcode-linux-arm-action) (root `@v1`) | `ubuntu-24.04-arm` (`aarch64`) &amp; ARM64 Linux/WSL2 | `GPL-3.0-only` | **Yes** (`cache` — zero buckets/secrets, `url`, or `xcfetch`) |
| Real Apple OS unit tests &amp; 5-OS visual/audio/`os_log` E2E (`actions/test-binary` &amp; `actions/boot-and-test`) | [**`ShintoKosei/xcode-linux-arm-action`**](https://github.com/ShintoKosei/xcode-linux-arm-action) (sub-actions `@v1`) | `ubuntu-24.04-arm` (`aarch64`) | `GPL-3.0-only` | **No** (Apple CDN IPSW) |

### Quickstart

```yaml
jobs:
  build-ios:
    runs-on: ubuntu-24.04-arm
    steps:
      - uses: actions/checkout@v7
      - uses: ShintoKosei/xcode-linux-arm-action/actions/restore-xcode-cache@v1
        with:
          accept-apple-license: "true"
          component: "xcode-slim"
      - id: ios
        uses: ShintoKosei/xcode-linux-arm-action@v1
        with:
          accept-apple-license: "true"
          toolchain-mode: "cache"   # or "url" (+ xcode-archive-url) / "xcfetch"; see Provisioning below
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

<details><summary><b>Architecture, ubuntu-24.04-arm Requirement, Caching &amp; MAP_JIT Mitigation</b></summary>

`ikernel` executes ARM64 Darwin Mach-O binaries natively on Linux ARM64 without QEMU (`ubuntu-24.04` `x86_64` fails closed during preflight and signposts to `ShintoKosei/macos-cross-action`).

| Stage | Behavior |
| --- | --- |
| **1. Preflight &amp; Disk** | Enforces `accept-apple-license == "true"` and `aarch64`, reclaims runner disk (`dotnet`, `android`, `ghc`, CodeQL). |
| **2. Runtime &amp; Rootfs Caching** | Reuses cached pure GPL-3.0 `ikernel` + `fwprep` in 0s (`cache-ikernel` + `ikernel-cache-dir`, never wiped by `post.mjs`). Streams optional caller-owned private `zstd -T0` rootfs snapshot (`rootfs-cache-read-url` / `rootfs-cache-write-url` / `rootfs-cache-headers`) or fetches Apple Restore IPSW entries via stdlib HTTP Range ZIP64. |
| **3. Private Xcode (Root Only)** | Restores repository-scoped `actions/cache` (`cache`), streams caller's `.tar.zst` (`url`), or uses `xcfetch` cookies; compiles guest `idroid-dns` -> `fwprep job` -> prunes `launchd.plist` headless. Skipped by `test-binary` &amp; `boot-and-test`. |
| **4. Linux Host Pre-Generators** | `prepare-swiftpm`, `prepare-cocoapods`, and `prepare-xcodegen` (`2.49.1`) run natively on Linux ARM64 to avoid Neoverse-N2 `MAP_JIT` APRR (`S3_6_C15_C1_5`) `SIGILL` inside `ikernel`. |
| **5. Guest Run &amp; Linux Signing** | Runs `setsid ikernel` with `ext4` flags (`CODE_SIGNING_ALLOWED=NO`), signs bottom-up via SHA-256-verified `rcodesign 0.29.0` (or `ldid`), verifies `MH_MAGIC_64` + `LC_CODE_SIGNATURE`, audits `.ipa`, symbolicates crashes via `llvm-symbolizer` (`21 -> 18`), and optionally uploads to TestFlight. |
| **6. Guaranteed Cleanup** | `dist/post.mjs` SIGKILLs lingering `ikernel`/`launchd` PGIDs, unmounts bind mounts, and wipes rootfs, Xcode, `.p12`, `.p8`, `.mobileprovision`, and `cookies.json`. |

</details>

<details><summary><b>8-Framework Zero-Mac Relay Gallery &amp; Turnkey Reusable Workflow</b></summary>

All templates use Node 24 Actions (`@v6`/`@v7`/`@v8`), **Gradle `9.9.4`**, **Kotlin `2.5.0`**, **CMP `1.13.0`**, **AGP `9.5.3`**, **JDK `21`/`25`**, **Rust `edition = "2024"`** (`dtolnay/rust-toolchain@stable`), and **XcodeGen `2.49.1`**.

| Framework | Full Example Workflow | Strategy |
| --- | --- | --- |
| **SwiftUI / Native iOS** | [`examples/swiftui-ios.yml`](examples/swiftui-ios.yml) | Single-job `ubuntu-24.04-arm` + `prepare-swiftpm: "true"` + `audit-ipa` |
| **KMP / Compose Multiplatform** | [`examples/kmp-compose-ios-relay.yml`](examples/kmp-compose-ios-relay.yml) | Job 1 `ubuntu-24.04` (`macos-cross-action` + Gradle `9.9.4` / Kotlin `2.5.0` / CMP `1.13.0`) -> Job 2 `iDroid` `.ipa` |
| **Flutter iOS** | [`examples/flutter-ios-relay.yml`](examples/flutter-ios-relay.yml) | Job 1 Linux `flutter build bundle` -> Job 2 `iDroid` `Runner.app` -> `rcodesign` `.ipa` |
| **Flutter macOS Desktop** | [`examples/flutter-macos-desktop.yml`](examples/flutter-macos-desktop.yml) | Job 1 `iDroid` `macos/Runner.app` -> Job 2 `macos-cross-action/actions/package@v1` `.dmg` |
| **Unity iOS** | [`examples/unity-ios-relay.yml`](examples/unity-ios-relay.yml) | Job 1 Linux `game-ci/unity-builder@v4` -> Job 2 `iDroid` `Unity-iPhone` -> `.ipa` |
| **React Native iOS** | [`examples/react-native-ios-relay.yml`](examples/react-native-ios-relay.yml) | Job 1 Linux Node 24 Metro bundle -> Job 2 `prepare-cocoapods: "true"` + `iDroid` -> `.ipa` |
| **Tauri v2 iOS** | [`examples/tauri-v2-ios-relay.yml`](examples/tauri-v2-ios-relay.yml) | Job 1 Linux Rust `edition = "2024"` `aarch64-apple-ios` -> Job 2 `prepare-xcodegen: "true"` (`2.49.1`) -> `.ipa` |
| **Native Shell (`nsh.dev`) iOS + E2E** | [`examples/nsh-ios-relay.yml`](examples/nsh-ios-relay.yml) | Job 1 Linux `install-nsh: "true"` -> Job 2 `iDroid` `.ipa` + `boot-and-test@v1` PNG &amp; `.wav` E2E |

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

Neither sub-action requires an Xcode archive or Apple ID cookies — both stream official Apple CDN Restore IPSW runtimes via HTTP Range. Supports **5 OSes**: `ios` (`iPhone14,7`, `dynamic-island`, `--app-group`, GPS, clipboard), `ipados` (`iPad13,18`), `watchos` (`Watch7,1`, ~5 GB, `crown DELTA`), `tvos` (`AppleTV14,1`, `key`), and `macos` (`MacBookAir10,1`). Declarative `ui-script` commands: `tap X Y`, `swipe X1 Y1 X2 Y2`, `hold X Y MS`, `key NAME`, `crown DELTA`, `wait SEC`, `shot NAME.png`, `listen SEC OUT.wav`. Setting `gpu-record: "true"` stubs Metal on headless cloud runners for UIKit/SwiftUI/CoreAnimation layout &amp; screenshot checks (heavy hardware 3D shaders are stubbed).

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
      tap 195 420
      swipe 195 600 195 200
      shot 02-scrolled.png
      listen 2 03-audio.wav
```

</details>

<details><summary><b>Provisioning Xcode (Mode A cache / Mode B url / Mode C xcfetch) &amp; Headless ext4 Flags</b></summary>

This repo never hosts or links Apple binaries. Supply Xcode for root `xcodebuild` through exactly one of three caller-owned modes:

| Mode | `toolchain-mode` | Storage | Apple ID cookie? | External bucket? | Best for |
| --- | --- | --- | --- | --- | --- |
| **A (new, recommended)** | `"cache"` | Your repository-scoped GitHub `actions/cache`, seeded once from a GitHub-hosted macOS runner | **No** | **No** | Zero-secret setups; fastest cold start |
| **B** | `"url"` | Your own S3/R2 presigned `.tar.zst` URL (`xcode-archive-url`, optional `xcode-archive-sha256` / `xcode-archive-headers`) | No | Yes | Sharing one archive across many repositories |
| **C** | `"xcfetch"` | Fetched from Apple with your Apple ID cookies (`xcfetch-cookies-b64`, auto-scrubbed) | Yes | No | No macOS runner and no bucket available |

**Mode A in three steps** (zero buckets, zero Apple ID cookies, zero Apple secrets):

```yaml
# 1. ONE time, manually (workflow_dispatch) from the default branch, on a GitHub-hosted macOS runner:
seed:
  runs-on: macos-15
  steps:
    - uses: ShintoKosei/xcode-linux-arm-action/actions/seed-xcode-cache@v1
      with:
        accept-apple-license: "true"   # fail-closed; verifies Xcode's Apple signature, thins to arm64
# 2. Linux ARM64 build job: restore the slim Xcode archive, then build in cache mode.
build:
  runs-on: ubuntu-24.04-arm
  steps:
    - uses: actions/checkout@v7
    - uses: ShintoKosei/xcode-linux-arm-action/actions/restore-xcode-cache@v1
      with: { accept-apple-license: "true", component: "xcode-slim" }
    - uses: ShintoKosei/xcode-linux-arm-action@v1
      with:
        accept-apple-license: "true"
        toolchain-mode: "cache"   # archive path + SHA-256 come from the restore step
        command: xcodebuild -project /work/workspace/MyApp.xcodeproj -scheme MyApp -sdk iphoneos CODE_SIGNING_ALLOWED=NO build
# 3. Linux x86_64 KMP/Rust/C cross-link job: restore only the ~75-90 MB iphoneos-sdk package.
link:
  runs-on: ubuntu-24.04
  steps:
    - uses: ShintoKosei/xcode-linux-arm-action/actions/restore-xcode-cache@v1
      with: { accept-apple-license: "true", component: "iphoneos-sdk" }   # exports IPHONEOS_SDKROOT, APPLE_CLANG_RT_IOS
```

> **Security & compliance boundaries.** `seed-xcode-cache` refuses `pull_request` events (cache-poisoning guard) and should only be dispatched manually from your default branch. Caches stay scoped to your own repository and are never published, attached to Releases (`assets: []`), or shared cross-repo. Xcode and Apple SDK content remain subject to Apple's Xcode and SDK license agreements; `accept-apple-license: "true"` is mandatory for every action and fails closed otherwise. Every temporary archive, extracted SDK, and staging directory is registered for unconditional removal by `dist/post.mjs`, including when `restore-xcode-cache` runs alone on `ubuntu-24.04`.

```bash
# Mode B: pack a slim .tar.zst on your own machine (add --include-metal for .metal shaders).
# --thin-arm64 lipo-thins host tools on a COPY of Xcode (SDKs and clang runtimes are never touched);
# --emit-ios-sdk also writes the standalone iphoneos-sdk.tar.zst used by Linux cross-link jobs.
bash tools/create-private-xcode-archive.sh \
  --input /Applications/Xcode.app \
  --output xcode-16.2-slim.tar.zst --include-metal --thin-arm64 \
  --emit-ios-sdk iphoneos-sdk.tar.zst
# Validate structure only:
bash tools/create-private-xcode-archive.sh --validate-only /path/to/Xcode.app
```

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

<details><summary><b>Local Execution on Windows (WSL2) &amp; Linux (ARM64 vs x86_64)</b></summary>

- **Standard `x86_64` Windows / Linux**: `ikernel` requires `aarch64`. Use [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action) (`macos-cross` / `macos-cross.ps1`) locally and dispatch real Apple OS runs to free GitHub `ubuntu-24.04-arm` runners via `macos-cross remote-test`.
- **Windows on ARM (ARM64 WSL2 with `CONFIG_SECCOMP_FILTER`) &amp; ARM64 Linux**: Keep `work-dir` / rootfs on native Linux **`ext4`** (never `/mnt/*` DrvFS; input repos and output `.ipa`/PNG/`.wav` may reside on `/mnt/*`):

```bash
# ARM64 Linux / ARM64 WSL2 (native ext4 work-dir):
INPUT_ACCEPT_APPLE_LICENSE=true INPUT_WORK_DIR="$HOME/.cache/xcode-linux-arm" \
  INPUT_APP_PATH=./MyApp.app INPUT_IPA_OUTPUT_PATH=./dist/MyApp.ipa \
  INPUT_AUDIT_IPA=true python3 -m src.cli
```

```powershell
# Windows on ARM PowerShell (translates paths via wslpath and pins rootfs to WSL2 ext4):
wsl -d Ubuntu-24.04 -- bash -lc 'INPUT_ACCEPT_APPLE_LICENSE=true INPUT_WORK_DIR="$HOME/.cache/xcode-linux-arm" python3 -m src.cli'
```

</details>

<details><summary><b>Full Inputs &amp; Outputs Reference (Root Action &amp; Runtime Sub-Actions)</b></summary>

| Entrypoint | Key Inputs (`default`) | Outputs |
| --- | --- | --- |
| **`ShintoKosei/xcode-linux-arm-action@v1`** (Root) | `accept-apple-license` (`"false"`, **required `"true"`**), `toolchain-mode` (`"url"`\|`"xcfetch"`\|`"cache"`), `xcode-archive-url`, `xcode-archive-path` (cache mode; falls back to `XCODE_CACHE_ARCHIVE_PATH`), `xcode-archive-sha256` (falls back to `XCODE_CACHE_ARCHIVE_SHA256` / `manifest.json`), `xcode-archive-headers`, `xcfetch-cookies-b64`, `xcode-version`, `ipsw-url`, `cache-ikernel` (`"true"`), `ikernel-cache-dir`, `rootfs-cache-read-url`, `rootfs-cache-write-url`, `rootfs-cache-headers`, `free-disk-space` (`"true"`), `prepare-swiftpm` (`"false"`), `swiftpm-project-dir` (`"."`), `prepare-cocoapods` (`"false"`), `prepare-xcodegen` (`"false"`), `xcodegen-version` (`"2.49.1"`), `command`, `timeout-minutes` (`"60"`), `work-dir` (`"/tmp/idroid-work"`), `app-path`, `ipa-output-path`, `package-format` (`"ipa"`\|`"tipa"`\|`"deb"`), `deb-scheme` (`"rootless"`\|`"roothide"`\|`"standard"`), `signer` (`"rcodesign"`\|`"ldid"`\|`"none"`), `audit-ipa` (`"true"`), `dsym-path`, `p12-{base64,file,password}`, `mobileprovision-{base64,file}`, `entitlements-path`, `upload-testflight` (`"false"`), `asc-{key-id,issuer-id,private-key}` | `root`, `ikernel`, `runner`, `guest-workspace`, `ipa-path` |
| **`actions/seed-xcode-cache@v1`** (macOS runner, default branch only) | `accept-apple-license`, `xcode-path`, `xcode-version`, `thin-arm64` (`"true"`), `include-metal` (`"false"`), `emit-ios-sdk` (`"true"`), `cache-key-prefix` (`"xcode-linux-arm-v1"`) | `slim-cache-key`, `ios-sdk-cache-key`, `xcode-version`, `xcode-build`, `slim-sha256`, `ios-sdk-sha256` |
| **`actions/restore-xcode-cache@v1`** (Linux `x86_64` or `aarch64`) | `accept-apple-license`, `component` (`"xcode-slim"`\|`"iphoneos-sdk"`), `cache-key-prefix`, `xcode-key-suffix`, `fail-on-cache-miss` (`"true"`), `staging-dir` | `cache-hit`, `archive-path`, `ios-sdk-path`, `clang-rt-ios-path`, `sha256`, `xcode-version` |
| **`actions/test-binary@v1`** | `accept-apple-license`, `binary-path` *(required)*, `binary-args`, `env-vars`, `dsym-path`, `system` (`"macos"`\|`"ios"`), `ipsw-url`, `cache-ikernel`, `ikernel-cache-dir`, `rootfs-cache-{read-url,write-url,headers}`, `timeout-minutes` (`"15"`), `work-dir` | `exit-code`, `log-path`, `symbolicated-summary` |
| **`actions/boot-and-test@v1`** | `accept-apple-license`, `system` (`"ios"`\|`"ipados"`\|`"watchos"`\|`"tvos"`\|`"macos"`), `device-model`, `dynamic-island` (`"auto"`\|`"always"`\|`"never"`), `ipsw-url`, `app-path`, `bundle-id`, `app-groups`, `gpu-record` (`"true"`), `gps-lat`, `gps-lon`, `clipboard-text`, `ui-script`, `verify-non-silent-audio` (`"false"`), `audio-rms-threshold` (`"0.002"`), `dsym-path`, `output-dir` (`"idroid-test-artifacts"`), `cache-ikernel`, `ikernel-cache-dir`, `rootfs-cache-{read-url,write-url,headers}`, `timeout-minutes` (`"30"`), `work-dir` | `screenshot-paths`, `audio-path`, `os-log-path`, `crash-detected`, `symbolicated-summary` |

</details>

---

**License &amp; Compliance**: Licensed under [`GPL-3.0-only`](LICENSE) (upstream [`tiann/iDroid`](https://github.com/tiann/iDroid) `GPL-3.0-or-later`, signing via [`indygreg/apple-platform-rs`](https://github.com/indygreg/apple-platform-rs) `MPL-2.0`). Zero Apple binaries are hosted or redistributed (Releases always ship `assets: []`); setting `accept-apple-license: "true"` confirms compliance with Apple's macOS/iOS/Xcode SLAs, and `dist/post.mjs` unconditionally wipes staged rootfs, Xcode, restored cache archives, extracted SDKs, and signing secrets at job teardown.
