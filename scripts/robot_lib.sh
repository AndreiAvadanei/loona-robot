# Shared by the scripts that talk to the robot. Expects HAL_ROOT; LOONA_SSH_OPTS may hold extra ssh options.
# Files travel as "cat | ssh" and "tar | ssh", so that each one is swapped in as a whole.
ROBOT_HOST="${LOONA_ROBOT_HOST:-loona}"

rssh() {
  # shellcheck disable=SC2086
  ssh ${LOONA_SSH_OPTS:-} "$@"
}

# send_file <local> <remote path> <mode>: written next to the target, then moved in one step (safe over a running
# program), and only if it arrived whole
send_file() {
  local size
  size="$(($(wc -c < "$1")))"
  rssh "$ROBOT_HOST" "mkdir -p '$(dirname "$2")' && cat > '$2.new' && [ \$((\$(wc -c < '$2.new'))) -eq $size ] && chmod $3 '$2.new' && mv -f '$2.new' '$2'" < "$1"
}

# <tar stream> | unpack_folder <remote parent> <name> <-xf or -xzf>: <name> replaces the old one only if it arrived whole
unpack_folder() {
  rssh "$ROBOT_HOST" "cd '$1' && rm -rf '.$2.new' && mkdir '.$2.new' && tar -C '.$2.new' $3 - && rm -rf '$2' && mv '.$2.new/$2' '$2' && rmdir '.$2.new'"
}

# Portable SHA-256 helper (works on macOS shasum and Linux sha256sum)
sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

# send_if_changed <local> <remote path> <mode> [<installed copy>]: skipped when the installed copy has these very bytes
send_if_changed() {
  local want have
  want="$(sha256_file "$1")"
  have="$(rssh "$ROBOT_HOST" "python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], \"rb\").read()).hexdigest())' '${4:-$2}' 2>/dev/null" < /dev/null || true)"
  if [ "$want" = "$have" ]; then
    echo "    unchanged: $(basename "$2")"
  else
    echo "    sending:   $(basename "$2")"
    send_file "$1" "$2" "$3"
  fi
}

# send_app <remote folder>: all the code that runs on the robot, as one folder
send_app() {
  COPYFILE_DISABLE=1 tar -C "$HAL_ROOT" --exclude='__pycache__' --exclude='*.pyc' --exclude='._*' --exclude='.DS_Store' -cf - \
    logging_util.py intent web loona_core robot tools/loona_monitor.py tools/wifi_boot.py |
    rssh "$ROBOT_HOST" "rm -rf '$1' && mkdir -p '$1' && tar -C '$1' -xf -"
}

ROBOT_PROGRAMS="loona-hald loona-perceptiond yolo_worker supertonic_worker"

need_binaries() {
  local b
  for b in $ROBOT_PROGRAMS libtinyasr_loona.so; do
    [ -f "$HAL_ROOT/build/aarch64/$b" ] || { echo "ERROR: build/aarch64/$b is missing: run scripts/build_all_aarch64.sh" >&2; exit 1; }
  done
}
