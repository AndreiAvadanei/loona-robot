#!/usr/bin/env bash
# Packs the files listed in assets.sha256 into dist/loona-assets.tar, for a release that fetch_assets.sh can download.
# The archive holds no user names, dates or extended attributes of the computer that made it.
set -euo pipefail
cd "$(dirname "$0")/.."
if command -v sha256sum >/dev/null 2>&1; then
  sha256sum -c assets.sha256 >/dev/null
else
  shasum -a 256 -c assets.sha256 >/dev/null
fi
mkdir -p dist
python3 - <<'PY'
import tarfile

def anonymous(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = info.mtime = 0
    info.uname = info.gname = "root"
    info.mode = 0o755 if info.name.endswith(".so") else 0o644
    return info

with open("assets.sha256", encoding="utf-8") as fp, tarfile.open("dist/loona-assets.tar", "w", format=tarfile.USTAR_FORMAT) as tar:
    for line in fp:
        tar.add(line.split(None, 1)[1].strip(), filter=anonymous)
PY
ls -lh dist/loona-assets.tar
