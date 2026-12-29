# Changelog

All notable changes to `xcode-linux-arm-action` are documented in this file.

## [v1.4.0] - 2026-12-30

### English

Syncs `xcode-linux-arm-action` with companion **`ShintoKosei/apple-cross-action@v2`** (`v2.0.0`, 5 non-Mac host platforms, 14 languages, pure-Rust/WASI `apple-cross-core`), adds local CLI `--no-inject-ui-probe` parity, upgrades all relay examples to `@v2` (including `<1s` `skip-sdk` fast-path signing for Flutter macOS Desktop), and closes documentation, Issue Template, and `SECURITY.md` errata.

#### Added & Changed
- **Local CLI `boot-and-test --no-inject-ui-probe` Parity (`src/local_cli.py`, `tests/test_v130_uitree_probe_ipa.py`)**: Exposed `--no-inject-ui-probe` on `boot-and-test` (`inject_ui_probe=not args.no_inject_ui_probe`) with unit tests covering both default `True` and opt-out `False`.
- **Cross-Repo Relay Examples Upgraded to `apple-cross-action@v2` (`examples/*.yml`)**: Upgraded all `ShintoKosei/apple-cross-action/...` workflow references from `@v1` to `@v2`, added explicit `ipa-out: dist-ios/MyApp-arm64.ipa` alignment in `examples/zero-secret-fullstack-swiftui-e2e.yml`, enabled `skip-sdk: "true"` (`<1s` pure-Rust fast path) in `examples/flutter-macos-desktop.yml`, and marked `APPLE_SDK_ARCHIVE_URL`/`SHA256` as optional on `examples/nsh-ios-relay.yml` & `examples/tauri-v2-ios-relay.yml`.
- **Issue Templates, `SECURITY.md` & Reference Documentation Overhaul (`.github/ISSUE_TEMPLATE/*.yml`, `SECURITY.md`, `README.md`, `README.zh-CN.md`, `CHANGELOG.md`)**:
  - Updated Issue Templates & `SECURITY.md` for `apple-cross-action`, `Rooted Android 16 Termux`, `cache` / zero-Xcode (`test-binary` & `boot-and-test`) modes, and ephemeral `.p8` key teardown scrubbing.
  - Completed bilingual `README.md` & `README.zh-CN.md` reference tables (`stage-ios-sdk` `dyld-cache-path`/`frameworks`, `test-binary` `free-disk-space`/`nano-rootfs`, `boot-and-test` `free-disk-space`/`inject-ui-probe`/`verify-non-blank-screen`/`blank-screen-max-dominant`/`visual-checks-json`, and `actions/cleanup-hook@v1`), fixed `ipados` default model (`iPad14,1`), listed all 16 declarative `ui-script` DSL commands, documented all 8 local CLI subcommands (`bin/xcode-linux-arm` & `bin/xcode-arm.ps1` + Rooted Android 16 Termux), and corrected `v1.2.0` visual-regression & `ui-script` DSL terminology.

### 简体中文

同步对接姊妹仓 **`ShintoKosei/apple-cross-action@v2`**（`v2.0.0`、5 大非 Mac 宿主平台、14 门语言与纯 Rust/WASI `apple-cross-core`），补齐本地 CLI `--no-inject-ui-probe` 参数、将全部接力示例升级至 `@v2`（含 Flutter macOS 桌面端 `<1s` `skip-sdk` 纯 Rust 快路径），并清零文档、Issue 模板与 `SECURITY.md` 勘误。

#### 新增与变更
- **本地 CLI `boot-and-test --no-inject-ui-probe` 对齐（`src/local_cli.py`、`tests/test_v130_uitree_probe_ipa.py`）**：为 `boot-and-test` 补接 `--no-inject-ui-probe` 参数（`inject_ui_probe=not args.no_inject_ui_probe`）并补齐默认 `True` 与禁用 `False` 单测覆盖。
- **跨仓接力示例全面升级至 `apple-cross-action@v2`（`examples/*.yml`）**：将全部 `ShintoKosei/apple-cross-action/...` 引用升为 `@v2`；在 `examples/zero-secret-fullstack-swiftui-e2e.yml` 补齐 `ipa-out: dist-ios/MyApp-arm64.ipa` 与 Job 2 对齐；在 `examples/flutter-macos-desktop.yml` 启用 `skip-sdk: "true"` 纯 Rust `<1s` 快路径；在 `examples/nsh-ios-relay.yml` 与 `examples/tauri-v2-ios-relay.yml` 将 `APPLE_SDK_ARCHIVE_URL`/`SHA256` 降标为可选。
- **Issue 模板、`SECURITY.md` 与双语文档全面勘误（`.github/ISSUE_TEMPLATE/*.yml`、`SECURITY.md`、`README.md`、`README.zh-CN.md`、`CHANGELOG.md`）**：
  - 同步 Issue 模板与 `SECURITY.md` 至 `apple-cross-action`，补入 `Rooted Android 16 Termux`、`cache` / 免 Xcode（`test-binary` 与 `boot-and-test`）模式及 `.p8` 临时私钥擦除说明。
  - 补全双语 `README.md` 与 `README.zh-CN.md` 参数速查表（`stage-ios-sdk`、`test-binary`、`boot-and-test` 全量新增输入输出及 `actions/cleanup-hook@v1`）、修正 `ipados` 默认机型为 `iPad14,1`、补齐 16 条声明式 `ui-script` DSL 指令、重写 8 子命令本地 CLI（`bin/xcode-linux-arm` 与 `bin/xcode-arm.ps1` + Rooted Android 16 Termux 用法），并修正 `v1.2.0` 视觉比对与 `ui-script` DSL 表述。

## [v1.3.0] - 2026-12-28

### English

Adds **zero-Xcode in-process UI & accessibility tree probe dylib injection** and **direct `.ipa` / `.tipa` / `.app.zip` hot-testing** without modifying application source code.

#### Added
- **In-Process UI Tree Probe (`src/guest_uitree_probe.c` -> `idroid-uitree-probe.dylib`)**: Zero-Xcode C/ObjC runtime probe exporting live guest UI and accessibility hierarchies to power `wait-text`, `tap-text`, `assert-text`, and `dump-ui` inside headless Apple guests.
- **Pure-Python Mach-O `LC_LOAD_WEAK_DYLIB` Injector (`src/runtime_testing.py`)**: Adds `inject_macho_load_weak_dylib()` and `compile_and_inject_guest_uitree_probe()` preserving `LC_CODE_SIGNATURE` as the final load command for clean `rcodesign` re-signing, with `DYLD_INSERT_LIBRARIES` fallback when header padding is full.
- **`inject-ui-probe` Input & Root `.app.zip` Extraction (`actions/boot-and-test/action.yml`, `src/runtime_testing.py`)**: Exposes `inject-ui-probe` (default `true`) and extends archive extraction to support `.tipa` and root `<App>.app/` `.app.zip` bundles alongside `Payload/<App>.app/`.

### 简体中文

新增**零 Xcode、零改代码的进程内 UI 与无障碍树实时探针注入**，以及**成品 `.ipa` / `.tipa` / `.app.zip` 直接热测**能力。

#### 新增
- **进程内 UI 树实时探针（`src/guest_uitree_probe.c` -> `idroid-uitree-probe.dylib`）**：零 Xcode 交叉编译的 C/ObjC 动态库，在无头 Guest 内实时导出界面与无障碍树，直接驱动 `wait-text`、`tap-text`、`assert-text` 与 `dump-ui`。
- **纯 Python Mach-O `LC_LOAD_WEAK_DYLIB` 注入器（`src/runtime_testing.py`）**：新增 `inject_macho_load_weak_dylib()` 与 `compile_and_inject_guest_uitree_probe()`，严格保持 `LC_CODE_SIGNATURE` 位于最后一个 Load Command 以确保 `rcodesign` 无损重签，头空间不足时自动回退至 `DYLD_INSERT_LIBRARIES`。
- **`inject-ui-probe` 开关与直解 `<App>.app/` 归档（`actions/boot-and-test/action.yml`、`src/runtime_testing.py`）**：新增 `inject-ui-probe` 输入（默认 `true`），并支持直接解包测试 `.tipa` 与不含 `Payload/` 前缀的 `.app.zip` 包。

## [v1.2.0] - 2026-12-28

### English

Adds the **Visual Regression Engine**, **Semantic UI E2E Automation**, **Zero-Secret IPSW `dyld_shared_cache` TBD v4 Extractor**, and **Rooted Android Termux host support** — closing the full loop from zero-Xcode SwiftUI builds to headless iOS runtime verification on ARM64 Linux and Android.

#### Added
- **Visual Regression Engine (`src/visual_regression.py`)**: Pure-Python PNG PSNR / entropy & pixel-diff engine with golden-baseline comparison, diff-heatmap generation, and configurable threshold gating in `actions/boot-and-test`.
- **Semantic UI E2E Automation (`actions/boot-and-test`, `src/guest_boot_helper.c`, `src/runtime_testing.py`)**: Declarative line-oriented ui-script DSL execution (accessibility tap, text assertion, wait, and screenshot capture) inside headless iOS guests.
- **Zero-Secret IPSW `dyld_shared_cache` TBD v4 Extractor (`src/ipsw_tbd_extractor.py`, `actions/stage-ios-sdk`)**: Clean-Room pure-Python extractor emitting linker-ready `.tbd` v4 symbol stubs from local iOS caches with zero redistribution.
- **Rooted Android Termux Support & Windows Launcher (`src/build_idroid.sh`, `bin/xcode-arm.ps1`, `bin/xcode-linux-arm`)**: Adds rooted Termux host detection, PowerShell AST-verified launcher with `x86_64` signposting, and `examples/zero-secret-fullstack-swiftui-e2e.yml`.

### 简体中文

新增**视觉回归比对引擎**、**语义化 UI 自动化 E2E**、**零密钥 IPSW `dyld_shared_cache` TBD v4 提取器**与 **Root Android Termux 宿主支持**，打通零 Xcode SwiftUI 编译到无头 iOS 运行时验收的完整闭环。

#### 新增
- **视觉回归引擎（`src/visual_regression.py`）**：纯 Python PNG PSNR / 熵值与像素差分比对，支持基准图校验、热力差分图输出及可配置阈值门禁。
- **语义化 UI E2E 自动化（`actions/boot-and-test`、`src/guest_boot_helper.c`、`src/runtime_testing.py`）**：支持在无头 iOS Guest 内执行声明式逐行 `ui-script` DSL（UI 点击、文本断言、等待与截屏脚本）。
- **零密钥 IPSW `dyld_shared_cache` TBD v4 提取器（`src/ipsw_tbd_extractor.py`、`actions/stage-ios-sdk`）**：洁净室纯 Python 从本地缓存生成 `.tbd` v4 符号存根，零二进制再分发。
- **Root Android Termux 支持与 Windows 启动器（`src/build_idroid.sh`、`bin/xcode-arm.ps1`、`bin/xcode-linux-arm`）**：补齐 Termux 宿主适配、通过 AST 校验的 PowerShell 启动器（含 `x86_64` 引导）及完整示例 `examples/zero-secret-fullstack-swiftui-e2e.yml`。

## [v1.1.2] - 2026-12-27

### English

Fixes 4 headless iOS 27 `.ipa` installation, code-signing, launch, and diagnostic issues in `actions/boot-and-test` (`src/guest_boot_helper.c` and `src/runtime_testing.py`):

#### Fixed
- **iOS 27 MobileContainerManager class & 3-arg CS info signature (`src/guest_boot_helper.c`)**: Probe `MCMAppContainer` first with fallback to `MCMAppBundleContainer`, and fix `container_set_code_signing_info_for_identifier` to `(const char *identifier, xpc_object_t info, xpc_object_t opts)`.
- **Always re-sign staged `.app` bundles bottom-up (`src/runtime_testing.py`)**: Stop skipping pre-signed ad-hoc `.ipa`s in `_sign_staged_app_for_boot`; ensure `0o755` permissions and sign `Frameworks/*.dylib`, `Frameworks/*.framework`, `PlugIns/*.appex`, and the main `.app` with `application-identifier: IDROIDAPPS.<bundle_id>` and `keychain-access-groups: ["IDROIDAPPS.<bundle_id>"]` (merging `com.apple.security.application-groups` when provided).
- **LaunchServices dual rebuild & foreground-verified launch (`src/guest_boot_helper.c`, `src/runtime_testing.py`)**: Check `applicationIsInstalled:` after `_LSPrivateRebuildApplicationDatabasesForSystemApps:YES internal:NO user:NO` and retry with `user:YES` if needed; verify foreground launch via `SBSCopyFrontmostApplicationDisplayIdentifier` (up to `60 × 0.5s` retries) plus a `1.5s` first-frame buffer before writing `/private/var/idroid/boot-ready`; bump `_wait_for_boot_ready` timeout cap to `150s`.
- **Guest black-box diagnostics (`install-diag.log`)**: Record every install/rebuild/launch step and `errno` (`- ___error` exported in `_LIBSYSTEM_TBD`) to `/private/var/idroid/install-diag.log`, clear stale logs before each boot, copy to `output-dir/install-diag.log`, and print it unconditionally in `finally:`.

### 简体中文

修复无头 iOS 27 下 `actions/boot-and-test`（`src/guest_boot_helper.c` 与 `src/runtime_testing.py`）安装、重签、前台拉起与诊断日志的 4 个根因缺陷：

#### 修复
- **iOS 27 容器类名与 3 参数签名修复（`src/guest_boot_helper.c`）**：优先探测 `MCMAppContainer` 并兼容回退 `MCMAppBundleContainer`；修正 `container_set_code_signing_info_for_identifier` 函数签名为 `(const char *identifier, xpc_object_t info, xpc_object_t opts)`。
- **始终自底向上重签暂存 `.app`（`src/runtime_testing.py`）**：不再跳过已预签名的 ad-hoc `.ipa`；统一补齐 `0o755` 权限并按 `Frameworks/*.dylib` → `Frameworks/*.framework` → `PlugIns/*.appex` → 主 `.app` 顺序注入 `application-identifier: IDROIDAPPS.<bundle_id>` 与 `keychain-access-groups`（若指定 `app-groups` 则合并）。
- **LaunchServices 双重建与前台核验启动（`src/guest_boot_helper.c`、`src/runtime_testing.py`）**：先执行 `(YES, NO, NO)` 重建并通过 `applicationIsInstalled:` 校验，未注册时补做 `(YES, NO, YES)`；通过 `SBSCopyFrontmostApplicationDisplayIdentifier` 轮询最多 `60 × 0.5s` 确认目标应用进入前台并等待 `1.5s` 首帧渲染后才写入 `boot-ready`，同时将 `_wait_for_boot_ready` 上限放宽至 `150s`。
- **黑盒安装诊断日志（`install-diag.log`）**：将每一步状态与 `errno`（`_LIBSYSTEM_TBD` 补充导出 `- ___error`）写入 `/private/var/idroid/install-diag.log`，每次启动前清理旧日志，`finally:` 中无条件复制到 `output-dir/install-diag.log` 并打印。

## [v1.1.1] - 2026-12-27

### English

Restores **`toolchain-mode: "url"`** (private S3 / Cloudflare R2 `.tar.zst`) as the recommended 100% Zero-Mac primary mode and introduces `actions/stage-ios-sdk` for direct Linux iOS SDK staging. All `v1.1.0` cache tooling remains intact for backward compatibility.

#### Added
- **`actions/stage-ios-sdk` (`src/stage_ios_sdk.py`)**: Pure-Linux composite action that downloads a dedicated `~75-90 MB` `iphoneos-sdk.tar.zst` (`ios-sdk-archive-url`) **or** streams a full `xcode-archive-url` through `zstd -dc | tar` extracting only `iPhoneOS*.sdk`, `usr/lib/swift/iphoneos`, and `libclang_rt.ios*.a` / `libclang_rt.osx.a` without writing the full 1.5 GB archive to disk. Verifies optional SHA-256 digests (`hmac.compare_digest`), exports `IPHONEOS_SDKROOT` / `APPLE_CLANG_RT_IOS`, bridges `libclang_rt.ios*.a` next to `APPLE_CLANG_RT_OSX`, and registers every path for unconditional `dist/post.mjs` removal.

#### Changed
- **Recommended Mode Reordered (`README.md`, `README.zh-CN.md`, `action.yml`, `reusable-ios-ipa.yml`, `examples/kmp-compose-ios-relay.yml`)**: Restored **`toolchain-mode: "url"`** as Mode A (Recommended) and moved **`toolchain-mode: "cache"`** (`seed-xcode-cache` / `restore-xcode-cache`) to Mode C (Not Recommended fallback) with explicit warnings about congested `macos-*` seeding queues and GitHub `actions/cache` 7-day inactivity / 10 GB eviction.
- **`examples/kmp-compose-ios-relay.yml`**: Restored to a 100% Zero-Mac 2-job Linux workflow (`actions/stage-ios-sdk@v1` on `ubuntu-24.04` -> `toolchain-mode: "url"` on `ubuntu-24.04-arm`).
- **CI**: Added live synthetic `iphoneos-sdk.tar.zst` + streaming `xcode-slim.tar.zst` end-to-end verification for `actions/stage-ios-sdk` in `.github/workflows/ci.yml`.

### 简体中文

恢复 **`toolchain-mode: "url"`**（私有 S3 / Cloudflare R2 `.tar.zst`）作为 100% 零 Mac 推荐首选模式，并新增纯 Linux 直拉子 Action `actions/stage-ios-sdk`；完整保留 `v1.1.0` 缓存工具以维持向后兼容。

#### 新增
- **`actions/stage-ios-sdk`（`src/stage_ios_sdk.py`）**：纯 Linux 复合 Action，支持直拉约 75–90 MB 的独立 `iphoneos-sdk.tar.zst`（`ios-sdk-archive-url`），或通过流式管道 `zstd -dc | tar` 直接从 `xcode-archive-url` 仅抽取 `iPhoneOS*.sdk`、`usr/lib/swift/iphoneos` 与 `libclang_rt.ios*.a` / `libclang_rt.osx.a`（无需将 1.5 GB 完整 Xcode 落盘）。支持流式全文 SHA-256 校验（`hmac.compare_digest`），导出 `IPHONEOS_SDKROOT` / `APPLE_CLANG_RT_IOS`，自动将 `libclang_rt.ios*.a` 桥接到 `APPLE_CLANG_RT_OSX` 同级目录，并注册所有路径交由 `dist/post.mjs` 无条件擦除。

#### 变更
- **推荐顺位与警示更新（`README.md`、`README.zh-CN.md`、`action.yml`、`reusable-ios-ipa.yml`、`examples/kmp-compose-ios-relay.yml`）**：将 **`toolchain-mode: "url"`** 恢复为模式 A（推荐首选），将 **`toolchain-mode: "cache"`**（`seed-xcode-cache` / `restore-xcode-cache`）移至模式 C（不推荐兜底），并醒目标注首次播种需排队拥挤的 `macos-*` Runner 以及 GitHub `actions/cache` **7 天无访问自动清退**与 **10 GB 驱逐**风险。
- **`examples/kmp-compose-ios-relay.yml`**：恢复为 100% 零 `macos-*` Runner 的双 Linux Job 模板（Job 1 `ubuntu-24.04` 使用 `actions/stage-ios-sdk@v1`，Job 2 `ubuntu-24.04-arm` 使用 `toolchain-mode: "url"`）。
- **CI**：在 `.github/workflows/ci.yml` 新增 `actions/stage-ios-sdk` 的合成 `iphoneos-sdk.tar.zst` 与流式 `xcode-slim.tar.zst` 端到端实跑校验。

## [v1.1.0]

### English

Adds a zero-secret, zero-bucket Xcode supply mode backed by your own repository `actions/cache`:

#### Added
- **`toolchain-mode: "cache"` (Mode A)**: provision Xcode from a slim `.tar.zst` restored by `actions/restore-xcode-cache` (`xcode-archive-path`, falling back to `XCODE_CACHE_ARCHIVE_PATH`; SHA-256 from `xcode-archive-sha256`, `XCODE_CACHE_ARCHIVE_SHA256`, or the sibling `manifest.json`, verified with a constant-time compare). The archive is deleted right after extraction to save disk on `ubuntu-24.04-arm`. No Apple ID cookies, no external S3/R2 bucket, no public redistribution; `url` and `xcfetch` modes are unchanged.
- **`actions/seed-xcode-cache`** (GitHub-hosted macOS runner, one-time, default branch only): verifies the preinstalled Xcode's Apple code signature, packs a thin slim archive plus a standalone `iphoneos-sdk` package, and saves both to your repository-scoped `actions/cache` with deterministic, idempotent keys. Refuses `pull_request` events to prevent cache poisoning.
- **`actions/restore-xcode-cache`** (Linux `x86_64` or `aarch64`): restores `xcode-slim` (exports `XCODE_CACHE_ARCHIVE_PATH` / `XCODE_CACHE_ARCHIVE_SHA256`) or the ~75-90 MB `iphoneos-sdk` (exports `IPHONEOS_SDKROOT` and `APPLE_CLANG_RT_IOS`, and bridges `libclang_rt.ios*.a` next to `APPLE_CLANG_RT_OSX` for Kotlin/Native `ios_arm64` cross-links), with `fail-on-cache-miss` guidance.
- **`tools/create-private-xcode-archive.sh --thin-arm64 / --emit-ios-sdk`**: `lipo -thin arm64` on host tools of a copy of Xcode (SDKs, clang runtimes, and Swift runtimes are never modified, so Apple signatures stay intact; roughly 1.3-1.5 GB, well under the 10 GB cache limit) and a standalone `iphoneos-sdk.tar.zst`.
- **Reusable workflow & KMP relay example** support `toolchain-mode: "cache"`; CI exercises `restore-xcode-cache` and cache-mode validation against synthetic mock archives.

#### Security & compliance
- Every action requires `accept-apple-license: "true"` and fails closed with the Apple SLA URL.
- Temporary archives, extracted SDKs, and staging directories are registered for unconditional removal by `dist/post.mjs`, including when `restore-xcode-cache` runs alone.
- Releases ship `assets: []`; caches never leave your repository scope.

### 简体中文

新增基于你自己仓库 `actions/cache` 的零密钥、零存储桶 Xcode 供给模式：

#### 新增
- **`toolchain-mode: "cache"`（模式 A）**：从 `actions/restore-xcode-cache` 恢复的精简 `.tar.zst` 提供 Xcode（`xcode-archive-path`，缺省回退 `XCODE_CACHE_ARCHIVE_PATH`；SHA-256 取自 `xcode-archive-sha256`、`XCODE_CACHE_ARCHIVE_SHA256` 或同目录 `manifest.json`，并以恒定时间比较校验）。解压后立即删除归档以节省 `ubuntu-24.04-arm` 磁盘。无需 Apple ID Cookie、无需外部 S3/R2 存储桶、无任何公开再分发；`url` 与 `xcfetch` 模式保持不变。
- **`actions/seed-xcode-cache`**（GitHub 托管 macOS Runner，仅需一次、仅限默认分支）：校验宿主机预装 Xcode 的 Apple 代码签名，打包 arm64 瘦身精简归档与独立 `iphoneos-sdk` 包，并以确定性、幂等的 key 保存到你仓库作用域的 `actions/cache`。拒绝 `pull_request` 事件以防缓存投毒。
- **`actions/restore-xcode-cache`**（Linux `x86_64` 或 `aarch64`）：恢复 `xcode-slim`（导出 `XCODE_CACHE_ARCHIVE_PATH` / `XCODE_CACHE_ARCHIVE_SHA256`）或约 75–90 MB 的 `iphoneos-sdk`（导出 `IPHONEOS_SDKROOT` 与 `APPLE_CLANG_RT_IOS`，并把 `libclang_rt.ios*.a` 桥接到 `APPLE_CLANG_RT_OSX` 同级目录，供 Kotlin/Native `ios_arm64` 交叉链接零配置使用），并提供 `fail-on-cache-miss` 引导。
- **`tools/create-private-xcode-archive.sh --thin-arm64 / --emit-ios-sdk`**：仅对 Xcode 副本中的宿主工具执行 `lipo -thin arm64`（绝不修改 SDK、clang 运行时与 Swift 运行时，Apple 签名保持完整；约 1.3–1.5 GB，远低于 10 GB 缓存上限），并输出独立 `iphoneos-sdk.tar.zst`。
- **可复用工作流与 KMP 接力示例**支持 `toolchain-mode: "cache"`；CI 使用合成 mock 归档实跑 `restore-xcode-cache` 与 cache 模式参数校验。

#### 安全与合规
- 所有 Action 均强制要求 `accept-apple-license: "true"`，否则立即失败并给出 Apple SLA 链接。
- 临时归档、解压的 SDK 与暂存目录均注册并由 `dist/post.mjs` 无条件擦除（包括单独运行 `restore-xcode-cache` 的场景）。
- Release 始终为 `assets: []`；缓存绝不离开你的仓库作用域。

## [v1.0.4]

### English

Headless iOS boot compatibility fix verified on live `ubuntu-24.04-arm` E2E runs:

#### Fixed & Improved
- **Headless CPU Software Rendering Alignment (`actions/boot-and-test`)**: Fixed `ikernel` `errno 2` (`ENOENT`) exit on startup by aligning headless OS boot with upstream `tiann/iDroid` `docker/entrypoint.sh` (`--refresh 60` CPU software rendering by default; passing `--gpu-record <path>` only when an explicit existing `.igdv` GPU record file is supplied instead of a non-existent `gpu-record.bin` path).
- **Upstream GPU Record Cache & Crash Report Filtering**: Persisted upstream `gpu/record/adreno840.igdv` inside the `cache-ikernel` tool cache and filtered harmless non-crash `.log` files in `DiagnosticReports` to prevent false-positive `crash-detected` flags during headless iOS boot.

### 简体中文

针对 `ubuntu-24.04-arm` 真实 E2E 运行中无头 iOS 启动的兼容性修复：

#### 修复与改进
- **对齐无头 CPU 软件渲染启动参数（`actions/boot-and-test`）**：修复 `ikernel` 启动时因不存在的 `gpu-record.bin` 触发 `errno 2`（`ENOENT`）退出的问题，对齐上游 `tiann/iDroid` `docker/entrypoint.sh`（默认以 `--refresh 60` 纯 CPU 软件渲染启动，仅在显式提供已存在的 `.igdv` 文件时传入 `--gpu-record <path>`）。
- **缓存上游 GPU 记录文件并过滤非崩溃日志**：将上游 `gpu/record/adreno840.igdv` 随 `cache-ikernel` 一并持久化缓存，并过滤 `DiagnosticReports` 中的普通非崩溃 `.log` 文件，避免无头 iOS 启动期间误报 `crash-detected`。

## [v1.0.3]

### English

Real-runner `ubuntu-24.04-arm` Stage 3 iOS boot helper linking and diagnostics fixes:

#### Fixed & Improved
- **Cross-Link `idroid-installd` on Linux ARM64 (`dyld_stub_binder` + Live CI Check)**: Added the missing `dyld_stub_binder` export to the zero-Xcode `libSystem.B.tbd` stub used when cross-linking `src/guest_boot_helper.c` (`idroid-installd`) with `ld64.lld` on Linux ARM64, and added a fast live `ubuntu-24.04-arm` compile/link/ad-hoc-sign CI verification step in `.github/workflows/ci.yml` asserting valid `arm64` Mach-O, `LC_CODE_SIGNATURE`, and `platform-application` entitlement.
- **First-Boot Headroom & Guaranteed Failure `os_log.txt` Diagnostics**: Raised first-boot panel port readiness timeout to `180s` for 2-vCPU cloud runners, included recent guest `os_log` tail lines in premature exit/timeout errors, and ensured `os_log.txt` is always flushed in `finally` for failure artifact inspection.

### 简体中文

针对 `ubuntu-24.04-arm` 真实 Runner Stage 3 iOS 启动助手链接与失败诊断的关键修复：

#### 修复与改进
- **修复 Linux ARM64 交叉链接 `idroid-installd`（补齐 `dyld_stub_binder` 并加入实时 CI 校验）**：在零 Xcode 交叉链接 `src/guest_boot_helper.c`（`idroid-installd`）所使用的 `libSystem.B.tbd` 桩文件中补齐缺失的 `dyld_stub_binder` 导出符号，并在 `.github/workflows/ci.yml` 的 `ubuntu-24.04-arm` 任务中新增实时编译、链接与签名校验步骤，断言产物为合法 `arm64` Mach-O、具备 `LC_CODE_SIGNATURE` 并嵌入 `platform-application` 权限。
- **提升首次启动宽限与兜底 `os_log.txt` 故障诊断**：将首次启动面板端口就绪等待超时提升至 `180s` 以适配 2-vCPU 云端 Runner，在提前退出或超时报错中附带最新 guest `os_log` 尾部日志，并确保在 `finally` 中始终落盘 `os_log.txt` 以便上传排查。

## [v1.0.2]

### English

Disk headroom and post-job scrub observability fixes verified on standard 72 GB GitHub-hosted `ubuntu-24.04-arm` runners:

#### Fixed & Improved
- **Runner Disk Space Reclamation for Runtime Sub-Actions (`free-disk-space: "true"`)**: Added `free-disk-space` (default `"true"`) to `actions/test-binary` and `actions/boot-and-test`, and expanded `reclaim_disk_space()` to remove additional bulky preinstalled `ubuntu-24.04-arm` toolchains (`/usr/local/.ghcup`, `/usr/share/swift`, `/usr/local/share/boost`, `/opt/az`, `/usr/share/miniconda`, `/usr/local/share/chromium`, `/opt/microsoft`) with before/after GiB telemetry—preventing `ENOSPC` during ~34 GB peak macOS IPSW staging on standard 72 GB runners.
- **Verifiable Post-Job Scrub Audit Logging (`dist/post.mjs`)**: Added explicit `Post scrub verified: <work-dir> removed=true` audit logging after work-directory cleanup so `/tmp/idroid-work` removal is directly verifiable in GitHub Actions logs.

### 简体中文

针对标准 72 GB GitHub 托管 `ubuntu-24.04-arm` Runner 的磁盘余量与清理可观测性优化：

#### 修复与改进
- **运行测试子 Action 磁盘清理与扩容（`free-disk-space: "true"`）**：为 `actions/test-binary` 与 `actions/boot-and-test` 新增 `free-disk-space` 参数（默认 `"true"`），并扩展 `reclaim_disk_space()` 清理更多 `ubuntu-24.04-arm` 预装大型工具链（`/usr/local/.ghcup`、`/usr/share/swift`、`/usr/local/share/boost`、`/opt/az`、`/usr/share/miniconda`、`/usr/local/share/chromium`、`/opt/microsoft`）同时输出清理前后 GiB 可用空间遥测，彻底避免标准 72 GB Runner 在约 34 GB macOS IPSW 峰值解包阶段触发 `ENOSPC`。
- **Post 阶段清理可验证日志（`dist/post.mjs`）**：在临时工作目录删除完成后显式输出 `Post scrub verified: <work-dir> removed=true` 审计日志，便于直接在 GitHub Actions 日志中确认 `/tmp/idroid-work` 已彻底清除。

## [v1.0.1]

### English

Real-runner `ubuntu-24.04-arm` E2E hardening fixes aligning `actions/boot-and-test`, `actions/test-binary`, and `cache-ikernel` with upstream `tiann/iDroid@1a7bdada`:

#### Fixed
- **Upstream `panel.py` Protocol Alignment (`actions/boot-and-test`)**: Aligned `panel.py` invocation with upstream `tiann/iDroid@1a7bdada` by passing `IDROID_PANEL_PORT` via environment variable instead of `--port`, automatically normalizing logical/physical coordinates into `0..1` range for `tap`/`swipe`/`hold`, converting `hold` durations from milliseconds to seconds, and matching upstream `listen <out.wav> <seconds>` argument ordering.
- **Zero-Xcode Guest Boot Helper (`src/guest_boot_helper.c` / `idroid-installd`)**: Replaced non-existent `fwprep install-app` and unsupported `panel.py launch`/`gps`/`clipboard` invocations with a Linux-compiled `idroid-installd` guest boot helper registered via `fwprep job`, providing `.ipa`/`.app` installation, App Group entitlements, simulated CoreLocation GPS, clipboard staging, foreground app launch, and panel-ready synchronization before executing `ui-script`.
- **Verified Multi-OS `SYSTEM_PROFILES` & Safe Rootfs Switching**: Populated `SYSTEM_PROFILES` (`ios`, `ipados`, `watchos`, `tvos`, `macos`) with upstream `Device.java` / `fwprep` verified Apple CDN IPSW/OTA URLs, minimal required member lists, and `iPad14,1` as the `ipados` default (retaining the `iPad13,18` alias); added `.idroid-device` mismatch cleanup for safe same-job rootfs switching and preserved `WindowServer` during macOS `boot-and-test`.
- **Complete `cache-ikernel` Tool Persistence & Auto Ad-Hoc Signing**: Persisted GPL-3.0 `tools/panel.py`, `scripts/sym.sh`, and `guest/installer/entitlements.plist` inside the `cache-ikernel` tool cache alongside `ikernel`/`fwprep`, and added automatic `rcodesign` ad-hoc signing for unsigned Mach-O inputs in `actions/test-binary`.

### 简体中文

针对 `ubuntu-24.04-arm` 真实 Runner E2E 运行场景的关键修复，完整对齐上游 `tiann/iDroid@1a7bdada` 协议：

#### 修复
- **对齐上游 `panel.py` 调用协议（`actions/boot-and-test`）**：改为通过 `IDROID_PANEL_PORT` 环境变量（而非 `--port`）传递端口，自动将 `tap`/`swipe`/`hold` 逻辑/物理坐标归一化为 `0..1` 区间、将 `hold` 时长由毫秒转换为秒，并按上游顺序传递 `listen <out.wav> <seconds>`。
- **零 Xcode 依赖 Guest 启动助手（`src/guest_boot_helper.c` / `idroid-installd`）**：移除不存在的 `fwprep install-app` 与不受支持的 `panel.py launch`/`gps`/`clipboard` 调用，改为在 Linux 宿主机直接编译 `idroid-installd` 并通过 `fwprep job` 注册，实现 `.ipa`/`.app` 安装、App Group 权限配置、CoreLocation 模拟 GPS、剪贴板注入、前台应用拉起以及执行 `ui-script` 前的面板就绪同步。
- **完善五大系统 `SYSTEM_PROFILES` 与同 Job Rootfs 安全切换**：为 `ios`、`ipados`、`watchos`、`tvos`、`macos` 填入上游 `Device.java` / `fwprep` 验证过的 Apple CDN IPSW/OTA 地址与最小成员清单，将 `ipados` 默认机型修正为 `iPad14,1`（保留 `iPad13,18` 兼容别名）；新增 `.idroid-device` 切换检测清理，并在 macOS `boot-and-test` 模式下保留 `WindowServer`。
- **完善 `cache-ikernel` 工具缓存与自动 Ad-hoc 签名**：将纯 GPL-3.0 的 `tools/panel.py`、`scripts/sym.sh` 与 `guest/installer/entitlements.plist` 随 `ikernel`/`fwprep` 一并缓存，并在 `actions/test-binary` 中为未签名的 Mach-O 输入二进制自动执行 `rcodesign` Ad-hoc 签名。

## [v1.0.0]

### English

Initial formal `GPL-3.0-only` clean-room release of `xcode-linux-arm-action` verified on GitHub-hosted `ubuntu-24.04-arm` (`aarch64`) runners with zero macOS runners and zero Apple binary redistribution.

#### Added
- **Pure Node 24 ESM Action Harness (`action.yml`, `dist/main.mjs`, `dist/test-binary-main.mjs`, `dist/boot-and-test-main.mjs`, `dist/post.mjs`)**: Zero npm dependencies across the root Action and both zero-Xcode-secret runtime test sub-actions, with guaranteed `post.mjs` process-group `SIGKILL`, bind-mount unmount, and unconditional recursive secret/work-dir scrubbing.
- **Cold-Start Caching (`cache-ikernel`, `ikernel-cache-dir`, Private `rootfs-cache-read-url` / `rootfs-cache-write-url`)**: Reuses compiled `GPL-3.0` `ikernel` + `fwprep` binaries in 0 seconds across runs (`actions/cache@v6`), plus optional caller-owned private `zstd -T0` rootfs snapshot read/write streaming for sub-minute warm starts with zero public Apple redistribution.
- **Native ARM64 Linux `tiann/iDroid` Builder (`src/build_idroid.sh`)**: Compiles pinned upstream `tiann/iDroid@1a7bdada05131e92e64c99215f5cbeb6381c6528` Linux ARM64 host binaries (`ikernel` C++20 static ELF and `fwprep` Go >= 1.26 CGO ELF) with CLI probe verification.
- **Selective HTTP Range ZIP64 IPSW Stager (`src/range_zip64.py`, `src/stage_rootfs.py`)**: Pure-stdlib HTTP `206` Range ZIP32/ZIP64 central-directory reader and selective extractor with transient error retries, caller-owned Xcode provisioning (`toolchain-mode: "url"` private `.tar.zst` or `"xcfetch"` authenticated cookies), post-Xcode guest `idroid-dns` compilation/signing, `fwprep job` registration, and headless `launchd.plist` `WindowServer` pruning.
- **Linux-Host Project Pre-Generators (`prepare-swiftpm`, `prepare-cocoapods`, `prepare-xcodegen` `2.49.1`)**: Resolves SwiftPM dependencies into `/work/SourcePackages`, runs CocoaPods (`bundle exec pod install` / `pod install`), and executes `xcodegen generate` natively on the Linux ARM64 host before `ikernel` boots—eliminating Neoverse-N2 `MAP_JIT` APRR `SIGILL` traps.
- **Zero-Xcode-Secret Runtime Testing Sub-Actions (`actions/test-binary`, `actions/boot-and-test`)**:
  - `ShintoKosei/xcode-linux-arm-action/actions/test-binary@v1`: Executes cross-compiled ARM64 macOS/iOS unit-test binaries (`cargo test --no-run`, Kotlin/Native `macosArm64Test` `test.kexe`, Go, C++, Swift) against real Apple `Foundation`/`CoreFoundation`/`Security` dylibs with zero Xcode archive required.
  - `ShintoKosei/xcode-linux-arm-action/actions/boot-and-test@v1`: Boots all 5 Apple OS families (`ios`, `ipados`, `watchos`, `tvos`, `macos`) with virtual Metal `--gpu-record` stubbing, `--app-group` shared container signing, GPS/clipboard injection, declarative `panel.py` UI actions (`tap`, `swipe`, `hold`, `key`, `crown`, `wait`, `shot`, `listen`), 16-bit PCM `.wav` non-silence RMS verification, `OS_ACTIVITY_DT_MODE=1` `os_log`, and automatic crash detection.
- **Pre-Submission `.ipa` Preflight Audit, Crash Symbolication, TestFlight Upload & Multi-Format Packaging (`src/package_ipa.py`, `src/ipa_audit_and_upload.py`)**:
  - `audit-ipa`: Validates `Info.plist`, mandatory `PrivacyInfo.xcprivacy`, AppIcon PNG dimensions (`>= 120px`), `PlugIns/*.appex` bundle-id prefixes, and Mach-O entitlements vs `.mobileprovision`.
  - Crash symbolication: Parses Darwin crash backtraces & JSON `.ips` frames via descending `llvm-symbolizer` (`21 -> 18`) and writes a Markdown table to `$GITHUB_STEP_SUMMARY`.
  - Direct Linux TestFlight upload (`upload-testflight`, `asc-key-id`, `asc-issuer-id`, `asc-private-key`) with ephemeral `.p8` scrubbing.
  - Linux `rcodesign` `0.29.0` (SHA-256 verified) / `ldid` signing and packaging into `.ipa`, `.tipa`, or `.deb` (`deb-scheme`: `rootless` `/var/jb/Applications`, `roothide`, `standard` `/Applications`).
- **Local ARM64 Linux & Windows on ARM WSL2 CLI (`bin/xcode-linux-arm`, `bin/xcode-arm.ps1`)**: Local staging, execution, runtime testing, `.ipa` auditing, and TestFlight upload on `aarch64` `ext4` with automatic Companion Signposting on `x86_64` hosts.
- **8-Framework Modernized Example Gallery & Bilingual Docs**: Complete zero-Mac workflows for SwiftUI, KMP/Compose Multiplatform (`Gradle 9.9.4`, `Kotlin 2.5.0`, `CMP 1.13.0`, `AGP 9.5.3`, `JDK 21`), Flutter iOS, Flutter macOS Desktop, Unity iOS, React Native iOS, Tauri v2 iOS (`Rust edition 2024`, `XcodeGen 2.49.1`), and Native Shell (`nsh.dev`) iOS + real iOS screenshot/audio E2E, paired with 3-Layer Companion Routing to `ShintoKosei/macos-cross-action`.

### 简体中文

`xcode-linux-arm-action` 首个 `GPL-3.0-only` 洁净室正式版本（`v1.0.0`），已在 GitHub 托管的 `ubuntu-24.04-arm` (`aarch64`) Runner 上完整验证——零 macOS Runner 依赖，零 Apple 二进制分发。

#### 新增
- **纯 Node 24 ESM Action 架构与兜底清理（`action.yml`、`dist/main.mjs`、`dist/test-binary-main.mjs`、`dist/boot-and-test-main.mjs`、`dist/post.mjs`）**：主 Action 与两个免 Xcode 密钥运行测试子 Action 全部零 npm 依赖，统一通过 `dist/post.mjs` 兜底终止残留进程组、卸载挂载并彻底抹除所有临时密钥与工作目录。
- **冷启动缓存加速（`cache-ikernel`、`ikernel-cache-dir` 与私有 `rootfs-cache-read-url` / `rootfs-cache-write-url`）**：支持跨运行 0 秒复用纯 `GPL-3.0` 编译产物 `ikernel` + `fwprep`（`actions/cache@v6`），并支持可选的调用方私有 `zstd -T0` rootfs 快照读写流，大幅缩短重复构建耗时且严守零 Apple 公开分发原则。
- **ARM64 Linux 原生 `tiann/iDroid` 构建器（`src/build_idroid.sh`）**：从固定上游 commit `tiann/iDroid@1a7bdada05131e92e64c99215f5cbeb6381c6528` 原生编译 Linux ARM64 宿主机可执行文件 `ikernel`（C++20 静态 ELF）与 `fwprep`（Go >= 1.26 CGO ELF）并完成 CLI 探针校验。
- **HTTP Range ZIP64 按需拉取与无头 Rootfs 装配（`src/range_zip64.py`、`src/stage_rootfs.py`）**：纯标准库 HTTP `206` Range ZIP32/ZIP64 选择性解压与自动重试，支持调用方自备 `url` 私有 `.tar.zst` 或 `xcfetch` 会话 Cookie 两种 Xcode 配置模式，以及 Xcode 解压后的 guest `idroid-dns` 编译签名、`fwprep job` 注册与无头 `launchd.plist` 裁剪。
- **Linux 宿主机原生工程预生成（`prepare-swiftpm`、`prepare-cocoapods`、`prepare-xcodegen` `2.49.1`）**：在 `ikernel` 启动前直接在 Linux ARM64 宿主机完成 SwiftPM 依赖预解析（`/work/SourcePackages`）、CocoaPods 安装（`pod install`）及 `xcodegen generate`，彻底规避 Neoverse-N2 缺少 `MAP_JIT` APRR 寄存器导致的 `SIGILL`。
- **免 Xcode 密钥真系统运行测试子 Action（`actions/test-binary`、`actions/boot-and-test`）**：
  - `ShintoKosei/xcode-linux-arm-action/actions/test-binary@v1`：无需任何 Xcode 归档即可在真实 Apple `Foundation`/`CoreFoundation`/`Security` 动态库环境下运行交叉编译的 ARM64 macOS/iOS 单元测试二进制（Rust `cargo test --no-run`、Kotlin/Native `macosArm64Test` `test.kexe`、Go、C++、Swift）。
  - `ShintoKosei/xcode-linux-arm-action/actions/boot-and-test@v1`：完整支持五大 Apple 系统（`ios`、`ipados`、`watchos`、`tvos`、`macos`）、虚拟 Metal `--gpu-record` 渲染桩、`--app-group` 共享容器签名、GPS/剪贴板注入、声明式 `panel.py` UI 动作脚本（`tap`、`swipe`、`hold`、`key`、`crown`、`wait`、`shot`、`listen`）、16-bit PCM `.wav` 非静音 RMS 能量断言、`OS_ACTIVITY_DT_MODE=1` 实时日志与自动崩溃检测。
- **上架前 `.ipa` 预检、崩溃符号化、Linux 直传 TestFlight 与多格式打包（`src/package_ipa.py`、`src/ipa_audit_and_upload.py`）**：
  - `audit-ipa`：自动校验 `Info.plist`、必填 `PrivacyInfo.xcprivacy` 隐私清单、AppIcon PNG 尺寸（`>= 120px`）、`PlugIns/*.appex` Bundle ID 前缀及 Mach-O 权限与 `.mobileprovision` 一致性。
  - 崩溃符号化：解析 Darwin 崩溃堆栈与 JSON `.ips` 帧，按 `llvm-symbolizer` 降序版本（`21 -> 18`）还原源码文件与行号并输出 Markdown 表格至 `$GITHUB_STEP_SUMMARY`。
  - Linux 直传 TestFlight（`upload-testflight`、`asc-key-id`、`asc-issuer-id`、`asc-private-key`），`.p8` 临时文件用完即焚。
  - 使用 SHA-256 强校验的 `rcodesign` `0.29.0` 或 `ldid` 签名并打包为 `.ipa`、`.tipa` 或 `.deb`（`deb-scheme` 支持 `rootless` `/var/jb/Applications`、`roothide` 与 `standard` `/Applications`）。
- **本地 ARM64 Linux 与 Windows on ARM WSL2 CLI（`bin/xcode-linux-arm`、`bin/xcode-arm.ps1`）**：支持在 `aarch64` 原生 `ext4` 上本地运行分阶段构建、测试、预检与上传，并在 `x86_64` 主机自动输出姊妹仓引导提示。
- **八大现代框架零 Mac 工作流模板与双语文档**：内置 SwiftUI、KMP/Compose Multiplatform（`Gradle 9.9.4`、`Kotlin 2.5.0`、`CMP 1.13.0`、`AGP 9.5.3`、`JDK 21`）、Flutter iOS、Flutter macOS 桌面端、Unity iOS、React Native iOS、Tauri v2 iOS（`Rust edition 2024`、`XcodeGen 2.49.1`）以及 Native Shell (`nsh.dev`) iOS 含真机截图/音频 E2E 测试模板，并配备与 `ShintoKosei/macos-cross-action` 的三层选型指路文档。
