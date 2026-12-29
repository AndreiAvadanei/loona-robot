#!/usr/bin/env bash
# Downloads the large files that are not in git (models, ONNX Runtime, yt-dlp runtime) from the release of this
# repository named in RELEASE, and checks every one against assets.sha256. Needs the GitHub CLI, signed in.
set -euo pipefail
cd "$(dirname "$0")/.."
RELEASE="${LOONA_ASSETS_RELEASE:-assets-v1}"

sha256_check() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c "$@"
  else
    shasum -a 256 -c "$@"
  fi
}

complete() { sha256_check assets.sha256 >/dev/null 2>&1; }

if complete; then
  echo "All assets are already here."
  exit 0
fi
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
REPO_ARGS=()
if [ -n "${LOONA_ASSETS_REPO:-}" ]; then
  REPO_ARGS=(--repo "$LOONA_ASSETS_REPO")
elif ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  REPO_ARGS=(--repo "AndreiAvadanei/loona-robot")
fi
gh release download "$RELEASE" "${REPO_ARGS[@]}" --pattern 'loona-assets.tar' --dir "$TMP"
tar -xf "$TMP/loona-assets.tar"
complete || { echo "ERROR: some assets do not match assets.sha256:" >&2; sha256_check assets.sha256 >&2 || true; exit 1; }
echo "Assets are in place."
