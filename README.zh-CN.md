# xcode-linux-arm-action

[![CI](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml/badge.svg)](https://github.com/ShintoKosei/xcode-linux-arm-action/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ShintoKosei/xcode-linux-arm-action?include_prereleases&sort=semver)](https://github.com/ShintoKosei/xcode-linux-arm-action/releases)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-ubuntu--24.04--arm%20%7C%20ARM64%20Linux%20%2F%20WSL2-purple.svg)](#架构概览与-ubuntu-2404-arm-硬件要求)

[English](README.md) | 简体中文

在 GitHub 托管的 **`ubuntu-24.04-arm` (`aarch64`)** Runner 上基于 [`tiann/iDroid`](https://github.com/tiann/iDroid) 无头运行 `xcodebuild`，并在 Linux 原生环境使用 [`rcodesign`](https://github.com/indygreg/apple-platform-rs) 或 `ldid` 完成 `.ipa` / `.tipa` / `.deb` 签名与打包——**零 macOS Runner 依赖**，**零 Apple 二进制分发**。

> **配套仓库 — [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action)（`Apache-2.0`）：** 如果需要在 `x86_64` `ubuntu-24.04` / WSL2 上交叉编译打包原生 macOS `.app`/`.dmg`，或在移交 `xcode-linux-arm-action` 前满速预编译链接 KMP / Compose Multiplatform `iosArm64` `.framework`，请配合 [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action) 使用（详见 [`examples/kmp-compose-ios-relay.yml`](./examples/kmp-compose-ios-relay.yml)）。

---

## 架构概览与 `ubuntu-24.04-arm` 硬件要求

`xcode-linux-arm-action` 通过 `tiann/iDroid` 的 `ikernel` 兼容层直接在 Linux ARM64 上运行 Apple ARM64 Mach-O 工具链（无需 QEMU CPU 模拟）：

```text
GitHub Actions Runner (ubuntu-24.04-arm, aarch64)
 ├── 1. 预检与磁盘空间清理
 │    ├── 强制校验 accept-apple-license == "true"（未显式同意即刻失败）
 │    ├── 强制校验 aarch64 主机架构（x86_64 主机直接快速报错退出）
 │    └── 清理 Runner 预装大型组件（dotnet、android、ghc、CodeQL）
 ├── 2. 构建 iDroid ARM64 运行时 & 按需拉取 IPSW Rootfs
 │    ├── 从固定 commit 编译 ARM64 Linux 版 ikernel 与 fwprep（及可选 guest idroid-dns）
 │    ├── 通过 HTTP Range ZIP64 精准拉取所需 macOS rootfs 条目
 │    ├── 同步宿主机 CA 证书与 HTTP(S)_PROXY 代理环境变量
 │    └── 将 $GITHUB_WORKSPACE 绑定挂载至 /work/workspace
 ├── 3. 私有 Xcode 工具链配置（仅限调用方自备）
 │    ├── toolchain-mode: "url"     -> 流式拉取调用方私有 R2/S3 .tar.zst 归档
 │    └── toolchain-mode: "xcfetch" -> 使用调用方 Apple ID 会话 cookies 拉取
 ├── 4. 可选 Linux 宿主机依赖预解析
 │    └── prepare-swiftpm: "true"   -> 在宿主机预解析 SwiftPM 至 /work/SourcePackages
 ├── 5. 无头 Guest 构建（setsid ikernel）
 │    └── 注入 ext4/无头推荐参数及 CODE_SIGNING_ALLOWED=NO 执行 xcodebuild
 ├── 6. Linux 原生签名、打包与 Mach-O 校验
 │    ├── 组装 Payload/<App>.app -> .ipa（或 .tipa / .deb）
 │    ├── 嵌入 .mobileprovision 并通过 rcodesign（或 ldid）自底向上签名
 │    └── 校验产物 Mach-O MH_MAGIC_64 与 LC_CODE_SIGNATURE (0x1d)
 └── 7. 兜底清理（dist/post.mjs）
      └── 强制 SIGKILL 残留 ikernel/launchd 进程组并彻底清除所有密钥与临时目录
```

> **为什么必须使用 `ubuntu-24.04-arm` (`aarch64`)：** `ikernel` 依赖 Linux ARM64 硬件直接执行 ARM64 Darwin 二进制。在 `ubuntu-24.04` (`x86_64`) 上运行会在预检阶段直接拦截并给出明确提示。

---

## 快速开始

### 方式一：直接调用 Action

```yaml
jobs:
  build-ios:
    runs-on: ubuntu-24.04-arm
    steps:
      - uses: actions/checkout@v7

      - name: 在 Linux ARM64 上构建并签名 iOS IPA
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

### 方式二：一键调用可复用工作流（Reusable Workflow）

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

## 配置私有 Xcode 工具链（零 Apple 二进制分发）

本仓库**严禁**托管、镜像或链接任何公开的 Xcode 压缩包或 Apple 二进制文件。调用方必须通过以下两种自备方式之一提供 Xcode：

### 模式 A（推荐）：`toolchain-mode: "url"` — 自建私有 R2 / S3 精简归档

在本地一次性将 Xcode 精简打包为 `.tar.zst` 并上传到你自己的**私有** Cloudflare R2、AWS S3 或 MinIO 存储桶，可避免每次 CI 解压 `.xip`，启动速度最快、稳定性最高。

1. **使用内置工具生成精简 Xcode 归档**：

   ```bash
   # 从本机已安装的 Xcode.app（或已解压的 Xcode .xip）打包
   bash tools/create-private-xcode-archive.sh \
     --input /Applications/Xcode.app \
     --output xcode-16.2-slim.tar.zst

   # 可选：如果项目需要编译 .metal 着色器，可附加 --include-metal
   bash tools/create-private-xcode-archive.sh \
     --input /Applications/Xcode.app \
     --output xcode-16.2-slim.tar.zst \
     --include-metal
   ```

   也可仅校验已解压的 Xcode 目录结构而不打包：

   ```bash
   bash tools/create-private-xcode-archive.sh --validate-only /path/to/Xcode.app
   ```

   脚本会自动验证 `Contents/Info.plist`、`Contents/Developer/Toolchains/XcodeDefault.xctoolchain`、`iPhoneOS*.sdk` 与 `MacOSX*.sdk`，剔除体积庞大的模拟器运行时与无关平台，使用 `zstd` 压缩并输出 SHA-256 校验值。

2. **上传至你的私有对象存储**（Cloudflare R2 / AWS S3 / Backblaze B2）：

   ```bash
   aws s3 cp xcode-16.2-slim.tar.zst s3://my-private-ci-bucket/xcode/xcode-16.2-slim.tar.zst
   ```

3. **在仓库中配置 Secrets**：
   - `XCODE_ARCHIVE_URL`：私有对象下载 URL 或预签名地址。
   - `XCODE_ARCHIVE_SHA256`：`tools/create-private-xcode-archive.sh` 输出的 SHA-256。
   - `XCODE_ARCHIVE_HEADERS` *（可选）*：按行分隔的鉴权请求头（如 `Authorization: Bearer <token>` 或 Cloudflare Access Service Token 请求头）。

### 模式 B：`toolchain-mode: "xcfetch"` — Apple Developer 会话 Cookie 模式

如果不使用私有对象存储，可通过 `toolchain-mode: "xcfetch"` 配合你自己的 Apple Developer 登录态 Cookie 直接从官方下载并解压 `.xip`（底层调用 `lbr77/xcfetch` + `saagarjha/unxip`）：

1. 在本地使用 `xcfetch` 获取 Apple Developer 会话 `cookies.json`。
2. 进行 Base64 编码并存入仓库 Secret `XCFETCH_COOKIES_B64`：

   ```bash
   base64 -w0 cookies.json
   ```

3. 在工作流中启用：

   ```yaml
   with:
     accept-apple-license: "true"
     toolchain-mode: "xcfetch"
     xcfetch-cookies-b64: ${{ secrets.XCFETCH_COOKIES_B64 }}
     xcode-version: "16.2"
   ```

`cookies.json` 仅在下载解压阶段短暂落盘，解压后立即删除，并已注册到 `dist/post.mjs` 兜底清理清单中（即使任务失败或被取消也会确保抹除）。

---

## `ext4` / 无头 `xcodebuild` 关键参数说明

在 Linux `ext4` 上的 `iDroid` 环境中，不存在 macOS WindowServer、Keychain 守护进程，也不支持 APFS 的 `chflags` 与签名扩展属性语义。因此建议始终为 `xcodebuild` 传入以下参数，并交由 Linux 原生 `rcodesign` 完成最终签名：

| 参数 / 构建变量 | 作用说明 |
| :--- | :--- |
| `-sdk iphoneos` | 指定构建真机 ARM64 iOS 目标而非模拟器。 |
| `-destination "generic/platform=iOS"` | 无头通用设备目标，避免检测 USB 真机或 CoreSimulator。 |
| `-skipMacroValidation` | 跳过 Swift Macro 交互式信任弹窗，防止无头 CI 卡死。 |
| `-skipPackagePluginValidation` | 跳过 SwiftPM 构建插件交互式信任弹窗。 |
| `CODE_SIGNING_ALLOWED=NO` | 关闭 Xcode 内部 `codesign` 阶段，彻底规避 Linux `ext4` 下 APFS `chflags` 与 Keychain 报错。 |
| `CODE_SIGNING_REQUIRED=NO` | 防止 guest Keychain 缺少开发者证书时导致构建中止。 |
| `CODE_SIGN_IDENTITY=""` | 清空工程默认签名身份配置。 |
| `-clonedSourcePackagesDirPath /work/SourcePackages` | 配合 `prepare-swiftpm: "true"` 直接使用 Linux 宿主机预解析好的 SwiftPM 源码包。 |
| `-disableAutomaticPackageResolution -skipPackageUpdates` | 让 `xcodebuild` 在离线模式下复用依赖，避免在 `ikernel` 内运行重型 SwiftPM 清单解析。 |

### Linux 原生签名与打包（`rcodesign` / `ldid`）

`xcodebuild` 编译出 `<App>.app` 后，`src/package_ipa.py` 会在 **Linux ARM64 宿主机** 上完成后续处理：

- 自动将 `mobileprovision-base64` / `mobileprovision-file` 嵌入 `<App>.app/embedded.mobileprovision`。
- 使用经过 SHA-256 强校验的 `rcodesign`（`apple-codesign/0.29.0`，`aarch64-unknown-linux-musl`）对嵌套 `.dylib`、`.framework`、`.appex` 及主 `.app` **自底向上**签名——默认支持 Ad-hoc 签名，也可传入 `.p12` + `entitlements-path` 完成正式证书签名。
- 将 `Payload/<App>.app` 打包为 `.ipa`、`.tipa`（TrollStore）或 `.deb`。
- 内置纯 Python Mach-O 校验器，验证最终产物具备有效的 `MH_MAGIC_64` 头与 `LC_CODE_SIGNATURE` (`0x1d`) 加载命令。

---

## Neoverse-N2 缺少 `MAP_JIT` APRR 与多框架接力工作流

GitHub 的 `ubuntu-24.04-arm` Runner 采用 ARM Neoverse-N2 处理器，**不支持 Apple Silicon 专有的 `MAP_JIT` APRR (`S3_6_C15_C1_5`) 寄存器**。在 `ikernel` 内运行依赖 APRR 进行 W^X JIT 切换的 Darwin 进程（如 **JVM / Gradle**、**Node/V8 JIT** 或**复杂 SwiftPM 清单求值**）可能触发 `SIGILL`。

本项目通过以下两套机制彻底规避该限制：

1. **SwiftUI / 原生 iOS（`prepare-swiftpm: "true"`）：** 先在 Linux ARM64 宿主机原生解析 SwiftPM 依赖与二进制 `.xcframework` 至 `/work/SourcePackages`，随后在 `iDroid` 内离线运行 `xcodebuild`。参考 [`examples/swiftui-ios.yml`](./examples/swiftui-ios.yml)。
2. **KMP / Compose Multiplatform 双 Job 零 Mac 接力（`macos-cross-action` + `xcode-linux-arm-action`）：**
   - **Job 1 (`ubuntu-24.04`, `x86_64`)：** 使用 `ShintoKosei/macos-cross-action/actions/setup@v1`（提供 `iPhoneOS.sdk`）与 `ShintoKosei/macos-cross-action/actions/setup-kotlin-native@v1`（`targets: "ios_arm64"`），在 Linux 原生 JVM + LLVM `ld64.lld` 下满速编译并链接 `ComposeApp.framework`。
   - **Job 2 (`ubuntu-24.04-arm`, `aarch64`)：** 下载预链接好的 `.framework`，在 `iDroid` 内以 `SKIP_GRADLE_BUILD=YES` 编译 `iosApp.xcodeproj`（全程不在 `ikernel` 内启动 JVM），并在 Linux 上用 `rcodesign` 签出 `.ipa`。
   - 开箱即用模板：[`examples/kmp-compose-ios-relay.yml`](./examples/kmp-compose-ios-relay.yml)。
3. **Flutter 双 Job 接力：** Job 1 在原生 Linux 完成 `flutter pub get` 与资源包构建，Job 2 在 `iDroid` 内归档 `Runner.app` 并在 Linux 上签名导出 `Runner.ipa`。参考 [`examples/flutter-ios-relay.yml`](./examples/flutter-ios-relay.yml)。

---

## 在 Windows (WSL2) 与本地 Linux 上运行说明

由于 `tiann/iDroid` 的 `ikernel` 直接在 Linux 内核上执行 ARM64 Darwin 二进制（无 CPU 指令模拟），本地运行能力取决于宿主机 CPU 架构：

### 普通 x86_64 Windows (WSL2) 与 x86_64 Linux 主机

`ikernel` **无法**在 `x86_64` 硬件上运行（预检会直接报错退出）。在普通 `x86_64` Windows WSL2 或 `x86_64` Linux 开发机上：

- 在 Ubuntu 24.04 WSL2 中使用 [`ShintoKosei/macos-cross-action`](https://github.com/ShintoKosei/macos-cross-action)（`bin/macos-cross`）直接在本地编译打包 macOS `.app`/`.dmg`，或满速预编译链接 KMP / Compose Multiplatform 的 `iosArm64` `.framework`。
- 将最终的 `xcodebuild` 编译与 iOS `.ipa` 打包交由 GitHub 免费云端 **`ubuntu-24.04-arm`** Runner 执行（参考 [`examples/kmp-compose-ios-relay.yml`](./examples/kmp-compose-ios-relay.yml)）。

### Windows on ARM（ARM64 WSL2）与本地 ARM64 Linux 主机（`aarch64`）

在 **Windows on ARM**（如搭载 Snapdragon X Elite 且 WSL2 内核已启用 `CONFIG_SECCOMP_FILTER` 的 ARM64 Ubuntu 24.04 WSL2）或**本地 ARM64 Linux 主机（`aarch64`）**上，可直接运行完整流程（`ikernel` + `fwprep` + 无头 `xcodebuild` + `rcodesign`）：

- **务必使用原生 Linux `ext4` 分区**（例如 `~/work` 与 `/tmp/idroid-work`）存放 `iDroid` rootfs、解压后的 Xcode 与构建工作区——**严禁使用 `/mnt/*`（DrvFS / 9p）**，否则会破坏 macOS 大小写敏感性、Apple `.framework/Versions/Current` 符号链接以及挂载/chroot 行为。
- 确认 `uname -m` 输出为 `aarch64` 且内核已开启 seccomp 过滤支持（`grep -E '^Seccomp:' /proc/self/status` 或 `zgrep CONFIG_SECCOMP_FILTER /proc/config.gz`），随后即可本地编译 `ikernel` 与 `fwprep`：

  ```bash
  bash src/build_idroid.sh --work-dir "$HOME/.cache/idroid-work" --out-dir "$HOME/.cache/idroid-work/bin"
  ```

- 在 `ext4` 上由 `rcodesign` 完成签名与校验后，再将最终 `.ipa` 产物拷贝至 Windows 挂载目录（如 `/mnt/c/...`）。

---

## Action 参数与输出参考

### Inputs

| 参数名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `accept-apple-license` | `"false"` | **必填（`"true"`）。** 显式确认同意 Apple macOS 与 Xcode 许可协议，否则预检直接失败。 |
| `toolchain-mode` | `"url"` | Xcode 获取模式：`"url"`（私有 `.tar.zst`）或 `"xcfetch"`（Apple ID 会话 cookies）。 |
| `xcode-archive-url` | `""` | 私有精简 Xcode `.tar.zst` 下载地址（`toolchain-mode: "url"`）。 |
| `xcode-archive-sha256` | `""` | 可选，用于校验 Xcode 归档完整性的 SHA-256 十六进制摘要。 |
| `xcode-archive-headers` | `""` | 可选，下载 `xcode-archive-url` 时附加的按行分隔 HTTP 请求头。 |
| `xcfetch-cookies-b64` | `""` | Base64 编码的 `xcfetch` `cookies.json`（`toolchain-mode: "xcfetch"`）。 |
| `xcode-version` | `""` | 可选，`xcfetch` 模式下的 Xcode 版本号（例如 `"16.2"`）。 |
| `ipsw-url` | `""` | 可选，自定义覆盖 Apple 官方 macOS Restore `.ipsw` 地址。 |
| `free-disk-space` | `"true"` | 准备环境前释放 Runner 磁盘空间。 |
| `prepare-swiftpm` | `"false"` | 在 Linux ARM64 宿主机预解析 SwiftPM 依赖至 `/work/SourcePackages`。 |
| `swiftpm-project-dir` | `"."` | 包含 `Package.swift` 或 `.xcodeproj` 的项目目录。 |
| `command` | `""` | 在无头 `iDroid` guest 环境中执行的 Shell 命令。 |
| `timeout-minutes` | `"60"` | guest 命令执行超时时长（分钟）。 |
| `work-dir` | `"/tmp/idroid-work"` | Linux 宿主机上存放 `iDroid`、rootfs 及临时构建文件的工作目录。 |
| `app-path` | `""` | 待签名打包的 `.app` 路径（宿主机路径或工作区相对路径）。 |
| `ipa-output-path` | `""` | 输出的 `.ipa`、`.tipa` 或 `.deb` 文件路径。 |
| `package-format` | `"ipa"` | 打包格式：`"ipa"`、`"tipa"` 或 `"deb"`。 |
| `signer` | `"rcodesign"` | Linux 端代码签名后端：`"rcodesign"`、`"ldid"` 或 `"none"`。 |
| `p12-base64` | `""` | Base64 编码的 PKCS#12 (`.p12`) 签名证书。 |
| `p12-file` | `""` | 本地 `.p12` 签名证书文件路径。 |
| `p12-password` | `""` | `.p12` 证书密码。 |
| `mobileprovision-base64` | `""` | Base64 编码的 `.mobileprovision` 描述文件。 |
| `mobileprovision-file` | `""` | 本地 `.mobileprovision` 文件路径。 |
| `entitlements-path` | `""` | 可选，签名时使用的 entitlements `.plist` 路径。 |

### Outputs

| 输出名 | 说明 |
| :--- | :--- |
| `root` | 已准备好的 `iDroid` guest 根文件系统路径。 |
| `ikernel` | 已编译的 ARM64 Linux `ikernel` 可执行文件路径。 |
| `runner` | 生成的可复用 guest 命令执行脚本路径。 |
| `guest-workspace` | guest 内可见的工作区挂载路径（`/work/workspace`）。 |
| `ipa-path` | 已签名并校验通过的 `.ipa`、`.tipa` 或 `.deb` 产物路径。 |

### 兜底清理机制（`dist/post.mjs`）

无论构建成功、失败还是被手动取消，`dist/post.mjs` 均会可靠执行：终止任何残留的 `ikernel` / `launchd` 进程组，并递归删除临时工作目录、临时 rootfs/Xcode、`.p12` 证书、`.mobileprovision`、密码文件与 `xcfetch` `cookies.json`。

---

## 许可协议、署名与合规声明

- **开源协议：** 本项目采用 **GNU General Public License v3.0 only (`GPL-3.0-only`)** 许可协议，详见 [`LICENSE`](./LICENSE)。
- **上游署名：** 本项目基于 [`tiann/iDroid`](https://github.com/tiann/iDroid)（`GPL-3.0-or-later`）构建，Linux 端签名能力使用 [`indygreg/apple-platform-rs`](https://github.com/indygreg/apple-platform-rs)（`rcodesign`，`MPL-2.0`）。
- **零 Apple 二进制分发 / DMCA 合规：** 本仓库不包含也不分发任何 Apple 专有软件、SDK、macOS rootfs 或 Xcode 压缩包。使用者必须通过个人 Apple Developer 账号或自建私有存储独立获取相关工具链。
- **Apple 最终用户许可协议（EULA）：** 使用 macOS 系统组件与 Xcode 须遵守 Apple macOS 与 Xcode 软件许可协议（包含 Apple 品牌硬件相关条款）。将 `accept-apple-license` 设为 `"true"` 即表示你已知悉并自行承担在你所部署环境中的协议合规责任。
