# First-Time Setup & Deployment Guide (From a Stock Loona)

This guide walks through taking a **brand-new stock Loona robot** (with no SSH and no modifications) all the way to running the complete `loona-robot` native stack permanently — **without redistributing the manufacturer's root filesystem**.

Every owner extracts their own robot's libraries and animation assets directly from their own robot so builds are verified against the exact ABI on their device.

> **Disclaimer:** This guide and its tools are provided **"AS IS"** for personal use on hardware you own. The authors are not responsible for how these tools are used, nor for any bricked devices, voided warranties, hardware damage, or data loss. Proceed at your own risk.
>
> **Safety guarantees:**
> - `/init.rc`, `/etc/init.d/adbd`, and the stock `/app/MII/1.5.22.MII/1.2.82.MII_app` binary are **never modified**.
> - Everything `loona-robot` installs lives under `/userdata/loona_hal/`.
> - Boot hooks back up the original `/etc/init.d/appinit.sh` and `/usr/sbin/init.sh` as `*.loona_hal_orig`, syntax-check every edit before writing, and start SSH + Wi-Fi **before** any app.
> - Every install performs a 60-second health check and **automatically rolls back** to the previous version if anything fails (even if SSH drops mid-install).
> - Creating `/userdata/loona_hal/DISABLE` (or running `--disable` / `--uninstall`) returns cleanly to the stock app.

---

## Prerequisites

On your workstation (macOS or Linux):

1. **Core toolchain:** `git`, `make`, a C++17 compiler, SQLite3 dev headers, Python 3.8+, `openssl`, and `ssh`.
2. **Docker with `linux/arm64` support** (Docker Desktop on macOS, or Docker + `qemu-user-static` on x86_64 Linux) for reproducible AArch64 cross-compilation against Loona's exact `glibc 2.28` / `GLIBCXX 3.4.25` ABI.
3. **For Step 1 (unlocking SSH on stock Loona) only:**
   - Loona already connected to your home Wi-Fi via the stock mobile app (and reachable on your LAN — AP client isolation must be off).
   - Your own copy of the official Loona Android APK/XAPK (`com.keyitech.loona`) to extract its client/server mTLS BKS keystores (`assets/ssl/app_socket.bks` and `server_socket.bks`).
   - Java `keytool` (any OpenJDK) and a BouncyCastle provider jar (`bcprov-*.jar`, e.g. `bcprov-jdk18on.jar` from Maven Central).
   - Your KEYI account `user_id` (needed by stock command `1` LAN authentication).
   - Host firewall allowing inbound TCP `23031` from Loona's LAN IP during the one-time bootstrap.
   - An SSH keypair (e.g. `ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519`).
4. **GitHub CLI (`gh`)** signed in (to download the pre-packed models & runtimes from `assets-v1` via `scripts/fetch_assets.sh`).

---

## Step 1: Unlock Persistent Key-Only SSH on Stock Loona

Stock Loona firmware (`1.0.72.MII.image`) already ships OpenSSH 7.8p1 (`/usr/sbin/sshd`), but does not generate host keys or start `sshd` at boot. Meanwhile, stock `1.2.82.MII_app` executes BlockPy graphical programs (command `101200`) via `/usr/bin/python3` as `root`.

[`tools/bootstrap_ssh.py`](../tools/bootstrap_ssh.py) uses this documented local protocol (see [`docs/re/app-protocol/14-graphical-programming.md`](re/app-protocol/14-graphical-programming.md)) to install **key-only** OpenSSH on port `2222` (`/etc/init.d/loona_sshd`, `/etc/ssh/sshd_config_loona_lab`, hooked into `/etc/init.d/appinit.sh` with a `.loona_lab_orig` backup). Password login is disabled and no unauthenticated shell port is ever opened.

```bash
# Optional dry run first (builds and validates the bundle locally without contacting the robot):
python3 tools/bootstrap_ssh.py --pubkey ~/.ssh/id_ed25519.pub --dry-run

# One-shot SSH bootstrap against your stock Loona on LAN:
python3 tools/bootstrap_ssh.py \
  --robot <ROBOT_LAN_IP> \
  --apk /path/to/Loona.xapk \
  --bcprov /path/to/bcprov-jdk18on.jar \
  --auth-id <YOUR_KEYI_USER_ID> \
  --pubkey ~/.ssh/id_ed25519.pub
```

> **Region note:** `--cloud-host` defaults to `euloona.keyirobot.cn`. For US/CN accounts pass your regional host (e.g. `usloona.keyirobot.cn`). If `--guide 100` is rejected, the script automatically retries with `--guide 0`.

Once it reports `SUCCESS`, add an SSH host alias in `~/.ssh/config` so all `loona-robot` scripts can talk to `loona` directly:

```sshconfig
Host loona
    HostName <ROBOT_LAN_IP>
    Port 2222
    User root
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
```

Verify SSH works (and survives a reboot if you wish — note the reboot caveat below!):

```bash
ssh loona 'id && uname -a && cat /tmp/loona_bootstrap_ssh.json'
```

> **Reboot caveat on stock Loona:** Stock `/sbin/reboot` is a vendor wrapper that only kills `MII_app` when invoked without arguments. If you ever need to reboot over SSH, run `ssh loona 'sync; /bin/busybox reboot -f'`.

---

## Step 2: Pull YOUR OWN Robot's Rootfs (No Rootfs Leak)

Because the manufacturer's shared libraries (`libhbmedia.so`, `libvision_control.so`, `libNavigation_algorithm.so`, `libvivideyes.so`, etc.) and `material.db` animations are proprietary, **this repository never distributes a rootfs**.

Instead, pull your own robot's files over SSH into `../system/rootfs` (one directory outside this git repo) using [`tools/pull_robot_rootfs.sh`](../tools/pull_robot_rootfs.sh):

```bash
# Option A (fastest, ~500 MB): enough for all AArch64 cross-builds and C++/Python tests
bash tools/pull_robot_rootfs.sh --minimal

# Option B (full backup, ~1.5 GB): also builds ../system/rootfs.complete.tar.gz
# required by tests/rehearse_install.sh (full Docker end-to-end install rehearsal)
bash tools/pull_robot_rootfs.sh --full
```

The script checks battery level first, downloads in small gzip-verified resumable chunks (safe over robot Wi-Fi), unpacks them into `../system/rootfs`, and automatically copies your robot's `intent.sqlite3` into `loona_core/data/intent.sqlite3` (gitignored). If you also want the full stock English voice-command alias catalog from your Android APK/XAPK, run:

```bash
python3 tools/extract_vendor_intents.py --rootfs ../system/rootfs --apk /path/to/Loona.xapk
```

*(Both files are optional at runtime: on the robot `loona-intentd` automatically falls back to `/app/MII/resource/material/*/intent.sqlite3`, and `loona-webapp` falls back to `tricks.json` + our custom acts.)*

If you unpack your rootfs elsewhere, point builds and tests to it via:

```bash
export LOONA_ROOTFS=/path/to/your/rootfs
export LOONA_ROOTFS_TAR=/path/to/your/rootfs.complete.tar.gz
```

> **Privacy reminder:** `../system/` contains proprietary vendor files plus your own robot's Wi-Fi credentials (`/userdata/MII/config/distribute.json`), cloud tokens, and SSH host keys. Keep it outside git and never share it.

---

## Step 3: Fetch Large Models & Runtime Assets

Neural networks and binary runtimes are kept out of git and listed with SHA-256 hashes in [`assets.sha256`](../assets.sha256):

- `models/ro-romgleza-v1.tzf` — custom-trained offline Romanian/Romglish TinyASR STT model (38 additional official TinyASR models covering 75 languages + optional `tinylid` can be downloaded on-demand from the Web App or pre-fetched with `python3 scripts/fetch_tinyasr_models.py --langs pl,de,...`)
- `models/silero_vad.onnx` — Silero voice activity detector
- `models/supertonic3_q8/` — 8-bit Supertonic 3 local neural TTS models (31 languages) + voice styles (`F1`–`F5`, `M1` in `assets-v1`; `M2`–`M5` also supported when present)
- `third_party/onnxruntime/aarch64/libonnxruntime.so` — AArch64 ONNX Runtime (glibc ≤ 2.28)
- `third_party/yt_runtime/yt_runtime_aarch64.tar.gz` — standalone musl Python + `yt-dlp` runtime (avoids V8/Node on Loona's 39-bit VA Linux 4.14 kernel)

Download and SHA-256 verify those assets from the release, then fetch our 26-class floor-level YOLO26n model (`models/loona_floor_320.onnx` + `models/loona_floor_320.labels.txt`, AGPL-3.0, hosted separately on Hugging Face at [`Andreiavadanei/loona-floor-yolo26n-v1`](https://huggingface.co/Andreiavadanei/loona-floor-yolo26n-v1) — not redistributed in this MIT repo or its release archive; pass `--coco80` if you prefer to export stock Ultralytics COCO-80 locally):

```bash
bash scripts/fetch_assets.sh
bash scripts/fetch_yolo_model.sh
```

*(If you ever need to rebuild `yt_runtime_aarch64.tar.gz` yourself from scratch on ARM64 Alpine musl, run `bash scripts/build_yt_runtime.sh`.)*

---

## Step 4: Run Host Tests & Cross-Compile for Loona (AArch64)

First verify everything builds and passes on your workstation (simulated hardware + your rootfs):

```bash
make -j4 EXTRA_CXXFLAGS=-Werror test
make test-python
```

Then compile and verify all AArch64 binaries inside Docker (`arm64v8/debian:buster`, matching Loona's exact `glibc 2.28` / `GLIBCXX <= 3.4.25` ABI):

```bash
bash scripts/build_all_aarch64.sh
```

This builds and tests under **your robot's own `/lib/ld-linux-aarch64.so.1`**:
1. `build/aarch64/loona-hald`, `loona-perceptiond`, `loona-hald-poc` (plus zero-cloud ELF `DT_NEEDED` audit, all ~1,373 `.txt` animations, 55 modes, 100k chaos transitions, and clean vendor `.so` `dlopen` check)
2. `build/aarch64/yolo_worker` (verified against `models/loona_floor_320.onnx`, or `models/yolo26n_416.onnx` if using `--coco80`)
3. `build/aarch64/supertonic_worker` (verified by synthesizing a test WAV via `models/supertonic3_q8`)
4. `build/aarch64/libtinyasr_loona.so` (Rust + C Cortex-A53 offline STT library)

### Optional: End-to-End Docker Install Rehearsal

If you ran `tools/pull_robot_rootfs.sh --full`, you can rehearse the **exact** installer, SSH upload, health check, broken-version automatic rollback, dropped-connection rollback, `--disable`, and `--uninstall` inside Docker against your own robot image before touching the physical robot:

```bash
bash tests/rehearse_install.sh
```

---

## Step 5: Configure Location, Language & Secrets

1. Edit [`config/config.robot.json`](../config/config.robot.json) before first install (or later on the robot at `/userdata/loona_hal/config/config.robot.json`):
   - Fill in `location` (`city`, `region`, `country`, `lat`, `lng`, `timezone`) so weather works.
   - Choose `language.default` (default `"ro"`; supports all **36 full UI + voice-command languages** and **76 spoken languages**, switchable anytime from the Web App and saved on the robot in `/userdata/loona_hal/state/language_settings.json` — see [`docs/WAKE_WORDS_AND_LANGUAGES.md`](WAKE_WORDS_AND_LANGUAGES.md)).
   - **Want 100% offline / zero-API-key operation?** Switch `providers.tts.backend` to `"supertonic"` and use the built-in TinyASR local STT (or set them live later from the Settings tab of the web UI). You can also point `providers.chat.backend` to a local LAN Ollama server.
2. Export whichever secrets you want stored on the robot (kept **only** on the robot in `/userdata/loona_hal/config/secrets.env` with mode `0600` — never saved in git):

```bash
export GEMINI_API_KEY="your-gemini-key"            # Gemini Chat, Search, Vision, Image Gen, Live Voice
export ELEVENLABS_API_KEY="your-elevenlabs-key"    # Optional: ElevenLabs Scribe v2 STT & Flash v2.5 TTS
export LOONA_CONTROL_TOKEN="your-web-access-code"  # Optional: password-protect the web UI on your LAN
```

---

## Step 6: Trial Run & Permanent Installation

### Optional non-destructive trial run from `/tmp`

Test the complete stack live on your robot without modifying any boot script (press `Ctrl+C` to stop and restore):

```bash
bash scripts/run_full_stack_on_robot.sh
```

### Permanent A/B Installation

```bash
# First install (uploads code, binaries, models, yt_runtime, config, and secrets):
bash scripts/install_permanent_on_robot.sh --install --set-secrets

# Check installed version, boot hooks, and running daemons:
bash scripts/install_permanent_on_robot.sh --status
```

Subsequent updates only transfer files whose SHA-256 changed (`bash scripts/install_permanent_on_robot.sh --install`). Use `--sync-config` only if you want to overwrite the robot's `config/config.robot.json` with your local copy.

### Open the Phone Web Studio & Install Local HTTPS Certificate

- **HTTP:** `http://<ROBOT_LAN_IP>:8095`
- **HTTPS (required by mobile browsers for Walkie-Talkie / microphone access):**
  1. Download the robot's locally generated Root CA from `http://<ROBOT_LAN_IP>:8095/ca.pem`.
  2. Install & trust the profile on iOS (Settings → Profile Downloaded → Certificate Trust Settings) or Android.
  3. Open `https://<ROBOT_LAN_IP>:8443` — the certificate is auto-scoped via `nameConstraints` strictly to `loona.local`, `localhost`, and RFC1918 private networks, and auto-renews if your router assigns a new LAN IP.
- **Changing Wi-Fi / Traveling (Multi-Wi-Fi & AP Captive Portal):**
  - Save multiple Wi-Fi networks directly in **Settings → Wi-Fi & Hotspot** (stored in stock-compatible `/userdata/MII/config/distribute.json`).
  - If Loona boots away from any known Wi-Fi, she automatically brings up a 2.4 GHz WPA2 setup hotspot (`SSID: Loona-Setup`, default password `loona123`, IP `192.168.14.1`), displays the credentials on her face screen, and redirects phones via Captive Portal straight to `http://192.168.14.1:8095/#wifi`.
  - Taking Loona somewhere with zero internet? Toggle **100% Offline / Vacation Mode** in Settings (or say *"Mod vacanță"* / *"Vacation mode"*).

---

## Step 7 (Optional): Patch & Flash Custom TH1520 Wake-Word Firmware

> **Note:** `loona-hald` and `loona-intentd` already push the active language's phonetic wake-phrase list (always keeping English *"Hello Loona"* and *"Hey Loona"*, plus native wake words for any of the 36 languages and any custom phrases you add in the Web App) live over `/dev/ttyS3` (`SetWorkParam 0x0134`) at startup and on every mode switch — so multilingual wake phrases work out-of-the-box even on stock `1.1.26.MII.th1520` without flashing. See [`docs/WAKE_WORDS_AND_LANGUAGES.md`](WAKE_WORDS_AND_LANGUAGES.md) for the full 36-language table.

We do **not** redistribute the manufacturer's TH1520 DSP firmware. If you also want the baked-in boot defaults to carry extended wake phrases for Romanian (`patch_th1520_ro.py`) or any of the 36 languages (`patch_th1520_multi.py`), supply your own stock `1.1.26.MII.th1520` (or `.zip`), patch it locally, and flash **only** the application region (`offset 0x40000`, leaving the bootloader untouched) over `/dev/ttyS3` via YMODEM-1K with full CRC-16/KERMIT verification using [`third_party/th1520_fw/th1520_flash.py`](../third_party/th1520_fw/th1520_flash.py):

```bash
# 1. Patch your stock 1.1.26.MII.th1520 locally (output is gitignored) and verify integrity
#    (Romanian RO4, or replace with patch_th1520_multi.py --lang pl for any other language)
python3 third_party/th1520_fw/patch_th1520_ro.py /path/to/1.1.26.MII.th1520 -o third_party/th1520_fw/1.1.26.RO4.th1520
python3 third_party/th1520_fw/th1520_flash.py --verify-only third_party/th1520_fw/1.1.26.RO4.th1520

# 2. Stop loona-hald (so /dev/ttyS3 is free), copy image + flasher to /tmp, flash, and restart
ssh loona '/userdata/loona_hal/stop_stack.sh'
cat third_party/th1520_fw/1.1.26.RO4.th1520 | ssh loona 'cat > /tmp/fw.th1520'
cat third_party/th1520_fw/th1520_flash.py | ssh loona 'cat > /tmp/th1520_flash.py'
ssh loona 'python3 /tmp/th1520_flash.py /tmp/fw.th1520 && rm -f /tmp/fw.th1520 /tmp/th1520_flash.py'
ssh loona '/userdata/loona_hal/start_stack.sh'
```

---

## Recovery & Rollback to Stock

At any moment you can switch back to the stock firmware cleanly:

```bash
# Next boot runs stock MII_app (keeps /userdata/loona_hal intact):
bash scripts/install_permanent_on_robot.sh --disable

# Re-enable loona-robot on next boot:
bash scripts/install_permanent_on_robot.sh --enable

# Restore original boot scripts and start stock MII_app immediately:
bash scripts/install_permanent_on_robot.sh --uninstall
```

For diagnostics, live event monitoring (`tools/loona_monitor.py`), Unix socket RPC examples, and troubleshooting, see [`docs/DEBUGGING.md`](DEBUGGING.md).
