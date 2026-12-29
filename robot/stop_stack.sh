#!/bin/sh
# Stops the supervisor first (so it never respawns daemons mid-shutdown), then every daemon politely, then by force.
stop_supervisor() {
  if [ -f /tmp/loona_supervisor.pid ]; then
    sp=$(cat /tmp/loona_supervisor.pid 2>/dev/null || true)
    [ -z "$sp" ] || kill "$1" "$sp" 2>/dev/null || true
  fi
  for p in $(ps | awk '/robot\/supervisor\.py/ && !/awk/ {print $1}'); do
    kill "$1" "$p" 2>/dev/null || true
  done
}
stop_supervisor -TERM
sleep 0.2
stop_supervisor -KILL

signal_python() {
  for pf in /tmp/loona_webapp.pid /tmp/loona_intentd.pid; do
    [ -f "$pf" ] || continue
    p=$(cat "$pf" 2>/dev/null || true)
    [ -z "$p" ] || kill "$1" "$p" 2>/dev/null || true
  done
  for pat in loona_webapp.py loona_intentd.py; do
    for p in $(ps | awk -v pat="$pat" '$0 ~ pat && !/awk/ {print $1}'); do
      kill "$1" "$p" 2>/dev/null || true
    done
  done
}
signal_python -TERM
killall -TERM loona-perceptiond loona-hald supertonic_worker yolo_worker 2>/dev/null || true
sleep 0.9
signal_python -KILL
killall -KILL loona-perceptiond loona-hald supertonic_worker yolo_worker 2>/dev/null || true
rm -f /dev/shm/fastrtps_* /tmp/loona_hald.sock /tmp/loona_perceptiond.sock /tmp/loona_intentd.sock \
  /tmp/loona_cam_h264.sock /tmp/loona_vivideyes_nv12.bin /tmp/loona_webapp.pid /tmp/loona_intentd.pid \
  /tmp/loona_supervisor.pid /tmp/loona_supervisor.json 2>/dev/null || true
exit 0
