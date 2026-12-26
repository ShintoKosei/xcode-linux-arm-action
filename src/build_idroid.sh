#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
#
# Builds upstream tiann/iDroid native ARM64 Linux host binaries (ikernel and fwprep)
# at pinned commit 1a7bdada05131e92e64c99215f5cbeb6381c6528 without Android NDK.
#
# Note on guest/dns/idroid-dns.c:
# Upstream builds idroid-dns as a Darwin Mach-O arm64e binary using xcrun + CoreFoundation
# + SystemConfiguration (scripts/build-dns.sh) and marks it optional in Dockerfile.
# Linux ARM64 CI compiles ikernel (C++20 static ELF) and fwprep (Go + CGO ELF); optional
# guest Darwin components are staged only when Xcode/Apple SDK is provisioned.

set -euo pipefail

IDROID_REPO="https://github.com/tiann/iDroid.git"
IDROID_COMMIT="1a7bdada05131e92e64c99215f5cbeb6381c6528"
GO_REQUIRED_VERSION="1.26.0"

WORK_DIR="${IDROID_WORK_DIR:-/tmp/idroid-work}"
OUT_DIR=""
SKIP_FWPREP=0
NO_APT=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --work-dir DIR    Working directory for upstream checkout and build tree (default: /tmp/idroid-work)
  --out-dir DIR     Output directory for built ARM64 Linux binaries (default: <work-dir>/bin)
  --skip-fwprep     Build only ikernel and skip building Go fwprep
  --no-apt          Do not invoke apt-get to install missing host build dependencies
  -h, --help        Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --work-dir)
      WORK_DIR="$2"
      shift 2
      ;;
    --out-dir)
      OUT_DIR="$2"
      shift 2
      ;;
    --skip-fwprep)
      SKIP_FWPREP=1
      shift
      ;;
    --no-apt)
      NO_APT=1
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

if [[ -z "$OUT_DIR" ]]; then
  OUT_DIR="$WORK_DIR/bin"
fi

HOST_ARCH="$(uname -m)"
if [[ "$HOST_ARCH" != "aarch64" ]]; then
  echo "ERROR: src/build_idroid.sh requires an aarch64 Linux host (ubuntu-24.04-arm), got '$HOST_ARCH'." >&2
  exit 1
fi

run_sudo() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    "$@"
  fi
}

install_apt_deps() {
  if [[ "$NO_APT" -eq 1 ]]; then
    return 0
  fi
  if ! command -v apt-get >/dev/null 2>&1; then
    return 0
  fi

  local pkgs=()
  command -v cmake >/dev/null 2>&1 || pkgs+=(cmake)
  command -v ninja >/dev/null 2>&1 || pkgs+=(ninja-build)
  command -v git >/dev/null 2>&1 || pkgs+=(git)
  command -v patch >/dev/null 2>&1 || pkgs+=(patch)
  command -v strip >/dev/null 2>&1 || pkgs+=(binutils)
  command -v file >/dev/null 2>&1 || pkgs+=(file)
  if [[ ! -f /usr/include/zlib.h ]]; then
    pkgs+=(zlib1g-dev)
  fi
  if ! command -v g++-14 >/dev/null 2>&1 && ! command -v g++ >/dev/null 2>&1; then
    pkgs+=(g++)
  fi

  local apt_updated=0
  if [[ "${#pkgs[@]}" -gt 0 ]]; then
    echo "[build_idroid] Installing host build dependencies: ${pkgs[*]}"
    run_sudo apt-get update -qq
    apt_updated=1
    run_sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${pkgs[@]}"
  fi

  # Prefer GCC 14 to match upstream Dockerfile (FROM gcc:14) when available in apt.
  if ! command -v g++-14 >/dev/null 2>&1; then
    if [[ "$apt_updated" -eq 0 ]]; then
      run_sudo apt-get update -qq
      apt_updated=1
    fi
    if apt-cache show g++-14 >/dev/null 2>&1; then
      echo "[build_idroid] Installing g++-14 to match upstream iDroid Dockerfile"
      run_sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends g++-14 gcc-14
    fi
  fi
}

ensure_go_toolchain() {
  local go_bin=""
  if command -v go >/dev/null 2>&1; then
    go_bin="$(command -v go)"
  elif [[ -x "$WORK_DIR/go-toolchain/go/bin/go" ]]; then
    go_bin="$WORK_DIR/go-toolchain/go/bin/go"
  fi

  if [[ -n "$go_bin" ]]; then
    local ver
    ver="$("$go_bin" env GOVERSION 2>/dev/null || "$go_bin" version | awk '{print $3}')"
    echo "[build_idroid] Found Go toolchain: $ver ($go_bin)"
    # Go 1.21+ supports GOTOOLCHAIN=auto to download Go 1.26.0 as declared in go.mod.
    if [[ "$ver" == go1.26* || "$ver" == go1.27* ]]; then
      export PATH="$(dirname "$go_bin"):$PATH"
      return 0
    fi
  fi

  # Download official Go 1.26.0 linux-arm64 toolchain into WORK_DIR to guarantee exact parity
  # with upstream tools/fwprep/go.mod (go 1.26.0).
  local go_root="$WORK_DIR/go-toolchain"
  if [[ ! -x "$go_root/go/bin/go" ]]; then
    local tar_url="https://go.dev/dl/go${GO_REQUIRED_VERSION}.linux-arm64.tar.gz"
    local tar_file="$WORK_DIR/go${GO_REQUIRED_VERSION}.linux-arm64.tar.gz"
    echo "[build_idroid] Downloading Go ${GO_REQUIRED_VERSION} (linux-arm64) for fwprep..."
    mkdir -p "$go_root"
    curl -fsSL --retry 3 --retry-delay 2 "$tar_url" -o "$tar_file"
    tar -xzf "$tar_file" -C "$go_root"
    rm -f "$tar_file"
  fi
  export PATH="$go_root/go/bin:$PATH"
}

checkout_upstream() {
  local src_dir="$1"
  mkdir -p "$src_dir"
  if [[ -d "$src_dir/.git" ]]; then
    local head_sha
    head_sha="$(git -C "$src_dir" rev-parse HEAD 2>/dev/null || true)"
    if [[ "$head_sha" == "$IDROID_COMMIT" ]]; then
      echo "[build_idroid] Reusing pinned tiann/iDroid checkout at $IDROID_COMMIT"
      return 0
    fi
    rm -rf "$src_dir"
    mkdir -p "$src_dir"
  fi

  echo "[build_idroid] Fetching tiann/iDroid @ $IDROID_COMMIT"
  git init -q "$src_dir"
  git -C "$src_dir" remote add origin "$IDROID_REPO"
  git -C "$src_dir" fetch --depth 1 origin "$IDROID_COMMIT"
  git -C "$src_dir" checkout -q --detach FETCH_HEAD
}

mkdir -p "$WORK_DIR" "$OUT_DIR"
WORK_DIR="$(cd "$WORK_DIR" && pwd)"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
install_apt_deps

SRC_DIR="$WORK_DIR/iDroid-src"
BUILD_DIR="$WORK_DIR/ikernel-build"
checkout_upstream "$SRC_DIR"

CXX_BIN="g++"
CC_BIN="gcc"
if command -v g++-14 >/dev/null 2>&1; then
  CXX_BIN="g++-14"
  CC_BIN="gcc-14"
fi

echo "[build_idroid] Building ikernel with $CXX_BIN (CMake + Ninja, RelWithDebInfo, static ARM64 ELF)"
cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G Ninja \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DCMAKE_C_COMPILER="$CC_BIN" \
  -DCMAKE_CXX_COMPILER="$CXX_BIN"
cmake --build "$BUILD_DIR" --parallel "$(nproc)"
strip "$BUILD_DIR/ikernel"
install -m 0755 "$BUILD_DIR/ikernel" "$OUT_DIR/ikernel"

echo "[build_idroid] Verifying ikernel binary: $OUT_DIR/ikernel"
if command -v file >/dev/null 2>&1; then
  file "$OUT_DIR/ikernel"
fi
set +e
USAGE_OUT="$("$OUT_DIR/ikernel" 2>&1)"
USAGE_RC=$?
set -e
if [[ "$USAGE_RC" -ne 2 || "$USAGE_OUT" != *"usage: ikernel"* ]]; then
  echo "ERROR: Unexpected ikernel smoke check result (rc=$USAGE_RC): $USAGE_OUT" >&2
  exit 1
fi
echo "[build_idroid] Verified ikernel CLI probe (exit 2 + usage string)"

if [[ "$SKIP_FWPREP" -eq 0 ]]; then
  ensure_go_toolchain
  echo "[build_idroid] Building fwprep with $(go version) via tools/fwprep/with-apfs.sh"
  (
    cd "$SRC_DIR/tools/fwprep"
    export GOTOOLCHAIN=auto
    CGO_ENABLED=1 ./with-apfs.sh build -trimpath -ldflags="-s -w" -o "$OUT_DIR/fwprep" .
  )
  chmod 0755 "$OUT_DIR/fwprep"
  if command -v file >/dev/null 2>&1; then
    file "$OUT_DIR/fwprep"
  fi
  set +e
  FWPREP_OUT="$("$OUT_DIR/fwprep" 2>&1)"
  FWPREP_RC=$?
  set -e
  if [[ "$FWPREP_RC" -ne 2 || "$FWPREP_OUT" != *"usage: fwprep"* ]]; then
    echo "ERROR: Unexpected fwprep smoke check result (rc=$FWPREP_RC): $FWPREP_OUT" >&2
    exit 1
  fi
  echo "[build_idroid] Verified fwprep CLI probe (exit 2 + usage string)"
fi

echo "[build_idroid] Done. Outputs:"
echo "  ikernel=$OUT_DIR/ikernel"
if [[ "$SKIP_FWPREP" -eq 0 ]]; then
  echo "  fwprep=$OUT_DIR/fwprep"
fi
