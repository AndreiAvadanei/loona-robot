#!/usr/bin/env python3
"""Generic offline TH1520 firmware patcher for multilingual wake phrases.

Reuses the verified slot-patching, CRC-16/KERMIT recalculation, and image
verification helpers from ``patch_th1520_ro.py`` and ``th1520_flash.py``,
combined with the 39-phoneme multilingual registry in
``loona_core/wake_phonemes.py``.

This repository does NOT redistribute manufacturer firmware binaries. Provide
your own stock ``1.1.26.MII.th1520`` image (or ``.zip`` archive containing it).

Examples:
  python3 third_party/th1520_fw/patch_th1520_multi.py \\
    third_party/th1520_fw/1.1.26.MII.th1520 --lang pl \\
    -o /tmp/1.1.26.PL6.th1520

  python3 third_party/th1520_fw/patch_th1520_multi.py \\
    third_party/th1520_fw/1.1.26.MII.th1520 --langs ro,pl \\
    -o /tmp/1.1.26.ML7.th1520
"""
from __future__ import annotations

import argparse
import hashlib
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

THIS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parent.parent
for p in (str(THIS_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from patch_th1520_ro import (  # noqa: E402
    EXPECTED_STOCK_SHA256,
    VERSION_TAG_ORIG,
    _replace_nul_padded_slots,
    load_stock_image,
    recompute_th1520_crcs,
)
from th1520_flash import APP_OFFSET, verify_th1520_image  # noqa: E402
from loona_core.wake_phonemes import (  # noqa: E402
    LANGUAGE_WAKE_PHRASES,
    MAX_TH1520_PAYLOAD_BYTES,
    compose_wake_phrases,
    estimate_payload_bytes,
    text_to_th1520_phonemes,
    validate_phonemes,
)

# Verified stock 512-byte (0x200) NUL-padded .data slots in 1.1.26.MII.th1520
STOCK_SLOT_PREFIXES: Tuple[Tuple[bytes, float], ...] = (
    (b"words=hh ah l ow l uw n ah;thresh=0.65;major=1;\x00", 0.65),
    (b"words=hh ah l ow l uw n ah;thresh=0.945;major=1;\x00", 0.945),
)
MAX_SLOT_BYTES = MAX_TH1520_PAYLOAD_BYTES  # 480 B inside 512 B NUL-padded slot


def _format_thresh(val: float) -> str:
    clamped = max(0.35, min(0.98, float(val)))
    s = f"{clamped:.3f}".rstrip("0").rstrip(".")
    return s if "." in s else f"{s}.0"


def build_slot_payload(phrases: Sequence[Dict[str, Any]], base_thresh: float) -> bytes:
    """Format NUL-terminated ``words=...;thresh=...;major=...;\\x00`` slot payload."""
    words_parts: List[str] = []
    thresh_parts: List[str] = []
    major_parts: List[str] = []
    for p in phrases:
        ok, norm = validate_phonemes(str(p.get("phonemes") or ""))
        if not ok:
            raise ValueError(f"Invalid wake phrase {p!r}: {norm}")
        words_parts.append(norm)
        off = float(p.get("thresh_offset", 0.0) or 0.0)
        thresh_parts.append(_format_thresh(base_thresh + off))
        major_parts.append(str(int(p.get("major", 1))))
    if not words_parts:
        raise ValueError("Wake phrase list cannot be empty")
    text = f"words={','.join(words_parts)};thresh={','.join(thresh_parts)};major={','.join(major_parts)};\x00"
    raw = text.encode("ascii")
    if len(raw) > MAX_SLOT_BYTES:
        raise ValueError(f"Formatted slot ({len(raw)} B) exceeds {MAX_SLOT_BYTES} B limit")
    return raw


def build_version_tag(langs: Sequence[str], phrase_count: int, custom_tag: Optional[str] = None) -> bytes:
    """Build exact 11-byte version tag ``<TAG3>.th1520\\x00`` matching ``MII.th1520\\x00``."""
    if custom_tag is not None:
        tag = custom_tag.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{3}", tag):
            raise ValueError(f"--tag must be exactly 3 ASCII alphanumeric chars, got {custom_tag!r}")
    else:
        n_digit = str(max(1, min(9, int(phrase_count))))
        if len(langs) == 1:
            prefix = re.sub(r"[^A-Z0-9]", "", langs[0].upper())[:2].ljust(2, "X")
            tag = f"{prefix}{n_digit}"
        else:
            tag = f"ML{n_digit}"
    raw = f"{tag}.th1520\x00".encode("ascii")
    assert len(raw) == len(VERSION_TAG_ORIG)
    return raw


def select_phrases_for_langs(
    langs: Sequence[str],
    custom_phrases: Optional[Sequence[Dict[str, Any]]] = None,
    *,
    max_bytes: int = MAX_SLOT_BYTES,
) -> List[Dict[str, Any]]:
    """Compose validated, byte-budgeted wake phrases for one or more language codes."""
    clean_langs: List[str] = []
    for raw in langs:
        c = str(raw or "").strip().lower().split("-")[0].split("_")[0]
        if c and c not in clean_langs:
            clean_langs.append(c)
    if not clean_langs:
        raise ValueError("At least one language code is required (--lang or --langs)")

    primary = clean_langs[0]
    secondary = clean_langs[1:]
    # Reserve 1 byte margin for NUL terminator vs newline in estimate_payload_bytes
    phrases = compose_wake_phrases(
        primary,
        list(custom_phrases or []),
        secondary_langs=secondary,
        max_bytes=max_bytes,
    )
    # When multiple languages are explicitly requested via --langs, also pull remaining
    # phrases from secondary languages while byte budget permits (deduplicated).
    seen = {p["phonemes"] for p in phrases}
    for sc in secondary:
        for item in LANGUAGE_WAKE_PHRASES.get(sc, []):
            ok, norm = validate_phonemes(str(item.get("phonemes") or ""))
            if not ok or norm in seen:
                continue
            entry = {
                "label": str(item.get("label") or norm),
                "phonemes": norm,
                "thresh_offset": float(item.get("thresh_offset", -0.05)),
                "major": int(item.get("major", 1)),
            }
            trial = phrases + [entry]
            if estimate_payload_bytes(trial, base_thresh=0.945) <= max_bytes:
                phrases.append(entry)
                seen.add(norm)
    return phrases


def patch_th1520_multi(
    stock_bytes: bytes,
    langs: Sequence[str],
    *,
    custom_phrases: Optional[Sequence[Dict[str, Any]]] = None,
    tag: Optional[str] = None,
    allow_unknown_stock: bool = False,
) -> Tuple[bytes, List[Dict[str, Any]], str]:
    """Patch stock TH1520 firmware with multilingual wake phrases, recompute CRCs, and verify."""
    verify_th1520_image(stock_bytes)
    in_sha = hashlib.sha256(stock_bytes).hexdigest()
    if in_sha != EXPECTED_STOCK_SHA256 and not allow_unknown_stock:
        raise ValueError(
            f"Unexpected stock TH1520 SHA-256: {in_sha}\n"
            f"Expected stock 1.1.26.MII.th1520: {EXPECTED_STOCK_SHA256}\n"
            "Pass --allow-unknown-stock only if you have verified slot compatibility."
        )

    phrases = select_phrases_for_langs(langs, custom_phrases=custom_phrases, max_bytes=MAX_SLOT_BYTES)
    ver_tag = build_version_tag(langs, len(phrases), custom_tag=tag)

    buf = bytearray(stock_bytes)
    total_slots = 0
    for orig, base_thresh in STOCK_SLOT_PREFIXES:
        repl = build_slot_payload(phrases, base_thresh)
        n = _replace_nul_padded_slots(buf, orig, repl, MAX_SLOT_BYTES)
        if n == 0:
            raise ValueError(f"Stock wake-word slot not found: {orig!r}")
        total_slots += n

    tag_pos = buf.find(VERSION_TAG_ORIG, APP_OFFSET + 0x200)
    if tag_pos == -1 or buf.find(VERSION_TAG_ORIG, tag_pos + 1) != -1:
        raise ValueError("Expected exactly one MII.th1520 version tag in application image")
    buf[tag_pos : tag_pos + len(ver_tag)] = ver_tag

    recompute_th1520_crcs(buf)
    out = bytes(buf)
    verify_th1520_image(out)
    tag_str = ver_tag[:-1].decode("ascii")
    print(f"[patch] Patched {total_slots} wake-word slots ({len(phrases)} phrases) + version tag -> {tag_str}")
    return out, phrases, tag_str


def _parse_langs(lang: Optional[str], langs_csv: Optional[str]) -> List[str]:
    out: List[str] = []
    if lang:
        for tok in lang.split(","):
            t = tok.strip().lower()
            if t and t not in out:
                out.append(t)
    if langs_csv:
        for tok in langs_csv.split(","):
            t = tok.strip().lower()
            if t and t not in out:
                out.append(t)
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Patch stock 1.1.26.MII.th1520 firmware with multilingual wake phrases."
    )
    ap.add_argument("stock_image", type=pathlib.Path, help="Path to stock 1.1.26.MII.th1520 (or .zip containing it)")
    ap.add_argument("--lang", help="Primary language code (e.g. pl, de, fr, ja, ko)")
    ap.add_argument("--langs", help="Comma-separated language codes (e.g. ro,pl or de,fr)")
    ap.add_argument(
        "--custom",
        action="append",
        default=[],
        help="Optional custom Latin wake phrase (e.g. 'Servus Loona') or raw ARPAbet phonemes",
    )
    ap.add_argument("--tag", help="Optional 3-char uppercase ASCII version tag (default: auto, e.g. PL6 / ML7)")
    ap.add_argument("-o", "--output", type=pathlib.Path, help="Destination .th1520 path")
    ap.add_argument("--dry-run", action="store_true", help="Print resolved phrases and slot sizes without writing")
    ap.add_argument(
        "--allow-unknown-stock",
        action="store_true",
        help="Allow patching a stock image whose SHA-256 differs from 1.1.26.MII.th1520",
    )
    args = ap.parse_args(argv)

    langs = _parse_langs(args.lang, args.langs)
    if not langs:
        ap.error("Specify --lang <code> or --langs <c1,c2,...>")

    custom_list: List[Dict[str, Any]] = []
    for raw_c in args.custom:
        ok, norm = validate_phonemes(raw_c)
        if ok:
            custom_list.append({"label": raw_c, "phonemes": norm, "thresh_offset": -0.05, "major": 1})
        else:
            ph = text_to_th1520_phonemes(raw_c)
            ok2, norm2 = validate_phonemes(ph)
            if not ok2:
                ap.error(f"Invalid --custom wake phrase {raw_c!r}: {norm2}")
            custom_list.append({"label": raw_c, "phonemes": norm2, "thresh_offset": -0.05, "major": 1})

    if args.dry_run:
        phrases = select_phrases_for_langs(langs, custom_phrases=custom_list, max_bytes=MAX_SLOT_BYTES)
        ver_tag = build_version_tag(langs, len(phrases), custom_tag=args.tag)[:-1].decode("ascii")
        print(f"[dry-run] langs={langs} tag={ver_tag} phrases={len(phrases)}:")
        for i, p in enumerate(phrases, 1):
            print(f"  {i}. {p['label']:24s} -> {p['phonemes']} (offset={p['thresh_offset']:+.2f})")
        for _, base_t in STOCK_SLOT_PREFIXES:
            pl = build_slot_payload(phrases, base_t)
            print(f"  slot({base_t}): {len(pl)}/{MAX_SLOT_BYTES} B")
        return 0

    stock = load_stock_image(args.stock_image)
    patched, phrases, tag_str = patch_th1520_multi(
        stock,
        langs,
        custom_phrases=custom_list,
        tag=args.tag,
        allow_unknown_stock=args.allow_unknown_stock,
    )
    out_path = args.output or (THIS_DIR / f"1.1.26.{tag_str}")
    out_sha = hashlib.sha256(patched).hexdigest()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(patched)
    print(f"[patch] Wrote {out_path} ({len(patched)} bytes, sha256={out_sha})")
    for i, p in enumerate(phrases, 1):
        print(f"  {i}. {p['label']:24s} -> {p['phonemes']} (offset={p['thresh_offset']:+.2f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
