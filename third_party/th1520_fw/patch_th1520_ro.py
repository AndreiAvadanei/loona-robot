#!/usr/bin/env python3
"""Patch stock TH1520 microphone DSP firmware (1.1.26.MII.th1520) with extra RO/EN wake phrases.

This repository does NOT redistribute the manufacturer's TH1520 firmware binary.
Provide your own stock ``1.1.26.MII.th1520`` image (or the stock ``.zip`` archive
containing it) and this script applies only the wake-phrase table edits, updates
the version tag to ``RO4.th1520``, recomputes every section CRC-16/KERMIT and the
application header CRC, and verifies the resulting image.

Added wake phrases (in addition to stock "Hello Loona"):
  - "Hello Loona" (two phonetic variants: ``hh ah l ow l uw n ah``, ``hh eh l ow l uw n ah``)
  - "Hey Loona"   (``hh ey l uw n ah``)
  - "Buna Loona"  (``b uw n ah l uw n ah``)

Example:
  python3 third_party/th1520_fw/patch_th1520_ro.py \\
    /path/to/1.1.26.MII.th1520 \\
    -o third_party/th1520_fw/1.1.26.RO4.th1520
"""
from __future__ import annotations

import argparse
import hashlib
import pathlib
import struct
import sys
import zipfile
from typing import List, Tuple

THIS_DIR = pathlib.Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from th1520_flash import APP_OFFSET, crc16_kermit, verify_th1520_image  # noqa: E402

EXPECTED_STOCK_SHA256 = "1dbd5bbc395fbd298517e4da119a357ce8f1cedd7e73df0c44f9cbb0e690a2c7"
EXPECTED_RO4_SHA256 = "d2fd4f03cf648323457027198e6ac3d480d6d2e15008291f44d1bb70ea44e2f4"

_WAKE_WORDS = "hh ah l ow l uw n ah,hh eh l ow l uw n ah,hh ey l uw n ah,b uw n ah l uw n ah"

# (stock_slot_prefix, patched_slot_value, max_slot_bytes)
# Each table entry sits inside a NUL-padded fixed-width slot in .data.
WAKE_PATCHES: List[Tuple[bytes, bytes, int]] = [
    (
        b"words=hh ah l ow l uw n ah;thresh=0.65;major=1;\x00",
        f"words={_WAKE_WORDS};thresh=0.65,0.65,0.60,0.60;major=1,1,1,1;\x00".encode("ascii"),
        0x100,
    ),
    (
        b"words=hh ah l ow l uw n ah;thresh=0.945;major=1;\x00",
        f"words={_WAKE_WORDS};thresh=0.945,0.945,0.90,0.90;major=1,1,1,1;\x00".encode("ascii"),
        0x100,
    ),
]

VERSION_TAG_ORIG = b"MII.th1520\x00"
VERSION_TAG_NEW = b"RO4.th1520\x00"


def load_stock_image(path: pathlib.Path) -> bytes:
    """Read a raw ``.th1520`` image or extract the single ``*.th1520`` member from a ``.zip``."""
    raw = path.read_bytes()
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            members = [n for n in zf.namelist() if n.lower().endswith(".th1520") and not n.startswith("__MACOSX/")]
            if len(members) != 1:
                raise ValueError(f"Expected 1 .th1520 entry in {path}, found: {members}")
            raw = zf.read(members[0])
    return raw


def _replace_nul_padded_slots(buf: bytearray, orig: bytes, repl: bytes, max_slot: int) -> int:
    """Replace every NUL-padded occurrence of ``orig`` with ``repl`` in place."""
    if len(repl) > max_slot:
        raise ValueError(f"Replacement ({len(repl)} B) exceeds slot capacity ({max_slot} B)")
    count = 0
    pos = APP_OFFSET + 0x200
    while True:
        idx = buf.find(orig, pos)
        if idx == -1:
            break
        # Verify the remaining bytes up to len(repl) are all NUL padding so we never clobber adjacent data.
        pad_start = idx + len(orig)
        pad_end = idx + len(repl)
        if pad_end > len(buf) or any(b != 0 for b in buf[pad_start:pad_end]):
            raise ValueError(f"Slot at {idx:#x} does not have enough NUL padding for {len(repl)} bytes")
        buf[idx:pad_end] = repl
        count += 1
        pos = pad_end
    return count


def recompute_th1520_crcs(buf: bytearray) -> None:
    """Recompute every section CRC-16/KERMIT and the header CRC-16/KERMIT at APP_OFFSET."""
    magic, _, _, entry, _, n_sec = struct.unpack_from("<IIIIII", buf, APP_OFFSET)
    if magic != 0x5AA5 or entry != 0x60000000 or not (1 <= n_sec <= 28):
        raise ValueError(f"Invalid TH1520 header: magic={magic:#x}, entry={entry:#x}, n_sec={n_sec}")
    cur = APP_OFFSET + 0x200
    for i in range(n_sec):
        off = APP_OFFSET + 0x18 + i * 16
        sz = struct.unpack_from("<I", buf, off)[0]
        sec_data = bytes(buf[cur : cur + sz])
        if len(sec_data) != sz:
            raise ValueError(f"Truncated section {i}")
        struct.pack_into("<H", buf, off + 8, crc16_kermit(sec_data))
        cur += sz
    if cur != len(buf):
        raise ValueError(f"End of sections {cur:#x} != file length {len(buf):#x}")
    hdr_crc = crc16_kermit(bytes(buf[APP_OFFSET : APP_OFFSET + 0x1FE]))
    struct.pack_into("<H", buf, APP_OFFSET + 0x1FE, hdr_crc)


def patch_th1520_ro(stock_bytes: bytes, *, allow_unknown_stock: bool = False) -> bytes:
    """Validate stock firmware, patch wake-word tables + version tag, recompute CRCs, and verify."""
    verify_th1520_image(stock_bytes)
    in_sha = hashlib.sha256(stock_bytes).hexdigest()
    if in_sha != EXPECTED_STOCK_SHA256 and not allow_unknown_stock:
        raise ValueError(
            f"Unexpected stock TH1520 SHA-256: {in_sha}\n"
            f"Expected stock 1.1.26.MII.th1520: {EXPECTED_STOCK_SHA256}\n"
            "Pass --allow-unknown-stock only if you have verified slot compatibility."
        )

    buf = bytearray(stock_bytes)
    total_slots = 0
    for orig, repl, max_slot in WAKE_PATCHES:
        n = _replace_nul_padded_slots(buf, orig, repl, max_slot)
        if n == 0:
            raise ValueError(f"Stock wake-word slot not found: {orig!r}")
        total_slots += n

    tag_pos = buf.find(VERSION_TAG_ORIG, APP_OFFSET + 0x200)
    if tag_pos == -1 or buf.find(VERSION_TAG_ORIG, tag_pos + 1) != -1:
        raise ValueError("Expected exactly one MII.th1520 version tag in application image")
    buf[tag_pos : tag_pos + len(VERSION_TAG_NEW)] = VERSION_TAG_NEW

    recompute_th1520_crcs(buf)
    out = bytes(buf)
    verify_th1520_image(out)
    print(f"[patch] Patched {total_slots} wake-word slots + version tag -> RO4.th1520")
    return out


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Patch stock 1.1.26.MII.th1520 firmware with RO/EN wake phrases.")
    ap.add_argument("stock_image", type=pathlib.Path, help="Path to stock 1.1.26.MII.th1520 (or .zip containing it)")
    ap.add_argument(
        "-o",
        "--output",
        type=pathlib.Path,
        default=THIS_DIR / "1.1.26.RO4.th1520",
        help="Destination path (default: third_party/th1520_fw/1.1.26.RO4.th1520)",
    )
    ap.add_argument(
        "--allow-unknown-stock",
        action="store_true",
        help="Allow patching a stock image whose SHA-256 differs from 1.1.26.MII.th1520",
    )
    args = ap.parse_args(argv)

    stock = load_stock_image(args.stock_image)
    patched = patch_th1520_ro(stock, allow_unknown_stock=args.allow_unknown_stock)
    out_sha = hashlib.sha256(patched).hexdigest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(patched)
    print(f"[patch] Wrote {args.output} ({len(patched)} bytes, sha256={out_sha})")
    if not args.allow_unknown_stock and out_sha != EXPECTED_RO4_SHA256:
        print(f"WARNING: output SHA-256 differs from reference {EXPECTED_RO4_SHA256}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
