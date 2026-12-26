#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
#
# Creates or validates a private slim Xcode .tar.zst archive for use with
# xcode-linux-arm-action (toolchain-mode: "url").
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
ZSTD_LEVEL="${ZSTD_LEVEL:-9}"

usage() {
  cat <<EOF
Usage:
  $(basename "$0") --validate-only <Xcode.app dir> [--include-metal]
  $(basename "$0") --input <Xcode.app|Xcode.xip> --output <xcode-slim.tar.zst> [--include-metal]

Options:
  --validate-only DIR   Validate slim Xcode directory layout without creating an archive
  --input PATH          Path to Xcode.app directory or Xcode.xip archive
  --output PATH         Output .tar.zst file path
  --include-metal       Require/include Contents/Developer/Toolchains/Metal.xctoolchain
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

if [[ -z "$INPUT_PATH" || -z "$OUTPUT_PATH" ]]; then
  echo "ERROR: Both --input and --output are required in pack mode." >&2
  usage >&2
  exit 2
fi

if ! command -v zstd >/dev/null 2>&1; then
  echo "ERROR: 'zstd' is required on PATH to compress the archive." >&2
  exit 1
fi

TMP_EXTRACT=""
cleanup() {
  if [[ -n "$TMP_EXTRACT" && -d "$TMP_EXTRACT" ]]; then
    rm -rf "$TMP_EXTRACT"
  fi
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

OUTPUT_DIR="$(dirname "$OUTPUT_PATH")"
mkdir -p "$OUTPUT_DIR"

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
tar -C "$PARENT_DIR" "${EXCLUDES[@]}" -cf - "$APP_BASENAME" | zstd -T0 "-${ZSTD_LEVEL}" -q -o "$OUTPUT_PATH"

SHA256="$(compute_sha256 "$OUTPUT_PATH")"
echo "[done] Archive written: $OUTPUT_PATH"
echo "SHA-256: $SHA256"
