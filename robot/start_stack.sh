#!/bin/sh
# Starts the native Loona stack; called by /usr/sbin/init.sh at boot and by the installer.
# Returns non-zero when loona-hald does not come up, so that init.sh falls back to the stock MII_app.
# Its settings are in config/stack.env.
unset LD_PRELOAD
unset LOONA_LOCAL_CA

HAL_BASE="${LOONA_HOME:-/userdata/loona_hal}"
LOG_DIR="$HAL_BASE/logs"
WEB_PORT=8095
WEB_HTTPS_PORT=8443
SYS_POWER=1
DEEP_SLEEP=1
WEBAPP=1
SUPERVISOR=1
OOM_SOFT_MB=180
HALD_EXTRA=""
INTENT_EXTRA=""
STACK_ENV="${LOONA_STACK_ENV:-$HAL_BASE/config/stack.env}"
[ ! -f "$STACK_ENV" ] || . "$STACK_ENV"
RAW_HALD_EXTRA="$HALD_EXTRA"
[ "${SYS_POWER:-1}" = "0" ] || HALD_EXTRA="$HALD_EXTRA --enable-sys-power"
[ "${DEEP_SLEEP:-1}" = "0" ] || HALD_EXTRA="$HALD_EXTRA --enable-deep-sleep"

mkdir -p "$LOG_DIR" "$HAL_BASE/state"

[ -x "$HAL_BASE/bin/loona-hald" ] || exit 1
[ -x "$HAL_BASE/bin/loona-perceptiond" ] || exit 1

"$HAL_BASE/stop_stack.sh" >/dev/null 2>&1 || true

# Prepare X3M MIPI LCD / Camera / GPIO registers (idempotent)
if command -v devmem >/dev/null 2>&1; then
  devmem 0xA60041b8 32 0xc7 2>/dev/null || true
  devmem 0xA60040c4 32 0x10F 2>/dev/null || true
fi
[ -e /sys/class/gpio/gpio50/value ] || echo 50 2>/dev/null > /sys/class/gpio/export || true
echo out 2>/dev/null > /sys/class/gpio/gpio50/direction || true
echo 1 2>/dev/null > /sys/class/gpio/gpio50/value || true
sleep 0.05
echo 0 2>/dev/null > /sys/class/gpio/gpio50/value || true
echo 0 2>/dev/null > /sys/devices/virtual/graphics/iar_cdev/iar_panel_standby || true
[ -e /sys/class/gpio/gpio51/value ] || echo 51 2>/dev/null > /sys/class/gpio/export || true
echo out 2>/dev/null > /sys/class/gpio/gpio51/direction || true
echo 0 2>/dev/null > /sys/class/gpio/gpio51/value || true
for h in 0 1 2 3; do
  echo 1 2>/dev/null > "/sys/class/vps/mipi_host${h}/param/stop_check_instart" || true
done

MII_LIB="$(for d in /app/MII/*.*.*.MII; do [ -d "$d/lib" ] && echo "${d##*/}"; done | awk -F. '/^[0-9]+\.[0-9]+\.[0-9]+\.MII$/ {n=$1*1000000+$2*1000+$3; if (n>m) {m=n; b=$0}} END {if (b) print "/app/MII/" b "/lib"}')"
export LD_LIBRARY_PATH="${MII_LIB:-/app/MII/1.5.22.MII/lib}:/lib/hbmedia:/lib/hbbpu:/lib/sensorlib:/etc/vio:/etc/cam:/lib:/usr/lib"
export WEB_PORT WEB_HTTPS_PORT

# 1. loona-hald: its process and its socket must be there within 8 seconds
# shellcheck disable=SC2086
nohup "$HAL_BASE/bin/loona-hald" --log-dir "$LOG_DIR" $HALD_EXTRA </dev/null >/dev/null 2>&1 &
HALD_PID=$!
READY=0
i=0
while [ "$i" -lt 32 ]; do
  kill -0 "$HALD_PID" 2>/dev/null || break
  if [ -S /tmp/loona_hald.sock ]; then
    READY=1
    break
  fi
  i=$((i + 1))
  sleep 0.25
done
if [ "$READY" -ne 1 ]; then
  "$HAL_BASE/stop_stack.sh" >/dev/null 2>&1 || true
  exit 1
fi

# 2. loona-perceptiond
nohup "$HAL_BASE/bin/loona-perceptiond" --log-dir "$LOG_DIR" </dev/null >/dev/null 2>&1 &
sleep 1.0

# 3. loona-intentd: voice, music/radio, live voice, vision, stories, maps
export PYTHONPATH="$HAL_BASE/app"
# shellcheck disable=SC2086
nohup python3 "$HAL_BASE/app/intent/loona_intentd.py" --log-dir "$LOG_DIR" $INTENT_EXTRA </dev/null >/dev/null 2>&1 &
echo $! > /tmp/loona_intentd.pid

# 4. loona-webapp: the web page
if [ "${WEBAPP:-1}" = "1" ]; then
  nohup python3 "$HAL_BASE/app/web/loona_webapp.py" --port "$WEB_PORT" --https-port "$WEB_HTTPS_PORT" \
    --log-dir "$LOG_DIR" </dev/null >/dev/null 2>&1 &
  echo $! > /tmp/loona_webapp.pid
fi

# 5. Supervisor watchdog & OOM protection (65s grace so switch_version.sh rollback is never masked)
if [ "${SUPERVISOR:-1}" = "1" ] && [ -f "$HAL_BASE/app/robot/supervisor.py" ]; then
  set -- --hal-base "$HAL_BASE" --log-dir "$LOG_DIR" --web-port "$WEB_PORT" --https-port "$WEB_HTTPS_PORT" \
    --grace-sec 65 --oom-soft-mb "${OOM_SOFT_MB:-180}"
  [ "${WEBAPP:-1}" = "1" ] || set -- "$@" --no-webapp
  [ "${SYS_POWER:-1}" = "0" ] && set -- "$@" --no-sys-power
  [ "${DEEP_SLEEP:-1}" = "0" ] && set -- "$@" --no-deep-sleep
  [ -z "$RAW_HALD_EXTRA" ] || set -- "$@" "--hald-extra=$RAW_HALD_EXTRA"
  [ -z "$INTENT_EXTRA" ] || set -- "$@" "--intent-extra=$INTENT_EXTRA"
  nohup python3 "$HAL_BASE/app/robot/supervisor.py" "$@" </dev/null >/dev/null 2>&1 &
  echo $! > /tmp/loona_supervisor.pid
fi

exit 0
