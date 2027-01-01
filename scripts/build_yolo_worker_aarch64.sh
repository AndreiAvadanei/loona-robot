#!/usr/bin/env bash
# Builds yolo_worker (Floor/COCO YOLO, C++ on ONNX Runtime) for the robot and runs it under the robot's own loader.
exec bash "$(dirname "$0")/build_ort_worker_aarch64.sh" yolo_worker
