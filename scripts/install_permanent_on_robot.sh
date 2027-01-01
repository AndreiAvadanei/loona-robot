#!/usr/bin/env bash
# Installs the native Loona stack on the robot for good, and takes it off again.
#
# Safety:
#   1. /init.rc, /etc/init.d/adbd and /app/MII/<ver>.MII/<ver>.MII_app are never modified.
#   2. Everything lives in /userdata/loona_hal: app/ (code, replaced as a whole), bin/, lib/, models/, yt_runtime/,
#      config/ (settings, API keys), state/ (music, maps, memory...), logs/.
#   3. SSH and Wi-Fi start before any app (robot/boot_hooks.py).
#   4. The boot scripts found at the first install are kept as *.loona_hal_orig; new ones are syntax-checked first.
#   5. /userdata/loona_hal/DISABLE brings back the stock app at the next boot; so does a loona-hald that cannot start.
#   6. If the new version does not answer within a minute, the previous one is put back and started.
set -euo pipefail

HAL_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/robot_lib.sh
. "$HAL_ROOT/scripts/robot_lib.sh"
ACTION=""
WEB_PORT=""
WEB_HTTPS_PORT=""
DEEP_SLEEP=""
SYNC_MODELS=0
SYNC_CONFIG=0
SET_SECRETS=0
YES=0

usage() {
  cat <<EOF
Usage: $(basename "$0") <action> [options]

Actions (choose one):
  --install             Put this version on the robot, take over from the old gateway if needed, and start it
  --uninstall           Restore the original boot scripts and start the stock app
  --disable             The next boot starts the stock app
  --enable              The next boot starts the native stack
  --status              Boot scripts, daemons and files, as they are now
  --remove-old-gateway  Delete what the retired loona_gateway left on the robot (only lists it, unless --yes is given)

Options:
  --robot <ssh-host>    SSH host (default: loona)
  --web-port <port>     Web page over HTTP (kept in config/stack.env; first install: 8095)
  --https-port <port>   Web page over HTTPS (kept in config/stack.env; first install: 8443)
  --no-deep-sleep       The robot only dozes when it sleeps (kept in config/stack.env)
  --sync-config         Replace the settings on the robot with config/config.robot.json
  --sync-models         Send the voice model and the YouTube program again even if they are there
  --set-secrets         Store GEMINI_API_KEY, ELEVENLABS_API_KEY and LOONA_CONTROL_TOKEN from this shell on the robot
  --yes                 Confirms --remove-old-gateway
  -h, --help            Show this help
EOF
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --install|--uninstall|--disable|--enable|--status|--remove-old-gateway) ACTION="${1#--}"; shift ;;
    --robot) [ $# -ge 2 ] || usage; ROBOT_HOST="$2"; shift 2 ;;
    --web-port) [ $# -ge 2 ] || usage; WEB_PORT="$2"; shift 2 ;;
    --https-port) [ $# -ge 2 ] || usage; WEB_HTTPS_PORT="$2"; shift 2 ;;
    --no-deep-sleep) DEEP_SLEEP=0; shift ;;
    --sync-config) SYNC_CONFIG=1; shift ;;
    --set-secrets) SET_SECRETS=1; shift ;;
    --yes) YES=1; shift ;;
    --sync-models) SYNC_MODELS=1; shift ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done

[ -n "$ACTION" ] || usage

case "$ACTION" in
  status)
    rssh "$ROBOT_HOST" '
      echo "=== Kill-switch ==="
      [ -f /userdata/loona_hal/DISABLE ] && echo "DISABLED (/userdata/loona_hal/DISABLE present -> stock MII_app on boot)" || echo "ENABLED (native HAL stack on boot)"
      echo "=== Boot Hooks ==="
      grep -q "loona_hal boot hook" /etc/init.d/appinit.sh 2>/dev/null && echo "appinit.sh : HOOKED (backup: $(ls -1 /etc/init.d/appinit.sh.loona_hal_orig 2>/dev/null || echo MISSING))" || echo "appinit.sh : STOCK"
      grep -q "loona_hal/start_stack.sh" /usr/sbin/init.sh 2>/dev/null && echo "init.sh    : HOOKED (backup: $(ls -1 /usr/sbin/init.sh.loona_hal_orig 2>/dev/null || echo MISSING))" || echo "init.sh    : STOCK"
      echo "=== Running Processes ==="
      _pid_alive() { p=$(cat "$1" 2>/dev/null || true); [ -n "$p" ] && kill -0 "$p" 2>/dev/null && echo "$p" || echo NONE; }
      echo "loona-hald        : $(pidof loona-hald 2>/dev/null || echo NONE)"
      echo "loona-perceptiond : $(pidof loona-perceptiond 2>/dev/null || echo NONE)"
      echo "loona-intentd     : $(_pid_alive /tmp/loona_intentd.pid)"
      echo "loona-webapp      : $(_pid_alive /tmp/loona_webapp.pid)"
      echo "loona-supervisor  : $(_pid_alive /tmp/loona_supervisor.pid)"
      _mii_pids() { ps | awk "/(^|[[:space:]\/])[0-9]+\.[0-9]+\.[0-9]+\.MII_app([[:space:]]|\$)/ && !/awk/ {print \$1}" | tr "\n" " " | sed "s/ $//"; }
      echo "stock MII_app     : $(_mii_pids | grep . || echo NONE)"
      echo "loona_sshd        : $(pidof dropbear sshd 2>/dev/null || echo CHECK)"
      echo "=== Installed Files ==="
      ls -lh /userdata/loona_hal /userdata/loona_hal/bin 2>/dev/null || echo "(not installed)"
      echo "=== Left From The Old Gateway ==="
      ls -d /userdata/loona_gateway /etc/init.d/loona_gateway 2>/dev/null || echo "nothing"
    '
    exit 0
    ;;

  disable)
    rssh "$ROBOT_HOST" 'mkdir -p /userdata/loona_hal && touch /userdata/loona_hal/DISABLE && sync && echo "Kill-switch ENABLED (/userdata/loona_hal/DISABLE). Stock MII_app will boot next."'
    exit 0
    ;;

  enable)
    rssh "$ROBOT_HOST" 'rm -f /userdata/loona_hal/DISABLE && sync && echo "Kill-switch REMOVED. Native Loona HAL stack will boot next."'
    exit 0
    ;;

  uninstall)
    echo "==> Restoring stock boot scripts on $ROBOT_HOST..."
    rssh "$ROBOT_HOST" '
      set -e
      [ ! -x /userdata/loona_hal/stop_stack.sh ] || /userdata/loona_hal/stop_stack.sh
      for f in /etc/init.d/appinit.sh /usr/sbin/init.sh; do
        [ -f "$f.loona_hal_orig" ] || continue
        cp -p "$f.loona_hal_orig" "$f.loona_hal_new" && chmod 755 "$f.loona_hal_new" && mv -f "$f.loona_hal_new" "$f"
        echo "restored $f"
      done
      touch /userdata/loona_hal/DISABLE 2>/dev/null || true
      sync
      _mii_pids() { ps | awk "/(^|[[:space:]\/])[0-9]+\.[0-9]+\.[0-9]+\.MII_app([[:space:]]|\$)/ && !/awk/ {print \$1}"; }
      if [ -z "$(_mii_pids)" ]; then
        export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}:/lib/sensorlib/:/lib/hbmedia/:/etc/vio/"
        nohup /usr/sbin/init.sh </dev/null >/dev/null 2>&1 &
        sleep 2
      fi
      echo "Rollback complete! MII_app PID: $(_mii_pids | tr "\n" " " | sed "s/ $//" | grep . || echo starting)"
    '
    exit 0
    ;;

  remove-old-gateway)
    if [ "$YES" -eq 1 ]; then
      rssh "$ROBOT_HOST" 'python3 /userdata/loona_hal/app/robot/migrate_gateway.py remove'
    else
      echo "This would be deleted from the robot for good:"
      rssh "$ROBOT_HOST" 'python3 /userdata/loona_hal/app/robot/migrate_gateway.py plan-remove'
      echo "Nothing was deleted. Add --yes to delete it."
    fi
    exit 0
    ;;
esac

# ---- ACTION: install ----
need_binaries
for req_asset in \
  "$HAL_ROOT/third_party/onnxruntime/aarch64/libonnxruntime.so" \
  "$HAL_ROOT/models/supertonic3_q8/onnx/vocoder.onnx" \
  "$HAL_ROOT/third_party/yt_runtime/yt_runtime_aarch64.tar.gz"; do
  if [ ! -f "$req_asset" ]; then
    echo "ERROR: required asset missing: ${req_asset#"$HAL_ROOT"/} — run scripts/fetch_assets.sh first" >&2
    exit 1
  fi
done
[ -f "$HAL_ROOT/models/silero_vad.onnx" ] || echo "WARNING: optional model missing: models/silero_vad.onnx (run scripts/fetch_assets.sh)" >&2
[ -f "$HAL_ROOT/models/loona_floor_320.onnx" ] || [ -f "$HAL_ROOT/models/loona_floor_416.onnx" ] || [ -f "$HAL_ROOT/models/yolo26n_416.onnx" ] || echo "WARNING: optional model missing: models/loona_floor_320.onnx or models/yolo26n_416.onnx (run scripts/fetch_yolo_model.sh for object recognition)" >&2
HOME_DIR=/userdata/loona_hal

echo "==> [1/4] Checking the robot..."
rssh "$ROBOT_HOST" '
  set -e
  python3 -c "import sys; assert sys.version_info >= (3, 8)"
  free=$(df -Pk /userdata | tail -n 1 | awk "{print \$4}")
  echo "    free on /userdata: $((free / 1024)) MB"
  [ "$free" -gt 409600 ] || { echo "ERROR: at least 400 MB are needed" >&2; exit 1; }
  cd /userdata && mkdir -p loona_hal/models loona_hal/config && rm -rf loona_hal/bin.new loona_hal/lib.new
'

echo "==> [2/4] Sending the code, programs and models (the robot keeps running)..."
send_app "$HOME_DIR/app.new"
send_file "$HAL_ROOT/config/config.robot.json" "$HOME_DIR/app.new/default.config.robot.json" 644
send_file "$HAL_ROOT/config/stack.env" "$HOME_DIR/app.new/default.stack.env" 644
for b in $ROBOT_PROGRAMS; do
  send_if_changed "$HAL_ROOT/build/aarch64/$b" "$HOME_DIR/bin.new/$b" 755 "$HOME_DIR/bin/$b"
done
for l in build/aarch64/libtinyasr_loona.so third_party/onnxruntime/aarch64/libonnxruntime.so; do
  send_if_changed "$HAL_ROOT/$l" "$HOME_DIR/lib.new/$(basename "$l")" 755 "$HOME_DIR/lib/$(basename "$l")"
done
for m in "$HAL_ROOT"/models/loona_floor_*.onnx "$HAL_ROOT"/models/loona_floor_*.labels.txt "$HAL_ROOT"/models/yolo26n_416.onnx "$HAL_ROOT"/models/silero_vad.onnx "$HAL_ROOT"/models/*.tzf; do
  [ ! -f "$m" ] || send_if_changed "$m" "$HOME_DIR/models/$(basename "$m")" 644
done
for m in "$HAL_ROOT"/models/tinyasr/*.tzf "$HAL_ROOT"/models/tinyasr/tinylid.bin; do
  [ ! -f "$m" ] || send_if_changed "$m" "$HOME_DIR/models/tinyasr/$(basename "$m")" 644
done
# These two may still be in the old gateway folder; the takeover then brings them along without sending them again
if [ "$SYNC_MODELS" -eq 1 ] || ! rssh "$ROBOT_HOST" '
    for d in /userdata/loona_hal/models /userdata/loona_gateway/supertonic_models; do
      [ -f $d/supertonic3_q8/onnx/vocoder.onnx ] && [ -f $d/supertonic3_q8/onnx/vector_estimator.onnx ] && exit 0
    done
    exit 1'; then
  echo "    sending:   supertonic3_q8"
  COPYFILE_DISABLE=1 tar -C "$HAL_ROOT/models" --exclude='._*' --exclude='.DS_Store' -cf - supertonic3_q8 |
    unpack_folder "$HOME_DIR/models" supertonic3_q8 -xf
else
  # Sync any newly added Supertonic 3 voice styles (e.g. M2..M5.json) without re-sending ONNX weights
  for vs in "$HAL_ROOT"/models/supertonic3_q8/voice_styles/*.json; do
    [ ! -f "$vs" ] || send_if_changed "$vs" "$HOME_DIR/models/supertonic3_q8/voice_styles/$(basename "$vs")" 644
  done
fi
if [ "$SYNC_MODELS" -eq 1 ] || ! rssh "$ROBOT_HOST" '
    [ -x /userdata/loona_hal/yt_runtime/bin/yt-dlp-musl ] || [ -x /userdata/loona_gateway/yt_runtime/bin/yt-dlp-musl ]'; then
  echo "    sending:   yt_runtime"
  unpack_folder "$HOME_DIR" yt_runtime -xzf < "$HAL_ROOT/third_party/yt_runtime/yt_runtime_aarch64.tar.gz"
fi
if [ "$SET_SECRETS" -eq 1 ]; then
  if [ -z "${GEMINI_API_KEY:-}" ] && [ -z "${ELEVENLABS_API_KEY:-}" ] && [ -z "${LOONA_CONTROL_TOKEN:-}" ]; then
    echo "ERROR: --set-secrets needs at least one of GEMINI_API_KEY, ELEVENLABS_API_KEY, or LOONA_CONTROL_TOKEN in this shell" >&2
    exit 1
  fi
  # Over stdin: never in a file here, never on a command line
  for k in GEMINI_API_KEY ELEVENLABS_API_KEY LOONA_CONTROL_TOKEN; do
    [ -z "${!k:-}" ] || printf '%s=%s\n' "$k" "${!k}"
  done | rssh "$ROBOT_HOST" "umask 077 && cd $HOME_DIR/config && cat > secrets.env.sent && touch secrets.env &&
    awk -F= 'NR == FNR { sent[\$1] = 1; print; next } !(\$1 in sent)' secrets.env.sent secrets.env > secrets.env.new &&
    mv -f secrets.env.new secrets.env && rm -f secrets.env.sent"  # keys that were not sent, such as the access code, stay
fi
[ "$SYNC_CONFIG" -eq 0 ] || send_file "$HAL_ROOT/config/config.robot.json" "$HOME_DIR/config/config.robot.json" 644

echo "==> [3/4] Switching to the new version..."
rssh "$ROBOT_HOST" "python3 $HOME_DIR/app.new/robot/boot_hooks.py check"
rssh "$ROBOT_HOST" "SET_WEB_PORT='$WEB_PORT' SET_WEB_HTTPS_PORT='$WEB_HTTPS_PORT' SET_DEEP_SLEEP='$DEEP_SLEEP' sh $HOME_DIR/app.new/robot/switch_version.sh"

echo "==> [4/4] Boot scripts..."
rssh "$ROBOT_HOST" "python3 $HOME_DIR/app/robot/boot_hooks.py install && rm -f $HOME_DIR/DISABLE && sync"
rssh "$ROBOT_HOST" '
  [ -f /userdata/loona_hal/config/secrets.env ] || echo "WARNING: there are no API keys on the robot: run again with --set-secrets"
  [ ! -d /userdata/loona_gateway ] || echo "The old /userdata/loona_gateway is no longer used. Once you are happy with the robot: --remove-old-gateway"'
echo "==> Installed and running. Back to the stock app: $(basename "$0") --disable (next boot) or --uninstall (now)."
