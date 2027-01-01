# Architecture and technical reference

How `loona-robot` works inside. For what it does and why, start with the [README](../README.md); to install it, follow
[First-Time Setup](FIRST_TIME_SETUP.md).

The target is the Loona robot by KEYi Tech: Horizon Robotics X3M, AArch64, Linux `4.14.74`, stock application
`1.2.82.MII_app`. `loona-robot` runs in place of that application. It links no vendor cloud library, uses no `LD_PRELOAD`
and no proxy, and the boot hooks can be undone. On the robot and in the code the project keeps its original name,
`loona_hal`.

<p align="center">
  <img src="images/architecture.svg" alt="Architecture of loona-robot: C++ hardware and perception daemons, Python services and the web app on the Loona robot" width="100%">
</p>

## Stock software and `loona-robot`, side by side

| Area | Stock Loona (`1.2.82.MII_app`) | `loona-robot` |
|---|---|---|
| **Privacy & Cloud** | Persistent vendor TCP `5050` + cloud proxy `:8001/:8500`; loads `duilite`/`agora`/`aws` | **Zero vendor cloud `.so`s** (build-time ELF audit). `loona-perceptiond` isolated in `CLONE_NEWNET` (zero `wlan0`). |
| **Offline Speech** | Cloud-only ASR & TTS | **TinyASR** (38 downloadable models, 75 languages + optional TinyLID) + Silero VAD + **Supertonic 3 Q8** C++ TTS (31 languages, 10 voices `F1..F5, M1..M5`) — runs 100% locally on the robot. |
| **Mapping & Nav** | Local obstacle avoidance only — no persistent home map | **2D/3D Graph-SLAM** (5 cm grid, 8 cm voxels, ICP, SE(2) loop closure, Voronoi rooms, A*, 50 Hz IMU motion, NL room nav). |
| **Display & Eyes** | Fixed faces routed through `NV12 -> BGRA -> LVGL -> BGRA -> NV12` | **Zero-LVGL NEON CW90** `HB_VOT` + **Real-Time Face Theme Engine** (7 packs × 8 palettes × 4 reactive modes). |
| **Conversational AI** | Cloud-proxied turn-based chat only | **Gemini Live WSS** real-time voice with barge-in + Gemini 3.x Search/Vision/Image + **local LAN Ollama**. |
| **Control App & Video** | Proprietary phone app requiring vendor account | **Self-hosted 36-Language PWA** (with automatic RTL for Arabic/Hebrew) with HTTPS, Walkie-Talkie, **hardware H.264 VENC HD stream** (fMP4 + MJPEG fallback), **Choreography Studio**, & **multi-Wi-Fi / AP Captive Portal**. |
| **Reliability & Updates** | Opaque firmware overwrites; no user process supervisor | **Process Supervisor + OOM Guard** (`oom_score_adj`, backoff auto-restart, idle model RAM relief), **Offline (Vacation) Mode**, atomic A/B 60s rollback, and Docker rehearsal. |

## Subsystems

### 1. Native C++17 Hardware HAL & Behavior Engine (`loona-hald`)
- **Zero-Allocation LPC54113 Motion MCU Bus:** Clean-room verified SPI protocol (`/dev/spidev2.0` @ 2 MHz, 14-byte Flexcomm FIFO chunking, `0x7E/0x7A/0x7C` byte-stuffing, CRC-16/CCITT-FALSE, `/dev/lpc54113` `SIGUSR1` IRQ wakeups, 128-slot TX ringbuffer, 500 ms calibrated battery heartbeat).
- **In-Memory `MaterialDb`:** Preloads all tables once into flat O(1) hash maps (<1 µs/event vs. stock's 10 SQLite queries per transition) with exact hardware filters (`TouchFlagFilter`, `LightShakeEarFilter`, `PowerKeyFilter`, `BatteryChargerFilter`, `McuEventDecoder`) and real kernel `rtcwake` suspend-to-RAM.
- **Zero-LVGL NEON Display & 3-Ringbuffer Full-Duplex JACK Audio:** Hand-written AArch64 NEON 8×8 tiled CW90 rotation (`yuv420p -> nv12` in one pass), synchronized 100 Hz `.txt` + H.264/AAC `.mp4` playback, and lock-free SPSC rings for animation audio, auto-ducked TTS (instant barge-in clear), `tanh` loudness boost, and live 40 ms mic capture.
- **Real-Time Face Theme Engine (`src/face_theme_engine.cpp`):** Zero-per-frame-heap YUV420P/NV12 visual transformer with connected-component eye tracking (protects non-eye scene props like hats/UFOs), 64×64 SDF LUTs, 16×256 BT.601 gradient LUTs, **7 packs** (`Classic`, `CyberVisor`, `KawaiiStar`, `NeonFox`, `PixelArcade`, `SuperKitty`, `SpiderHero`), **8 palettes** (`Turquoise`, `Violet`, `Sakura`, `Emerald`, `Solar`, `Rainbow`, `Original`, `Crimson`), and **4 reactive modes** (`Fixed`, `Auto`, `Shuffle`, `AutoShuffle`).

### 2. Network-Isolated Perception & Local Object Vision (`loona-perceptiond`, `yolo_worker`)
- **Fail-Closed Network Namespace:** Runs under `unshare(CLONE_NEWNET)` with `lo` only, trapping `libvision_control.so`'s internal ZMQ proxy (`13579`/`24680`) away from LAN/WAN and enforcing `workflow.json` `display.on == false`.
- **Clean Offline Vendor `.so` Bridge:** Loads only offline vision/nav/eye libraries with `RTLD_DEEPBIND` isolation, serving all 100 registered algorithms (`alg_id` `1..901`), 30 Hz VL53L5CX 8×8 ToF extraction, 25 FPS zero-copy VividEyes SHM, BPU Face ID enrollment, **hardware H.264 VENC streaming** (`800×600` / `1600×1200` over `/tmp/loona_cam_h264.sock` → pure-stdlib fMP4 MSE), and multi-viewer MJPEG fallback.
- **Local YOLO26n ONNX Worker (`src/yolo_worker.cpp`):** Persistent C++17 ONNX Runtime worker (~45–50 MB RSS) running our 26-class floor-level YOLO26n model (`320×320` with auto-discovered `.labels.txt`, or fallback to stock COCO-80 `416×416`), with `libturbojpeg` 1/2 & 1/4 DCT prescaling and blur/darkness gating.

### 3. Hybrid Offline & Cloud Voice, Conversation & Gemini Live (`loona-intentd`, `supertonic_worker`)
- **On-Device Speech & Multilingual Wake Words:** Cortex-A53 `libtinyasr_loona.so` (Rust + zero-copy int16 C shim) with bundled `ro-romgleza-v1.tzf`, 38 on-demand SHA-256-verified TinyASR models (75 languages, max 1 in RAM), optional `tinylid` spoken-language ID, and `silero_vad.onnx`; C++17 ONNX `supertonic_worker` running 4-stage Supertonic 3 Q8 with full BMP NFKD + Hangul Jamo tokenization (31 languages, 10 voices), Lanczos 16 kHz resampling, and inline PCM streaming (zero flash writes); live TH1520 multilingual ARPABET wake phrases over UART (`set_wake_phrases` IPC, always preserving English *Hello/Hey Loona*).
- **Cloud & Live AI:** Pure-stdlib RFC 6455 WSS Gemini Live voice (`intent/native_live_voice.py`), Gemini 3.x Chat/Search/Vision/Image Gen, local LAN Ollama (`OllamaChatProvider`), ElevenLabs Scribe v2 (ISO 639-3) & Flash v2.5 / automatic `eleven_v3` routing, and parallel DNS-racing HTTP client (`loona_core/http_client.py`).

### 4. Full 2D/3D Graph-SLAM, Room Mapping & Navigation (`loona_core/spatial/`, `src/spatial_motion.cpp`)
- **50 Hz Calibrated C++ Motion Controller:** Closed-loop velocity control, 650 ms deadman watchdog, hardware-IMU straight heading hold, discrete turns with carpet torque boost & stall detection, foreign-motion tracking, and sub-ms safety interlocks.
- **Pure-Stdlib SLAM Modules:** 5 cm 2D log-odds grid (RLE JSON <250 KB/apartment), 8 cm 3D RGB voxels, polar-ICP ToF odometry, Huber-EMA kinematic self-calibration, correlative scan matching, visual-geometric loop closure (with dark-room fallback to 940 nm IR ToF), SE(2) Gauss-Newton pose-graph optimization, 360° global relocalizer, Voronoi room segmentation, No-Go zones, frontier auto-exploration, weighted A* + line-of-sight smoothing, multilingual spatial chat (36 locales), and flight-recorder ZIP export + offline replay (`tools/spatial_replay.py`).
- **Two Mapping Methods (Map → Maps → Mapping method):** *Walls* (default) keeps every straight wall as a landmark in an EKF, re-reads a turn once it is finished and checks the pose against the drawn floor plan while driving on a finished map; *Classic* is scan matching plus the pose graph. The choice applies to the next new map, and a saved map is always followed with the method it was drawn with. The eye icon beside a recording draws that same drive with both methods, side by side.
- **Furniture (experimental, off by default):** with *Recognise furniture* on, YOLO sightings of sofas, beds and appliances are kept with the map and weigh in only when Loona has to find her place again; they never move the walls or the pose while she tracks normally. The pieces found also answer *"go to the sofa"* and *"where is the bed?"*.

## Repository layout

```text
src/ include/      C++17 daemons (loona-hald, loona-perceptiond, loona-hald-poc,
                   yolo_worker, supertonic_worker, tinyasr_loona_shim)
loona_core/        Shared Python 3.8 stdlib core: config, DNS-racing HTTP/WSS clients,
                   multilingual registry (76 langs) + 36 NLU packs (locales/) + TH1520 wake phonemes,
                   intent engine, memory, wifi_manager (multi-Wi-Fi + AP Captive Portal),
                   fmp4_muxer (Annex-B H.264 -> MSE fMP4), choreography studio engine,
                   providers/ (Gemini, Ollama, ElevenLabs, Supertonic, Music, Radio, Stories, Weather),
                   spatial/ (2D/3D SLAM), data/ (incl. tinyasr_catalog.json)
intent/            loona_intentd.py, Gemini Live voice, TinyASR STT + TinyLID, object curiosity,
                   proactive loop, music dance, native SLAM bridge
web/               loona_webapp.py, local Root CA TLS manager, 320x240 screen renderer,
                   36-language RTL-capable PWA UI (static/i18n/*.json)
robot/             On-robot lifecycle: start_stack.sh, stop_stack.sh, supervisor.py (watchdog + OOM),
                   switch_version.sh, boot_hooks.py, wifi_boot.sh, migrate_gateway.py
config/            Default config.robot.json and stack.env (API keys are never stored here)
models/            Neural networks (fetched via scripts/fetch_assets.sh, fetch_tinyasr_models.py & fetch_yolo_model.sh)
third_party/       ONNX Runtime header/lib, musl yt-dlp runtime, TH1520 wake-phrase patchers (RO & multi-lang) & YMODEM-1K flasher
scripts/           AArch64 Docker cross-builders, asset/TinyASR fetchers & packer, YOLO fetcher/exporter, atomic A/B installer
tools/             Stock SSH bootstrapper (bootstrap_ssh.py), rootfs puller (pull_robot_rootfs.sh),
                   vendor intent extractor (extract_vendor_intents.py), Wi-Fi boot decoder, live SSH monitor,
                   Supertonic NFKD generator (gen_supertonic_nfkd.py), 36-pack validator (i18n_validate.py),
                   SLAM hardware simulator & log replayer; acts/ builds our own songs, scenes & games
tests/             C++ & Python test suites (incl. test_multilingual_engine.py) + Docker end-to-end installer rehearsal
examples/          Standalone PoCs, including `stock_api_gateway/` (replace all cloud APIs while keeping stock `1.2.82.MII_app`)
docs/              First-time setup, multilingual wake-word table (WAKE_WORDS_AND_LANGUAGES.md), verified HAL/behavior/perception specs,
                   debugging, Web Studio screenshots & architecture diagram (docs/images/), and the
                   sanitized stock Loona reverse-engineering archive (docs/re/)
```

## On-robot layout

```text
/userdata/loona_hal/
├── app/                 Python services, robot/ launchers & tools/ (atomically replaced per install)
├── bin/ lib/ models/    AArch64 C++ binaries, libtinyasr_loona.so, libonnxruntime.so, neural models
├── yt_runtime/          Self-contained ARM64 musl Python + yt-dlp
├── config/              config.robot.json, stack.env (ports/power), secrets.env (mode 0600, root-only)
├── state/               Music cache, photo gallery, stories, memory, SLAM maps, local TLS CA & certs
├── logs/                48h rotating logs (hald, perceptiond, intentd, webapp, wifi_boot, metrics)
├── previous/            Last known-good snapshot for automatic rollback
├── start_stack.sh  stop_stack.sh  wifi_boot.sh
└── DISABLE              If present, next boot starts stock 1.2.82.MII_app
```

## Web app security

- **Web protection:** Refuses DNS-rebinding `Host` headers, blocks cross-site `POST` and cross-site camera `GET` requests, supports optional `LOONA_CONTROL_TOKEN` auth cookie, and issues an RFC1918-constrained local Root CA for HTTPS.
