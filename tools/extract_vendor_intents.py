#!/usr/bin/env python3
"""Extract vendor voice-intent databases locally from YOUR OWN robot rootfs and APK/XAPK.

This repository intentionally does not distribute the manufacturer's phrase database
(``intent.sqlite3``) or the APK voice-command list (``test_voicecommand.json``).
Run this script locally after pulling your robot's rootfs and/or supplying your copy
of the official Android APK/XAPK:

  # Extract intent.sqlite3 from ../system/rootfs (or $LOONA_ROOTFS):
  python3 tools/extract_vendor_intents.py --rootfs ../system/rootfs

  # Extract voice_intents.json from your own Loona APK/XAPK:
  python3 tools/extract_vendor_intents.py --apk /path/to/Loona.xapk

  # Or both at once:
  python3 tools/extract_vendor_intents.py --rootfs ../system/rootfs --apk /path/to/Loona.xapk
"""
from __future__ import annotations

import argparse
import io
import json
import os
import pathlib
import re
import shutil
import sqlite3
import sys
import zipfile
from typing import Any, Dict, List, Optional

HAL_ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_DIR = HAL_ROOT / "loona_core" / "data"
APK_VOICE_ASSET = "assets/flutter_assets/assets/configs/test_voicecommand.json"


def find_rootfs_intent_db(rootfs: pathlib.Path) -> Optional[pathlib.Path]:
    """Locate a readable ``intent.sqlite3`` inside a robot rootfs (newest material version first)."""
    mat_root = rootfs / "app" / "MII" / "resource" / "material"
    if not mat_root.is_dir():
        return None
    candidates = sorted(
        mat_root.glob("*.material/intent.sqlite3"),
        key=lambda p: tuple(int(x) for x in re.findall(r"\d+", p.parent.name)),
        reverse=True,
    )
    for cand in candidates:
        if cand.is_file():
            try:
                if cand.stat().st_size > 0:
                    return cand
            except OSError:
                continue
    return None


def copy_intent_sqlite(src: pathlib.Path, dst: pathlib.Path) -> int:
    """Validate and atomically copy ``intent.sqlite3`` into ``dst``; returns row count."""
    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        row_count = int(conn.execute("SELECT COUNT(*) FROM DataItems").fetchone()[0])
    finally:
        conn.close()
    if row_count <= 0:
        raise ValueError(f"{src} has no rows in DataItems")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".sqlite3.tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    return row_count


def read_apk_voicecommand_json(source: pathlib.Path) -> Dict[str, Any]:
    """Load ``test_voicecommand.json`` from an ``.xapk``, ``.apk``, or raw ``.json`` file."""
    if source.suffix.lower() == ".json":
        return json.loads(source.read_text(encoding="utf-8"))

    with zipfile.ZipFile(source) as zf:
        names = set(zf.namelist())
        if APK_VOICE_ASSET in names:
            return json.loads(zf.read(APK_VOICE_ASSET).decode("utf-8"))
        apks = sorted(n for n in names if n.lower().endswith(".apk") and "config." not in n.lower())
        preferred = [n for n in apks if "loona" in n.lower()]
        member = (preferred or apks or [None])[0]
        if member is None:
            raise ValueError(f"{source} does not contain {APK_VOICE_ASSET} or a nested base APK")
        with zipfile.ZipFile(io.BytesIO(zf.read(member))) as inner:
            if APK_VOICE_ASSET not in inner.namelist():
                raise ValueError(f"{member} inside {source} is missing {APK_VOICE_ASSET}")
            return json.loads(inner.read(APK_VOICE_ASSET).decode("utf-8"))


def build_voice_intents_payload(raw_vc: Dict[str, Any]) -> Dict[str, Any]:
    """Convert raw APK ``test_voicecommand.json`` into ``loona_core/data/voice_intents.json`` format."""
    categories: List[Dict[str, Any]] = []
    intents: List[Dict[str, Any]] = []
    for cat in raw_vc.get("category") or []:
        items = cat.get("list") or []
        categories.append(
            {
                "category": cat.get("category"),
                "skill_id": cat.get("skill_id"),
                "title": cat.get("title"),
                "bottom_title": cat.get("bottom_title"),
                "count": len(items),
            }
        )
        for it in items:
            intents.append(
                {
                    "intent": it.get("intent"),
                    "intent_id": it.get("intent_id"),
                    "sub_title": it.get("sub_title"),
                    "aliases": it.get("content") or [],
                    "category": cat.get("category"),
                    "category_title": cat.get("title"),
                    "skill_id": it.get("skill_id"),
                    "is_lock": it.get("is_lock"),
                    "cover_path": it.get("cover_path"),
                    "loona_control_order": it.get("loona_control_order"),
                }
            )
    unique_names = {str(it.get("intent") or "").strip() for it in intents if str(it.get("intent") or "").strip()}
    return {
        "source": f"APK {APK_VOICE_ASSET}",
        "categories": categories,
        "intents": intents,
        "unique_count": len(unique_names),
    }


def extract_voice_intents(apk_or_json: pathlib.Path, dst: pathlib.Path) -> Dict[str, Any]:
    raw_vc = read_apk_voicecommand_json(apk_or_json)
    payload = build_voice_intents_payload(raw_vc)
    if not payload["intents"]:
        raise ValueError(f"No voice intents found in {apk_or_json}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, dst)
    return payload


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Extract vendor intent.sqlite3 (from your robot rootfs) and voice_intents.json (from your APK/XAPK)."
    )
    ap.add_argument(
        "--rootfs",
        type=pathlib.Path,
        default=None,
        help="Path to extracted robot rootfs (default: $LOONA_ROOTFS or ../system/rootfs when present)",
    )
    ap.add_argument(
        "--intent-db",
        type=pathlib.Path,
        default=None,
        help="Direct path to a stock intent.sqlite3 file (overrides --rootfs discovery)",
    )
    ap.add_argument(
        "--apk",
        type=pathlib.Path,
        default=None,
        help="Path to your Loona Android .xapk, .apk, or extracted test_voicecommand.json",
    )
    ap.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=DATA_DIR,
        help=f"Output directory (default: {DATA_DIR})",
    )
    args = ap.parse_args(argv)

    did_any = False

    # 1. intent.sqlite3 from --intent-db or --rootfs (or auto-discovered ../system/rootfs)
    db_src: Optional[pathlib.Path] = args.intent_db
    if db_src is None:
        rootfs = args.rootfs or pathlib.Path(os.environ.get("LOONA_ROOTFS", str(HAL_ROOT.parent / "system" / "rootfs")))
        if rootfs.is_dir():
            db_src = find_rootfs_intent_db(rootfs)
        elif args.rootfs is not None:
            print(f"ERROR: rootfs directory not found: {rootfs}", file=sys.stderr)
            return 1

    if db_src is not None:
        if not db_src.is_file():
            print(f"ERROR: intent.sqlite3 not found: {db_src}", file=sys.stderr)
            return 1
        dst_db = args.out_dir / "intent.sqlite3"
        rows = copy_intent_sqlite(db_src, dst_db)
        print(f"[ok] {dst_db} ({rows} rows, from {db_src})")
        did_any = True
    elif args.rootfs is not None:
        print(f"ERROR: no intent.sqlite3 found under {args.rootfs}/app/MII/resource/material/", file=sys.stderr)
        return 1

    # 2. voice_intents.json from --apk
    if args.apk is not None:
        if not args.apk.is_file():
            print(f"ERROR: APK/XAPK file not found: {args.apk}", file=sys.stderr)
            return 1
        dst_vi = args.out_dir / "voice_intents.json"
        payload = extract_voice_intents(args.apk, dst_vi)
        print(
            f"[ok] {dst_vi} ({len(payload['intents'])} entries, "
            f"{payload['unique_count']} unique intents, {len(payload['categories'])} categories)"
        )
        did_any = True

    if not did_any:
        print(
            "Nothing extracted. Pass --rootfs /path/to/rootfs (or run tools/pull_robot_rootfs.sh first) "
            "and/or --apk /path/to/Loona.xapk.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
