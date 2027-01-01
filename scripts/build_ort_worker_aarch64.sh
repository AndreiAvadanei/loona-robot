#!/usr/bin/env bash
# AArch64 build of one ONNX Runtime worker inside Debian buster (glibc 2.28, GLIBCXX 3.4.25: the robot's versions),
# followed by a real run under the loader and libraries of the robot's rootfs.
# Usage: build_ort_worker_aarch64.sh yolo_worker|supertonic_worker
set -euo pipefail

HAL_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOTFS="${LOONA_ROOTFS:-$HAL_ROOT/../system/rootfs}"
NAME="${1:-}"
case "$NAME" in yolo_worker|supertonic_worker) ;; *) echo "Usage: $(basename "$0") yolo_worker|supertonic_worker" >&2; exit 2 ;; esac
[ -f "$ROOTFS/lib/libc.so.6" ] || { echo "ERROR: robot rootfs not found at $ROOTFS" >&2; exit 1; }
YOLO_TEST_MODEL=""
if [ "$NAME" = yolo_worker ]; then
  if [ -f "$HAL_ROOT/models/loona_floor_320.onnx" ]; then
    if [ ! -f "$HAL_ROOT/models/loona_floor_320.labels.txt" ]; then
      echo "ERROR: models/loona_floor_320.labels.txt is missing — run: bash scripts/fetch_yolo_model.sh --force" >&2
      exit 1
    fi
    YOLO_TEST_MODEL="models/loona_floor_320.onnx"
  elif [ -f "$HAL_ROOT/models/loona_floor_416.onnx" ]; then
    if [ ! -f "$HAL_ROOT/models/loona_floor_416.labels.txt" ]; then
      echo "ERROR: models/loona_floor_416.labels.txt is missing alongside models/loona_floor_416.onnx" >&2
      exit 1
    fi
    YOLO_TEST_MODEL="models/loona_floor_416.onnx"
  elif [ -f "$HAL_ROOT/models/yolo26n_416.onnx" ]; then
    YOLO_TEST_MODEL="models/yolo26n_416.onnx"
  else
    echo "ERROR: no YOLO model found (expected models/loona_floor_320.onnx or models/yolo26n_416.onnx) — run: bash scripts/fetch_yolo_model.sh" >&2
    exit 1
  fi
fi
mkdir -p "$HAL_ROOT/build/aarch64"

docker run --rm --platform linux/arm64 -e NAME="$NAME" -e YOLO_TEST_MODEL="$YOLO_TEST_MODEL" \
  -v "$HAL_ROOT:/hal" -v "$(cd "$ROOTFS" && pwd):/rootfs:ro" -w /hal \
  arm64v8/debian:buster bash -lc '
    set -euo pipefail
    sed -i "s|deb.debian.org|archive.debian.org|g; s|security.debian.org|archive.debian.org|g; /buster-updates/d" /etc/apt/sources.list
    apt-get -o Acquire::Check-Valid-Until=false update -qq >/dev/null
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq g++ binutils file >/dev/null

    ORT=third_party/onnxruntime
    BIN=build/aarch64/$NAME
    g++ -std=c++17 -O3 -DNDEBUG -Wall -Wextra -I "$ORT/include" "src/$NAME.cpp" \
      -L "$ORT/aarch64" -lonnxruntime -lpthread -ldl -lm "-Wl,-rpath,\$ORIGIN/../lib" -o "$BIN.new"
    strip "$BIN.new"

    readelf -d "$BIN.new" | grep -E "NEEDED|RUNPATH|RPATH"
    BAD=$(readelf -V "$BIN.new" | grep -oE "GLIBC(XX)?_[0-9.]+" | sort -u | awk -F"[_.]" "(\$1 == \"GLIBC\" && \$3 > 28) || (\$1 == \"GLIBCXX\" && \$4 > 25)")
    [ -z "$BAD" ] || { echo "FATAL: newer than the robot: $BAD" >&2; exit 1; }
    echo "[PASS] GLIBC <= 2.28 and GLIBCXX <= 3.4.25"

    run() { /rootfs/lib/ld-linux-aarch64.so.1 --library-path "/hal/$ORT/aarch64:/rootfs/lib:/rootfs/usr/lib" "/hal/$BIN.new" "$@"; }
    if [ "$NAME" = yolo_worker ]; then
      echo "==> Verifying yolo_worker against $YOLO_TEST_MODEL..."
      run --model "$YOLO_TEST_MODEL" --image tests/fixtures/bus.jpg --threads 2
    else
      run --model-dir models/supertonic3_q8 --voice F1 --lang ro --steps 4 --threads 4 --seed 42 \
        --text "Bună! Eu sunt Loona, robotul tău." --out-wav /tmp/verify.wav --wav-16k
      file /tmp/verify.wav
    fi
    chmod 755 "$BIN.new"
    mv -f "$BIN.new" "$BIN"
  '
ls -lh "$HAL_ROOT/build/aarch64/$NAME"
