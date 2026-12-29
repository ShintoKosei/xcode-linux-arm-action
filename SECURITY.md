# Security Policy

## Supported Versions

Security fixes and workflow hardening updates are maintained on the current release series:

| Version | Supported |
| :--- | :--- |
| `v1` (`v1.x`) | Yes |
| Older snapshots / unpinned branches | No |

## Secret Handling & Clean-Room Boundaries

`xcode-linux-arm-action` is designed to process caller-supplied secrets ephemerally and leave zero sensitive material behind on the runner:

- `dist/post.mjs` always runs on job completion (including failures and cancellations) to terminate lingering `ikernel`/`launchd` process groups and recursively wipe temporary work directories, `xcfetch` `cookies.json`, temporary `.p12` certificates, `.p8` private keys, `.mobileprovision` profiles, and password files.
- All downloaded signing tools (`rcodesign`) are verified against pinned SHA-256 digests before execution.
- This repository never hosts or distributes Apple binaries, Xcode archives, or macOS rootfs images.

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, use GitHub Private Vulnerability Reporting:

- [Report a vulnerability privately](https://github.com/ShintoKosei/xcode-linux-arm-action/security/advisories/new)

When submitting a report, please include:

1. A clear description of the vulnerability and potential impact (e.g., secret leakage, command injection, archive path traversal, or privilege escalation).
2. Minimal steps to reproduce, affected file(s), and runner environment (`ubuntu-24.04-arm`, ARM64 Linux, ARM64 WSL2, or Rooted Android 16 Termux).
3. Any suggested remediation if known.

Do **not** attach Apple certificates (`.p12`), `.p8` private keys, Apple ID `cookies.json`, private Xcode archive URLs, or proprietary Apple binaries to reports.
