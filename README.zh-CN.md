# xcode-linux-arm-action

**开源苹果工具链替代生态的 ARM64 真系统运行、视觉回归与无头 Xcode 引擎（`ubuntu-24.04-arm`、Windows on ARM WSL2 与 Rooted Android 16 Termux）**

[English](README.md) · **简体中文**

在 GitHub 托管的免费 **`ubuntu-24.04-arm` (`aarch64`)** Runner 上，基于 [`tiann/iDroid`](https://github.com/tiann/iDroid) 与 [`rcodesign`](https://github.com/indygreg/apple-platform-rs) 直接无头运行 `xcodebuild`、在真实五大 Apple 系统（**iOS、iPadOS、watchOS、tvOS、macOS**）执行单测与截屏/音频 E2E、自动完成上架前 `.ipa` 预检与崩溃符号化，并在 Linux 原生签名打包 `.ipa` / `.tipa` / Rootless `.deb` 与直传 TestFlight——**零 macOS 硬件**、**零苹果文件再分发**、`dist/post.mjs` 强制擦除所有临时文件与密钥。若需在 **5 大非 Mac 宿主平台**上以纯 Rust/WASI 内核 **`apple-cross-core`** 零 Xcode 极速交叉编译 **14 门语言** macOS `.dmg`/`.pkg` 与 iOS `.ipa`/`.tipa`，请配合姊妹仓 [`ShintoKosei/apple-cross-action`](https://github.com/ShintoKosei/apple-cross-action)（`@v2`，生产实证：[`ShintoKosei/Opuix`](https://github.com/ShintoKosei/Opuix) 迁移后签名 macOS `.dmg` 从 **`67.41 MiB`** 降至 **`10.89 MiB`** / 实测 **`11.06 MiB`** `.dmg` + **`12.12 MiB`** `.ipa` 且 macOS Runner 消耗归零）。

[![CI](https://img.shields.io/github/actions/workflow/status/ShintoKosei/xcode-linux-arm-action/ci.yml?branch=main&logo=githubactions&logoColor=white&label=CI)](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml)
[![Marketplace](https://img.shields.io/badge/Marketplace-xcode--linux--arm--action-7C3AED?logo=githubactions&logoColor=white)](https://github.com/marketplace/actions/xcode-headless-ios-builder-on-arm64-linux-idroid)
[![Release](https://img.shields.io/github/v/release/ShintoKosei/xcode-linux-arm-action?display_name=tag&include_prereleases&sort=semver&logo=github&logoColor=white&label=Release)](https://github.com/ShintoKosei/xcode-linux-arm-action/releases)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0--only-2563EB?logo=gnu&logoColor=white)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-ubuntu--24.04--arm%20%7C%20ARM64%20Linux-E95420?logo=ubuntu&logoColor=white)](#快速上手)
[![Targets](https://img.shields.io/badge/Targets-iOS%20%7C%20iPadOS%20%7C%20watchOS%20%7C%20tvOS%20%7C%20macOS-111827?logo=apple&logoColor=white)](#支持目标与系统)

---

## 支持目标与系统

![iOS](https://img.shields.io/badge/iOS-真系统%20%26%20xcodebuild-111827?logo=apple&logoColor=white)
![iPadOS](https://img.shields.io/badge/iPadOS-启动截屏%20E2E-111827?logo=apple&logoColor=white)
![watchOS](https://img.shields.io/badge/watchOS-真系统%20E2E-111827?logo=apple&logoColor=white)
![tvOS](https://img.shields.io/badge/tvOS-真系统%20E2E-111827?logo=apple&logoColor=white)
![macOS](https://img.shields.io/badge/macOS-原生单测-111827?logo=apple&logoColor=white)
![ARM64 Linux](https://img.shields.io/badge/ARM64%20Linux-ubuntu--24.04--arm%20%2F%20WSL2-E95420?logo=ubuntu&logoColor=white)

### 姊妹仓分工

| 场景需求 | 推荐仓库 | Runner / 宿主机 | 许可证 | 是否需要 Xcode 密钥？ |
| --- | --- | --- | --- | --- |
| 零 Xcode 五端编译（`macOS`/`iOS`/`watchOS`/`tvOS`/`visionOS`）覆盖 **14 门语言**、纯 Rust/WASI 内核 **`apple-cross-core`**（`codesign`/`asc-jwt`/`UDZO`）、Swift 宏与 **SwiftData `@Model`/`@Query`** + Swift 6 **`Testing`**、Storyboard/XIB/CoreData/Metal/CoreML/`Assets.car`/`.appex`、`.dmg`/`.pkg`/`.ipa`/`.tipa` 与免钥匙串 ASC 证书签发 | [**`ShintoKosei/apple-cross-action`**](https://github.com/ShintoKosei/apple-cross-action)（`@v2`） | **5 大非 Mac 宿主平台**：Linux、Windows（原生 NTFS 与 WSL2）、Android Termux、**HarmonyOS 7** 与 **`📱 iOS/iPadOS a-Shell`** | `Apache-2.0` | **不需要** |
| 无头 `xcodebuild`（SwiftUI/UIKit/CocoaPods/XcodeGen/Flutter/Unity/RN/Tauri/NSH）-> `.ipa` 与直传 TestFlight | [**`ShintoKosei/xcode-linux-arm-action`**](https://github.com/ShintoKosei/xcode-linux-arm-action)（主 Action `@v1`） | `ubuntu-24.04-arm` (`aarch64`) 与 ARM64 Linux/WSL2 | `GPL-3.0-only` | **需要**（推荐 `url`，亦支持 `xcfetch` 或兜底 `cache`） |
| 真实 Apple 系统单测（`nano-rootfs`）、**防黑屏与红图视觉回归**（`assert-non-blank`、`assert-shot`）、**成品 `.ipa`/`.tipa` 零改代码进程内 UI 树探针**（`idroid-uitree-probe.dylib` `LC_LOAD_WEAK_DYLIB` 自动注入驱动 `wait-text`、`tap-text`、`assert-text`、`dump-ui`）、`type`/`open-url` 及零密钥 `dyld_shared_cache` `.tbd` v4 提桩 | [**`ShintoKosei/xcode-linux-arm-action`**](https://github.com/ShintoKosei/xcode-linux-arm-action)（子 Action `@v1`） | `ubuntu-24.04-arm`、ARM64 WSL2 与 **Rooted Android 16 Termux** | `GPL-3.0-only` | **不需要**（Apple CDN IPSW） |

---

## 快速上手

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
          toolchain-mode: "url"   # 推荐首选（全程 0 次 macOS Runner），详见下方 Xcode 供给说明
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

## 架构、框架接力模板与参数速查

<details><summary><b>架构概览、ubuntu-24.04-arm 硬件要求、冷启动缓存与 MAP_JIT 规避</b></summary>

`ikernel` 直接在 Linux ARM64 硬件上原生执行 ARM64 Darwin Mach-O 二进制（无需 QEMU；在 `ubuntu-24.04` `x86_64` 上运行会立即失败并引导至 `ShintoKosei/apple-cross-action`）。

| 阶段 | 核心机制 |
| --- | --- |
| **1. 预检与磁盘清理** | 强校验 `accept-apple-license == "true"` 与 `aarch64`，清理 Runner 预装冗余组件（`dotnet`、`android`、`ghc`、CodeQL）。 |
| **2. 运行时与 Rootfs 缓存** | 0 秒复用纯 GPL-3.0 `ikernel` + `fwprep`（`cache-ikernel` + `ikernel-cache-dir`，绝不被 `post.mjs` 误删）。支持读写调用方私有 `zstd -T0` rootfs 快照（`rootfs-cache-read-url` / `rootfs-cache-write-url` / `rootfs-cache-headers`），或通过纯标准库 HTTP Range ZIP64 拉取 Apple Restore IPSW。 |
| **3. 私有 Xcode（仅主 Action）** | 拉取私有 `.tar.zst`（`url`，推荐首选）、使用 `xcfetch` cookies 或恢复兜底 `actions/cache`（`cache`）；自动编译 guest `idroid-dns` -> `fwprep job` -> 无头裁剪 `launchd.plist`。`test-binary` 与 `boot-and-test` 自动跳过。 |
| **4. Linux 宿主机预生成** | `prepare-swiftpm`、`prepare-cocoapods` 与 `prepare-xcodegen`（`2.49.1`）在 Linux ARM64 宿主机原生执行，彻底规避 Neoverse-N2 缺少 `MAP_JIT` APRR（`S3_6_C15_C1_5`）导致的 `SIGILL`。 |
| **5. 无头执行与 Linux 签名** | `setsid ikernel` 配合 `ext4` 参数（`CODE_SIGNING_ALLOWED=NO`）构建，SHA-256 校验版 `rcodesign 0.29.0`（或 `ldid`）自底向上签名，校验 `MH_MAGIC_64` + `LC_CODE_SIGNATURE`，自动预检 `.ipa`、降序 `llvm-symbolizer`（`21 -> 18`）崩溃符号化并可选直传 TestFlight。 |
| **6. 兜底清理** | `dist/post.mjs` 强杀残留 `ikernel`/`launchd` 进程组、卸载挂载并彻底抹除 rootfs、Xcode、`.p12`、`.p8`、`.mobileprovision` 与 `cookies.json`。 |

</details>

<details><summary><b>九大零 Mac 接力工作流模板库（覆盖八大框架）与可复用工作流</b></summary>

全部模板均已对齐 **Node 24 Actions（`@v6`/`@v7`/`@v8`）**、**Gradle `9.9.4`**、**Kotlin `2.5.0`**、**CMP `1.13.0`**、**AGP `9.5.3`**、**JDK `21`/`25`**、**Rust `edition = "2024"`**（`dtolnay/rust-toolchain@stable`）与 **XcodeGen `2.49.1`**。

| 框架生态 | 完整工作流模板 | 宿主机预准备 / 双 Job 接力方案 |
| --- | --- | --- |
| **零密钥全栈 SwiftUI 构建 + iOS 27.2.1 视觉验收** | [`examples/zero-secret-fullstack-swiftui-e2e.yml`](examples/zero-secret-fullstack-swiftui-e2e.yml) | Job 1 `apple-cross-action@v2` Swift 100% 直出 `.ipa` -> Job 2 `boot-and-test@v1` 黑白屏防挂死与截屏断言 |
| **SwiftUI / 原生 iOS (`xcodebuild`)** | [`examples/swiftui-ios.yml`](examples/swiftui-ios.yml) | 单 Job `ubuntu-24.04-arm` + `prepare-swiftpm: "true"` + `audit-ipa` |
| **KMP / Compose Multiplatform** | [`examples/kmp-compose-ios-relay.yml`](examples/kmp-compose-ios-relay.yml) | Job 1 `ubuntu-24.04`（`stage-ios-sdk@v1` + `apple-cross-action@v2` + Gradle `9.9.4` / Kotlin `2.5.0` / CMP `1.13.0`）-> Job 2 `iDroid` `.ipa` |
| **Flutter iOS** | [`examples/flutter-ios-relay.yml`](examples/flutter-ios-relay.yml) | Job 1 Linux `flutter build bundle` -> Job 2 `iDroid` `Runner.app` -> `rcodesign` `.ipa` |
| **Flutter macOS 桌面端** | [`examples/flutter-macos-desktop.yml`](examples/flutter-macos-desktop.yml) | Job 1 `iDroid` `macos/Runner.app` -> Job 2 `apple-cross-action/actions/setup@v2`（`skip-sdk: "true"`）+ `apple-cross-action/actions/package@v2` `.dmg` |
| **Unity iOS** | [`examples/unity-ios-relay.yml`](examples/unity-ios-relay.yml) | Job 1 Linux `game-ci/unity-builder@v4` -> Job 2 `iDroid` `Unity-iPhone` -> `.ipa` |
| **React Native iOS** | [`examples/react-native-ios-relay.yml`](examples/react-native-ios-relay.yml) | Job 1 Linux Node 24 Metro bundle -> Job 2 `prepare-cocoapods: "true"` + `iDroid` -> `.ipa` |
| **Tauri v2 iOS** | [`examples/tauri-v2-ios-relay.yml`](examples/tauri-v2-ios-relay.yml) | Job 1 Linux Rust `edition = "2024"` `aarch64-apple-ios` -> Job 2 `prepare-xcodegen: "true"`（`2.49.1`）-> `.ipa` |
| **Native Shell (`nsh.dev`) iOS + E2E** | [`examples/nsh-ios-relay.yml`](examples/nsh-ios-relay.yml) | Job 1 Linux `apple-cross-action@v2`（`install-nsh: "true"`）-> Job 2 `iDroid` `.ipa` + `boot-and-test@v1` PNG &amp; `.wav` E2E |

```yaml
# 一键复用工作流（.github/workflows/reusable-ios-ipa.yml@v1）：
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

<details><summary><b>免 Xcode 密钥真系统测试（actions/test-binary 与 actions/boot-and-test — 五大 Apple 系统）</b></summary>

两个子 Action **均不需要任何 Xcode 归档或 Apple ID Cookie**，仅通过 HTTP Range 从 Apple 官方 CDN 拉取运行态 IPSW。支持全系列 **5 大系统**：`ios`（`iPhone14,7`、灵动岛 `dynamic-island`、`--app-group`、GPS、剪贴板）、`ipados`（`iPad14,1`）、`watchos`（`Watch7,1`，约 5 GB、`crown DELTA`）、`tvos`（`AppleTV14,1`、`key`）与 `macos`（`MacBookAir10,1`）。声明式逐行 `ui-script` DSL 指令（共 16 条）：底层输入 `tap X Y`、`swipe X1 Y1 X2 Y2`、`hold X Y MS`、`key NAME`、`crown DELTA`、`wait SEC`、`shot NAME.png`、`listen SEC OUT.wav`；高阶视觉与语义 `assert-non-blank`、`assert-shot`、`wait-text`、`tap-text`、`assert-text`、`type`、`open-url`、`dump-ui`。`gpu-record: "true"` 在无物理 GPU 的云端 Runner 上提供虚拟 Metal 渲染桩，适合 UIKit/SwiftUI/CoreAnimation 布局与截屏验证（重度硬件 3D 着色器由虚拟桩接管）。

```yaml
# 1. 真实 Apple 动态库单元测试（Rust、KMP macosArm64Test、Go、C++、Swift）：
- uses: ShintoKosei/xcode-linux-arm-action/actions/test-binary@v1
  with:
    accept-apple-license: "true"
    system: "macos"
    binary-path: "target/aarch64-apple-darwin/debug/deps/my_crate-tests"
    binary-args: "--nocapture"
    dsym-path: "target/aarch64-apple-darwin/debug/deps/my_crate-tests.dSYM"
```

```yaml
# 2. 五端可视化 UI、音频 RMS 非静音校验与 os_log E2E 测试：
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

<details><summary><b>配置 Xcode（模式 A url [推荐首选] / 模式 B xcfetch / 模式 C cache [不推荐兜底]）与 ext4 无头编译参数</b></summary>

本仓库严禁托管或链接任何 Apple 二进制文件。主 Action 执行 `xcodebuild` 时，请从以下三种调用方自备模式中任选其一提供 Xcode：

| 模式 | `toolchain-mode` | 存储位置 | 需要 Apple ID Cookie？ | 需要外部存储桶？ | 适用场景 |
| --- | --- | --- | --- | --- | --- |
| **A（推荐首选）** | `"url"` | 你自有的私有 S3 / Cloudflare R2 `.tar.zst`（`--thin-arm64` 仅 ~1.4 GB、零出口流量费、多仓永久共享、永不过期、全程 **0 次 macOS Runner**） | **否** | 是 | **生产环境与真正 100% 零 Mac CI** |
| **B** | `"xcfetch"` | 使用你的 Apple ID Cookie 在纯 Linux 上从 Apple 获取（`xcfetch-cookies-b64`，用后即毁） | 是 | 否 | 没有存储桶时的纯 Linux 方案 |
| **C（不推荐）** | `"cache"` | 你自己仓库作用域的 GitHub `actions/cache`（由 `actions/seed-xcode-cache` 在 `macos-*` Runner 上播种） | 否 | 否 | 仅作无存储桶时的临时兜底 |

> [!WARNING]
> **不推荐在生产或低频发版仓库使用模式 C（`toolchain-mode: "cache"`）：** 首次播种仍需等待拥挤的 GitHub `macos-*` Runner 队列（违背零 Mac 初衷），且受限于 GitHub Actions 缓存 **7 天无访问自动过期清退**与 **10 GB 仓库总容量驱逐**机制，一旦被驱逐又必须重新排队跑 `macos-*`。配置一次永久有效的 Cloudflare R2 / S3 私有 URL（**模式 A：`"url"`**）综合性价比远高于缓存模式。

**模式 A（推荐首选，100% 零 Mac）**：配合 `actions/stage-ios-sdk@v1` 供 Linux `x86_64` 交叉链接 Job 直拉，主构建 Job 使用 `toolchain-mode: "url"`：

```bash
# 在本机一次性打包（需要编译 .metal 着色器时附加 --include-metal）。
# --thin-arm64 仅对 Xcode 副本中的宿主工具做 lipo 瘦身（绝不触碰 SDK 与 clang 运行时）；
# --emit-ios-sdk 额外输出约 75–90 MB 的独立 iphoneos-sdk.tar.zst 供 Linux 交叉链接 Job 直拉。
bash tools/create-private-xcode-archive.sh \
  --input /Applications/Xcode.app \
  --output xcode-16.2-slim.tar.zst --include-metal --thin-arm64 \
  --emit-ios-sdk iphoneos-sdk.tar.zst
# 仅校验目录结构不打包：
bash tools/create-private-xcode-archive.sh --validate-only /path/to/Xcode.app
```

```yaml
# Linux x86_64 的 KMP/Rust/C 交叉链接 Job（直拉独立 iphoneos-sdk.tar.zst，或流式从 xcode-archive-url 只抽 iOS SDK）：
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
# Linux ARM64 无头 xcodebuild 构建 Job：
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

**模式 C（仅作兜底，受 `macos-*` 队列与 7 天缓存清退限制）**：`actions/seed-xcode-cache@v1`（仅默认分支手动 `workflow_dispatch`，拒绝 `pull_request`）与 `actions/restore-xcode-cache@v1` 仍保留以兼容旧配置。

> **安全与合规边界。** 本 Action 绝不对外发布缓存或归档，也不会附加到 Release（`assets: []`）或跨仓库共享。Xcode 与 Apple SDK 内容仍受 Apple Xcode/SDK 许可协议约束；所有 Action 均强制要求 `accept-apple-license: "true"`，否则立即失败。所有临时归档、解压出的 SDK 与暂存目录都会注册并由 `dist/post.mjs` 无条件擦除（包括在 `ubuntu-24.04` 上单独运行 `stage-ios-sdk` 或 `restore-xcode-cache` 的场景）。

| 推荐无头 `ext4` 参数 | 作用说明 |
| --- | --- |
| `-sdk iphoneos -destination "generic/platform=iOS"` | 指定真机 ARM64 iOS SDK，跳过 USB 真机与 CoreSimulator 检测。 |
| `-skipMacroValidation -skipPackagePluginValidation` | 跳过 Swift Macro 与构建插件交互式弹窗，避免无头 CI 卡死。 |
| `CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=""` | 规避 Linux `ext4` 下 Keychain 与 APFS `chflags` 报错，统一由 Linux `rcodesign` 签名。 |
| `-clonedSourcePackagesDirPath /work/SourcePackages -disableAutomaticPackageResolution -skipPackageUpdates` | 离线复用宿主机 `prepare-swiftpm: "true"` 预解析的 SwiftPM 依赖。 |

</details>

<details><summary><b>上架前 .ipa 预检、崩溃符号化、Linux 直传 TestFlight 与 .tipa / .deb 多格式打包</b></summary>

- **`audit-ipa: "true"`**：自动校验 `Info.plist` 必填键、`PrivacyInfo.xcprivacy`、AppIcon PNG 尺寸（`>= 120px`）、`PlugIns/*.appex` Bundle ID 前缀与权限描述文件一致性，报告写入 `$GITHUB_STEP_SUMMARY`。
- **`dsym-path`**：按降序探测 `llvm-symbolizer`（`21 -> 18`）还原 Darwin 崩溃堆栈与 `.ips` 源码行号并写入 `$GITHUB_STEP_SUMMARY`。
- **`upload-testflight: "true"`**：通过 App Store Connect `.p8` 密钥（`asc-key-id`、`asc-issuer-id`、`asc-private-key`，`finally` 与 `post.mjs` 双重抹除）直接从 Linux 上传 TestFlight。
- **`package-format`**：支持 `"ipa"`（App Store/Ad-Hoc）、`"tipa"`（TrollStore）与 `"deb"`（`deb-scheme` 支持 `"rootless"` `/var/jb/Applications`、`"roothide"` 或 `"standard"` `/Applications`）。

```yaml
- uses: ShintoKosei/xcode-linux-arm-action@v1
  with:
    accept-apple-license: "true"
    xcode-archive-url: ${{ secrets.XCODE_ARCHIVE_URL }}
    command: xcodebuild -project /work/workspace/MyApp.xcodeproj -scheme MyApp -sdk iphoneos -destination "generic/platform=iOS" CODE_SIGNING_ALLOWED=NO build
    app-path: ".build/DerivedData/Build/Products/Release-iphoneos/MyApp.app"
    ipa-output-path: "dist/MyApp.ipa"
    package-format: "ipa" # 或 "tipa" / "deb"（deb-scheme: "rootless"|"roothide"|"standard"）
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

<details><summary><b>本地 CLI（`bin/xcode-linux-arm` 与 `bin/xcode-arm.ps1`）—— ARM64 Linux、Windows on ARM WSL2 与 Rooted Android 16 Termux</b></summary>

- **普通 `x86_64` Windows / Linux**：`ikernel` 需要 `aarch64` 硬件（`audit-ipa`、`upload-testflight`、`visual-diff`、`extract-ipsw-tbd` 四个纯 Python 子命令支持全架构直跑）。交叉编译请本地使用 [`ShintoKosei/apple-cross-action`](https://github.com/ShintoKosei/apple-cross-action)（`apple-cross` / `apple-cross.ps1 --native`），并通过 `apple-cross remote-test` 调度免费云端 `ubuntu-24.04-arm` 跑真系统测试。
- **ARM64 Linux、Windows on ARM（启用 `CONFIG_SECCOMP_FILTER` 的 ARM64 WSL2）与 Rooted Android 16 Termux**：`--work-dir` 必须固定在原生 `ext4`/`f2fs` 分区（如 `~/.cache/xcode-linux-arm/work` 或 Termux 的 `/data/local/tmp/xcode-linux-arm`，严禁 `/mnt/*` DrvFS 或 `/sdcard` FUSE；输入 `.ipa`/二进制与输出 PNG/`.wav` 可放任意目录）。

| 子命令 | 架构支持 | 核心参数与用途说明 |
| --- | --- | --- |
| `stage` | `aarch64` | 在 `ext4` 上装配无头 iDroid 运行时（与可选 Xcode）：`--accept-apple-license`、`--system`、`--device-model`、`--toolchain-mode`、`--work-dir` |
| `run` | `aarch64` | 在已装配的 iDroid Guest 内执行命令：`--work-dir`、`--timeout-minutes`、`-- <cmd...>` |
| `test-binary` | `aarch64` | 免 Xcode 密钥运行 ARM64 macOS/iOS 单测二进制：`--binary-path`、`--system`、`--nano-rootfs`、`--dsym-path` |
| `boot-and-test` | `aarch64` | 启动五大 Apple 系统、执行 16 指令 `ui-script` 并验收画面与音频：`--app-path`、`--ui-script-file`、`--no-inject-ui-probe`、`--verify-non-blank-screen`、`--verify-non-silent-audio` |
| `audit-ipa` | 全架构 | 上架前 `.ipa`/`.tipa` 预检：`&lt;ipa_path&gt;`、`--mobileprovision`、`--json` |
| `upload-testflight` | 全架构 | 通过 ASC API v1 直传 `.ipa` 至 TestFlight：`&lt;ipa_path&gt;`、`--key-id`、`--issuer-id`、`--private-key`、`--platform` |
| `visual-diff` | 全架构 | 零依赖 PNG 防黑屏与 PSNR/熵值/像素差分回归比对：`&lt;actual_png&gt;`、`--baseline`、`--diff-out`、`--max-diff-ratio` |
| `extract-ipsw-tbd` | 全架构 | 免密钥从 `dyld_shared_cache` 提桩合成 `.tbd` v4：`--dyld-cache`、`--sdk-out`、`--framework` |

```bash
# ARM64 Linux / ARM64 WSL2（通过 bin/xcode-linux-arm 调用全部 8 个子命令）：
./bin/xcode-linux-arm stage --accept-apple-license --system ios --work-dir "$HOME/.cache/xcode-linux-arm/work"
./bin/xcode-linux-arm run --work-dir "$HOME/.cache/xcode-linux-arm/work" -- uname -a
./bin/xcode-linux-arm test-binary --accept-apple-license --system macos --nano-rootfs --binary-path ./my_tests
./bin/xcode-linux-arm boot-and-test --accept-apple-license --system ios --app-path ./dist/MyApp.ipa --verify-non-blank-screen --no-inject-ui-probe
./bin/xcode-linux-arm audit-ipa ./dist/MyApp.ipa --json
./bin/xcode-linux-arm upload-testflight ./dist/MyApp.ipa --key-id "$ASC_KEY_ID" --issuer-id "$ASC_ISSUER_ID" --private-key ./AuthKey.p8
./bin/xcode-linux-arm visual-diff ./shot.png --baseline ./golden.png --diff-out ./diff.png
./bin/xcode-linux-arm extract-ipsw-tbd --dyld-cache ./dyld_shared_cache_arm64e --sdk-out ./iPhoneOS.sdk --framework UIKit

# Rooted Android 16 Termux（工作目录固定在 /data/local/tmp ext4/f2fs，严禁 /sdcard FUSE）：
su -c './bin/xcode-linux-arm boot-and-test --accept-apple-license --system ios --work-dir /data/local/tmp/xcode-linux-arm --app-path /sdcard/Download/MyApp.ipa --verify-non-blank-screen'
```

```powershell
# Windows on ARM PowerShell（自动通过 wslpath 转换路径并固定 rootfs 至 WSL2 ext4，x86_64 自动输出姊妹仓引导）：
.\bin\xcode-arm.ps1 boot-and-test --accept-apple-license --system ios --app-path .\dist\MyApp.ipa --verify-non-blank-screen
.\bin\xcode-arm.ps1 audit-ipa .\dist\MyApp.ipa --json
```

</details>

<details><summary><b>完整 Inputs / Outputs 参数速查表（主 Action 与运行测试子 Action）</b></summary>

| Action 入口 | 核心 Inputs（默认值） | 核心 Outputs |
| --- | --- | --- |
| **`ShintoKosei/xcode-linux-arm-action@v1`**（主 Action） | `accept-apple-license`（`"false"`，**必填 `"true"`**）、`toolchain-mode`（`"url"`\|`"xcfetch"`\|`"cache"`）、`xcode-archive-url`、`xcode-archive-path`（cache 模式；缺省回退 `XCODE_CACHE_ARCHIVE_PATH`）、`xcode-archive-sha256`（缺省回退 `XCODE_CACHE_ARCHIVE_SHA256` / `manifest.json`）、`xcode-archive-headers`、`xcfetch-cookies-b64`、`xcode-version`、`ipsw-url`、`cache-ikernel`（`"true"`）、`ikernel-cache-dir`、`rootfs-cache-read-url`、`rootfs-cache-write-url`、`rootfs-cache-headers`、`free-disk-space`（`"true"`）、`prepare-swiftpm`（`"false"`）、`swiftpm-project-dir`（`"."`）、`prepare-cocoapods`（`"false"`）、`prepare-xcodegen`（`"false"`）、`xcodegen-version`（`"2.49.1"`）、`command`、`timeout-minutes`（`"60"`）、`work-dir`（`"/tmp/idroid-work"`）、`app-path`、`ipa-output-path`、`package-format`（`"ipa"`\|`"tipa"`\|`"deb"`）、`deb-scheme`（`"rootless"`\|`"roothide"`\|`"standard"`）、`signer`（`"rcodesign"`\|`"ldid"`\|`"none"`）、`audit-ipa`（`"true"`）、`dsym-path`、`p12-{base64,file,password}`、`mobileprovision-{base64,file}`、`entitlements-path`、`upload-testflight`（`"false"`）、`asc-{key-id,issuer-id,private-key}` | `root`、`ikernel`、`runner`、`guest-workspace`、`ipa-path` |
| **`actions/stage-ios-sdk@v1`**（推荐首选，Linux `x86_64` 或 `aarch64`，0 次 macOS Runner） | `accept-apple-license`、`ios-sdk-archive-url`、`ios-sdk-archive-sha256`、`xcode-archive-url`（流式回退）、`xcode-archive-sha256`、`archive-headers`、`dyld-cache-path`、`frameworks` | `ios-sdk-path`、`clang-rt-ios-path`、`sha256` |
| **`actions/seed-xcode-cache@v1`**（模式 C 兜底，*不推荐*） | `accept-apple-license`、`xcode-path`、`xcode-version`、`thin-arm64`（`"true"`）、`include-metal`（`"false"`）、`emit-ios-sdk`（`"true"`）、`cache-key-prefix`（`"xcode-linux-arm-v1"`） | `slim-cache-key`、`ios-sdk-cache-key`、`xcode-version`、`xcode-build`、`slim-sha256`、`ios-sdk-sha256` |
| **`actions/restore-xcode-cache@v1`**（模式 C 兜底，*不推荐*） | `accept-apple-license`、`component`（`"xcode-slim"`\|`"iphoneos-sdk"`）、`cache-key-prefix`、`xcode-key-suffix`、`fail-on-cache-miss`（`"true"`）、`staging-dir` | `cache-hit`、`archive-path`、`ios-sdk-path`、`clang-rt-ios-path`、`sha256`、`xcode-version` |
| **`actions/test-binary@v1`** | `accept-apple-license`、`binary-path` *（必填）*、`binary-args`、`env-vars`、`dsym-path`、`system`（`"macos"`\|`"ios"`）、`ipsw-url`、`free-disk-space`（`"true"`）、`nano-rootfs`（`"false"`）、`cache-ikernel`、`ikernel-cache-dir`、`rootfs-cache-{read-url,write-url,headers}`、`timeout-minutes`（`"15"`）、`work-dir` | `exit-code`、`log-path`、`symbolicated-summary` |
| **`actions/boot-and-test@v1`** | `accept-apple-license`、`system`（`"ios"`\|`"ipados"`\|`"watchos"`\|`"tvos"`\|`"macos"`）、`device-model`、`dynamic-island`（`"auto"`\|`"always"`\|`"never"`）、`ipsw-url`、`free-disk-space`（`"true"`）、`app-path`、`bundle-id`、`app-groups`、`gpu-record`（`"true"`）、`gps-lat`、`gps-lon`、`clipboard-text`、`inject-ui-probe`（`"true"`）、`ui-script`、`verify-non-blank-screen`（`"false"`）、`blank-screen-max-dominant`（`"0.985"`）、`verify-non-silent-audio`（`"false"`）、`audio-rms-threshold`（`"0.002"`）、`dsym-path`、`output-dir`（`"idroid-test-artifacts"`）、`cache-ikernel`、`ikernel-cache-dir`、`rootfs-cache-{read-url,write-url,headers}`、`timeout-minutes`（`"30"`）、`work-dir` | `screenshot-paths`、`audio-path`、`os-log-path`、`crash-detected`、`symbolicated-summary`、`visual-checks-json` |
| **`actions/cleanup-hook@v1`** | `accept-apple-license`（`"false"`）、`scrub-paths`（`""`） | — *（注册无条件 `dist/post.mjs` 清理钩子）* |

</details>

---

## 许可与合规

本仓库采用 [`GPL-3.0-only`](LICENSE) 开源许可（基于 [`tiann/iDroid`](https://github.com/tiann/iDroid) `GPL-3.0-or-later` 与 [`indygreg/apple-platform-rs`](https://github.com/indygreg/apple-platform-rs) `MPL-2.0`）。不托管、不分发任何 Apple 二进制文件（Release 始终为 `assets: []`）；设置 `accept-apple-license: "true"` 即表示你已知悉并自行承担 Apple macOS/iOS/Xcode 许可协议合规责任，作业结束时 `dist/post.mjs` 会无条件彻底清除 rootfs、Xcode、恢复的缓存归档、解压出的 SDK 与全部签名密钥。
