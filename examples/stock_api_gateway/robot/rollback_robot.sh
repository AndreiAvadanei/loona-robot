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
  ssh -o BatchMode=yes "$ROBOT" '
    p=$(ps | grep "1.2.82.MII_app" | grep -v grep | awk "{print \$1}" | head -n 1)
    [ -n "$p" ] && kill -TERM "$p"
    sleep 2
    cd /app/MII/1.5.22.MII
    nohup env LD_LIBRARY_PATH=:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/ \
      LD_PRELOAD=/usr/lib/libtcmalloc.so SSL_CERT_DIR=/etc/ssl/certs \
      ./1.2.82.MII_app >/userdata/MII/log/MII_app_restored.out 2>&1 &
    echo "  stock MII_app restarted cleanly (pid=$!)"
  '
fi
echo "==> Rollback complete."
