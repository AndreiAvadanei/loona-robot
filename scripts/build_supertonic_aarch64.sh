#!/usr/bin/env bash
# Builds supertonic_worker (local Romanian voice, C++ on ONNX Runtime) for the robot and runs it under the robot's own loader.
exec bash "$(dirname "$0")/build_ort_worker_aarch64.sh" supertonic_worker
