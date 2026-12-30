#!/usr/bin/env bash
# Anti-brick, reversible installer for Stock Loona API Gateway PoC (LAN-Server / Raspberry Pi mode).
#
# Safety guarantees:
#   - NEVER modifies /app/MII/<ver>.MII/<ver>.MII_app, /init.rc, or sshd.
#   - Runs a pre-flight TLS check FROM the robot to your gateway BEFORE editing
#     /usr/sbin/init.sh or /etc/hosts; aborts if unreachable or cert fails.
#   - Stores all files under /userdata/loona_api_poc/.
#   - Guards LD_PRELOAD with a SAFE_MODE kill-switch in /usr/sbin/init.sh.
#   - Optional outbound blocking (--block-outbound) is OFF by default so you choose
#     between router firewall blocking, on-robot blackhole routes, or neither.
#
# Usage:
#   bash robot/install_on_robot.sh --gateway-ip <PI_LAN_IP> [--robot loona] \
#     [--ca-cert state/certs/loona_local_ca.pem] [--shim robot/libmii_local_ca.so] \
#     [--dns-mode] [--ntp-ip <ROUTER_IP>] [--block-outbound] [--dry-run] [--restart-app]
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
POC_ROOT="$(cd "$HERE/.." && pwd)"

ROBOT="loona"
GATEWAY_IP=""
CA_CERT="$POC_ROOT/state/certs/loona_local_ca.pem"
SHIM_SO="$HERE/libmii_local_ca.so"
DNS_MODE=0
NTP_IP=""
BLOCK_OUTBOUND=0
DRY_RUN=0
RESTART_APP=0

while [ $# -gt 0 ]; do
  case "$1" in
    --gateway-ip) GATEWAY_IP="$2"; shift 2 ;;
    --robot) ROBOT="$2"; shift 2 ;;
    --ca-cert) CA_CERT="$2"; shift 2 ;;
    --shim) SHIM_SO="$2"; shift 2 ;;
    --dns-mode) DNS_MODE=1; shift ;;
    --ntp-ip) NTP_IP="$2"; shift 2 ;;
    --block-outbound) BLOCK_OUTBOUND=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --restart-app) RESTART_APP=1; shift ;;
    -h|--help)
      sed -n '1,17p' "$0"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$GATEWAY_IP" ]; then
  echo "ERROR: --gateway-ip <LAN_IP_OF_GATEWAY> is required" >&2
  exit 2
fi
if [ ! -f "$CA_CERT" ]; then
  echo "ERROR: CA cert not found at $CA_CERT (run: python3 gateway.py init-ca --config config.json --gateway-ip $GATEWAY_IP)" >&2
  exit 1
fi
if [ ! -f "$SHIM_SO" ]; then
  echo "ERROR: AArch64 shim not found at $SHIM_SO (run: bash robot/build_shim.sh)" >&2
  exit 1
fi

REMOTE_DIR="/userdata/loona_api_poc"
DOMAINS=(
  "euloona.keyirobot.cn"
  "usloona.keyirobot.cn"
  "apiusloona.keyirobot.cn"
  "bjloona.keyirobot.cn"
  "jploona.keyirobot.cn"
  "auloona.keyirobot.cn"
  "loonaotacdn.keyirobot.cn"
  "factory.loonaai.com"
  "joyinside.jd.com"
  "api.weatherapi.com"
  "api.openai.com"
  "generativelanguage.googleapis.com"
)

echo "=== Stock Loona API Gateway PoC Installer ==="
echo "  Robot SSH host : $ROBOT"
echo "  Gateway LAN IP : $GATEWAY_IP"
echo "  CA cert        : $CA_CERT"
echo "  Shim binary    : $SHIM_SO"
echo "  Hosts mode     : $([ "$DNS_MODE" = "1" ] && echo "LAN DNS (skip /etc/hosts)" || echo "Managed /etc/hosts block")"
echo "  Block outbound : $([ "$BLOCK_OUTBOUND" = "1" ] && echo "YES (24 blackhole routes + sinkholes)" || echo "NO (optional; see --block-outbound or router firewall)")"
echo "  NTP override   : ${NTP_IP:-none}"
echo "  Dry-run        : $DRY_RUN"

echo "==> [1/4] Pre-flight check: SSH, disk space, and gateway TLS reachability from robot..."
ssh -o BatchMode=yes -o ConnectTimeout=8 "$ROBOT" "mkdir -p '$REMOTE_DIR'"
scp -q -o BatchMode=yes "$CA_CERT" "$ROBOT:$REMOTE_DIR/loona_local_ca.pem"
scp -q -o BatchMode=yes "$SHIM_SO" "$ROBOT:$REMOTE_DIR/libmii_local_ca.so"

ssh -o BatchMode=yes "$ROBOT" "
  set -e
  chmod 644 '$REMOTE_DIR/loona_local_ca.pem'
  chmod 755 '$REMOTE_DIR/libmii_local_ca.so'

  ROOT_FREE=\$(df -k / | tail -n 1 | awk '{print \$4}')
  UD_FREE=\$(df -k /userdata | tail -n 1 | awk '{print \$4}')
  echo \"  Free space: /=\${ROOT_FREE}KB, /userdata=\${UD_FREE}KB\"
  [ \"\$ROOT_FREE\" -gt 20480 ] || { echo 'ABORT: / has <20MB free' >&2; exit 1; }
  [ \"\$UD_FREE\" -gt 102400 ] || { echo 'ABORT: /userdata has <100MB free' >&2; exit 1; }

  PONG=\$(curl -sS --max-time 5 --cacert '$REMOTE_DIR/loona_local_ca.pem' \
    --resolve 'euloona.keyirobot.cn:8001:$GATEWAY_IP' \
    -X POST 'https://euloona.keyirobot.cn:8001/ping')
  echo \"  Pre-flight :8001/ping -> \$PONG\"
  echo \"\$PONG\" | grep -q pong || { echo 'ABORT: gateway :8001/ping failed' >&2; exit 1; }

  PONG2=\$(curl -sS --max-time 5 --cacert '$REMOTE_DIR/loona_local_ca.pem' \
    --resolve 'euloona.keyirobot.cn:8500:$GATEWAY_IP' \
    -X POST 'https://euloona.keyirobot.cn:8500/ping')
  echo \"  Pre-flight :8500/ping -> \$PONG2\"
  echo \"\$PONG2\" | grep -q pong || { echo 'ABORT: gateway :8500/ping failed' >&2; exit 1; }
"

if [ "$DRY_RUN" = "1" ]; then
  echo "==> DRY RUN complete. Pre-flight PASSED! No system files (/etc/hosts, /usr/sbin/init.sh) were modified."
  exit 0
fi

echo "==> [2/4] Installing SAFE_MODE-guarded LD_PRELOAD hook into /usr/sbin/init.sh..."
ssh -o BatchMode=yes "$ROBOT" "python3 - <<'PY'
import pathlib, shutil

p = pathlib.Path('/usr/sbin/init.sh')
orig = pathlib.Path('/usr/sbin/init.sh.loona_poc_orig')
if not orig.exists():
    shutil.copy2(p, orig)
    print('  saved backup:', orig)

txt = orig.read_text()
marker = '        # launch mode select'
if marker not in txt:
    raise SystemExit('ABORT: expected marker not found in /usr/sbin/init.sh (firmware mismatch)')

block = '''        # loona_api_poc private CA trust hook (kill-switch: touch /userdata/loona_api_poc/SAFE_MODE)
        if [ ! -f /userdata/loona_api_poc/SAFE_MODE ] && [ -f /userdata/loona_api_poc/libmii_local_ca.so ] && [ -f /userdata/loona_api_poc/loona_local_ca.pem ]; then
            export LOONA_LOCAL_CA=\"/userdata/loona_api_poc/loona_local_ca.pem\"
            if [ -n \"\${LD_PRELOAD:-}\" ]; then
                export LD_PRELOAD=\"\$LD_PRELOAD:/userdata/loona_api_poc/libmii_local_ca.so\"
            else
                export LD_PRELOAD=\"/userdata/loona_api_poc/libmii_local_ca.so\"
            fi
        fi

'''
txt = txt.replace(marker, block + marker, 1)
p.write_text(txt)
print('  patched /usr/sbin/init.sh cleanly from backup baseline')
PY
sh -n /usr/sbin/init.sh
chmod 755 /usr/sbin/init.sh"

if [ "$DNS_MODE" = "0" ]; then
  echo "==> [3/4] Writing managed /etc/hosts block -> $GATEWAY_IP..."
  DOM_CSV="$(IFS=,; echo "${DOMAINS[*]}")"
  ssh -o BatchMode=yes "$ROBOT" "python3 - '$GATEWAY_IP' '$DOM_CSV' <<'PY'
import pathlib, re, shutil, sys

gw_ip = sys.argv[1]
domains = [d for d in sys.argv[2].split(',') if d]
hosts = pathlib.Path('/etc/hosts')
bak = pathlib.Path('/userdata/loona_api_poc/hosts.orig')
if not bak.exists():
    shutil.copy2(hosts, bak)

txt = hosts.read_text()
txt = re.sub(r'\n?# BEGIN loona_api_poc\n.*?# END loona_api_poc\n?', '\n', txt, flags=re.S)
txt = txt.rstrip() + '\n\n# BEGIN loona_api_poc\n'
for d in domains:
    txt += f'{gw_ip} {d}\n'
txt += '# END loona_api_poc\n'
hosts.write_text(txt)
print(f'  wrote {len(domains)} API domain mappings (-> {gw_ip}) to /etc/hosts')
PY"
else
  echo "==> [3/4] Skipping /etc/hosts (--dns-mode selected)."
fi

if [ "$BLOCK_OUTBOUND" = "1" ]; then
  echo "==> [3b/4] Enabling optional on-robot outbound blocking (24 blackhole routes + sinkholes)..."
  bash "$HERE/outbound_block.sh" --enable --robot "$ROBOT"
fi

if [ -n "$NTP_IP" ]; then
  echo "==> [3c/4] Redirecting /etc/chrony.conf to local NTP $NTP_IP..."
  ssh -o BatchMode=yes "$ROBOT" "
    [ -f /etc/chrony.conf.loona_poc_orig ] || cp /etc/chrony.conf /etc/chrony.conf.loona_poc_orig
    printf 'server %s iburst\ndriftfile /var/lib/chrony/drift\nmakestep 1 3\nrtcsync\n' '$NTP_IP' > /etc/chrony.conf
    killall chronyd 2>/dev/null || true
    /usr/sbin/chronyd &
  "
fi

if [ "$RESTART_APP" = "1" ]; then
  echo "==> [4/4] Restarting stock MII_app with Private-CA shim..."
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
    PRELOAD="/userdata/loona_api_poc/libmii_local_ca.so"
    [ -f /usr/lib/libtcmalloc.so ] && PRELOAD="/usr/lib/libtcmalloc.so:$PRELOAD"
    nohup env LD_LIBRARY_PATH=:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/ \
      LOONA_LOCAL_CA=/userdata/loona_api_poc/loona_local_ca.pem \
      LD_PRELOAD="$PRELOAD" \
      SSL_CERT_DIR=/etc/ssl/certs \
      "./$APP_BIN" </dev/null >/userdata/MII/log/MII_app_api_poc.out 2>&1 &
    echo "  $APP_BIN restarted from $APP_DIR (pid=$!)"
REMOTE_EOF
else
  echo "==> [4/4] Installed cleanly! Reboot the robot or re-run with --restart-app to activate."
fi

echo "Emergency kill-switch on robot: ssh $ROBOT 'touch /userdata/loona_api_poc/SAFE_MODE'"
echo "Full 1-command rollback       : bash robot/rollback_robot.sh --robot $ROBOT --restart-app"
