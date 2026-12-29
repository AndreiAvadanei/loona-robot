#!/usr/bin/env bash
# Reproducible AArch64 Cortex-A53 build of libtinyasr_loona.so (tinyasr 0.2.0 C-API + int16 shim)
# Targets Loona's exact ABI: Linux 4.14.74, aarch64 ARMv8.0-A (Cortex-A53), glibc <= 2.28.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
HAL_ROOT="$(cd "$HERE/.." && pwd)"
ROOTFS="${LOONA_ROOTFS:-$HAL_ROOT/../system/rootfs}"
[ -f "$ROOTFS/lib/libc.so.6" ] || { echo "ERROR: robot rootfs not found at $ROOTFS" >&2; exit 1; }

TINYASR_VER="0.2.0"
TINYASR_SHA256="f39c8d30e19eb3864e2cee4b2c545d82adda86744664e5fcf7705c9694efaf35"
CACHE_DIR="$HAL_ROOT/build/tinyasr_cache"
OUT_DIR="$HAL_ROOT/build/aarch64"
mkdir -p "$CACHE_DIR" "$OUT_DIR"

TARBALL="$CACHE_DIR/tinyasr-$TINYASR_VER.tar.gz"
if [ ! -f "$TARBALL" ]; then
  echo "==> Downloading tinyasr-$TINYASR_VER sdist from PyPI..."
  URL="$(curl -fsSL "https://pypi.org/pypi/tinyasr/$TINYASR_VER/json" | grep -oE 'https://[^"]+/tinyasr-'"$TINYASR_VER"'\.tar\.gz' | head -1)"
  curl -fsSL -o "$TARBALL" "$URL"
fi
if command -v sha256sum >/dev/null 2>&1; then
  echo "$TINYASR_SHA256  $TARBALL" | sha256sum -c -
else
  echo "$TINYASR_SHA256  $TARBALL" | shasum -a 256 -c -
fi

if [ ! -d "$CACHE_DIR/tinyasr-$TINYASR_VER/vendor/tinyasr" ]; then
  tar -xzf "$TARBALL" -C "$CACHE_DIR"
fi

# Build reusable buster+rust1.85 image once so rebuilds are fast
BUILDER_IMG="loona-tinyasr-builder:buster-rust1.85"
if ! docker image inspect "$BUILDER_IMG" >/dev/null 2>&1; then
  echo "==> Building cached $BUILDER_IMG (arm64v8/debian:buster + Rust 1.85.1)..."
  docker build --platform linux/arm64 -t "$BUILDER_IMG" - <<'EOF'
FROM arm64v8/debian:buster
RUN sed -i 's|deb.debian.org/debian|archive.debian.org/debian|g; s|security.debian.org/debian-security|archive.debian.org/debian-security|g; /buster-updates/d' /etc/apt/sources.list && \
    apt-get -o Acquire::Check-Valid-Until=false update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      gcc libc6-dev binutils file curl ca-certificates && \
    rm -rf /var/lib/apt/lists/*
ENV RUSTUP_HOME=/usr/local/rustup \
    CARGO_HOME=/usr/local/cargo \
    PATH=/usr/local/cargo/bin:$PATH
RUN curl -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain 1.85.1 && \
    rustc --version && cargo --version
EOF
fi

echo "==> Compiling tinyasr-$TINYASR_VER (Cortex-A53) + libtinyasr_loona.so in $BUILDER_IMG..."
docker run --rm --platform linux/arm64 \
  -v "$HAL_ROOT:/hal" -v "$(cd "$ROOTFS" && pwd):/rootfs:ro" -w /hal \
  "$BUILDER_IMG" bash -lc '
    set -euo pipefail
    SRC="/hal/build/tinyasr_cache/tinyasr-'"$TINYASR_VER"'/vendor/tinyasr"
    TARGET_DIR="/hal/build/tinyasr_cache/cargo_target"

    # Compile strictly for ARMv8.0-A Cortex-A53 baseline (tinyasr handles dotprod/i8mm runtime dispatch safely)
    RUSTFLAGS="-C target-cpu=cortex-a53 -C relocation-model=pic" \
      cargo build --release --offline --features c-api \
        --manifest-path "$SRC/Cargo.toml" \
        --target-dir "$TARGET_DIR"

    LIB_A="$TARGET_DIR/release/libtinyasr.a"
    OUT_SO="/hal/build/aarch64/libtinyasr_loona.so"

    gcc -O3 -mcpu=cortex-a53 -fPIC -shared \
      -I"$SRC/include" \
      -o "$OUT_SO" \
      /hal/src/tinyasr_loona_shim.c \
      -Wl,--whole-archive "$LIB_A" -Wl,--no-whole-archive \
      -Wl,--gc-sections \
      -lpthread -ldl -lm

    strip --strip-unneeded "$OUT_SO"

    echo "==> Auditing ELF ABI & exported symbols of $OUT_SO:"
    file "$OUT_SO"
    ls -lh "$OUT_SO"
    readelf -d "$OUT_SO" | grep NEEDED || true
    BAD_GLIBC=$(readelf -V "$OUT_SO" | grep -oE "GLIBC_2\.[0-9]+" | awk -F. "\$2 > 28 {print}" | sort -u || true)
    if [ -n "$BAD_GLIBC" ]; then
      echo "FATAL: $OUT_SO requires glibc > 2.28: $BAD_GLIBC" >&2
      exit 1
    fi
    echo "GLIBC version ceiling check: PASS (<= 2.28)"

    echo "==> Exported tinyasr_* symbols:"
    nm -D --defined-only "$OUT_SO" | grep " tinyasr_" | head -n 30

    # Smoke-test dlopen + tinyasr_version() under exact robot ld-linux-aarch64.so.1!
    cat > /tmp/test_dlopen.c << "CEOF"
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
int main(int argc, char **argv) {
    void *h = dlopen(argv[1], RTLD_NOW);
    if (!h) { fprintf(stderr, "dlopen failed: %s\n", dlerror()); return 1; }
    uint32_t (*ver)(void) = (uint32_t (*)(void))dlsym(h, "tinyasr_version");
    void *push16 = dlsym(h, "tinyasr_file_push_pcm16");
    if (!ver || !push16) { fprintf(stderr, "missing symbols\n"); return 2; }
    printf("dlopen OK! tinyasr_version() = %u, push_pcm16=%p\n", ver(), push16);
    dlclose(h);
    return 0;
}
CEOF
    gcc -O2 -o /tmp/test_dlopen /tmp/test_dlopen.c -ldl
    ROBOT_LD="/rootfs/lib/ld-linux-aarch64.so.1"
    ROBOT_LIB="/rootfs/lib:/rootfs/usr/lib"
    "$ROBOT_LD" --library-path "$ROBOT_LIB" /tmp/test_dlopen "$OUT_SO"
  '

echo "==> Done! Built $OUT_DIR/libtinyasr_loona.so"
