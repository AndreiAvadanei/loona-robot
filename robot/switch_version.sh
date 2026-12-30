#!/bin/sh
# Run by the installer on the robot, from the freshly sent app.new: stops the running stack, takes over from the old
# gateway if there is one, puts the new version in place and starts it. If anything goes wrong on the way, or the new
# version does not answer within a minute, the previous version is put back and started.
set -eu
trap '' HUP PIPE  # the connection that started this may be gone when the previous version has to be put back
HOME_DIR="${LOONA_HOME:-/userdata/loona_hal}"
LAUNCHERS="start_stack.sh stop_stack.sh wifi_boot.sh"
STAGE=untouched
MIGRATED=0
cd "$HOME_DIR"

app_pids() {
  ps | awk '(/loona_gateway serve/ || /(^|[[:space:]\/])[0-9]+\.[0-9]+\.[0-9]+\.MII_app([[:space:]]|$)/) && !/awk/ {print $1}'
}

stop_everything() {
  sh app.new/robot/stop_stack.sh
  if [ -x /etc/init.d/loona_gateway ]; then
    /etc/init.d/loona_gateway stop >/dev/null 2>&1 || true
  fi
  for sig in TERM KILL; do
    for p in $(app_pids); do kill "-$sig" "$p" 2>/dev/null || true; done
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      [ -n "$(app_pids)" ] || return 0
      sleep 0.3
    done
  done
}

healthy() {
  i=0
  while [ "$i" -lt 60 ]; do
    i=$((i + 1))
    for pf in /tmp/loona_intentd.pid /tmp/loona_webapp.pid; do
      [ -s "$pf" ] || continue
      kill -0 "$(cat "$pf")" 2>/dev/null || { echo "    $(basename "$pf" .pid) stopped by itself" >&2; return 1; }
    done
    if [ -S /tmp/loona_intentd.sock ] && pidof loona-hald >/dev/null &&
       { [ "$WEBAPP" = 0 ] || python3 -c "import sys, urllib.request as u; u.urlopen('http://127.0.0.1:' + sys.argv[1] + '/health', timeout=2)" "$PORT" 2>/dev/null; }; then
      return 0
    fi
    sleep 1
  done
  return 1
}

go_back() {
  trap - EXIT
  set +e
  echo "    The new version could not be started; going back to the previous one." >&2
  sh "$HOME_DIR/stop_stack.sh" 2>/dev/null
  if [ "$STAGE" = switched ]; then
    [ "$MIGRATED" -eq 0 ] || python3 app/robot/migrate_gateway.py undo
    rm -rf failed
    mkdir failed
    mv app failed/app
    [ ! -d previous/app ] || mv previous/app app
    for d in bin lib; do
      for f in previous/$d/*; do
        [ ! -f "$f" ] || mv -f "$f" "$d/"
      done
    done
    for f in $LAUNCHERS; do
      if [ -f "previous/$f" ]; then mv -f "previous/$f" "$f"; else rm -f "$f"; fi
    done
    rm -rf previous
  fi
  sync
  if [ -x start_stack.sh ] && ./start_stack.sh >>logs/switch.log 2>&1; then
    echo "    The previous version is running again (the failed one is in failed/, its messages in logs/)." >&2
  else
    LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/" nohup /usr/sbin/init.sh </dev/null >/dev/null 2>&1 &
    echo "    Started the stock app." >&2
  fi
  exit 1
}

# The first install writes the settings, later ones keep what is on the robot
mkdir -p config state logs bin lib models
[ -f config/stack.env ] || cp app.new/default.stack.env config/stack.env
set_env() {
  [ -n "$2" ] || return 0
  grep -v "^$1=" config/stack.env > config/stack.env.new || true
  echo "$1=$2" >> config/stack.env.new
  mv -f config/stack.env.new config/stack.env
}
set_env WEB_PORT "${SET_WEB_PORT:-}"
set_env WEB_HTTPS_PORT "${SET_WEB_HTTPS_PORT:-}"
set_env DEEP_SLEEP "${SET_DEEP_SLEEP:-}"
PORT=$(WEB_PORT=8095 && . ./config/stack.env && echo "${WEB_PORT:-8095}")
WEBAPP=$(WEBAPP=1 && . ./config/stack.env && echo "${WEBAPP:-1}")

trap go_back EXIT
stop_everything

[ -f state/.migrated_from_gateway ] || MIGRATED=1
python3 app.new/robot/migrate_gateway.py migrate
[ -f config/config.robot.json ] || cp app.new/default.config.robot.json config/config.robot.json

# previous/ keeps what this version replaces
rm -rf previous failed
mkdir -p previous/bin previous/lib
for f in $LAUNCHERS; do
  [ ! -f "$f" ] || cp -p "$f" previous/
done
STAGE=switched
[ ! -d app ] || mv app previous/app
mv app.new app
for d in bin lib; do
  for f in $d.new/*; do
    [ -f "$f" ] || continue
    b=$(basename "$f")
    [ ! -f "$d/$b" ] || mv -f "$d/$b" "previous/$d/$b"
    mv -f "$f" "$d/$b"
  done
  rm -rf $d.new
done
for f in $LAUNCHERS; do
  cp "app/robot/$f" "$f.new"
  chmod 755 "$f.new"
  mv -f "$f.new" "$f"
done
sync

./start_stack.sh >logs/switch.log 2>&1  # not to the connection: a script that can't write its messages would stop
healthy
trap - EXIT
pidof loona-perceptiond >/dev/null || echo "    WARNING: loona-perceptiond (camera, distances) is not running: see logs/perceptiond.log" >&2
echo "    The new version answers on port $PORT."
