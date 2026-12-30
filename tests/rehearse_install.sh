#!/usr/bin/env bash
# Rehearses the real installer in Docker, on the robot's original file system (../system/rootfs.complete.tar.gz), with
# the robot's own SSH server, shell and Python: first install, unchanged reinstall, a broken version (must go back by
# itself), the boot scripts, uninstall. No internet inside, no right to power off or suspend anything.
# Camera and motors are not there, so loona-perceptiond stops at once: only its warning is expected.
set -euo pipefail

HAL_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAR="${LOONA_ROOTFS_TAR:-$HAL_ROOT/../system/rootfs.complete.tar.gz}"
IMAGE=loona-rehearsal:rootfs
BOX="loona-rehearsal-$$"
WORK="$(mktemp -d)"
trap 'docker rm -f "$BOX" >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT

docker image inspect "$IMAGE" >/dev/null 2>&1 || docker import --platform linux/arm64 "$TAR" "$IMAGE" >/dev/null
ssh-keygen -q -t ed25519 -N "" -f "$WORK/key"
docker run -d --name "$BOX" --platform linux/arm64 --cap-add SYS_ADMIN --cap-add NET_ADMIN \
  --security-opt apparmor=unconfined --security-opt seccomp=unconfined \
  -p 127.0.0.1::2222 -p 127.0.0.1::8095 "$IMAGE" /bin/sh -c 'while :; do sleep 30; done' >/dev/null
docker exec -i "$BOX" /bin/sh -c '
  ip route del default; umount /etc/hosts
  mkdir -p /home/root/.ssh /run/sshd /var/empty
  cat > /home/root/.ssh/authorized_keys && chmod 600 /home/root/.ssh/authorized_keys
  /etc/init.d/loona_sshd start' < "$WORK/key.pub"
port() { docker port "$BOX" "$1/tcp" | head -n 1 | sed 's/.*://'; }
WEB="http://127.0.0.1:$(port 8095)"
export LOONA_ROBOT_HOST=root@127.0.0.1
export LOONA_SSH_OPTS="-F /dev/null -o Port=$(port 2222) -o IdentityFile=$WORK/key -o IdentitiesOnly=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
sleep 1

in_box() { docker exec "$BOX" /bin/sh -c "$1"; }
ok() { echo "[PASS] $1"; }
fail() { echo "[FAIL] $1" >&2; tail -n 30 "$WORK/log" >&2; exit 1; }
up() { for _ in $(seq 1 30); do curl -sf -m 2 "$WEB/health" >/dev/null && return 0; sleep 0.5; done; return 1; }
app_runs() { for _ in $(seq 1 20); do in_box 'grep -q "MII_app" /tmp/started 2>/dev/null' && return 0; sleep 0.5; done; return 1; }
install() { GEMINI_API_KEY=test ELEVENLABS_API_KEY=test bash "$1/scripts/install_permanent_on_robot.sh" --install "${@:2}" > "$WORK/log" 2>&1; }

# The stock app cannot work here; this stand-in only tells that it was started
APP_DIR=$(in_box 'for d in /app/MII/*.*.*.MII; do [ -d "$d" ] && echo "${d##*/}"; done | awk -F. "/^[0-9]+\.[0-9]+\.[0-9]+\.MII$/ {n=\$1*1000000+\$2*1000+\$3; if (n>m) {m=n; b=\$0}} END {if (b) print \"/app/MII/\" b}"')
APP_BIN=$(in_box "ls -1 '$APP_DIR' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.MII_app$' | head -n 1")
APP="$APP_DIR/$APP_BIN"
[ -n "$APP_DIR" ] && [ -n "$APP_BIN" ] || fail "could not detect stock /app/MII/<ver>.MII/<ver>.MII_app in rootfs"
in_box "printf '#!/bin/sh\necho MII_app >> /tmp/started\nexec sleep 600\n' > $APP && chmod 755 $APP"
in_box 'md5sum /etc/init.d/appinit.sh /usr/sbin/init.sh' > "$WORK/boot0"

install "$HAL_ROOT" --set-secrets && up || fail "first install"
ok "first install answers"
[ "$(in_box 'stat -c %a /userdata/loona_hal/config/secrets.env')" = 600 ] || fail "API keys are readable by others"
ok "API keys are only for root"

in_box 'echo LOONA_CONTROL_TOKEN=rehearsal >> /userdata/loona_hal/config/secrets.env'
install "$HAL_ROOT" --set-secrets && up || fail "new API keys"
[ "$(in_box 'cut -d= -f1 /userdata/loona_hal/config/secrets.env | sort | tr "\n" " "')" = "ELEVENLABS_API_KEY GEMINI_API_KEY LOONA_CONTROL_TOKEN " ] ||
  fail "new API keys removed the access code"
ok "new API keys keep the access code"

in_box 'echo mine > /userdata/loona_hal/state/mine.txt'
install "$HAL_ROOT" && up || fail "second install"
! grep -q "sending:" "$WORK/log" || fail "unchanged files were sent again"
ok "second install sends no program again"

mkdir -p "$WORK/broken/build"
(cd "$HAL_ROOT" && cp -R scripts robot intent web loona_core config tools logging_util.py "$WORK/broken/" &&
  ln -s "$PWD/build/aarch64" "$WORK/broken/build/aarch64" && ln -s "$PWD/third_party" "$PWD/models" "$WORK/broken/")
echo 'raise SystemExit("broken on purpose")' > "$WORK/broken/web/loona_webapp.py"
! install "$WORK/broken" || fail "a broken version was accepted"
up || fail "the previous version did not come back"
whole() { in_box '! grep -q "broken on purpose" /userdata/loona_hal/app/web/loona_webapp.py && [ "$(cat /userdata/loona_hal/state/mine.txt)" = mine ] && [ ! -d /userdata/loona_hal/previous ]'; }
whole || fail "the previous version is not whole"
ok "a broken version goes back by itself"

install "$WORK/broken" &
for _ in $(seq 1 600); do pgrep -f "$WORK/key .*switch_version.sh" >/dev/null && break; sleep 0.1; done
pkill -9 -f "$WORK/key .*switch_version.sh" || fail "the switch was not caught in the act"
! wait $! || fail "an interrupted install claims success"
for _ in $(seq 1 90); do in_box '! ps | grep -q "[s]witch_version.sh"' && break; sleep 1; done
up && whole || fail "the previous version did not come back after the connection was lost"
ok "a broken version goes back even when the connection is lost"

in_box 'echo WEBAPP=0 >> /userdata/loona_hal/config/stack.env'
install "$HAL_ROOT" || fail "install without the web page"
! curl -sf -m 2 "$WEB/health" >/dev/null || fail "WEBAPP=0 still starts the web page"
in_box 'sed -i /^WEBAPP=0/d /userdata/loona_hal/config/stack.env'
ok "installs with the web page switched off"

boot() { in_box '/userdata/loona_hal/stop_stack.sh; pkill -f MII_app; rm -f /tmp/started; (/usr/sbin/init.sh </dev/null >/dev/null 2>&1 &)' >/dev/null 2>&1 || true; }
boot; up || fail "the stack does not start at boot"
! in_box '[ -e /tmp/started ]' || fail "the stock app started too"
ok "boot starts the native stack, not the stock app"
bash "$HAL_ROOT/scripts/install_permanent_on_robot.sh" --disable > "$WORK/log" 2>&1
boot; app_runs || fail "DISABLE does not start the stock app"
! up || fail "DISABLE still starts the stack"
ok "DISABLE starts the stock app"
bash "$HAL_ROOT/scripts/install_permanent_on_robot.sh" --enable > "$WORK/log" 2>&1
in_box 'cd /userdata/loona_hal/bin && mv loona-hald hald.keep && printf "#!/bin/sh\nexit 1\n" > loona-hald && chmod 755 loona-hald'
boot; app_runs || fail "a hald that cannot start does not fall back to the stock app"
in_box 'cd /userdata/loona_hal/bin && mv hald.keep loona-hald'
ok "a hald that cannot start falls back to the stock app"

bash "$HAL_ROOT/scripts/install_permanent_on_robot.sh" --uninstall > "$WORK/log" 2>&1 || fail "uninstall"
in_box 'md5sum /etc/init.d/appinit.sh /usr/sbin/init.sh' | cmp - "$WORK/boot0" || fail "boot scripts differ from the original"
app_runs || fail "uninstall does not start the stock app"
ok "uninstall puts the original boot scripts back"
