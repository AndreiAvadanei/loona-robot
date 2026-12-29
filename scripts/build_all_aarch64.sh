#!/usr/bin/env bash
# Everything the installer needs from build/aarch64, built and tested in Docker against the robot's own libraries.
set -euo pipefail
cd "$(dirname "$0")"
for s in build_aarch64 build_yolo_worker_aarch64 build_supertonic_aarch64 build_tinyasr_aarch64; do
  echo "==== $s"
  bash "$s.sh"
done
