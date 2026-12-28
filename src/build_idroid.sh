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
GO_FALLBACK_VERSION="go1.26.0"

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
if [[ "$HOST_ARCH" != "aarch64" && "$HOST_ARCH" != "arm64" ]]; then
  echo "ERROR: src/build_idroid.sh requires an aarch64 Linux or Android Termux host, got '$HOST_ARCH'." >&2
  exit 1
fi
IS_TERMUX=0
if [[ -n "${TERMUX_VERSION:-}" || "${PREFIX:-}" == *"com.termux"* ]]; then
  IS_TERMUX=1
  if [[ -z "${SSL_CERT_FILE:-}" && -f "${PREFIX}/etc/tls/cert.pem" ]]; then
    export SSL_CERT_FILE="${PREFIX}/etc/tls/cert.pem"
  fi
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
  if [[ "$IS_TERMUX" -eq 1 ]]; then
    if command -v pkg >/dev/null 2>&1; then
      local tpkgs=()
      command -v clang >/dev/null 2>&1 || tpkgs+=(clang)
      command -v cmake >/dev/null 2>&1 || tpkgs+=(cmake)
      command -v ninja >/dev/null 2>&1 || tpkgs+=(ninja)
      command -v git >/dev/null 2>&1 || tpkgs+=(git)
      command -v curl >/dev/null 2>&1 || tpkgs+=(curl)
      command -v patch >/dev/null 2>&1 || tpkgs+=(patch)
      if [[ ! -f "${PREFIX}/etc/tls/cert.pem" ]]; then
        tpkgs+=(ca-certificates)
      fi
      if [[ "${#tpkgs[@]}" -gt 0 ]]; then
        echo "[build_idroid] Installing Termux build dependencies: ${tpkgs[*]}"
        pkg install -y "${tpkgs[@]}"
      fi
    fi
    return 0
  fi
  if ! command -v apt-get >/dev/null 2>&1; then
    return 0
  fi

  local pkgs=()
  command -v gcc >/dev/null 2>&1 || pkgs+=(gcc)
  command -v g++ >/dev/null 2>&1 || pkgs+=(g++)
  if ! dpkg -s libc6-dev >/dev/null 2>&1 && [[ ! -f /usr/include/stdio.h ]]; then
    pkgs+=(libc6-dev)
  fi
  command -v pkg-config >/dev/null 2>&1 || pkgs+=(pkg-config)
  command -v patch >/dev/null 2>&1 || pkgs+=(patch)
  if [[ ! -f /usr/include/zlib.h ]]; then
    pkgs+=(zlib1g-dev)
  fi
  command -v cmake >/dev/null 2>&1 || pkgs+=(cmake)
  command -v ninja >/dev/null 2>&1 || pkgs+=(ninja-build)
  command -v strip >/dev/null 2>&1 || pkgs+=(binutils)
  command -v file >/dev/null 2>&1 || pkgs+=(file)
  if [[ ! -f /etc/ssl/certs/ca-certificates.crt ]]; then
    pkgs+=(ca-certificates)
  fi
  command -v curl >/dev/null 2>&1 || pkgs+=(curl)
  command -v git >/dev/null 2>&1 || pkgs+=(git)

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

go_version_meets_min() {
  local ver="$1"
  if [[ "$ver" =~ ^go([0-9]+)\.([0-9]+) ]]; then
    local major="${BASH_REMATCH[1]}"
    local minor="${BASH_REMATCH[2]}"
    if (( major > 1 || (major == 1 && minor >= 26) )); then
      return 0
    fi
  fi
  return 1
}

resolve_go_download_version() {
  local latest=""
  latest="$(curl -fsSL --retry 3 --retry-delay 2 "https://go.dev/VERSION?m=text" 2>/dev/null | head -n 1 | tr -d '\r\n' || true)"
  if [[ "$latest" =~ ^go([2-9]\.|1\.(2[6-9]|[3-9][0-9])) ]]; then
    printf '%s\n' "$latest"
  else
    printf '%s\n' "$GO_FALLBACK_VERSION"
  fi
}

ensure_go_toolchain() {
  local go_bin=""
  local ver=""
  if command -v go >/dev/null 2>&1; then
    go_bin="$(command -v go)"
    ver="$("$go_bin" env GOVERSION 2>/dev/null || "$go_bin" version | awk '{print $3}')"
    echo "[build_idroid] Found host Go toolchain: $ver ($go_bin)"
    if go_version_meets_min "$ver"; then
      export PATH="$(dirname "$go_bin"):$PATH"
      return 0
    fi
  fi

  local go_root="$WORK_DIR/go-toolchain"
  if [[ -x "$go_root/go/bin/go" ]]; then
    ver="$("$go_root/go/bin/go" env GOVERSION 2>/dev/null || "$go_root/go/bin/go" version | awk '{print $3}')"
    if go_version_meets_min "$ver"; then
      echo "[build_idroid] Reusing staged Go toolchain: $ver ($go_root/go/bin/go)"
      export PATH="$go_root/go/bin:$PATH"
      return 0
    fi
    rm -rf "$go_root"
  fi

  # Auto-fetch official Go >= 1.26 linux-arm64 toolchain into WORK_DIR to satisfy tools/fwprep/go.mod.
  local go_ver
  go_ver="$(resolve_go_download_version)"
  local tar_url="https://go.dev/dl/${go_ver}.linux-arm64.tar.gz"
  local tar_file="$WORK_DIR/${go_ver}.linux-arm64.tar.gz"
  echo "[build_idroid] Downloading ${go_ver} (linux-arm64) for fwprep..."
  mkdir -p "$go_root"
  curl -fsSL --retry 3 --retry-delay 2 "$tar_url" -o "$tar_file"
  tar -xzf "$tar_file" -C "$go_root"
  rm -f "$tar_file"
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
if [[ "$IS_TERMUX" -eq 1 ]] && command -v clang++ >/dev/null 2>&1; then
  CXX_BIN="clang++"
  CC_BIN="clang"
elif command -v g++-14 >/dev/null 2>&1 && command -v gcc-14 >/dev/null 2>&1; then
  CXX_BIN="g++-14"
  CC_BIN="gcc-14"
elif ! command -v g++ >/dev/null 2>&1 && command -v clang++ >/dev/null 2>&1; then
  CXX_BIN="clang++"
  CC_BIN="clang"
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
    CC="$CC_BIN" CXX="$CXX_BIN" CGO_ENABLED=1 ./with-apfs.sh build -trimpath -ldflags="-s -w" -o "$OUT_DIR/fwprep" .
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
