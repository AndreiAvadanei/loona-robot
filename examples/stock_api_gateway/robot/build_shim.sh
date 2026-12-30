#!/usr/bin/env bash
# Reproducible AArch64 build + robot glibc 2.28 / OpenSSL 1.1.1 verification
# for examples/stock_api_gateway/robot/libmii_local_ca.so using Docker (arm64v8).
#
# Prerequisites:
#   - Your own robot's minimal rootfs pulled via tools/pull_robot_rootfs.sh --minimal
#     (expected at LOONA_ROOTFS or ../system/rootfs next to the repo root).
#   - Docker with linux/arm64 support.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/../../.." && pwd)"
ROOTFS="${LOONA_ROOTFS:-$REPO_ROOT/../system/rootfs}"

if [ ! -f "$ROOTFS/lib/libc.so.6" ]; then
  echo "ERROR: robot rootfs not found at $ROOTFS" >&2
  echo "Pull your robot's minimal rootfs first: bash tools/pull_robot_rootfs.sh --minimal" >&2
  exit 1
fi

echo "==> Building AArch64 libmii_local_ca.so against robot glibc 2.28 inside Docker..."
docker run --rm --platform linux/arm64 \
  -v "$HERE:/src" \
  -v "$(cd "$ROOTFS" && pwd):/rootfs:ro" \
  -w /src \
  arm64v8/debian:bookworm bash -lc '
    set -euo pipefail
    if ! command -v gcc >/dev/null 2>&1; then
      apt-get update -qq >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        gcc libc6-dev binutils python3 libssl-dev openssl file >/dev/null
    fi

    # Link with -nostdlib against the robot glibc 2.28 libs so ONLY GLIBC_2.17 symbols are referenced
    gcc -shared -fPIC -O2 -Wall -Wextra -Werror -fno-stack-protector -nostdlib \
      -Wl,-soname,libmii_local_ca.so \
      -o libmii_local_ca.so mii_local_ca.c \
      -L /rootfs/lib -Wl,--no-as-needed \
      -l:libpthread.so.0 -l:libdl.so.2 -l:libc.so.6

    echo "==> ELF metadata & GLIBC symbol versions:"
    file libmii_local_ca.so || true
    readelf -h libmii_local_ca.so | grep -E "Class:|Machine:"
    readelf -d libmii_local_ca.so | grep NEEDED
    readelf -V libmii_local_ca.so | grep -E "Name: GLIBC"

    BAD_VER=$(readelf -V libmii_local_ca.so | grep -oE "GLIBC_2\.[0-9]+" | awk -F. "\$2 > 28 {print}" || true)
    if [ -n "$BAD_VER" ]; then
      echo "FATAL: binary requires glibc newer than robot 2.28: $BAD_VER" >&2
      exit 1
    fi
    echo "GLIBC compatibility check: PASS (<= 2.28)"

    gcc -O2 -Wall -pthread -o /tmp/test_shim_openssl test_shim_openssl.c -lssl -lcrypto -lpthread

    mkdir -p /tmp/shim_test
    openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/shim_test/ca.key -out /tmp/shim_test/ca.pem \
      -days 10 -subj "/CN=LoonaTestCA" -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
    openssl req -newkey rsa:2048 -nodes -keyout /tmp/shim_test/srv.key -out /tmp/shim_test/srv.csr \
      -subj "/CN=euloona.keyirobot.cn" 2>/dev/null
    printf "basicConstraints=CA:FALSE\nsubjectAltName=DNS:euloona.keyirobot.cn,DNS:api.weatherapi.com,DNS:factory.loonaai.com\n" > /tmp/shim_test/ext.cnf
    openssl x509 -req -in /tmp/shim_test/srv.csr -CA /tmp/shim_test/ca.pem -CAkey /tmp/shim_test/ca.key -CAcreateserial \
      -out /tmp/shim_test/srv.pem -days 10 -extfile /tmp/shim_test/ext.cnf 2>/dev/null
    openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/shim_test/rogue.key -out /tmp/shim_test/rogue.pem \
      -days 10 -subj "/CN=euloona.keyirobot.cn" -addext "subjectAltName=DNS:euloona.keyirobot.cn" 2>/dev/null

    python3 - <<PY &
import socket, ssl, threading, time
def serve(port, cert, key):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen(16)
    while True:
        try:
            c, _ = s.accept()
            ss = ctx.wrap_socket(c, server_side=True)
            ss.recv(4096)
            ss.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\nConnection: close\r\n\r\n\"pong\"")
            ss.close()
        except Exception:
            pass
threading.Thread(target=serve, args=(19443, "/tmp/shim_test/srv.pem", "/tmp/shim_test/srv.key"), daemon=True).start()
threading.Thread(target=serve, args=(19444, "/tmp/shim_test/rogue.pem", "/tmp/shim_test/rogue.key"), daemon=True).start()
time.sleep(15)
PY
    SRV_PID=$!
    sleep 1

    echo "==> Running 8 security & compatibility checks:"
    if /tmp/test_shim_openssl fm1230 127.0.0.1 19443 euloona.keyirobot.cn >/dev/null 2>&1; then
      echo "FAIL: control without shim unexpectedly succeeded" >&2; exit 1
    fi
    echo "  [PASS] 1. Without shim: rejected (FM1230 pinned behavior)"

    LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
      /tmp/test_shim_openssl fm1230 127.0.0.1 19443 euloona.keyirobot.cn
    LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
      /tmp/test_shim_openssl fm1230 127.0.0.1 19443 factory.loonaai.com
    echo "  [PASS] 2. With shim (FM1230 store): accepted CA-signed euloona + factory"

    LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
      /tmp/test_shim_openssl default 127.0.0.1 19443 api.weatherapi.com
    echo "  [PASS] 3. With shim (verify_locations): accepted CA-signed weatherapi"

    if LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
      /tmp/test_shim_openssl fm1230 127.0.0.1 19444 euloona.keyirobot.cn >/dev/null 2>&1; then
      echo "FAIL: shim accepted unrelated self-signed cert!" >&2; exit 1
    fi
    echo "  [PASS] 4. With shim: rejected unrelated rogue self-signed cert"

    if LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
      /tmp/test_shim_openssl fm1230 127.0.0.1 19443 euloona.keyirobot.cn wrong.example.com >/dev/null 2>&1; then
      echo "FAIL: shim bypassed hostname verification!" >&2; exit 1
    fi
    echo "  [PASS] 5. With shim: hostname mismatch strictly rejected"

    if LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem LOONA_SAFE_MODE=1 \
      /tmp/test_shim_openssl fm1230 127.0.0.1 19443 euloona.keyirobot.cn >/dev/null 2>&1; then
      echo "FAIL: SAFE_MODE did not disable shim!" >&2; exit 1
    fi
    echo "  [PASS] 6. SAFE_MODE=1: shim cleanly bypassed"

    LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
      /tmp/test_shim_openssl threads 127.0.0.1 19443 euloona.keyirobot.cn
    echo "  [PASS] 7. 16-thread concurrent pthread_once stress test passed"

    if [ -x /rootfs/usr/bin/curl ]; then
      ROBOT_CURL="/rootfs/lib/ld-linux-aarch64.so.1 --library-path /rootfs/lib:/rootfs/usr/lib /rootfs/usr/bin/curl"
      ROBOT_CA="/rootfs/etc/ssl/certs/ca-certificates.crt"
      if $ROBOT_CURL -sf --cacert "$ROBOT_CA" --resolve euloona.keyirobot.cn:19443:127.0.0.1 https://euloona.keyirobot.cn:19443/ping >/dev/null 2>&1; then
        echo "FAIL: robot curl without shim unexpectedly succeeded!" >&2; exit 1
      fi
      BODY=$(LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
        $ROBOT_CURL -sf --cacert "$ROBOT_CA" --resolve euloona.keyirobot.cn:19443:127.0.0.1 https://euloona.keyirobot.cn:19443/ping)
      if [ "$BODY" != "\"pong\"" ]; then
        echo "FAIL: robot curl with shim returned unexpected body: $BODY" >&2; exit 1
      fi
      if LD_PRELOAD=$PWD/libmii_local_ca.so LOONA_LOCAL_CA=/tmp/shim_test/ca.pem \
        $ROBOT_CURL -sf --cacert "$ROBOT_CA" --resolve euloona.keyirobot.cn:19444:127.0.0.1 https://euloona.keyirobot.cn:19444/ping >/dev/null 2>&1; then
        echo "FAIL: robot curl with shim accepted rogue cert!" >&2; exit 1
      fi
      echo "  [PASS] 8. Exact robot rootfs curl + OpenSSL 1.1.1a + glibc 2.28 verified"
    else
      echo "  [SKIP] 8. /rootfs/usr/bin/curl not present in minimal rootfs"
    fi

    kill $SRV_PID 2>/dev/null || true
    rm -f /tmp/test_shim_openssl
  '
chmod 755 "$HERE/libmii_local_ca.so"
echo "==> Done! Verified AArch64 shim ready at: $HERE/libmii_local_ca.so"
