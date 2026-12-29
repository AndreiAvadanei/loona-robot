#!/usr/bin/env bash
# Downloads YOLO26n weights directly from Ultralytics and exports models/yolo26n_416.onnx locally.
#
# This repository intentionally does NOT redistribute Ultralytics YOLO weights (AGPL-3.0) in git
# or in its release archives. Running this script fetches the official checkpoint directly from
# Ultralytics and exports a static 416x416 ONNX model compatible with src/yolo_worker.cpp.
#
# Usage:
#   bash scripts/fetch_yolo_model.sh [--out <path>] [--model yolo26n.pt] [--imgsz 416] [--force]
#   LOONA_YOLO_RUNNER=uv|python|docker bash scripts/fetch_yolo_model.sh
set -euo pipefail

HAL_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_PATH="$HAL_ROOT/models/yolo26n_416.onnx"
MODEL_NAME="${LOONA_YOLO_MODEL:-yolo26n.pt}"
IMGSZ="${LOONA_YOLO_IMGSZ:-416}"
OPSET="${LOONA_YOLO_OPSET:-17}"
FORCE=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [--out <path>] [--model <name.pt>] [--imgsz <px>] [--force]

Downloads the Ultralytics YOLO checkpoint directly from upstream and exports a static
ONNX model for yolo_worker (default: models/yolo26n_416.onnx).

Options:
  --out <path>    Destination ONNX file (default: models/yolo26n_416.onnx)
  --model <name>  Ultralytics model weight name/path (default: yolo26n.pt)
  --imgsz <px>    Square input size in pixels (default: 416)
  --force         Re-export even if the output file already exists
  -h, --help      Show this help
EOF
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --out) [ $# -ge 2 ] || usage; OUT_PATH="$2"; shift 2 ;;
    --model) [ $# -ge 2 ] || usage; MODEL_NAME="$2"; shift 2 ;;
    --imgsz) [ $# -ge 2 ] || usage; IMGSZ="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done

case "$OUT_PATH" in
  /*) ;;
  *) OUT_PATH="$HAL_ROOT/$OUT_PATH" ;;
esac

if [ "$FORCE" -eq 0 ] && [ -s "$OUT_PATH" ]; then
  echo "YOLO model already exists: $OUT_PATH (pass --force to re-export)"
  exit 0
fi

mkdir -p "$(dirname "$OUT_PATH")"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

cat > "$TMP/export_yolo.py" <<'PY'
import inspect
import os
import pathlib
import shutil
import sys

from ultralytics import YOLO

model_name = sys.argv[1]
out_path = pathlib.Path(sys.argv[2])
imgsz = int(sys.argv[3])
opset = int(sys.argv[4])

work_dir = pathlib.Path(os.getcwd())
model = YOLO(model_name)
kwargs = dict(format="onnx", imgsz=imgsz, opset=opset, simplify=True, dynamic=False, batch=1)
# Export standard [1, 84, N] head when supported (yolo_worker also handles [1, N, 6] end2end).
sig = inspect.signature(model.export)
if "end2end" in sig.parameters:
    kwargs["end2end"] = False
exported = pathlib.Path(model.export(**kwargs))
if not exported.is_file():
    raise RuntimeError(f"Export did not produce file: {exported}")

try:
    import onnxruntime as ort

    sess = ort.InferenceSession(str(exported), providers=["CPUExecutionProvider"])
    in_shape = sess.get_inputs()[0].shape
    out_shape = sess.get_outputs()[0].shape
    print(f"[verify] ONNX input={in_shape}, output={out_shape}")
    if len(in_shape) != 4 or in_shape[2] != imgsz or in_shape[3] != imgsz:
        raise RuntimeError(f"Unexpected input shape: {in_shape}")
    if not (len(out_shape) == 3 and (out_shape[1] == 84 or out_shape[2] == 6)):
        raise RuntimeError(f"Unsupported yolo_worker output shape: {out_shape}")
except ImportError:
    pass

out_path.parent.mkdir(parents=True, exist_ok=True)
tmp_dst = out_path.with_suffix(".onnx.tmp")
shutil.copy2(exported, tmp_dst)
os.replace(tmp_dst, out_path)
print(f"[ok] Exported {out_path} ({out_path.stat().st_size} bytes) from {model_name} in {work_dir}")
PY

RUNNER="${LOONA_YOLO_RUNNER:-auto}"
if [ "$RUNNER" = "auto" ]; then
  if command -v python3 >/dev/null 2>&1 && python3 -c "import ultralytics, onnx" >/dev/null 2>&1; then
    RUNNER="python"
  elif command -v uv >/dev/null 2>&1; then
    RUNNER="uv"
  elif command -v docker >/dev/null 2>&1; then
    RUNNER="docker"
  elif command -v python3 >/dev/null 2>&1; then
    RUNNER="venv"
  else
    echo "ERROR: need uv, docker, or python3 to export $MODEL_NAME to ONNX" >&2
    exit 1
  fi
fi

echo "==> Exporting $MODEL_NAME (${IMGSZ}x${IMGSZ}, opset $OPSET) via $RUNNER..."
case "$RUNNER" in
  python)
    (cd "$TMP" && python3 "$TMP/export_yolo.py" "$MODEL_NAME" "$OUT_PATH" "$IMGSZ" "$OPSET")
    ;;
  uv)
    (cd "$TMP" && uv run --no-project --python 3.12 \
      --with "ultralytics>=8.4" --with onnx --with onnxslim --with onnxruntime \
      python "$TMP/export_yolo.py" "$MODEL_NAME" "$OUT_PATH" "$IMGSZ" "$OPSET")
    ;;
  venv)
    python3 -m venv "$TMP/venv"
    "$TMP/venv/bin/pip" install --quiet --upgrade pip
    "$TMP/venv/bin/pip" install --quiet "ultralytics>=8.4" onnx onnxslim onnxruntime
    (cd "$TMP" && "$TMP/venv/bin/python" "$TMP/export_yolo.py" "$MODEL_NAME" "$OUT_PATH" "$IMGSZ" "$OPSET")
    ;;
  docker)
    OUT_DIR="$(dirname "$OUT_PATH")"
    OUT_BASE="$(basename "$OUT_PATH")"
    docker run --rm -v "$TMP:/work" -v "$OUT_DIR:/out" -w /work python:3.11-slim bash -lc "
      set -euo pipefail
      pip install --no-cache-dir --quiet 'ultralytics>=8.4' onnx onnxslim onnxruntime
      python /work/export_yolo.py '$MODEL_NAME' '/out/$OUT_BASE' '$IMGSZ' '$OPSET'
    "
    ;;
  *)
    echo "ERROR: unknown LOONA_YOLO_RUNNER='$RUNNER' (expected auto|python|uv|venv|docker)" >&2
    exit 2
    ;;
esac

ls -lh "$OUT_PATH"
