#!/usr/bin/env bash
# Safe, anti-brick two-daemon SSH runner for loona-hald + loona-perceptiond on real Loona X3M.
# - Uploads build/aarch64/loona-hald and build/aarch64/loona-perceptiond to /tmp (zero rootfs edits).
# - Cleanly stops stock MII_app and cleans stale FastDDS SHM segments.
# - Runs stock cold-boot ToF pinmux (setup_tof @ 0xd84620: devmem + gpio50) and sleep-recovery sysfs
#   resets (iar_panel_standby=0, gpio51=0, mipi_host0..3 stop_check_instart=1).
# - Probes Linux unshare(CLONE_NEWNET) support before starting loona-perceptiond (warns loudly if
#   kernel lacks CONFIG_NET_NS and falls back to --no-isolate-net only when requested/necessary).
# - ALWAYS cleanly stops both daemons and restores stock MII_app on Ctrl+C / EXIT!
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
HAL_ROOT="$(cd "$HERE/.." && pwd)"
HALD_BIN="$HAL_ROOT/build/aarch64/loona-hald"
PERC_BIN="$HAL_ROOT/build/aarch64/loona-perceptiond"
ROBOT_HOST="${LOONA_ROBOT_HOST:-loona}"
KEEP_STOPPED=0
ALLOW_NO_NETNS=0
ENABLE_SYS_POWER=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [options] [-- <extra loona-hald args...>]

Options:
  --robot <ssh-host>     SSH host alias/IP (default: loona or \$LOONA_ROBOT_HOST)
  --keep-stopped         Leave stock MII_app stopped on exit
  --allow-no-netns       Fall back to --no-isolate-net if kernel lacks CLONE_NEWNET
  --enable-sys-power     Pass --enable-sys-power to loona-hald (enables real PowerOFF)
  -h, --help             Show this help
EOF
  exit 1
}

EXTRA_HALD_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --robot) [ $# -ge 2 ] || usage; ROBOT_HOST="$2"; shift 2 ;;
    --keep-stopped) KEEP_STOPPED=1; shift ;;
    --allow-no-netns) ALLOW_NO_NETNS=1; shift ;;
    --enable-sys-power) ENABLE_SYS_POWER=1; shift ;;
    --) shift; EXTRA_HALD_ARGS=("$@"); break ;;
    -h|--help) usage ;;
    *) EXTRA_HALD_ARGS+=("$1"); shift ;;
  esac
done

for B in "$HALD_BIN" "$PERC_BIN"; do
  if [ ! -x "$B" ]; then
    echo "ERROR: Missing AArch64 binary $B. Build first: bash scripts/build_aarch64.sh" >&2
    exit 1
  fi
done

echo "==> Uploading loona-hald & loona-perceptiond to $ROBOT_HOST:/tmp/..."
scp -q "$HALD_BIN" "$PERC_BIN" "$ROBOT_HOST:/tmp/"
ssh "$ROBOT_HOST" "chmod +x /tmp/loona-hald /tmp/loona-perceptiond"

RESTORED=0
restore_robot() {
  if [ "$RESTORED" -eq 1 ]; then
    return
  fi
  RESTORED=1
  echo ""
  echo "==> Stopping loona-perceptiond & loona-hald cleanly..."
  ssh "$ROBOT_HOST" '
    killall -TERM loona-perceptiond 2>/dev/null || true
    killall -TERM loona-hald 2>/dev/null || true
    sleep 1
    killall -KILL loona-perceptiond loona-hald 2>/dev/null || true
    rm -f /tmp/loona_hald.sock /tmp/loona_perceptiond.sock /tmp/loona_vivideyes_nv12.bin
  ' || true
  if [ "$KEEP_STOPPED" -eq 1 ]; then
    echo "==> --keep-stopped set: leaving stock MII_app stopped."
    return
  fi
  echo "==> Restoring stock MII_app via /usr/sbin/init.sh..."
  ssh "$ROBOT_HOST" '
    _mii_pids() { ps | awk "/(^|[[:space:]\/])[0-9]+\.[0-9]+\.[0-9]+\.MII_app([[:space:]]|\$)/ && !/awk/ {print \$1}"; }
    if [ -z "$(_mii_pids)" ]; then
      export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/"
      nohup /usr/sbin/init.sh </dev/null >/dev/null 2>&1 &
      sleep 2
    fi
    _mii_pids | grep . || echo "WARNING: MII_app did not appear yet"
  ' || true
}
trap restore_robot EXIT INT TERM

echo "==> Stopping stock MII_app and preparing X3M hardware (ToF pinmux, camera, display)..."
ssh "$ROBOT_HOST" '
  _mii_pids() { ps | awk "/(^|[[:space:]\/])[0-9]+\.[0-9]+\.[0-9]+\.MII_app([[:space:]]|\$)/ && !/awk/ {print \$1}"; }
  PIDS=$(_mii_pids)
  if [ -n "$PIDS" ]; then
    kill -TERM $PIDS 2>/dev/null || true
    for i in 1 2 3 4 5 6 7 8 9 10; do
      [ -n "$(_mii_pids)" ] || break
      sleep 0.3
    done
    PIDS=$(_mii_pids)
    if [ -n "$PIDS" ]; then
      kill -KILL $PIDS 2>/dev/null || true
      for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
        [ -n "$(_mii_pids)" ] || break
        sleep 0.3
      done
    fi
  fi
  killall -TERM loona-perceptiond loona-hald 2>/dev/null || true
  rm -f /dev/shm/fastrtps_* /tmp/loona_hald.sock /tmp/loona_perceptiond.sock /tmp/loona_vivideyes_nv12.bin 2>/dev/null || true

  # Stock setup_tof() @ 0xd84620: cold-boot pinmux + gpio50 reset pulse
  if command -v devmem >/dev/null 2>&1; then
    devmem 0xA60041b8 32 0xc7 2>/dev/null || true
    devmem 0xA60040c4 32 0x10F 2>/dev/null || true
  fi
  [ -e /sys/class/gpio/gpio50/value ] || echo 50 > /sys/class/gpio/export 2>/dev/null || true
  echo out > /sys/class/gpio/gpio50/direction 2>/dev/null || true
  echo 1 > /sys/class/gpio/gpio50/value 2>/dev/null || true
  sleep 0.05
  echo 0 > /sys/class/gpio/gpio50/value 2>/dev/null || true

  # Recover from stock SLEEP/CHARGE_FG low_power() state
  echo 0 > /sys/devices/virtual/graphics/iar_cdev/iar_panel_standby 2>/dev/null || true
  [ -e /sys/class/gpio/gpio51/value ] || echo 51 > /sys/class/gpio/export 2>/dev/null || true
  echo out > /sys/class/gpio/gpio51/direction 2>/dev/null || true
  echo 0 > /sys/class/gpio/gpio51/value 2>/dev/null || true
  for h in 0 1 2 3; do
    echo 1 > "/sys/class/vps/mipi_host${h}/param/stop_check_instart" 2>/dev/null || true
  done
  echo "Hardware prepared cleanly."
'

PERC_NET_FLAG=""
if ! ssh "$ROBOT_HOST" 'unshare --net true 2>/dev/null'; then
  if [ "$ALLOW_NO_NETNS" -eq 1 ]; then
    echo "WARNING: Kernel lacks unshare --net; using --no-isolate-net as allowed by --allow-no-netns."
    PERC_NET_FLAG="--no-isolate-net"
  else
    echo "WARNING: unshare CLI probe unavailable/failed; loona-perceptiond will attempt unshare(CLONE_NEWNET) directly (pass --allow-no-netns to allow fallback)."
  fi
fi

REMOTE_HALD_ARGS=""
if [ "$ENABLE_SYS_POWER" -eq 1 ]; then
  REMOTE_HALD_ARGS="$REMOTE_HALD_ARGS --enable-sys-power"
fi
for a in "${EXTRA_HALD_ARGS[@]+"${EXTRA_HALD_ARGS[@]}"}"; do
  REMOTE_HALD_ARGS="$REMOTE_HALD_ARGS $(printf '%q' "$a")"
done

echo "==> Launching loona-hald + loona-perceptiond on $ROBOT_HOST (Ctrl+C to stop and restore stock MII_app)..."
SSH_TTY_FLAG=""
if [ -t 0 ]; then
  SSH_TTY_FLAG="-t"
fi
ssh $SSH_TTY_FLAG "$ROBOT_HOST" "
  set -e
  MII_LIB=\$(for d in /app/MII/*.*.*.MII; do [ -d \"\$d/lib\" ] && echo \"\${d##*/}\"; done | awk -F. '/^[0-9]+\.[0-9]+\.[0-9]+\.MII\$/ {n=\$1*1000000+\$2*1000+\$3; if (n>m) {m=n; b=\$0}} END {if (b) print \"/app/MII/\" b \"/lib\"}')
  export LD_LIBRARY_PATH=\"\${MII_LIB:-/app/MII/1.5.22.MII/lib}:/lib/hbmedia:/lib/hbbpu:/lib/sensorlib:/etc/vio:/etc/cam:/lib:/usr/lib\"
  /tmp/loona-hald$REMOTE_HALD_ARGS &
  HALD_PID=\$!
  for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    [ -S /tmp/loona_hald.sock ] && break
    sleep 0.2
  done
  /tmp/loona-perceptiond $PERC_NET_FLAG &
  PERC_PID=\$!
  trap 'kill -TERM \$PERC_PID \$HALD_PID 2>/dev/null || true; wait' INT TERM EXIT
  wait \$HALD_PID \$PERC_PID
"
