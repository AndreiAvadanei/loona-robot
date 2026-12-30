#!/usr/bin/env bash
# Tries the current code on the robot without installing it: everything goes to /tmp/loona_run and is gone at the next
# reboot. It uses the settings, API keys, state and models of the installed stack (/userdata/loona_hal).
# Ctrl+C stops it and starts again what the robot normally runs.
set -euo pipefail

HAL_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/robot_lib.sh
. "$HAL_ROOT/scripts/robot_lib.sh"
RUN=/tmp/loona_run
DETACH=0
WEB_PORT=8095
SYS_POWER=1
DEEP_SLEEP=1
WEBAPP=1
INTENT_EXTRA=""

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

  --robot <ssh-host>   SSH host (default: loona)
  --detach             Leave it running and return
  --no-proactive       No actions of her own
  --no-webapp          Without the web page
  --no-sys-power       Never really power off or reboot
  --no-deep-sleep      Never really suspend
  --web-port <port>    Web page over HTTP (default: 8095)
EOF
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --robot) [ $# -ge 2 ] || usage; ROBOT_HOST="$2"; shift 2 ;;
    --detach) DETACH=1; shift ;;
    --no-proactive) INTENT_EXTRA="--no-proactive"; shift ;;
    --no-webapp) WEBAPP=0; shift ;;
    --no-sys-power) SYS_POWER=0; shift ;;
    --no-deep-sleep) DEEP_SLEEP=0; shift ;;
    --web-port) [ $# -ge 2 ] || usage; WEB_PORT="$2"; shift 2 ;;
    *) usage ;;
  esac
done
need_binaries

echo "==> Sending the code to $ROBOT_HOST:$RUN..."
rssh "$ROBOT_HOST" "
  [ -f /userdata/loona_hal/config/config.robot.json ] || { echo 'ERROR: no settings on the robot yet: run install_permanent_on_robot.sh --install once' >&2; exit 1; }
  mkdir -p $RUN/bin /userdata/loona_hal/logs
  for d in config state logs lib models yt_runtime; do ln -sfn /userdata/loona_hal/\$d $RUN/\$d; done"
send_app "$RUN/app"
for b in $ROBOT_PROGRAMS; do
  send_if_changed "$HAL_ROOT/build/aarch64/$b" "$RUN/bin/$b" 755
done
send_file "$HAL_ROOT/robot/stop_stack.sh" "$RUN/stop_stack.sh" 755
printf 'WEB_PORT=%s\nWEB_HTTPS_PORT=8443\nSYS_POWER=%s\nDEEP_SLEEP=%s\nWEBAPP=%s\nINTENT_EXTRA="%s"\n' \
  "$WEB_PORT" "$SYS_POWER" "$DEEP_SLEEP" "$WEBAPP" "$INTENT_EXTRA" | rssh "$ROBOT_HOST" "cat > $RUN/stack.env"

normal_again() {
  trap - EXIT INT TERM
  echo "==> Starting again what the robot normally runs..."
  rssh "$ROBOT_HOST" "
    sh $RUN/stop_stack.sh
    export LD_LIBRARY_PATH=\${LD_LIBRARY_PATH:-}:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/
    nohup /usr/sbin/init.sh </dev/null >/dev/null 2>&1 &" || true
}
trap normal_again EXIT INT TERM

echo "==> Starting..."
rssh "$ROBOT_HOST" "
  for sig in TERM KILL; do
    for i in 1 2 3 4 5 6 7 8 9 10; do
      p=\$(ps | awk '/(^|[[:space:]\/])[0-9]+\.[0-9]+\.[0-9]+\.MII_app([[:space:]]|\$)/ && !/awk/ {print \$1}')
      [ -n \"\$p\" ] || break
      [ \$i -gt 1 ] || kill -\$sig \$p
      sleep 0.3
    done
  done
  LOONA_HOME=$RUN LOONA_STACK_ENV=$RUN/stack.env sh $RUN/app/robot/start_stack.sh"
echo "    http://<robot>:$WEB_PORT   |   ssh $ROBOT_HOST python3 $RUN/app/tools/loona_monitor.py"

if [ "$DETACH" -eq 1 ]; then
  trap - EXIT INT TERM
  exit 0
fi
echo "==> Running; Ctrl+C stops it."
rssh "$ROBOT_HOST" "tail -n 0 -F /userdata/loona_hal/logs/*.log" || true
