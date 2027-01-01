# Third-party components

| Component | Where | Terms |
|---|---|---|
| ONNX Runtime | `third_party/onnxruntime/` (header in git, library as an asset) | MIT, © Microsoft Corporation |
| Floor-level YOLO26n weights ([`Andreiavadanei/loona-floor-yolo26n-v1`](https://huggingface.co/Andreiavadanei/loona-floor-yolo26n-v1), fine-tuned from Ultralytics YOLO26n on ODSR-IHS + Open Images V7; plus optional stock COCO-80 export via `--coco80`) | fetched locally by `scripts/fetch_yolo_model.sh` to `models/loona_floor_320.onnx` + `.labels.txt` (not distributed in this repository or its release archive) | AGPL-3.0 (Ultralytics YOLO26n derivative; training datasets under their respective licenses), or a commercial license from Ultralytics |
| Supertonic 3 voice model (Supertone), 8-bit version | asset `models/supertonic3_q8/` | BigScience Open RAIL-M; check the model's license and use-restrictions before redistribution |
| Silero VAD | asset `models/silero_vad.onnx` | MIT, © Silero Team |
| yt-dlp, CPython, musl and the Alpine libraries they need | asset `third_party/yt_runtime/yt_runtime_aarch64.tar.gz` | Unlicense, PSF License, MIT, and the licenses of each library |
| tinyasr | downloaded by `scripts/build_tinyasr_aarch64.sh`, linked into `libtinyasr_loona.so` | GPL-3.0-or-later; it applies to that library when it is distributed |
| `tests/fixtures/bus.jpg` | sample image distributed with Ultralytics YOLO | AGPL-3.0 |

`models/ro-romgleza-v1.tzf`, the offline Romanian speech model, was trained for this project.

Vendor databases and firmware are **not** distributed in this repository or in its release archives:
- `loona_core/data/intent.sqlite3` and `loona_core/data/voice_intents.json` are gitignored; extract them locally from your own robot rootfs and APK with `tools/extract_vendor_intents.py` (or let the robot read its own `/app/MII/resource/material/*/intent.sqlite3` directly at runtime).
- `third_party/th1520_fw/1.1.26.RO4.th1520` is gitignored; patch your own stock `1.1.26.MII.th1520` locally with `third_party/th1520_fw/patch_th1520_ro.py`.
- The protocol and behavior documents in `docs/` were written by studying the manufacturer's software in order to interoperate with it.

No firmware, binary, database or decompiled code of the manufacturer is part of this repository or of its assets. The
programs load the vendor libraries and assets that are already on the robot.

Loona is a product of its manufacturer. This project is independent and not affiliated with or endorsed by it.
