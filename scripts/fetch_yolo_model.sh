#!/usr/bin/env bash
# Fetches the floor-level YOLO26n ONNX model + sidecar labels from Hugging Face (default),
# or optionally downloads & exports the stock COCO-80 Ultralytics YOLO26n checkpoint locally.
#
# This MIT-licensed repository intentionally does NOT redistribute Ultralytics YOLO weights
# or fine-tuned YOLO derivatives (AGPL-3.0) in git or in its GitHub release archives.
# Instead:
#   - Default mode pulls our 26-class floor-level YOLO26n model (320x320) directly from
#     https://huggingface.co/Andreiavadanei/loona-floor-yolo26n-v1 (licensed AGPL-3.0) and
#     verifies its SHA-256 checksums (models/loona_floor_320.onnx + .labels.txt).
#   - Legacy --coco80 (or --model <name.pt>) mode downloads an upstream Ultralytics checkpoint
#     and exports a static ONNX model locally (default: models/yolo26n_416.onnx).
#
# Usage:
#   bash scripts/fetch_yolo_model.sh [--floor] [--out <path>] [--repo <hf-repo>] [--rev <rev>] [--force]
#   bash scripts/fetch_yolo_model.sh --coco80 [--out <path>] [--model yolo26n.pt] [--imgsz 416] [--force]
#   LOONA_YOLO_RUNNER=uv|python|docker bash scripts/fetch_yolo_model.sh --coco80
set -euo pipefail

HAL_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

DEFAULT_HF_REPO="Andreiavadanei/loona-floor-yolo26n-v1"
DEFAULT_HF_REV="main"
DEFAULT_FLOOR_ONNX_FILE="loona_floor_320.onnx"
DEFAULT_FLOOR_LABELS_FILE="loona_floor_320.labels.txt"
PINNED_FLOOR_ONNX_SHA256="46ef6f08fc82fb2e9d99ae77f864d03fdd5c5604ab0dc4b91252040ac8e92aec"
PINNED_FLOOR_LABELS_SHA256="50893bbe301c65d2680e0aeed26f17e663cc36ac67ab4a1826be419c73332dde"

MODE="floor"
HF_REPO="${LOONA_FLOOR_HF_REPO:-$DEFAULT_HF_REPO}"
HF_REV="${LOONA_FLOOR_HF_REV:-$DEFAULT_HF_REV}"
OUT_PATH=""
MODEL_NAME="${LOONA_YOLO_MODEL:-}"
IMGSZ="${LOONA_YOLO_IMGSZ:-416}"
OPSET="${LOONA_YOLO_OPSET:-17}"
FORCE=0

usage() {
  cat <<EOF
Usage:
  $(basename "$0") [--floor] [--out <path>] [--repo <hf-repo>] [--rev <rev>] [--force]
  $(basename "$0") --coco80 [--out <path>] [--model <name.pt>] [--imgsz <px>] [--force]

Default (--floor):
  Downloads the AGPL-3.0 floor-level YOLO26n ONNX model and sidecar labels file from
  Hugging Face (${DEFAULT_HF_REPO}) and verifies SHA-256 checksums:
    - models/loona_floor_320.onnx
    - models/loona_floor_320.labels.txt
  Requires only curl, wget, or python3 (no PyTorch or Ultralytics installation).

Legacy (--coco80 or --model <name.pt>):
  Downloads an upstream Ultralytics checkpoint and exports a static ONNX model locally
  for yolo_worker (default: models/yolo26n_416.onnx).

Options:
  --floor         Fetch floor-level YOLO26n from Hugging Face (default)
  --coco80        Download & export upstream Ultralytics COCO-80 YOLO locally
  --out <path>    Destination ONNX path (default: models/loona_floor_320.onnx for --floor,
                  or models/yolo26n_416.onnx for --coco80)
  --repo <id>     Hugging Face repo id (default: ${DEFAULT_HF_REPO}; env: LOONA_FLOOR_HF_REPO)
  --rev <rev>     Hugging Face branch/tag/commit (default: ${DEFAULT_HF_REV}; env: LOONA_FLOOR_HF_REV)
  --model <name>  Ultralytics checkpoint name/path (implies --coco80; default: yolo26n.pt)
  --imgsz <px>    Square input size in pixels for --coco80 export (default: 416)
  --force         Re-download / re-export even if the output file already exists
  -h, --help      Show this help
EOF
  exit 1
}

if [ -n "$MODEL_NAME" ]; then
  MODE="coco80"
fi

while [ $# -gt 0 ]; do
  case "$1" in
    --floor) MODE="floor"; shift ;;
    --coco80) MODE="coco80"; shift ;;
    --out) [ $# -ge 2 ] || usage; OUT_PATH="$2"; shift 2 ;;
    --repo) [ $# -ge 2 ] || usage; HF_REPO="$2"; shift 2 ;;
    --rev) [ $# -ge 2 ] || usage; HF_REV="$2"; shift 2 ;;
    --model) [ $# -ge 2 ] || usage; MODE="coco80"; MODEL_NAME="$2"; shift 2 ;;
    --imgsz) [ $# -ge 2 ] || usage; IMGSZ="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done

if [ -z "$OUT_PATH" ]; then
  if [ "$MODE" = "floor" ]; then
    OUT_PATH="$HAL_ROOT/models/$DEFAULT_FLOOR_ONNX_FILE"
  else
    OUT_PATH="$HAL_ROOT/models/yolo26n_416.onnx"
  fi
fi

case "$OUT_PATH" in
  /*) ;;
  *) OUT_PATH="$HAL_ROOT/$OUT_PATH" ;;
esac

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$1"
  fi
}

download_url() {
  local url="$1"
  local dst="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 --retry-delay 2 -o "$dst" "$url"
  elif command -v wget >/dev/null 2>&1; then
    wget -q --tries=3 -O "$dst" "$url"
  elif command -v python3 >/dev/null 2>&1; then
    python3 - "$url" "$dst" <<'PY'
import sys, urllib.request
req = urllib.request.Request(sys.argv[1], headers={"User-Agent": "loona-hal-fetch-yolo/1.0"})
with urllib.request.urlopen(req, timeout=120) as resp, open(sys.argv[2], "wb") as out:
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        out.write(chunk)
PY
  else
    echo "ERROR: need curl, wget, or python3 to download $url" >&2
    exit 1
  fi
}

if [ "$MODE" = "floor" ]; then
  case "$OUT_PATH" in
    *.onnx) LABELS_PATH="${OUT_PATH%.onnx}.labels.txt" ;;
    *) LABELS_PATH="${OUT_PATH}.labels.txt" ;;
  esac

  CHECK_PINNED=0
  if [ "$HF_REPO" = "$DEFAULT_HF_REPO" ] && [ "$HF_REV" = "$DEFAULT_HF_REV" ]; then
    CHECK_PINNED=1
  fi

  if [ "$FORCE" -eq 0 ] && [ -s "$OUT_PATH" ] && [ -s "$LABELS_PATH" ]; then
    if [ "$CHECK_PINNED" -eq 1 ]; then
      GOT_ONNX="$(sha256_of "$OUT_PATH")"
      GOT_LABELS="$(sha256_of "$LABELS_PATH")"
      if [ "$GOT_ONNX" = "$PINNED_FLOOR_ONNX_SHA256" ] && [ "$GOT_LABELS" = "$PINNED_FLOOR_LABELS_SHA256" ]; then
        echo "Floor YOLO model already exists and matches SHA-256: $OUT_PATH (pass --force to re-download)"
        exit 0
      fi
      echo "Floor YOLO model already exists with a different SHA-256: $OUT_PATH (pass --force to overwrite from Hugging Face)"
      exit 0
    else
      echo "Floor YOLO model already exists: $OUT_PATH (pass --force to re-download)"
      exit 0
    fi
  fi

  mkdir -p "$(dirname "$OUT_PATH")"
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP" "${OUT_PATH}.tmp" "${LABELS_PATH}.tmp"' EXIT

  BASE_URL="https://huggingface.co/${HF_REPO}/resolve/${HF_REV}"
  echo "==> Fetching floor-level YOLO26n (AGPL-3.0) from https://huggingface.co/${HF_REPO} (${HF_REV})..."
  download_url "${BASE_URL}/${DEFAULT_FLOOR_ONNX_FILE}" "$TMP/$DEFAULT_FLOOR_ONNX_FILE"
  download_url "${BASE_URL}/${DEFAULT_FLOOR_LABELS_FILE}" "$TMP/$DEFAULT_FLOOR_LABELS_FILE"

  if [ ! -s "$TMP/$DEFAULT_FLOOR_ONNX_FILE" ] || [ ! -s "$TMP/$DEFAULT_FLOOR_LABELS_FILE" ]; then
    echo "ERROR: downloaded floor YOLO files are empty" >&2
    exit 1
  fi

  GOT_ONNX="$(sha256_of "$TMP/$DEFAULT_FLOOR_ONNX_FILE")"
  GOT_LABELS="$(sha256_of "$TMP/$DEFAULT_FLOOR_LABELS_FILE")"
  if [ "$CHECK_PINNED" -eq 1 ]; then
    if [ "$GOT_ONNX" != "$PINNED_FLOOR_ONNX_SHA256" ]; then
      echo "ERROR: SHA-256 mismatch for $DEFAULT_FLOOR_ONNX_FILE" >&2
      echo "  expected: $PINNED_FLOOR_ONNX_SHA256" >&2
      echo "  got:      $GOT_ONNX" >&2
      exit 1
    fi
    if [ "$GOT_LABELS" != "$PINNED_FLOOR_LABELS_SHA256" ]; then
      echo "ERROR: SHA-256 mismatch for $DEFAULT_FLOOR_LABELS_FILE" >&2
      echo "  expected: $PINNED_FLOOR_LABELS_SHA256" >&2
      echo "  got:      $GOT_LABELS" >&2
      exit 1
    fi
    echo "[verify] SHA-256 OK for model and labels"
  else
    echo "[info] Custom repo/rev (${HF_REPO}@${HF_REV}) — skipping pinned SHA-256 check"
    echo "       onnx sha256:   $GOT_ONNX"
    echo "       labels sha256: $GOT_LABELS"
  fi

  CLASS_COUNT="$(grep -c '[^[:space:]]' "$TMP/$DEFAULT_FLOOR_LABELS_FILE" || true)"
  if [ "$CLASS_COUNT" -lt 1 ]; then
    echo "ERROR: labels file contains no classes: $DEFAULT_FLOOR_LABELS_FILE" >&2
    exit 1
  fi

  cp "$TMP/$DEFAULT_FLOOR_ONNX_FILE" "${OUT_PATH}.tmp"
  cp "$TMP/$DEFAULT_FLOOR_LABELS_FILE" "${LABELS_PATH}.tmp"
  mv -f "${OUT_PATH}.tmp" "$OUT_PATH"
  mv -f "${LABELS_PATH}.tmp" "$LABELS_PATH"

  echo "[ok] Installed floor YOLO model (${CLASS_COUNT} classes, license: AGPL-3.0):"
  ls -lh "$OUT_PATH" "$LABELS_PATH"
  exit 0
fi

# ---------------------------------------------------------------------------
# Legacy --coco80 mode: download upstream Ultralytics checkpoint & export ONNX
# ---------------------------------------------------------------------------
MODEL_NAME="${MODEL_NAME:-yolo26n.pt}"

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
