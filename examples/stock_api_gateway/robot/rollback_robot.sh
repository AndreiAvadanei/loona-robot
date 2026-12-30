#!/usr/bin/env bash
# Guaranteed 1-command rollback for the Stock Loona API Gateway PoC.
# Usage:
#   bash robot/rollback_robot.sh [--robot loona] [--safe-mode-only] [--restart-app]
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROBOT="loona"
SAFE_ONLY=0
RESTART_APP=0

while [ $# -gt 0 ]; do
  case "$1" in
    --robot) ROBOT="$2"; shift 2 ;;
    --safe-mode-only) SAFE_ONLY=1; shift ;;
    --restart-app) RESTART_APP=1; shift ;;
    -h|--help)
      sed -n '1,5p' "$0"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [ "$SAFE_ONLY" = "1" ]; then
  ssh -o BatchMode=yes "$ROBOT" '
    mkdir -p /userdata/loona_api_poc
    touch /userdata/loona_api_poc/SAFE_MODE
    echo "SAFE_MODE enabled (LD_PRELOAD shim is now a transparent no-op)."
  '
  exit 0
fi

echo "==> Removing optional outbound blackhole routes & sinkholes (if any)..."
bash "$HERE/outbound_block.sh" --disable --robot "$ROBOT" || true

echo "==> Rolling back Stock Loona API Gateway PoC hooks on $ROBOT..."
ssh -o BatchMode=yes "$ROBOT" "
python3 - <<'PY'
import pathlib, re, shutil

hosts = pathlib.Path('/etc/hosts')
txt = hosts.read_text()
txt = re.sub(r'\n?# BEGIN loona_api_poc\n.*?# END loona_api_poc\n?', '\n', txt, flags=re.S)
txt = re.sub(r'\n?# BEGIN loona_api_poc_block\n.*?# END loona_api_poc_block\n?', '\n', txt, flags=re.S)
hosts.write_text(txt.rstrip() + '\n')
print('  cleaned /etc/hosts')

orig = pathlib.Path('/usr/sbin/init.sh.loona_poc_orig')
if orig.exists():
    shutil.copy2(orig, '/usr/sbin/init.sh')
    print('  restored /usr/sbin/init.sh from', orig)

cbak = pathlib.Path('/etc/chrony.conf.loona_poc_orig')
if cbak.exists():
    shutil.copy2(cbak, '/etc/chrony.conf')
    print('  restored /etc/chrony.conf from', cbak)
PY
chmod 755 /usr/sbin/init.sh
rm -f /userdata/loona_api_poc/libmii_local_ca.so /userdata/loona_api_poc/SAFE_MODE
"

if [ "$RESTART_APP" = "1" ]; then
  ssh -o BatchMode=yes "$ROBOT" sh -s <<'REMOTE_EOF'
    set -e
    TARGET=$(python3 - <<'PY'
import os, pathlib, re, sys

root = pathlib.Path('/app/MII')
ver_re = re.compile(r'^(\d+)\.(\d+)\.(\d+)\.MII$')
app_re = re.compile(r'^(\d+)\.(\d+)\.(\d+)\.MII_app$')

best = None
if root.is_dir():
    for d in root.iterdir():
        m = ver_re.match(d.name)
        if m and d.is_dir():
            ver = tuple(int(x) for x in m.groups())
            if best is None or ver > best[0]:
                best = (ver, d)

if best is None:
    sys.exit('ABORT: no /app/MII/<ver>.MII directory found')

apps = [f for f in best[1].iterdir() if app_re.match(f.name) and os.access(str(f), os.X_OK)]
if len(apps) != 1:
    sys.exit('ABORT: expected 1 executable *.MII_app in %s, found %d' % (best[1], len(apps)))

print(str(best[1]) + ' ' + apps[0].name)
PY
)
    APP_DIR="${TARGET%% *}"
    APP_BIN="${TARGET##* }"

    pids=$(ps | grep -E "[0-9]+\.[0-9]+\.[0-9]+\.MII_app" | grep -v grep | awk '{print $1}' || true)
    for p in $pids; do kill -TERM "$p" 2>/dev/null || true; done
    sleep 2
    pids2=$(ps | grep -E "[0-9]+\.[0-9]+\.[0-9]+\.MII_app" | grep -v grep | awk '{print $1}' || true)
    for p in $pids2; do kill -9 "$p" 2>/dev/null || true; done
    sleep 1

    cd "$APP_DIR"
    if [ -f /usr/lib/libtcmalloc.so ]; then
      nohup env LD_LIBRARY_PATH=:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/ \
        LD_PRELOAD=/usr/lib/libtcmalloc.so SSL_CERT_DIR=/etc/ssl/certs \
        "./$APP_BIN" </dev/null >/userdata/MII/log/MII_app_restored.out 2>&1 &
    else
      nohup env LD_LIBRARY_PATH=:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/ \
        SSL_CERT_DIR=/etc/ssl/certs \
        "./$APP_BIN" </dev/null >/userdata/MII/log/MII_app_restored.out 2>&1 &
    fi
    echo "  stock $APP_BIN restarted cleanly from $APP_DIR (pid=$!)"
REMOTE_EOF
fi
echo "==> Rollback complete."
