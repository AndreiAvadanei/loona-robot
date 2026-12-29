#!/usr/bin/env bash
# Reproducible Docker ARM64 musl builder for Loona's standalone yt-dlp runtime.
# Uses yt-dlp 2026+ with YouTube visionos/tv_simply/web_safari clients (no Node/V8
# needed on Loona's 39-bit VA Linux 4.14.74 kernel; zero glibc 2.23 dependencies).
set -euo pipefail

mkdir -p "$(dirname "$0")/../third_party/yt_runtime"
OUT_DIR="$(cd "$(dirname "$0")/../third_party/yt_runtime" && pwd)"
OUT_TAR="$OUT_DIR/yt_runtime_aarch64.tar.gz"

echo "[build_yt_runtime] Building lean ARM64 musl Python + yt-dlp zipapp..."
docker run --rm --platform linux/arm64 -v "$OUT_DIR:/out" alpine:edge sh -c '
set -e
apk add --no-cache python3 curl ca-certificates >/dev/null
mkdir -p /tmp/yt_runtime/bin /tmp/yt_runtime/lib /tmp/yt_runtime/cache

curl -fsSL -o /tmp/yt_runtime/yt-dlp https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp
chmod +x /tmp/yt_runtime/yt-dlp
python3 /tmp/yt_runtime/yt-dlp --version

cp -a /lib/ld-musl-aarch64.so.1 /tmp/yt_runtime/lib/
cp -a /usr/bin/python3* /tmp/yt_runtime/bin/
ldd /usr/bin/python3 2>/dev/null | awk "/=>/ {print \$3}" | while read -r so; do
  [ -f "$so" ] && cp -aL "$so" /tmp/yt_runtime/lib/
done

PYVER="$(python3 -c "import sys; print(f\"{sys.version_info.major}.{sys.version_info.minor}\")")"
mkdir -p "/tmp/yt_runtime/lib/python${PYVER}"
cp -a "/usr/lib/python${PYVER}/"* "/tmp/yt_runtime/lib/python${PYVER}/"

rm -rf "/tmp/yt_runtime/lib/python${PYVER}/test" \
       "/tmp/yt_runtime/lib/python${PYVER}/ensurepip" \
       "/tmp/yt_runtime/lib/python${PYVER}/idlelib" \
       "/tmp/yt_runtime/lib/python${PYVER}/tkinter" \
       "/tmp/yt_runtime/lib/python${PYVER}/turtledemo" \
       "/tmp/yt_runtime/lib/python${PYVER}/pydoc_data" \
       "/tmp/yt_runtime/lib/python${PYVER}/config-"* 2>/dev/null || true
find "/tmp/yt_runtime/lib/python${PYVER}" -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

find "/tmp/yt_runtime/lib/python${PYVER}/lib-dynload" -name "*.so" | while read -r mod; do
  ldd "$mod" 2>/dev/null | awk "/=>/ {print \$3}" | while read -r so; do
    [ -f "$so" ] && cp -aL "$so" /tmp/yt_runtime/lib/
  done
done

cat > /tmp/yt_runtime/bin/yt-dlp-musl << EOF
#!/bin/sh
DIR="\$(cd "\$(dirname "\$0")/.." && pwd)"
export PYTHONHOME="\$DIR"
export PYTHONPATH="\$DIR/lib/python${PYVER}:\$DIR/lib/python${PYVER}/lib-dynload"
export SSL_CERT_FILE="\${SSL_CERT_FILE:-/etc/ssl/certs/ca-certificates.crt}"
exec "\$DIR/lib/ld-musl-aarch64.so.1" --library-path "\$DIR/lib" "\$DIR/bin/python3" "\$DIR/yt-dlp" --cache-dir "\$DIR/cache" --extractor-args "youtube:player_client=visionos,tv_simply,web_safari" "\$@"
EOF
chmod +x /tmp/yt_runtime/bin/yt-dlp-musl

du -sh /tmp/yt_runtime
tar -czf /out/yt_runtime_aarch64.tar.gz -C /tmp yt_runtime
ls -lh /out/yt_runtime_aarch64.tar.gz
'
echo "[build_yt_runtime] Done: $OUT_TAR"
