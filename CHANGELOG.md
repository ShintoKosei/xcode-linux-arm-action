# Changelog

All notable changes to `xcode-linux-arm-action` are documented in this file.

## [v0.1.0]

### English

Initial `GPL-3.0-only` clean-room release of `xcode-linux-arm-action` verified on GitHub-hosted `ubuntu-24.04-arm` (`aarch64`) runners with zero macOS runners and zero Apple binary redistribution.

#### Added
- **Pure Node 24 ESM Action Harness (`action.yml`, `dist/main.mjs`, `dist/post.mjs`)**: Zero npm dependencies, 24 inputs and 5 outputs (`root`, `ikernel`, `runner`, `guest-workspace`, `ipa-path`), plus guaranteed `post.mjs` process-group `SIGKILL`, bind-mount unmount, and recursive secret/work-dir scrubbing.
- **Native ARM64 Linux `tiann/iDroid` Builder (`src/build_idroid.sh`)**: Compiles pinned upstream `tiann/iDroid@1a7bdada05131e92e64c99215f5cbeb6381c6528` Linux ARM64 host binaries (`ikernel` C++20 static ELF and `fwprep` Go >= 1.26 CGO ELF) with CLI probe verification.
- **Selective HTTP Range ZIP64 IPSW Stager (`src/range_zip64.py`, `src/stage_rootfs.py`)**: Pure-stdlib HTTP `206` Range ZIP32/ZIP64 central-directory reader and selective extractor with transient error retries, caller-owned Xcode provisioning (`toolchain-mode: "url"` private `.tar.zst` or `"xcfetch"` authenticated cookies), post-Xcode guest `idroid-dns` compilation/signing, `fwprep job` registration, and headless `launchd.plist` `WindowServer` pruning.
- **Host Pre-Staging & Headless Guest Runner (`src/preflight.py`, `src/prepare_host_deps.py`, `src/run_guest.py`)**: Fail-closed `accept-apple-license` and `aarch64` host guards, Linux ARM64 SwiftPM pre-staging (`/work/SourcePackages`) avoiding Neoverse-N2 `MAP_JIT` APRR `SIGILL`, non-blocking timeout enforcement, and reusable guest `runner` script generation.
- **Linux Native Signing, Packaging & Verification (`src/package_ipa.py`)**: Bundles `<App>.app` into `.ipa`, `.tipa`, or `.deb`, embeds `.mobileprovision`, signs bottom-up via SHA-256-verified `rcodesign` `0.29.0` (or `ldid`), and verifies `MH_MAGIC_64` + `LC_CODE_SIGNATURE` (`0x1d`) Mach-O headers.
- **Private Slim Xcode Helper Tool (`tools/create-private-xcode-archive.sh`)**: Builds and validates caller-owned slim `.tar.zst` Xcode archives (`--validate-only`, `--input`, `--output`, `--include-metal`).
- **Reusable Workflow, CI & Ready-to-Copy Relay Examples**: `.github/workflows/reusable-ios-ipa.yml`, `.github/workflows/ci.yml` (`verify-arm64` + opt-in `xcodebuild-smoke`), `tests/fixtures/SmokeSwiftUIApp`, `examples/kmp-compose-ios-relay.yml` (paired with `ShintoKosei/macos-cross-action`), `examples/flutter-ios-relay.yml`, `examples/swiftui-ios.yml`, and bilingual documentation (`README.md`, `README.zh-CN.md`).

### 简体中文

`xcode-linux-arm-action` 首个 `GPL-3.0-only` 洁净室正式版本，已在 GitHub 托管的 `ubuntu-24.04-arm` (`aarch64`) Runner 上完整验证——零 macOS Runner 依赖，零 Apple 二进制分发。

#### 新增
- **纯 Node 24 ESM Action 入口与兜底清理（`action.yml`、`dist/main.mjs`、`dist/post.mjs`）**：零 npm 依赖，完整支持 24 项输入与 5 项输出（`root`、`ikernel`、`runner`、`guest-workspace`、`ipa-path`）；`dist/post.mjs` 兜底终止残留进程组、卸载挂载并彻底清除所有临时密钥与工作目录。
- **ARM64 Linux 原生 `tiann/iDroid` 构建脚本（`src/build_idroid.sh`）**：从固定上游 commit `tiann/iDroid@1a7bdada05131e92e64c99215f5cbeb6381c6528` 原生编译 Linux ARM64 宿主机可执行文件 `ikernel`（C++20 静态 ELF）与 `fwprep`（Go >= 1.26 CGO ELF）并执行 CLI 自检。
- **HTTP Range ZIP64 按需拉取与无头 Rootfs 装配（`src/range_zip64.py`、`src/stage_rootfs.py`）**：纯标准库 HTTP `206` Range ZIP32/ZIP64 选择性解压与自动重试，支持调用方自备 `url` 私有 `.tar.zst` 或 `xcfetch` 会话 Cookie 两种 Xcode 配置模式，以及 Xcode 解压后的 guest `idroid-dns` 编译签名、`fwprep job` 注册与无头 `launchd.plist` 裁剪。
- **预检、宿主机 SwiftPM 预解析与无头执行器（`src/preflight.py`、`src/prepare_host_deps.py`、`src/run_guest.py`）**：严格校验 `accept-apple-license` 与 `aarch64` 架构，支持宿主机预解析 SwiftPM 至 `/work/SourcePackages` 以规避 Neoverse-N2 缺少 `MAP_JIT` APRR 寄存器导致的 `SIGILL`，并提供非阻塞超时控制与可复用 `runner` 脚本。
- **Linux 原生签名、打包与 Mach-O 校验（`src/package_ipa.py`）**：支持 `.ipa` / `.tipa` / `.deb` 打包、自动嵌入 `.mobileprovision`、使用 SHA-256 强校验的 `rcodesign` `0.29.0`（或 `ldid`）自底向上签名，并校验 `MH_MAGIC_64` 与 `LC_CODE_SIGNATURE` (`0x1d`)。
- **私有精简 Xcode 归档脚本（`tools/create-private-xcode-archive.sh`）**：协助用户在本地制作与校验私有精简 `.tar.zst` Xcode 归档（`--validate-only`、`--input`、`--output`、`--include-metal`）。
- **可复用工作流、CI 与多框架接力模板**：提供 `.github/workflows/reusable-ios-ipa.yml`、`.github/workflows/ci.yml`、`tests/fixtures/SmokeSwiftUIApp`、`examples/kmp-compose-ios-relay.yml`（联动 `ShintoKosei/macos-cross-action`）、`examples/flutter-ios-relay.yml`、`examples/swiftui-ios.yml` 及中英双语文档。
