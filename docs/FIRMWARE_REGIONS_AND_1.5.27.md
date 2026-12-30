# Regional Firmware Comparison (Mainland China vs. Global) & `1.5.27.MII` Analysis

**Date:** 2026-12-30  
**Scope:** Independent verification of whether KEYi Tech distributes different Loona firmware builds to Mainland China versus overseas regions (EU, US, Japan, Australia), followed by a technical diff of the newly pushed global release **`1.5.27.MII`** (`1.0.74.MII.image` / `1.2.87.MII_app` / `1.2.71.MII.material`) against the previously documented **`1.5.22.MII`** baseline (`1.0.72.MII.image` / `1.2.82.MII_app` / `1.2.70.MII.material`).

> **Disclaimer:** Provided **"AS IS"** for educational, security research, and interoperability purposes on hardware you own. No vendor binaries, firmware images, API keys, certificates, or personal device identifiers are included in this document or repository. See the main [README](../README.md#disclaimer) for full disclaimer terms.

---

## TL;DR

1. **Mainland China and the rest of the world receive 100% bit-for-bit identical firmware.** Every regional OTA endpoint (`bjloona`, `euloona`, `usloona`/`apiusloona`, `jploona`, `auloona`, and `tsloona`) returns byte-identical `/check/loona` manifests and identical SHA-256 packages across both Tencent CDN clusters (Mainland China and Overseas). There is no separate Mainland China firmware image or binary.
2. **Regional differences happen dynamically in the cloud (`:8001`), not in the firmware.** The single global `MII_app` binary ships with all regional backends compiled in. At runtime, **only `bjloona.keyirobot.cn` (Mainland China)** activates **JD JoyInside** (`active: true`); EU, US, JP, and AU all return `active: false` and route GPT, Gemini, and Azure Speech through their respective regional proxies/zones.
3. **`1.5.27.MII` (released 2026-12-29/30 with `force: true`) is a global GDPR / child-privacy / security hardening update.** Across all regions, it removes background cloud uploaders (camera snapshots, wake-word audio, chat logs), switches audio/JPEG staging to RAM, adds AES-256-GCM local encryption backed by the FM1230 secure element (including encrypted local logs), removes `CURLOPT_SSL_VERIFYPEER=0` / `ignoreSSL()` by installing KEYI's CAs into `/etc/ssl/certs`, adds camera/mic/AI privacy switches + parental daily usage limits (`MODE_USAGE_LIMIT`), adds full local user-data erasure hooks, expands UI localization from 3 to 22 languages (with RTL/BiDi support), and updates `adbd`.
4. **What did *not* change:** The low-level OTA flashing pipeline (`otaupdate`, `up_partition.sh`, non-enforced RSA signature verification, `hrut_otaserver`, `/etc/pubkey.pem`) and the secondary MCU firmwares (`mcu`, `powermcu`, `th1520`) remain unchanged from `1.5.22.MII`.

---

## 1. Regional OTA Control Plane Comparison

Querying `POST /api/v1/Appindex/getServerListV2` across EU, CN (including Mainland China app flags `issue_plat=3`, `region=cn`, `lan=zh`), US, and JP returns the same five production regions:

| Region | Server ID | API Host | Resolved IP (2026-12-30) | App/User Media COS Bucket |
|---|---:|---|---|---|
| **Mainland China** (`cn`) | 4 | `bjloona.keyirobot.cn` | `123.56.28.214` (Beijing) | `bjloona-1251538927.cos.ap-beijing.myqcloud.com` |
| **Europe** (`eu`) | 1 | `euloona.keyirobot.cn` | `18.156.21.8` (Frankfurt) | `euloona-1251538927.cos.eu-frankfurt.myqcloud.com` |
| **United States** (`us`) | 2 | `apiusloona.keyirobot.cn` / `usloona.keyirobot.cn` | `52.6.217.209` (us-east-1) | `usloona-1251538927.cos.na-ashburn.myqcloud.com` |
| **Japan** (`jp`) | 3 | `jploona.keyirobot.cn` | `52.196.169.5` (Tokyo) | `jploona-1251538927.cos.ap-tokyo.myqcloud.com` |
| **Australia** (`au`) | 7 | `auloona.keyirobot.cn` | `191.239.181.113` | `jploona-1251538927.cos.ap-tokyo.myqcloud.com` |
| **China Test** | — | `tsloona.keyirobot.cn` | `101.200.133.138` | — |

### Verified OTA Check Results (`POST :8001/check/loona`)

- **Byte-for-byte identical JSON manifests:** Querying `/check/loona` on `bjloona`, `euloona`, `apiusloona`, `usloona`, `jploona`, and `auloona` (including testing `bjloona` with a Beijing `X-Forwarded-For` header and with an EU robot's JWT) produces **100% identical JSON responses** for `1.5.22.MII → 1.5.27.MII`, including identical release notes, timestamps (`new_version_time: 1798606636`), `force: true`, and download URLs on `https://loonaotacdn.keyirobot.cn/robot/...`.
- **Identical full upgrade history:** Walking the OTA chain from `1.0.0.MII` to latest produces the exact same sequence on all six responding servers (`bjloona`, `euloona`, `usloona`, `jploona`, `auloona`, `tsloona`):
  ```text
  1.0.0.MII -> 1.0.70.MII -> 1.2.49.MII -> 1.2.80.MII -> 1.3.61.MII (full=true) -> 1.4.78.MII -> 1.5.27.MII
  ```
- **Single `.MII` firmware track:** Over 60 alternate suffixes probed on `bjloona` (e.g. `.CN`, `.MII_CN`, `.MIICN`, `.MIBAO`, `.CHN`, `.ZH`, `.M004`, `.KYL`, `.DM`) are rejected by the server's format validator (`VersionNum格式校验不通过`), matching the regex `^([0-9]{1,}\.){3}MII$` compiled into `MII_app`. Non-existent major/minor `.MII` numbers (`0.0.0.MII`, `2.0.0.MII`, `3.0.0.MII`) return empty on both `bjloona` and `euloona`.
- **Regional COS buckets do not host firmware:** All four regional COS buckets return HTTP `404` for `/robot/image/1.0.74.MII.image.zip`; they store only user/app assets (e.g., country lists, community media, generated images).

---

## 2. CDN GeoDNS Split & Byte-for-Byte Package Verification

Although all regional API servers point to the single hostname `loonaotacdn.keyirobot.cn`, Tencent CDN splits DNS resolution by client subnet (verified via EDNS Client Subnet against `119.29.29.29` and `223.5.5.5`) under the same CDN distribution ID (`qafqes8m`):

| GeoDNS Region (ECS Subnet) | Tencent CDN CNAME Target | Tested Edge PoP IP(s) |
|---|---|---|
| **Mainland China — Beijing** (`123.56.28.0/24`) | `qafqes8m.sched.dma-dk.tdnsdl1.cn` | `116.196.150.240` |
| **Mainland China — Shanghai** (`101.81.0.0/24`) | `qafqes8m.sched.dma-dk.tdnsdl1.cn` | `113.125.231.123` |
| **Mainland China — Shenzhen** (`119.29.29.0/24`) | `qafqes8m.sched.dma-dk.tdnsdl1.cn` | `43.141.52.15` |
| **Europe** (`18.156.21.0/24`) | `qafqes8m.ovslegodl.sched.ovscdns.com` | `43.168.75.43`, `43.175.168.135` |
| **United States** (`52.6.217.0/24`) | `qafqes8m.ovslegodl.sched.ovscdns.com` | `43.146.103.53` |
| **Japan** (`52.196.169.0/24`) | `qafqes8m.ovslegodl.sched.ovscdns.com` | `43.175.16.92` |
| **Australia** (`191.239.181.0/24`) | `qafqes8m.ovslegodl.sched.ovscdns.com` | `43.146.175.42` |

To rule out origin-level divergence between the Mainland China cluster and the overseas cluster, we executed:
- **48 `HEAD` checks** (all 6 packages × 8 edge PoPs across CN Beijing/Shanghai/Shenzhen, EU, US, JP, AU): identical `Content-Length`, `Last-Modified`, and `ETag` everywhere.
- **28 full downloads** (all 6 packages directly from CN Beijing, EU, and US, plus all 5 non-image packages from JP and AU) followed by strict byte-for-byte comparison (`filecmp.cmp(..., shallow=False)`): **0 differing bytes across every region and package**.

| Component (`1.5.27.MII`) | Version | Size (bytes) | Last-Modified (GMT) | MD5 / CDN ETag | SHA-256 (CN == EU == US == JP == AU) |
|---|---|---:|---|---|---|
| `image` | `1.0.74.MII.image` | 194,535,292 | 2026-11-18 08:16:25 | `d4d9ba9b21144553c57a3ce6da6bc04e` | `b47c75c95e055c61dc78a7425739ea19b3946c72a135ee7d2bc55496e3378aeb` |
| `program` | `1.2.87.MII.program` (`1.2.82→1.2.87`) | 10,033,632 | 2026-12-29 16:49:31 | `d8d198a682273d5d52b3cc8590c33b78` | `925ce3038779d73bc4ee0c515cfa510de99c24667af923013350340483fec67c` |
| `material` | `1.2.71.MII.material` (`1.2.70→1.2.71`) | 951,066 | 2026-11-18 08:16:25 | `ae528b27f13fde7cdf3b68eb75fc9177` | `accea2e5026342a884980adf6612f6b4a66e17269a80f361e50f526de89d1b94` |
| `mcu` | `1.1.98.MII.mcu` | 211,844 | 2025-08-27 02:19:05 | `a394cd77b4029931caa45b56890eb8cc` | `d9f923dc2f8713dbe499fa285d3eb9b32958e315a255bad6bd1b02d103d27e2a` |
| `powermcu` | `1.0.16.MII.powermcu` | 16,923 | 2023-11-03 01:26:47 | `92d979e0bba661bb164424709a058301` | `3e6dde034c55ca3b26787b4ddc73e3c18b1ca63ca6713e73e55b4635ee708a86` |
| `th1520` | `1.1.26.MII.th1520` | 1,273,107 | 2024-05-10 07:12:37 | `84745b91a1dc3846bf21550e45882fa0` | `47e46a240b4bdc55841c780fc15c1cfa97954ad16505d26fba8090953870f778` |

---

## 3. Where Regions Actually Differ (Runtime Cloud Configuration)

Because every Loona worldwide runs the same binary, regional AI routing and service selection are pushed dynamically from each region's `:8001` API server (observed 2026-12-30; all credentials redacted):

| `:8001` Endpoint | Mainland China (`bjloona`) | Europe (`euloona`) | US (`apiusloona`) | Japan (`jploona`) | Australia (`auloona`) |
|---|---|---|---|---|---|
| **`/aiJoyinside/key`** | **`active: true`** — live JD JoyInside V2 config (`joyinside.jd.com`) | `active: false` (empty) | `active: false` (empty) | `active: false` (empty) | `active: false` (empty) |
| **`/v2/key/gpt`** | `gpt-5-mini`, proxy `bjloona:8500` | `gpt-5-mini`, proxy `euloona:8500` | `gpt-5-mini`, proxy `apiusloona:8500` | `gpt-5-mini`, proxy `jploona:8500` | `gpt-5-mini`, proxy `auloona:8500` |
| **`/key/google`** (Gemini) | `jploona:8500` + relay `bjloona:8500/midjp` | `apiusloona:8500` + relay `euloona:8500/midus` | `apiusloona:8500` | `jploona:8500` | Disabled (`code: 7`) |
| **`/v2/key/microsoft`** (Speech) | TTS & ASR: `westeurope` | TTS: `germanywestcentral`, ASR: `westeurope` | TTS & ASR: `westus2` | TTS: `japaneast`, ASR: `westeurope` | TTS & ASR: `australiaeast` |
| **`/switch/hellollona`** | `flag: false` | `flag: false` | `flag: false` | `flag: false` | `flag: false` |
| **`/snapshot/need`** | `false` | `false` | `false` | `false` | `false` |
| **`/loonaLog/whisper`** | `flag: false` | `flag: false` | `flag: false` | `flag: false` | `flag: false` |

This explains why earlier static analysis of an EU robot's `1.2.82.MII_app` binary already showed `joyinside.jd.com` endpoints compiled in: the JD JoyInside client is shipped globally and toggled on solely when `server_host` points to `bjloona.keyirobot.cn`.

---

## 4. Technical Diff: `1.5.27.MII` vs. `1.5.22.MII`

Release `1.5.27.MII` (`force: true`) carries the vendor changelog:
> *"This update strengthens privacy and data security. As part of our ongoing efforts to meet GDPR requirements, we’ve improved how we obtain user consent, protect children’s privacy, and manage personal data."*

Below is the verified static diff across all components (`1.2.87.MII_app` built `Dec 29 2026`, vs. `1.2.82.MII_app` built `Sep 21 2026`).

### 4.1 Application Binary (`1.2.87.MII_app` vs. `1.2.82.MII_app`)

- **Local encryption with AES-256-GCM + FM1230 secure element:**
  - Added `DataKey` (`KYDK` / `KYSK` wrapped keys stored via the FM1230 hardware secure element, using OpenSSL `EVP_aes_256_gcm`, `RAND_bytes`, `OPENSSL_cleanse`, `seal`, `open`, `crc32`, and atomic file writes).
  - Replaced plaintext log writing with encrypted rotating logs (`LogEncFormatter`, `LogEncRotatingFileSink`) plus `startup_cleaning_log`.
  - Added `DataTracking::load_key_locked()` for local telemetry protection and `TcpAuth::startup_check()`.
- **Strict TLS verification enabled everywhere:**
  - Removed `openai::_detail::Session::ignoreSSL()`, `gemini::Session::ignoreSSL()`, and `curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 0L)`.
  - Replaced with `enableSSLVerify()` and `CURLOPT_SSL_VERIFYPEER = 1L` + `CURLOPT_SSL_VERIFYHOST = 2L`, relying on the KEYI CAs newly added to `/etc/ssl/certs/ca-certificates.crt` in `1.0.74.MII.image`.
- **Background cloud uploaders removed & media moved to RAM:**
  - Completely removed from the binary: `FileUpload` (`/upload/check`, `/upload/slice`, `/upload/finish`), `WakeupVoiceUpload` (`/switch/hellollona`), `UploadImageManager` (`/snapshot/need` and `hook::chargeStationImageDumpHook`), `ChatMachine::upload_chat_record()`, `ChatMachine::upload_chat_summary()`, and `tar -zcf /tmp/...` archival shell calls.
  - Replaced disk-staged JPEG/audio helpers with in-memory encoders: `PictureTools::encodeYUV420PToJPEG(..., std::vector<unsigned char>&)`, `CodecUtils::encode_to_memory(...)`, `Whisper::ask_whisper(std::vector<unsigned char> const&, UtrSrc)`, and `openai::_detail::CategoryAudio::transcribe(..., std::vector<unsigned char> const&)` — removing `/tmp/audio.ogg` and `/tmp/images/` staging.
- **Granular privacy switches & hardware enforcement:**
  - Added `PrivacySwitchCfg` (`privacy_switch_cfg`), configured from the phone app via `SET_PRIVACY_SWITCH` under `TcpSystemSettings` (`100600`), covering: `camera`, `microphone`, `voice_interaction`, `face_recognition`, `ai_chat`, `ai_draw`, `auto_gpt`, `image_text`, `image_text_chat`, `listen_actively`.
  - Enforced directly in camera pipelines (`VisionMgr`, `VisionRead`, `VisionReadVideo`, `VisionChasingGameball::apply_camera_switch(bool)`, `need_camera_permission()` including `VisionReadCharge` and `VisionReadSuperFeat`) and audio capture (`jackAudioCapture::set_mic_enabled(bool)`, `ControllerBase::reject_voice_command()`, `is_blocked_by_privacy()`).
  - Added on-screen LVGL indicators: `StatusDotWidget` (`show_steady`, `show_blink`, `clear`), `PrivacyStatusWidget`, `PrivacyTipWidget`, and three UI icons (`icon_camera_off.png`, `icon_mic_off.png`, `icon_usage_limit.png`).
- **Parental policy & daily usage limits:**
  - Added `ParentalPolicyCfg` (`parental_policy`, synced from `guideinfo` via `WifiConnectMonitor::refresh_guide_info()`): `enabled`, `face`, `voice`, `ai`, `child`, `daily_usage_limit_minutes` (`omitted` / `unlimited` / `limited`).
  - Added `DailyUsageLimitMgr` (`daily_usage_time`, daily rollover after NTP sync) and a new controller mode **`ControllerUsageLimit` (`CONTROLLER_MODE = 23000`, `MODE_USAGE_LIMIT`)** with `UsageLimitWidget`.
- **Full local user-data erasure ("Right to Erasure"):**
  - Added `UserDataGuard` (`s_generation`, `s_mutex`) and `.reset()` / `.clear*()` hooks across nearly every persistent module: `VisionReadFace::clear_all_faces`, `NaviPathCfg::clear_all_paths`, `LearnHistoryHistory::clear_all_cfg`, `DataTracking::clear`, `WifiConnectMonitor::clear_distribute_conf`, `FileUtils::clear_directory`, cleanup of `/userdata/frame.jpg`, `/userdata/frame.yuv`, `/userdata/record`, plus `.reset()` on `ChatMachine`, `ChatGpt`, `ServerTokensManager`, `LoonaBindCfg`, `BehaviorSettings`, `ListenActivelyCfg`, `VoiceAutoGptCfg`, `VoiceImageTextCfg`, `VoiceTriggerCount`, `PrivacySwitchCfg`, `ParentalPolicyCfg`, `DailyUsageLimitMgr`, `TTSVoicesCfg`, `LowBatteryCfg`, `Growth`, `Medal`, `UserTasks`, `NpsBase`, `LangManager`, and `utils::DateTime`.
  - Also added `ControllerStorytelling::save_story_memory()` and `BotClient::send_wakeup_rsp()`. No top-level `TCP_COMMAND` IDs were added or removed.
- **22-language UI, fallback font & RTL/BiDi support:**
  - Expanded `resource/font/loona_language.json` from 3 languages (`en`, `ja`, `zh`) to 22 (`ar`, `de`, `el`, `en`, `es`, `fr`, `ft`, `he`, `hr`, `it`, `ja`, `ko`, `nl`, `pl`, `pt`, `pt_br`, `ru`, `sl`, `sv`, `tr`, `tw`, `zh`), each with 7 privacy/usage-limit UI strings.
  - Added `resource/font/loona_font_fallback.ttf`, `LoonaFont::get_main_font` / `get_fallback_font` / `set_loona_language`, and LVGL BiDi + Arabic shaping (`_lv_bidi_process`, `_lv_txt_ap_proc`).
  - Added 6 spoken privacy/tip prompts (`get_text_mic_closed`, `get_text_camera_closed`, `get_text_tip_ai_chat/draw/vision/voice_interaction`) across all ~89 `Lang_*` voice locale classes.

### 4.2 Base OS Image (`1.0.74.MII.image` vs. `1.0.72.MII.image`)

- **Partition layout & unchanged partitions:** Same 812,371,968-byte partial GPT `disk.img`; `veeprom`, `ddr`, `bl31`, `bpu`, `logo`, `oem`, `update.sh`, and `warning.txt` are byte-identical.
- **KEYI CA certificates added to system trust store:** Added `usr/share/ca-certificates/keyi/keyi-ca-01.crt` (`CN=intermediateCA`) and `keyi-ca-02.crt` (`O=KEYI` root), linked under `/etc/ssl/certs/` and merged into `/etc/ssl/certs/ca-certificates.crt`.
- **ADB & `android-tools` updated:** Replaced `/usr/bin/adbd` (`133,944 → 184,080` bytes), placed the vendor's 717-byte ADB public key at `/adb_keys`, removed `/etc/profile.d/adbd.sh` and `/usr/bin/adb_auth.sh`, rewrote `/usr/sbin/adb_hotplug.sh` (supports both `usb_gadget/g1` and `usb_gadget/adb` with dynamic UDC discovery), and bundled `android-tools` utilities (`adb`, `fastboot`, `android-gadget-setup`, `make_ext4fs`, `mkbootimg`, `simg2img`, etc.) plus `libbsd.so.0.9.1` and `libcrypto.so.1.0.2`.
- **Rebuilt boot chain (`Nov 5 2026`):** `sbl` (0 string changes), `uboot` (same `2018.09-g77adf13`, timestamp updated), `vbmeta`, `boot` (same `Linux 4.14.74`, identical uncompressed size `11,954,184` B with 1,133 bytes differing from build metadata), `recovery`, and same-size rebuilt `libhbplayer.so`, `bcmdhd.ko`, `r8189fs.ko`.
- **Unchanged OS & OTA components:** `otaupdate` (RSA signature failure remains non-fatal), `up_partition.sh`, `hrut_otaserver`, `/etc/pubkey.pem`, `/etc/shadow`, `/etc/passwd`, `/init.rc`, `/etc/init.d/appinit.sh`, `/etc/rc5.d/S46_otaserver.sh`, `wpa_supplicant.conf`, `hostapd.conf`, and `sshd_config`.

### 4.3 Behavior Database (`material.db` `1.2.71` vs. `1.2.70`) & Secondary Firmwares

- **`mcu` (`1.1.98`), `powermcu` (`1.0.16`), `th1520` (`1.1.26`):** Identical to `1.5.22.MII`.
- **`material.db` (`1.2.70 → 1.2.71`, +4 KiB):** No schema changes; adds one functional state transition in `rsp_state` (birth/idle state `5111` + `UNRECOGNIZED` event `31005` → stare state `5131`, probability `50`), plus trailing blank rows in `rsp_communication` (+49), `rsp_osg` (+5), `rsp_rsp` (+4), `rsp_mode` (+3), and `rsp_state` (+1).

---

## 5. Practical Notes for `loona-robot` & Stock API Gateway Users

- **If you already run `loona-robot` (`1.5.22.MII` baseline):** Stock `MII_app` does not run, so this forced OTA is never triggered. Keep your `1.5.22.MII` backup if you plan to roll back to stock. Build/install scripts, runtime daemons, and tests now auto-detect `/app/MII/<ver>.MII`, `*MII_app`, and `*.MII.material` across both `1.5.22.MII` and `1.5.27.MII` (verified against the extracted `1.5.27.MII` firmware; physical hardware live-testing so far is on `1.5.22.MII`).
- **If you run the stock API gateway PoC ([`STOCK_APP_API_GATEWAY.md`](STOCK_APP_API_GATEWAY.md)):**
  - On `1.5.22.MII`, the gateway's `/check/loona` handler already freezes OTA updates so `1.5.27.MII` will not overwrite your `/etc/init.d/appinit.sh` SSH hook or `system` partition.
  - **What changes if a robot is already on `1.5.27.MII` (`1.2.87.MII_app`):**
    1. **DNS-only `:8500` override (without `LD_PRELOAD`) no longer works:** because `1.2.87.MII_app` removed `CURLOPT_SSL_VERIFYPEER=0` / `ignoreSSL()`, port `:8500` now enforces strict TLS verification.
    2. **The `LD_PRELOAD` shim (`libmii_local_ca.so`) already covers `:8500` too:** `mii_local_ca.c` already interposes all six OpenSSL CA-store entrypoints (`SSL_CTX_new`, `SSL_CTX_set_cert_store`, `X509_STORE_load_locations`, `X509_STORE_set_default_paths`, `SSL_CTX_load_verify_locations`, `SSL_CTX_set_default_verify_paths`), and `/usr/sbin/init.sh` is byte-identical in `1.0.74.MII.image`. No shim change is required for TLS trust.
    3. **Remaining caveats on `1.5.27.MII` (not yet live-tested):** `robot/install_on_robot.sh --restart-app` and `robot/rollback_robot.sh --restart-app` auto-detect the active `/app/MII/<ver>.MII/<ver>.MII_app`, and `apiusloona.keyirobot.cn` is included in the default domain lists. However, `1.5.27.MII` has not yet been live-tested on hardware, and `MII_app.log` is encrypted on `1.2.87.MII_app`, so debugging relies on gateway logs (`state/logs/gateway_audit.jsonl`) rather than plaintext robot logs.
