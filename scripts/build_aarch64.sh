#!/usr/bin/env bash
# Reproducible AArch64 build for Loona (Horizon X3M, Linux 4.14.74, glibc 2.28, GLIBCXX <= 3.4.25)
# Uses arm64v8/debian:buster (exact glibc 2.28, GCC 8.3, FFmpeg ABI 58/58/56/5/3, ALSA 2, SQLite3)
# and verifies execution, full BehaviorEngine + two-daemon IPC, and clean vendor .so ABI resolution
# directly under the robot's extracted ld-linux-aarch64.so.1 + rootfs shared libraries!
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
HAL_ROOT="$(cd "$HERE/.." && pwd)"
ROOTFS="${LOONA_ROOTFS:-$HAL_ROOT/../system/rootfs}"

if [ ! -f "$ROOTFS/lib/libc.so.6" ]; then
  echo "ERROR: robot rootfs not found at $ROOTFS" >&2
  exit 1
fi

mkdir -p "$HAL_ROOT/build/aarch64"

echo "==> Building AArch64 loona-hald, loona-perceptiond, loona-hald-poc & tests in arm64v8/debian:buster..."
docker run --rm --platform linux/arm64 \
  -v "$HAL_ROOT:/hal" -v "$(cd "$ROOTFS" && pwd):/rootfs:ro" -w /hal \
  arm64v8/debian:buster bash -lc '
    set -euo pipefail
    sed -i "s|deb.debian.org/debian|archive.debian.org/debian|g; s|security.debian.org/debian-security|archive.debian.org/debian-security|g; /buster-updates/d" /etc/apt/sources.list
    if ! command -v g++ >/dev/null 2>&1 || [ ! -f /usr/include/sqlite3.h ] || [ ! -f /usr/include/aarch64-linux-gnu/libavformat/avformat.h ]; then
      apt-get -o Acquire::Check-Valid-Until=false update -qq >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        g++ make binutils file libsqlite3-dev \
        libavformat-dev libavcodec-dev libavutil-dev libswscale-dev libswresample-dev libasound2-dev >/dev/null
    fi

    MII_VER=$(ls -1 /rootfs/app/MII 2>/dev/null | grep -E "^[0-9]+\.[0-9]+\.[0-9]+\.MII$" | sort -t. -k1,1n -k2,2n -k3,3n | while read -r d; do if [ -d "/rootfs/app/MII/$d/lib" ]; then echo "$d"; fi; done | tail -n 1 || true)
    [ -n "$MII_VER" ] || { echo "ERROR: no /rootfs/app/MII/<ver>.MII/lib found" >&2; exit 1; }
    MAT_VER=$(ls -1 /rootfs/app/MII/resource/material 2>/dev/null | grep -E "^[0-9]+\.[0-9]+\.[0-9]+\.MII\.material$" | sort -t. -k1,1n -k2,2n -k3,3n | while read -r d; do if [ -f "/rootfs/app/MII/resource/material/$d/material.db" ]; then echo "$d"; fi; done | tail -n 1 || true)
    [ -n "$MAT_VER" ] || { echo "ERROR: no /rootfs/app/MII/resource/material/<ver>.MII.material/material.db found" >&2; exit 1; }
    echo "==> Detected robot rootfs versions: app=$MII_VER material=$MAT_VER"
    if [ -f build/aarch64/loona-perceptiond ] && ! readelf -d build/aarch64/loona-perceptiond 2>/dev/null | grep -Fq "/app/MII/$MII_VER/lib"; then
      rm -f build/aarch64/loona-perceptiond
    fi

    make BUILD_DIR=build/aarch64 CXX=g++ ENABLE_AV=1 MII_APP_DIR="/app/MII/$MII_VER" \
      EXTRA_CXXFLAGS="-O3 -mcpu=cortex-a53 -fomit-frame-pointer -Werror" \
      all tests

    echo "==> Auditing ELF ABI & ZERO-CLOUD DT_NEEDED across all AArch64 binaries:"
    for BIN in build/aarch64/loona-hald build/aarch64/loona-perceptiond build/aarch64/loona-hald-poc; do
      echo "--- $BIN ---"
      file "$BIN"
      NEEDED=$(readelf -d "$BIN" | grep NEEDED || true)
      echo "$NEEDED"
      if echo "$NEEDED" | grep -qiE "duilite|kewosi|agora|aws|kvs|Microsoft|azure|speech"; then
        echo "FATAL: forbidden China/cloud .so detected in $BIN!" >&2
        exit 1
      fi
      BAD_GLIBC=$(readelf -V "$BIN" | grep -oE "GLIBC_2\.[0-9]+" | awk -F. "\$2 > 28 {print}" || true)
      if [ -n "$BAD_GLIBC" ]; then
        echo "FATAL: $BIN requires glibc > 2.28: $BAD_GLIBC" >&2
        exit 1
      fi
      BAD_CXX=$(readelf -V "$BIN" | grep -oE "GLIBCXX_3\.4\.[0-9]+" | awk -F. "\$3 > 25 {print}" || true)
      if [ -n "$BAD_CXX" ]; then
        echo "FATAL: $BIN requires GLIBCXX > 3.4.25: $BAD_CXX" >&2
        exit 1
      fi
    done
    echo "ABI & zero-cloud audit: PASS (GLIBC <= 2.28, GLIBCXX <= 3.4.25, ZERO cloud libs)"

    ROBOT_LD="/rootfs/lib/ld-linux-aarch64.so.1"
    ROBOT_LIB="/rootfs/lib/hbmedia:/rootfs/lib/hbbpu:/rootfs/lib/sensorlib:/rootfs/etc/vio:/rootfs/etc/cam:/rootfs/lib:/rootfs/usr/lib"
    VENDOR_LIB="/rootfs/app/MII/$MII_VER/lib"
    WORKFLOW_JSON="/rootfs/app/MII/$MII_VER/solution_configs/workflow.json"
    MAT_ROOT="/rootfs/app/MII/resource/material/$MAT_VER"
    MAT_DB="$MAT_ROOT/material.db"
    MAT_DIR="$MAT_ROOT/AST_F_heart_1"

    echo "==> [1/6] Executing loona-hald-poc --self-test, --check-hbmedia & --check-jack under EXACT robot ld.so:"
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/loona-hald-poc --self-test
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/loona-hald-poc --check-hbmedia
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/loona-hald-poc --check-jack

    echo "==> [2/6] Executing test_hal_protocol (real .txt + .mp4) under EXACT robot ld.so:"
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/test_hal_protocol \
      "$MAT_DIR/AST_F_heart_1.txt" "$MAT_DIR/AST_F_heart_1.mp4"

    echo "==> [3/6] Executing test_behavior_engine (real material.db + 50k benchmark) under EXACT robot ld.so:"
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/test_behavior_engine "$MAT_DB"

    echo "==> [4/6] Executing test_exhaustive_compat (ALL ~1,373 .txt + 55 modes + 100k chaos + live PTY + 16-client IPC) under EXACT robot ld.so:"
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/test_exhaustive_compat /rootfs "$MAT_ROOT"

    echo "==> [5/6] Verifying clean offline vendor .so dlopen + C++ ABI symbols under EXACT robot ld.so:"
    "$ROBOT_LD" --library-path "$VENDOR_LIB:$ROBOT_LIB" build/aarch64/loona-perceptiond \
      --check-vendor-libs "$VENDOR_LIB" --workflow-json "$WORKFLOW_JSON"

    echo "==> [6/6] Executing two-daemon IPC integration test (loona-hald + loona-perceptiond) natively on AArch64:"
    # Run tests/test_daemon_ipc via env LD_LIBRARY_PATH on buster (same glibc 2.28/libstdc++ ABI)
    # since fork+exec invokes binaries directly without ld.so wrapper
    LD_LIBRARY_PATH="$ROBOT_LIB" build/aarch64/test_daemon_ipc \
      build/aarch64/loona-hald build/aarch64/loona-perceptiond "$MAT_DB" "$MAT_ROOT"

    echo "==> Benchmarking real animations (H.264 + AAC 16/48 kHz + NEON CW90) on robot libs:"
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/loona-hald-poc --bench-mp4 "$MAT_DIR/AST_F_heart_1.mp4"
    "$ROBOT_LD" --library-path "$ROBOT_LIB" build/aarch64/loona-hald-poc --bench-mp4 "$MAT_ROOT/G_starting_up_2_1/G_starting_up_2_1.mp4"
  '

ls -lh "$HAL_ROOT/build/aarch64/loona-hald" \
       "$HAL_ROOT/build/aarch64/loona-perceptiond" \
       "$HAL_ROOT/build/aarch64/loona-hald-poc"
echo "==> Done! All robot-verified AArch64 binaries ready in $HAL_ROOT/build/aarch64/"
