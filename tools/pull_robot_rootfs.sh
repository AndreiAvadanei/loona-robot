#!/usr/bin/env bash
# Pulls YOUR OWN Loona robot's filesystem over SSH into ../system/rootfs so you can
# cross-compile AArch64 binaries, run rootfs-backed tests, and rehearse installs locally.
#
# This repository intentionally never distributes the manufacturer's rootfs.
# Every owner extracts their own copy directly from their own robot.
set -euo pipefail

HAL_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/robot_lib.sh
. "$HAL_ROOT/scripts/robot_lib.sh"

MODE="minimal"
OUT_BASE="${LOONA_SYSTEM_DIR:-$HAL_ROOT/../system}"
FORCE=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [--minimal | --full] [--out <dir>] [--robot <ssh-host>] [--force]

Modes:
  --minimal   (default) Pull only what build_all_aarch64.sh and unit tests need into
              <out>/rootfs (~500 MB): /lib, /usr/lib (sans python3.8), /etc/{vio,cam,configs,init.d/appinit.sh},
              /usr/sbin/init.sh, /userdata/configs, /app/MII/*.MII/{lib,solution_configs}, /app/MII/resource/material.
  --full      Pull the full persistent filesystem in verified, resumable chunks into <out>/parts/,
              unpack into <out>/rootfs/, and pack <out>/rootfs.complete.tar.gz for tests/rehearse_install.sh.

Options:
  --out <dir>         Destination directory (default: ../system)
  --robot <ssh-host>  SSH host alias (default: \$LOONA_ROBOT_HOST or 'loona')
  --force             Re-download chunks even if already cached and valid
  -h, --help          Show this help
EOF
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --minimal) MODE="minimal"; shift ;;
    --full) MODE="full"; shift ;;
    --out) [ $# -ge 2 ] || usage; OUT_BASE="$2"; shift 2 ;;
    --robot) [ $# -ge 2 ] || usage; ROBOT_HOST="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done

mkdir -p "$OUT_BASE/parts" "$OUT_BASE/meta" "$OUT_BASE/rootfs"
PARTS_DIR="$OUT_BASE/parts"
META_DIR="$OUT_BASE/meta"
ROOTFS_DIR="$OUT_BASE/rootfs"

echo "==> Checking SSH connectivity & battery on $ROBOT_HOST..."
BAT="$(rssh -o ConnectTimeout=10 "$ROBOT_HOST" '
  echo "uptime: $(cat /proc/uptime)" >&2
  cat /sys/bus/i2c/devices/i2c-0/0-0062/cw2015_cur_percent 2>/dev/null || echo unknown
')" || {
  echo "ERROR: cannot reach $ROBOT_HOST over SSH. See docs/FIRST_TIME_SETUP.md." >&2
  exit 1
}
echo "    robot battery: ${BAT}%"
case "$BAT" in
  ''|*[!0-9]*) ;;
  *)
    if [ "$BAT" -lt 25 ]; then
      echo "WARNING: battery is below 25% — plug Loona into USB power or dock before pulling large dumps." >&2
    fi
    ;;
esac

fetch_chunk() {
  local name="$1"
  local remote_cmd="$2"
  local out="$PARTS_DIR/$name.tar.gz"
  local sha="$META_DIR/$name.sha256"
  local err="$META_DIR/$name.ssh.err"

  if [ "$FORCE" -eq 0 ] && [ -f "$out" ] && gzip -t "$out" 2>/dev/null; then
    echo "    cached:      $name.tar.gz ($(du -h "$out" | awk '{print $1}'))"
    return 0
  fi

  echo "    downloading: $name ..."
  rm -f "$out.tmp"
  if rssh -o ConnectTimeout=10 -o ServerAliveInterval=10 -o ServerAliveCountMax=6 "$ROBOT_HOST" "$remote_cmd" 2>"$err" | gzip -1 > "$out.tmp"; then
    if gzip -t "$out.tmp" 2>>"$err"; then
      mv -f "$out.tmp" "$out"
      sha256_file "$out" > "$sha"
      echo "    verified:    $name.tar.gz ($(du -h "$out" | awk '{print $1}'))"
      return 0
    fi
  fi
  rm -f "$out.tmp"
  echo "ERROR: failed downloading chunk '$name' (see $err)" >&2
  return 1
}

unpack_chunk() {
  local name="$1"
  local archive="$PARTS_DIR/$name.tar.gz"
  echo "    unpacking:   $name.tar.gz -> $ROOTFS_DIR"
  # Ignore expected non-root mknod/fifo warnings when unpacking onto a workstation filesystem
  tar -xzf "$archive" -C "$ROOTFS_DIR" --no-same-owner 2>/dev/null || \
    tar -xzf "$archive" -C "$ROOTFS_DIR" 2>/dev/null || true
}

if [ "$MODE" = "minimal" ]; then
  echo "==> Pulling MINIMAL rootfs for AArch64 cross-builds and tests..."
  fetch_chunk "min_01_lib_etc" \
    'cd / && tar cf - lib etc/vio etc/cam etc/configs etc/init.d/appinit.sh usr/sbin/init.sh userdata/configs 2>/dev/null || true'
  fetch_chunk "min_02_usr_lib" \
    'cd / && printf "usr/lib/python3.8\n" > /tmp/.loona_pull_excl && tar cf - -X /tmp/.loona_pull_excl usr/lib && rm -f /tmp/.loona_pull_excl'
  fetch_chunk "min_03_mii_libs" \
    'cd / && paths=""; for d in app/MII/*.MII; do [ -d "$d/lib" ] && paths="$paths $d/lib"; [ -d "$d/solution_configs" ] && paths="$paths $d/solution_configs"; done; tar cf - $paths'
  fetch_chunk "min_04_materials" \
    'cd / && tar cf - app/MII/resource/material'

  for c in min_01_lib_etc min_02_usr_lib min_03_mii_libs min_04_materials; do
    unpack_chunk "$c"
  done
else
  echo "==> Pulling FULL persistent rootfs (for builds, tests, and Docker rehearse_install.sh)..."
  fetch_chunk "00_base_os" \
    'cd / && tar cf - bin sbin lib etc init init.rc share tftpboot factory home verity_key media 2>/dev/null || true'
  fetch_chunk "01_usr_small" \
    'cd / && tar cf - usr/bin usr/sbin usr/share usr/libexec usr/aarch64-keyi-linux 2>/dev/null || true'
  fetch_chunk "02_usr_lib_python38" \
    'cd / && tar cf - usr/lib/python3.8'
  fetch_chunk "03_usr_lib_rest" \
    'cd / && printf "usr/lib/python3.8\n" > /tmp/.loona_pull_excl && tar cf - -X /tmp/.loona_pull_excl usr/lib && rm -f /tmp/.loona_pull_excl'
  fetch_chunk "04_app_mii" \
    'cd / && printf "app/MII/resource\n" > /tmp/.loona_pull_excl && tar cf - -X /tmp/.loona_pull_excl app && rm -f /tmp/.loona_pull_excl'
  fetch_chunk "05_app_resources" \
    'cd / && tar cf - app/MII/resource'
  fetch_chunk "06_userdata_var" \
    'cd / && printf "var/volatile/tmp\nuserdata/MII/log\nuserdata/loona_hal/logs\n" > /tmp/.loona_pull_excl && tar cf - -X /tmp/.loona_pull_excl userdata var && rm -f /tmp/.loona_pull_excl'

  for c in 00_base_os 01_usr_small 02_usr_lib_python38 03_usr_lib_rest 04_app_mii 05_app_resources 06_userdata_var; do
    unpack_chunk "$c"
  done

  echo "==> Packing $OUT_BASE/rootfs.complete.tar.gz for tests/rehearse_install.sh..."
  COPYFILE_DISABLE=1 tar -czf "$OUT_BASE/rootfs.complete.tar.gz.tmp" -C "$ROOTFS_DIR" .
  mv -f "$OUT_BASE/rootfs.complete.tar.gz.tmp" "$OUT_BASE/rootfs.complete.tar.gz"
  ls -lh "$OUT_BASE/rootfs.complete.tar.gz"
fi

if [ ! -f "$ROOTFS_DIR/lib/libc.so.6" ]; then
  echo "ERROR: $ROOTFS_DIR/lib/libc.so.6 is missing after unpack!" >&2
  exit 1
fi

if [ -f "$HAL_ROOT/tools/extract_vendor_intents.py" ]; then
  python3 "$HAL_ROOT/tools/extract_vendor_intents.py" --rootfs "$ROOTFS_DIR" || true
fi

cat <<EOF

==> Done! Robot rootfs ready at: $ROOTFS_DIR
    You can now run:
      bash scripts/build_all_aarch64.sh
      make -j4 test && make test-python
$( [ "$MODE" = "full" ] && echo "      bash tests/rehearse_install.sh" )

    PRIVACY REMINDER: $OUT_BASE contains proprietary vendor files plus your own
    robot's Wi-Fi credentials, tokens, and SSH keys. NEVER commit or share it!
EOF
