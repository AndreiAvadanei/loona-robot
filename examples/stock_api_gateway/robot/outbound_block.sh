#!/usr/bin/env bash
# Optional on-robot outbound blocker for stock Loona (1.2.82.MII_app).
#
# Loona's kernel (4.14.74) has no iptables/nftables, and two bundled vendor
# libraries contain 24 hardcoded public IPv4s that bypass DNS and /etc/hosts:
#   - libauth_kewosi-x3m.so : 114.114.114.114, 119.29.29.29, 223.5.5.5
#   - libagora-rtc-sdk.so   : 21 hardcoded Agora RTC edge IPs
#
# When running the gateway on a LAN server (e.g. Raspberry Pi), a single router
# firewall rule blocking WAN egress from the robot's IP is the strongest layer.
# This script provides an optional ON-ROBOT layer using kernel blackhole routes
# (/sbin/ip route replace blackhole <ip>/32) plus /etc/hosts 0.0.0.0 sinkholes.
#
# Usage:
#   bash robot/outbound_block.sh --enable  [--robot loona] [--no-sinkholes]
#   bash robot/outbound_block.sh --disable [--robot loona]
#   bash robot/outbound_block.sh --status  [--robot loona]
#   bash robot/outbound_block.sh --enable  --local   # when run directly on Loona
set -euo pipefail

ROBOT="loona"
ACTION=""
LOCAL=0
USE_SINKHOLES=1

BLACKHOLE_IPS="114.114.114.114 119.29.29.29 223.5.5.5 \
106.14.12.130 107.155.51.193 112.126.96.46 115.236.96.54 118.190.148.38 \
13.124.182.235 13.127.149.196 13.209.247.137 15.206.47.129 193.118.34.186 \
199.190.44.132 23.98.43.152 35.178.208.187 47.107.39.93 50.171.126.121 \
52.194.158.59 52.52.84.170 52.58.56.244 54.65.86.72 58.220.220.196 61.147.236.154"

SINKHOLE_DOMAINS="dui.ai api.dui.ai auth.dui.ai dds.dui.ai asr.dui.ai res.download.dui.ai \
auth.duiopen.com api.duiopen.com lasr.duiopen.com oauth2.duiopen.com tts.duiopen.com \
agora.io agoraio.cn ap1-tls.agora.io ap2-tls.agora.io ap1-tls.agoraio.cn ap2-tls.agoraio.cn \
stun.kinesisvideo.eu-central-1.amazonaws.com \
stun.kinesisvideo.us-east-1.amazonaws.com \
stun.kinesisvideo.ap-northeast-1.amazonaws.com \
stun.kinesisvideo.ap-northeast-2.amazonaws.com \
stun.kinesisvideo.cn-north-1.amazonaws.com.cn \
stun.kinesisvideo.cn-northwest-1.amazonaws.com.cn"

while [ $# -gt 0 ]; do
  case "$1" in
    --enable) ACTION="enable"; shift ;;
    --disable) ACTION="disable"; shift ;;
    --status) ACTION="status"; shift ;;
    --robot) ROBOT="$2"; shift 2 ;;
    --local) LOCAL=1; shift ;;
    --no-sinkholes) USE_SINKHOLES=0; shift ;;
    -h|--help)
      sed -n '1,21p' "$0"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$ACTION" ]; then
  echo "ERROR: specify one of --enable, --disable, or --status" >&2
  exit 2
fi

run_target() {
  if [ "$LOCAL" = "1" ]; then
    sh -c "$1"
  else
    ssh -o BatchMode=yes "$ROBOT" "$1"
  fi
}

case "$ACTION" in
  enable)
    run_target "
      set -e
      if [ -x /sbin/ip ]; then
        for ip in $BLACKHOLE_IPS; do
          /sbin/ip route replace blackhole \"\${ip}/32\" 2>/dev/null || true
        done
        echo 'Installed 24 kernel blackhole routes for hardcoded vendor IPs.'
      else
        echo 'WARNING: /sbin/ip not found; skipped kernel blackhole routes.' >&2
      fi
      if [ '$USE_SINKHOLES' = '1' ]; then
        python3 - '$SINKHOLE_DOMAINS' <<'PY'
import pathlib, re, sys
domains = [d for d in sys.argv[1].split() if d]
hosts = pathlib.Path('/etc/hosts')
txt = hosts.read_text()
txt = re.sub(r'\n?# BEGIN loona_api_poc_block.*?# END loona_api_poc_block\n?', '\n', txt, flags=re.S)
txt = txt.rstrip() + '\n\n# BEGIN loona_api_poc_block\n'
for d in domains:
    txt += f'0.0.0.0 {d}\n'
txt += '# END loona_api_poc_block\n'
hosts.write_text(txt)
print(f'Added {len(domains)} 0.0.0.0 sinkhole entries to /etc/hosts.')
PY
      fi
    "
    ;;
  disable)
    run_target "
      set -e
      if [ -x /sbin/ip ]; then
        for ip in $BLACKHOLE_IPS; do
          /sbin/ip route del blackhole \"\${ip}/32\" 2>/dev/null || true
        done
        echo 'Removed kernel blackhole routes.'
      fi
      python3 - <<'PY'
import pathlib, re
hosts = pathlib.Path('/etc/hosts')
txt = hosts.read_text()
txt = re.sub(r'\n?# BEGIN loona_api_poc_block.*?# END loona_api_poc_block\n?', '\n', txt, flags=re.S)
hosts.write_text(txt.rstrip() + '\n')
print('Removed /etc/hosts sinkhole block.')
PY
    "
    ;;
  status)
    run_target "
      echo '--- Active blackhole routes ---'
      /sbin/ip route show type blackhole 2>/dev/null || true
      echo '--- /etc/hosts sinkhole block ---'
      sed -n '/# BEGIN loona_api_poc_block/,/# END loona_api_poc_block/p' /etc/hosts 2>/dev/null || true
    "
    ;;
esac
