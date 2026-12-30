#!/usr/bin/env bash
# Safe, anti-brick SSH runner for loona-hald-poc.
# - Uploads build/aarch64/loona-hald-poc to /tmp (zero persistent edits to /app or rootfs).
# - Cleanly stops stock MII_app so /dev/spidev2.0, /dev/lpc54113, /dev/ttyS3, and HB_VOT are free.
# - Runs your loona-hald-poc command interactively.
# - ALWAYS restarts stock MII_app via /usr/sbin/init.sh on exit or Ctrl+C!
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
HAL_ROOT="$(cd "$HERE/.." && pwd)"
BIN="$HAL_ROOT/build/aarch64/loona-hald-poc"
ROBOT_HOST="${LOONA_ROBOT_HOST:-loona}"
KEEP_STOPPED=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [--robot <ssh-host>] [--keep-stopped] -- <loona-hald-poc args...>

Examples:
  $(basename "$0") -- sensors --watch
  $(basename "$0") -- led-demo --cycles 2
  $(basename "$0") -- move --demo
  $(basename "$0") -- th1520
  $(basename "$0") -- play AST_F_heart_1
EOF
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --robot) [ $# -ge 2 ] || usage; ROBOT_HOST="$2"; shift 2 ;;
    --keep-stopped) KEEP_STOPPED=1; shift ;;
    --) shift; break ;;
    -h|--help) usage ;;
    *) break ;;
  esac
done

[ $# -gt 0 ] || usage

if [ ! -x "$BIN" ]; then
  echo "AArch64 binary missing at $BIN. Build it first: bash scripts/build_aarch64.sh" >&2
  exit 1
fi

echo "==> Uploading loona-hald-poc to $ROBOT_HOST:/tmp/loona-hald-poc..."
scp -q "$BIN" "$ROBOT_HOST:/tmp/loona-hald-poc"
ssh "$ROBOT_HOST" "chmod +x /tmp/loona-hald-poc"

RESTORED=0
restore_mii_app() {
  if [ "$RESTORED" -eq 1 ]; then
    return
  fi
  RESTORED=1
  if [ "$KEEP_STOPPED" -eq 1 ]; then
    echo "==> --keep-stopped set: leaving stock MII_app stopped."
    return
  fi
  echo ""
  echo "==> Restoring stock MII_app via /usr/sbin/init.sh..."
  ssh "$ROBOT_HOST" '
    killall -q loona-hald-poc 2>/dev/null || true
    _mii_pids() { ps | awk "/(^|[[:space:]\/])[0-9]+\.[0-9]+\.[0-9]+\.MII_app([[:space:]]|\$)/ && !/awk/ {print \$1}"; }
    if [ -z "$(_mii_pids)" ]; then
      export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/"
      nohup /usr/sbin/init.sh </dev/null >/dev/null 2>&1 &
      sleep 2
    fi
    _mii_pids | grep . || echo "WARNING: MII_app did not appear yet"
  ' || true
}
trap restore_mii_app EXIT INT TERM

echo "==> Stopping stock MII_app temporarily on $ROBOT_HOST..."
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
  echo "MII_app stopped."
'

echo "==> Running: /tmp/loona-hald-poc $*"
# Quote args safely for remote shell
REMOTE_ARGS=""
for a in "$@"; do
  REMOTE_ARGS="$REMOTE_ARGS $(printf '%q' "$a")"
done

SSH_TTY_FLAG=""
if [ -t 0 ]; then
  SSH_TTY_FLAG="-t"
fi
ssh $SSH_TTY_FLAG "$ROBOT_HOST" "LD_LIBRARY_PATH=/lib/hbmedia:/lib/sensorlib:/etc/vio:/lib:/usr/lib /tmp/loona-hald-poc$REMOTE_ARGS"
