#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
#
# Creates or validates a private slim Xcode .tar.zst archive for use with
# xcode-linux-arm-action (toolchain-mode: "cache" or "url").
#
# Run this script on your own macOS machine (or authorized host) to strip unused
# simulator runtimes and non-iOS platforms, pack the slim Xcode bundle into a
# Zstandard tar archive, and print the SHA-256 digest for your private S3/R2 bucket.

set -euo pipefail

MODE="pack"
VALIDATE_DIR=""
INPUT_PATH=""
OUTPUT_PATH=""
INCLUDE_METAL=0
THIN_ARM64=0
IOS_SDK_OUTPUT=""
ZSTD_LEVEL="${ZSTD_LEVEL:-9}"

usage() {
  cat <<EOF
Usage:
  $(basename "$0") --validate-only <Xcode.app dir> [--include-metal]
  $(basename "$0") --input <Xcode.app|Xcode.xip> --output <xcode-slim.tar.zst> [--include-metal] [--thin-arm64] [--emit-ios-sdk <iphoneos-sdk.tar.zst>]
  $(basename "$0") --input <Xcode.app|Xcode.xip> --emit-ios-sdk <iphoneos-sdk.tar.zst>

Options:
  --validate-only DIR   Validate slim Xcode directory layout without creating an archive
  --input PATH          Path to Xcode.app directory or Xcode.xip archive
  --output PATH         Output .tar.zst file path
  --include-metal       Require/include Contents/Developer/Toolchains/Metal.xctoolchain
  --thin-arm64          Thin host tool/framework fat binaries to arm64 (on a temporary copy; SDKs and
                        compiler runtime dirs are never touched; no strip, signatures stay intact)
  --emit-ios-sdk PATH   Also write a small iphoneos-sdk.tar.zst (iPhoneOS.sdk, usr/lib/swift/iphoneos,
                        clang-rt/) for Linux cross-linking jobs
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --validate-only)
      MODE="validate"
      VALIDATE_DIR="$2"
      shift 2
      ;;
    --input)
      INPUT_PATH="$2"
      shift 2
      ;;
    --output)
      OUTPUT_PATH="$2"
      shift 2
      ;;
    --include-metal)
      INCLUDE_METAL=1
      shift
      ;;
    --thin-arm64)
      THIN_ARM64=1
      shift
      ;;
    --emit-ios-sdk)
      IOS_SDK_OUTPUT="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

validate_xcode_layout() {
  local xcode_dir="$1"
  local missing=()

  if [[ ! -d "$xcode_dir" ]]; then
    echo "ERROR: Xcode directory does not exist: $xcode_dir" >&2
    return 1
  fi

  if [[ ! -f "$xcode_dir/Contents/Info.plist" ]]; then
    missing+=("Contents/Info.plist")
  fi

  if [[ ! -d "$xcode_dir/Contents/Developer/Toolchains/XcodeDefault.xctoolchain" ]]; then
    missing+=("Contents/Developer/Toolchains/XcodeDefault.xctoolchain")
  fi

  shopt -s nullglob
  local ios_sdks=("$xcode_dir"/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS*.sdk)
  local mac_sdks=("$xcode_dir"/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX*.sdk)
  shopt -u nullglob

  if [[ "${#ios_sdks[@]}" -eq 0 ]]; then
    missing+=("Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS*.sdk")
  fi

  if [[ "${#mac_sdks[@]}" -eq 0 ]]; then
    missing+=("Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX*.sdk")
  fi

  if [[ "$INCLUDE_METAL" -eq 1 ]]; then
    if [[ ! -d "$xcode_dir/Contents/Developer/Toolchains/Metal.xctoolchain" ]]; then
      missing+=("Contents/Developer/Toolchains/Metal.xctoolchain")
    fi
  fi

  if [[ "${#missing[@]}" -gt 0 ]]; then
    echo "ERROR: Invalid slim Xcode layout in '$xcode_dir'. Missing required paths:" >&2
    for item in "${missing[@]}"; do
      echo "  - $item" >&2
    done
    return 1
  fi

  echo "[ok] Valid slim Xcode layout: $xcode_dir"
  echo "  iPhoneOS SDK: ${ios_sdks[0]}"
  echo "  MacOSX SDK:   ${mac_sdks[0]}"
  if [[ "$INCLUDE_METAL" -eq 1 ]]; then
    echo "  Metal:        $xcode_dir/Contents/Developer/Toolchains/Metal.xctoolchain"
  fi
  return 0
}

compute_sha256() {
  local target="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$target" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$target" | awk '{print $1}'
  else
    python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$target"
  fi
}

if [[ "$MODE" == "validate" ]]; then
  if [[ -z "$VALIDATE_DIR" ]]; then
    echo "ERROR: --validate-only requires a directory argument." >&2
    exit 2
  fi
  validate_xcode_layout "$VALIDATE_DIR"
  exit 0
fi

if [[ -z "$INPUT_PATH" || ( -z "$OUTPUT_PATH" && -z "$IOS_SDK_OUTPUT" ) ]]; then
  echo "ERROR: --input and (--output and/or --emit-ios-sdk) are required in pack mode." >&2
  usage >&2
  exit 2
fi

if ! command -v zstd >/dev/null 2>&1; then
  echo "ERROR: 'zstd' is required on PATH to compress the archive." >&2
  exit 1
fi

TMP_EXTRACT=""
TMP_THIN=""
TMP_SDK=""
cleanup() {
  local d
  for d in "$TMP_EXTRACT" "$TMP_THIN" "$TMP_SDK"; do
    if [[ -n "$d" && -d "$d" ]]; then
      rm -rf "$d"
    fi
  done
}
trap cleanup EXIT

XCODE_DIR="$INPUT_PATH"
if [[ -f "$INPUT_PATH" && "$INPUT_PATH" == *.xip ]]; then
  TMP_EXTRACT="$(mktemp -d)"
  echo "[pack] Extracting XIP archive into temporary workspace..."
  if command -v unxip >/dev/null 2>&1; then
    unxip "$INPUT_PATH" "$TMP_EXTRACT"
  elif command -v xip >/dev/null 2>&1; then
    (cd "$TMP_EXTRACT" && xip --expand "$INPUT_PATH")
  else
    echo "ERROR: Neither 'unxip' nor macOS 'xip' was found on PATH." >&2
    exit 1
  fi
  shopt -s nullglob
  apps=("$TMP_EXTRACT"/Xcode*.app)
  shopt -u nullglob
  if [[ "${#apps[@]}" -eq 0 ]]; then
    echo "ERROR: Expanded .xip did not contain an Xcode*.app bundle." >&2
    exit 1
  fi
  XCODE_DIR="${apps[0]}"
fi

validate_xcode_layout "$XCODE_DIR"

# Paths (relative to Contents/) that --thin-arm64 must never touch.
is_thin_protected() {
  case "$1" in
    Developer/Platforms/*/Developer/SDKs/*) return 0 ;;
    Developer/Toolchains/*.xctoolchain/usr/lib/clang/*/lib/darwin/*) return 0 ;;
    Developer/Toolchains/*.xctoolchain/usr/lib/swift/*) return 0 ;;
  esac
  return 1
}

# Paths (relative to Contents/) excluded from the slim tar archive (no need to thin).
is_thin_excluded() {
  case "$1" in
    Developer/Platforms/iPhoneSimulator.platform|Developer/Platforms/iPhoneSimulator.platform/*) return 0 ;;
    Developer/Platforms/WatchOS.platform|Developer/Platforms/WatchOS.platform/*) return 0 ;;
    Developer/Platforms/WatchSimulator.platform|Developer/Platforms/WatchSimulator.platform/*) return 0 ;;
    Developer/Platforms/AppleTVOS.platform|Developer/Platforms/AppleTVOS.platform/*) return 0 ;;
    Developer/Platforms/AppleTVSimulator.platform|Developer/Platforms/AppleTVSimulator.platform/*) return 0 ;;
    Developer/Platforms/XROS.platform|Developer/Platforms/XROS.platform/*) return 0 ;;
    Developer/Platforms/XRSimulator.platform|Developer/Platforms/XRSimulator.platform/*) return 0 ;;
    Developer/Documentation|Developer/Documentation/*) return 0 ;;
    Developer/Runtimes|Developer/Runtimes/*) return 0 ;;
  esac
  if [[ "$INCLUDE_METAL" -eq 0 ]]; then
    case "$1" in
      Developer/Toolchains/Metal.xctoolchain|Developer/Toolchains/Metal.xctoolchain/*) return 0 ;;
    esac
  fi
  return 1
}

has_working_python3() {
  command -v python3 >/dev/null 2>&1 && python3 -c "import sys" >/dev/null 2>&1
}

list_fat_macho_candidates() {
  local contents="$1"
  if has_working_python3; then
    python3 - "$contents" "$INCLUDE_METAL" <<'PY'
import os, sys

contents = sys.argv[1]
include_metal = sys.argv[2] == "1"
fat_magics = {b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"}
excluded_prefixes = (
    "Developer/Platforms/iPhoneSimulator.platform",
    "Developer/Platforms/WatchOS.platform",
    "Developer/Platforms/WatchSimulator.platform",
    "Developer/Platforms/AppleTVOS.platform",
    "Developer/Platforms/AppleTVSimulator.platform",
    "Developer/Platforms/XROS.platform",
    "Developer/Platforms/XRSimulator.platform",
    "Developer/Documentation",
    "Developer/Runtimes",
)
if not include_metal:
    excluded_prefixes = excluded_prefixes + ("Developer/Toolchains/Metal.xctoolchain",)

def is_protected(rel: str) -> bool:
    if rel.startswith("Developer/Platforms/") and "/Developer/SDKs/" in rel:
        return True
    if rel.startswith("Developer/Toolchains/") and ".xctoolchain/usr/lib/clang/" in rel and "/lib/darwin/" in rel:
        return True
    if rel.startswith("Developer/Toolchains/") and ".xctoolchain/usr/lib/swift/" in rel:
        return True
    return False

def is_excluded(rel: str) -> bool:
    for p in excluded_prefixes:
        if rel == p or rel.startswith(p + "/"):
            return True
    return False

for dirpath, dirnames, filenames in os.walk(contents, followlinks=False):
    rel_dir = os.path.relpath(dirpath, contents).replace("\\", "/")
    if rel_dir == ".":
        rel_dir = ""
    kept = []
    for d in dirnames:
        sub = f"{rel_dir}/{d}" if rel_dir else d
        if is_excluded(sub) or is_protected(sub + "/"):
            continue
        kept.append(d)
    dirnames[:] = kept
    for name in filenames:
        rel = f"{rel_dir}/{name}" if rel_dir else name
        if is_excluded(rel) or is_protected(rel):
            continue
        full = os.path.join(dirpath, name)
        if os.path.islink(full):
            continue
        try:
            with open(full, "rb") as fh:
                magic = fh.read(4)
        except OSError:
            continue
        if magic in fat_magics:
            sys.stdout.buffer.write(full.encode("utf-8", "surrogateescape") + b"\0")
PY
    return 0
  fi

  local f rel magic
  while IFS= read -r -d '' f; do
    rel="${f#"$contents"/}"
    if is_thin_excluded "$rel" || is_thin_protected "$rel"; then
      continue
    fi
    magic="$(head -c 4 "$f" 2>/dev/null | od -An -tx1 | tr -d ' \n')"
    case "$magic" in
      cafebabe|bebafeca|cafebabf|bfbabeca) printf '%s\0' "$f" ;;
    esac
  done < <(find "$contents" -type f -size +0 -print0)
}

copy_mode_bits() {
  local src="$1" dst="$2"
  if has_working_python3; then
    python3 -c 'import os,stat,sys; os.chmod(sys.argv[2], stat.S_IMODE(os.stat(sys.argv[1]).st_mode))' "$src" "$dst"
    return 0
  fi
  local mode
  if [[ "$(uname -s)" == "Darwin" ]]; then
    mode="$(stat -f '%Lp' "$src" 2>/dev/null || true)"
  else
    mode="$(stat -c '%a' "$src" 2>/dev/null || true)"
  fi
  if [[ -n "$mode" ]]; then
    chmod "$mode" "$dst"
  fi
}

thin_xcode_copy() {
  local app="$1" contents f archs tmp count=0
  contents="$app/Contents"
  while IFS= read -r -d '' f; do
    archs="$(lipo -archs "$f" 2>/dev/null || true)"
    case " $archs " in
      *" x86_64 "*) ;;
      *) continue ;;
    esac
    case " $archs " in
      *" arm64 "*) ;;
      *) continue ;;
    esac
    tmp="$f.thin.$$"
    if lipo -thin arm64 "$f" -output "$tmp" 2>/dev/null; then
      # Preserve exact mode bits and atomically replace (works even on 0555 read-only binaries).
      copy_mode_bits "$f" "$tmp"
      mv -f "$tmp" "$f"
      count=$((count + 1))
    else
      rm -f "$tmp"
    fi
  done < <(list_fat_macho_candidates "$contents")
  echo "[thin] Thinned $count fat Mach-O file(s) to arm64"
}

emit_ios_sdk() {
  local app="$1" out="$2" dev sdk_link sdk_real stage sdk_sha swift_dir clang_dir lib
  dev="$app/Contents/Developer"
  sdk_link="$dev/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS.sdk"
  if [[ ! -e "$sdk_link" ]]; then
    shopt -s nullglob
    local cands=("$dev"/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS*.sdk)
    shopt -u nullglob
    if [[ "${#cands[@]}" -eq 0 ]]; then
      echo "ERROR: iPhoneOS SDK not found under $dev" >&2
      return 1
    fi
    sdk_link="${cands[0]}"
  fi
  sdk_real="$(cd -P "$sdk_link" && pwd)"
  TMP_SDK="$(mktemp -d)"
  stage="$TMP_SDK/stage"
  mkdir -p "$stage"
  cp -a "$sdk_real" "$stage/iPhoneOS.sdk"
  swift_dir="$dev/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/iphoneos"
  if [[ -d "$swift_dir" ]]; then
    mkdir -p "$stage/usr/lib/swift"
    cp -a "$swift_dir" "$stage/usr/lib/swift/iphoneos"
  fi
  mkdir -p "$stage/clang-rt"
  shopt -s nullglob
  for clang_dir in "$dev"/Toolchains/XcodeDefault.xctoolchain/usr/lib/clang/*/lib/darwin; do
    for lib in "$clang_dir"/libclang_rt.ios*.a "$clang_dir"/libclang_rt.osx.a; do
      cp -a "$lib" "$stage/clang-rt/"
    done
  done
  shopt -u nullglob
  mkdir -p "$(dirname "$out")"
  echo "[ios-sdk] Creating $out"
  tar -C "$stage" -cf - . | zstd -T0 "-${ZSTD_LEVEL}" -q -f -o "$out"
  sdk_sha="$(compute_sha256 "$out")"
  echo "iOS SDK archive: $out"
  echo "IOS-SDK-SHA-256: $sdk_sha"
}

if [[ -n "$IOS_SDK_OUTPUT" ]]; then
  emit_ios_sdk "$XCODE_DIR" "$IOS_SDK_OUTPUT"
fi

if [[ -z "$OUTPUT_PATH" ]]; then
  exit 0
fi

OUTPUT_DIR="$(dirname "$OUTPUT_PATH")"
mkdir -p "$OUTPUT_DIR"

if [[ "$THIN_ARM64" -eq 1 ]]; then
  # Never modify the host install: thin a temporary copy (prefer APFS CoW clone on macOS).
  TMP_THIN="$(mktemp -d)"
  echo "[thin] Copying $(basename "$XCODE_DIR") to a temporary workspace..."
  cp -c -a "$XCODE_DIR" "$TMP_THIN/" 2>/dev/null || cp -a "$XCODE_DIR" "$TMP_THIN/"
  XCODE_DIR="$TMP_THIN/$(basename "$XCODE_DIR")"
  thin_xcode_copy "$XCODE_DIR"
fi

PARENT_DIR="$(cd "$(dirname "$XCODE_DIR")" && pwd)"
APP_BASENAME="$(basename "$XCODE_DIR")"

EXCLUDES=(
  "--exclude=${APP_BASENAME}/Contents/Developer/Platforms/iPhoneSimulator.platform"
  "--exclude=${APP_BASENAME}/Contents/Developer/Platforms/WatchOS.platform"
  "--exclude=${APP_BASENAME}/Contents/Developer/Platforms/WatchSimulator.platform"
  "--exclude=${APP_BASENAME}/Contents/Developer/Platforms/AppleTVOS.platform"
  "--exclude=${APP_BASENAME}/Contents/Developer/Platforms/AppleTVSimulator.platform"
  "--exclude=${APP_BASENAME}/Contents/Developer/Platforms/XROS.platform"
  "--exclude=${APP_BASENAME}/Contents/Developer/Platforms/XRSimulator.platform"
  "--exclude=${APP_BASENAME}/Contents/Developer/Documentation"
  "--exclude=${APP_BASENAME}/Contents/Developer/Runtimes"
)
if [[ "$INCLUDE_METAL" -eq 0 ]]; then
  EXCLUDES+=("--exclude=${APP_BASENAME}/Contents/Developer/Toolchains/Metal.xctoolchain")
fi

echo "[pack] Creating slim archive: $OUTPUT_PATH (zstd -$ZSTD_LEVEL)"
tar -C "$PARENT_DIR" "${EXCLUDES[@]}" -cf - "$APP_BASENAME" | zstd -T0 "-${ZSTD_LEVEL}" -q -f -o "$OUTPUT_PATH"

SHA256="$(compute_sha256 "$OUTPUT_PATH")"
echo "[done] Archive written: $OUTPUT_PATH"
echo "SHA-256: $SHA256"
