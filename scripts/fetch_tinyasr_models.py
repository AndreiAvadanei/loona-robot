#!/usr/bin/env python3
"""Fetch official TinyASR (.tzf.gz) and TinyLID (tinylid.bin.gz) models with strict SHA-256 verification.

Pure Python 3.8+ stdlib — runs identically on macOS/Linux dev hosts and on Loona (aarch64).

Examples:
  python3 scripts/fetch_tinyasr_models.py --langs pl,de,fr
  python3 scripts/fetch_tinyasr_models.py --tier 1 --with-tinylid
  python3 scripts/fetch_tinyasr_models.py --all --dest /userdata/loona_hal/models/tinyasr
  python3 scripts/fetch_tinyasr_models.py --list
"""
from __future__ import annotations

import argparse
import pathlib
import sys
from typing import List

HAL_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(HAL_ROOT) not in sys.path:
    sys.path.insert(0, str(HAL_ROOT))

from intent.stt_tinyasr import TinyASRModelManager, load_tinyasr_catalog  # noqa: E402
from loona_core.languages import list_languages, resolve_lang_code  # noqa: E402


def _fmt_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024.0 * 1024.0):.1f} MB"


def _progress_printer(model_id: str):
    state = {"last_pct": -1}

    def _cb(done: int, total: int) -> None:
        if total <= 0:
            return
        pct = int(min(100, (done * 100) // total))
        if pct != state["last_pct"] and (pct % 10 == 0 or pct == 100):
            state["last_pct"] = pct
            sys.stdout.write(f"\r  [{model_id}] {pct:3d}% ({_fmt_mb(done)} / {_fmt_mb(total)})")
            sys.stdout.flush()
            if pct == 100:
                sys.stdout.write("\n")
                sys.stdout.flush()

    return _cb


def parse_args(argv: List[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Download & SHA-256 verify TinyASR / TinyLID offline STT models for Loona."
    )
    p.add_argument(
        "--langs",
        default="",
        help="Comma-separated language codes (e.g. pl,de,fr,ja,nb).",
    )
    p.add_argument(
        "--models",
        default="",
        help="Comma-separated explicit TinyASR catalog model IDs (e.g. pl-cs-sk,fr-de).",
    )
    p.add_argument(
        "--tier",
        type=int,
        choices=(1, 2, 3),
        default=None,
        help="Download primary TinyASR models for all languages up to tier 1, 2, or 3.",
    )
    p.add_argument(
        "--all",
        action="store_true",
        help="Download all 38 downloadable TinyASR models in tinyasr_catalog.json.",
    )
    p.add_argument(
        "--with-tinylid",
        action="store_true",
        help="Also download tinylid.bin for automatic spoken language identification.",
    )
    p.add_argument(
        "--with-vad",
        action="store_true",
        help="Also download silero_vad.onnx if missing.",
    )
    p.add_argument(
        "--dest",
        default=str(HAL_ROOT / "models" / "tinyasr"),
        help="Destination directory for decompressed models (default: models/tinyasr).",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Re-download even if the model file already exists in --dest.",
    )
    p.add_argument(
        "--list",
        action="store_true",
        help="List all catalog models, languages, sizes, and install status without downloading.",
    )
    return p.parse_args(argv)


def main(argv: List[str]) -> int:
    args = parse_args(argv)
    dest_dir = pathlib.Path(args.dest).expanduser().resolve()
    mgr = TinyASRModelManager(models_dir=str(dest_dir))
    catalog = load_tinyasr_catalog()
    cat_models = catalog.get("models") or {}

    if args.list:
        print(f"{'MODEL ID':<22} {'SIZE':>8}  {'STATUS':<10}  LANGUAGES")
        print("-" * 72)
        for item in mgr.list_catalog_models():
            st = "bundled" if item["bundled"] else ("installed" if item["installed"] else "available")
            langs_s = ",".join(item["languages"])
            print(f"{item['id']:<22} {_fmt_mb(item['size']):>8}  {st:<10}  {langs_s}")
        lid = mgr.tinylid_status()
        lid_st = "installed" if lid["installed"] else "available"
        print(f"{'tinylid':<22} {_fmt_mb(lid['size']):>8}  {lid_st:<10}  ({lid['languages']} languages)")
        return 0

    targets: List[str] = []
    seen: set = set()

    def _add(mid: str) -> None:
        if mid not in seen:
            seen.add(mid)
            targets.append(mid)

    if args.all:
        for mid in sorted(cat_models.keys()):
            if not cat_models[mid].get("bundled"):
                _add(mid)

    if args.tier is not None:
        tier_langs = [entry["code"] for entry in list_languages(max_tier=args.tier)]
        for mid in mgr.models_for_languages(tier_langs, include_bundled=False):
            _add(mid)

    if args.langs:
        raw_langs = [x.strip() for x in args.langs.split(",") if x.strip()]
        valid_langs: List[str] = []
        for raw in raw_langs:
            code = resolve_lang_code(raw, default="")
            if not code:
                print(f"ERROR: Unsupported language code: {raw!r}", file=sys.stderr)
                return 2
            valid_langs.append(code)
        for mid in mgr.models_for_languages(valid_langs, include_bundled=False):
            _add(mid)

    if args.models:
        for raw in args.models.split(","):
            mid = raw.strip()
            if not mid:
                continue
            if mid not in cat_models:
                print(f"ERROR: Unknown TinyASR catalog model: {mid!r}", file=sys.stderr)
                return 2
            if cat_models[mid].get("bundled"):
                print(f"Skipping bundled model {mid} (distributed with Loona assets).")
                continue
            _add(mid)

    if args.with_tinylid:
        _add("tinylid")
    if args.with_vad:
        _add("silero_vad")

    if not targets:
        print("Nothing to download. Pass --langs, --tier, --all, --models, --with-tinylid, or --list.", file=sys.stderr)
        return 2

    dest_dir.mkdir(parents=True, exist_ok=True)
    print(f"Target directory: {dest_dir}")
    print(f"Planned downloads ({len(targets)}): {', '.join(targets)}")

    failed: List[str] = []
    for mid in targets:
        entry = mgr._catalog_entry(mid)
        dst_file = dest_dir / str(entry.get("filename") or f"{mid}.tzf")
        if dst_file.is_file() and dst_file.stat().st_size > 0 and not args.force:
            print(f"  [skip] {mid} already installed at {dst_file}")
            continue
        try:
            out = mgr.download_model(
                mid,
                target_dir=str(dest_dir),
                progress_cb=_progress_printer(mid),
                force=args.force,
            )
            print(f"  [ok]   {mid} -> {out} ({_fmt_mb(out.stat().st_size)})")
        except Exception as exc:
            print(f"\n  [FAIL] {mid}: {exc}", file=sys.stderr)
            failed.append(mid)

    if failed:
        print(f"Completed with {len(failed)} failure(s): {', '.join(failed)}", file=sys.stderr)
        return 1
    print("All requested TinyASR models verified and installed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
