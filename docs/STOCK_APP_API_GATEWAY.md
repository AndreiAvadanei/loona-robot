# Replacing All Cloud APIs While Keeping Stock Loona (`1.2.82.MII_app`)

This guide documents a minimal, self-contained **Proof of Concept (PoC)** in [`examples/stock_api_gateway/`](../examples/stock_api_gateway/) that replaces **every remote cloud API** called by Loona's factory application (`1.2.82.MII_app`) — while keeping factory firmware, the `1.2.82.MII_app` binary, movement, autonomy, and built-in behaviors **completely untouched**.

It is designed to run on a **Raspberry Pi, Linux box, or macOS machine** on your LAN (pure Python 3.8+ standard library, zero `pip` packages required) and works out of the box with **OpenAI / ChatGPT** or any **OpenAI-compatible local server** (such as Ollama).

> **Firmware status:** All API contracts below are live-verified on **`1.5.22.MII` (`1.2.82.MII_app`)**. On **`1.5.27.MII` (`1.2.87.MII_app`)**, strict TLS verification was enabled on `:8500` too (so the `LD_PRELOAD` shim is required for `:8500` as well; `libmii_local_ca.so` already hooks all six OpenSSL CA-store entrypoints, and `install_on_robot.sh` / `rollback_robot.sh` auto-detect the active `/app/MII/<ver>.MII/<ver>.MII_app`), **but `1.5.27.MII` has not yet been live-tested on hardware**. See [Regional Firmware Comparison & `1.5.27.MII` Analysis](FIRMWARE_REGIONS_AND_1.5.27.md) for details.
>
> **Disclaimer:** Provided **"AS IS"** for personal, educational, and interoperability use on hardware you own. See the main [README](../README.md#disclaimer) for full disclaimer and risk notes.

---

## 1. Frequently Asked Questions (Read First)

### Can I stream Loona's microphone and speaker over the stock local TCP protocol (`:9676`) without modifying the robot?
**Not while keeping autonomy intact.** The stock local mTLS TCP protocol on port `9676` (see [`docs/re/app-protocol/`](re/app-protocol/README.md)) does not expose raw microphone/speaker streaming alongside normal autonomous behavior (`ControllerFace`):
- **LAN WebRTC (`100900` / `signalingClientLocal`)** switches `MII_app` into remote-control mode (`ControllerLanConfig`), pausing autonomy while active.
- **Graphical Programming (`101200` / `:9679`)** only plays bundled audio files (no live mic stream) and switches into `ControllerGraphic`, also pausing autonomy.

Instead of trying to pull raw audio out over `:9676`, the cleanest way to put your own AI behind stock `MII_app` is to **replace the cloud APIs that `MII_app` already calls** for STT, intent routing, ChatGPT, TTS, image generation, weather, and wakeup/heartbeat. *(Note: if you do have SSH access on the robot, stock audio runs through JACK `loop2jack`, so an on-robot helper can also tap `arecord`/`aplay -D loop2jack` directly.)*

### Can I use `loona-robot`'s custom eye themes with stock `1.2.82.MII_app`?
**No.** The real-time custom face themes (7 packs × 8 palettes × 4 reactive modes) live in `loona-hald`'s `FaceThemeEngine`, which transforms live YUV420P/NV12 animation frames right before they are written to the `HB_VOT` display pipeline. Stock `1.2.82.MII_app` drives the display directly and does not support injecting custom animated eye packs.
- Choose **this PoC** if you strictly want to keep stock `1.2.82.MII_app` running and only swap out its cloud/AI APIs.
- Choose the main **`loona-robot` stack** ([First-Time Setup](FIRST_TIME_SETUP.md)) if you want custom eye themes, home SLAM mapping, offline on-robot speech, choreography studio, and zero vendor cloud libraries — while still reusing Loona's original on-device animations, sounds, vision libraries, and one-command rollback to stock.

### Why is an `LD_PRELOAD` shim needed instead of just a DNS/proxy override?
Stock `1.2.82.MII_app` uses **two different TLS validation paths**:

| Ports / Services | How `1.2.82.MII_app` verifies TLS | Can DNS/proxy override work with **0 robot changes**? |
|---|---|---|
| **`:8500`** (Unified AI Proxy: ChatGPT `/v1/chat/completions`, Azure TTS SSML, Whisper, Images) | Disables peer verification (`CURLOPT_SSL_VERIFYPEER = 0`) on `1.2.82.MII_app` (**fixed in `1.2.87.MII_app` / `1.5.27.MII`**, which enforces `CURLOPT_SSL_VERIFYPEER = 1` + `VERIFYHOST = 2`). | **Yes on `1.5.22.MII` only (partial); No on `1.5.27.MII`:** On `1.2.82.MII_app`, redirecting `<region>loona.keyirobot.cn` in your router DNS lets you terminate TLS on `:8500` with a self-signed cert and forward ChatGPT to your own API key — *provided* you raw-TCP passthrough `:443`, `:8001`, `:10088`, and `:5050` to KEYI's real servers (STT, intents, auth, and telemetry stay on KEYI's cloud). On `1.2.87.MII_app` (`1.5.27.MII`), this DNS-only shortcut no longer works and the `LD_PRELOAD` shim is required for `:8500` too. |
| **`:443`**, **`:8001`** (Login, Keys, STT, Intents, OTA, Privacy gates), **`:10088`** (Wakeauth), **`factory.loonaai.com`** | `HttpsBase::sslctx_function()` → `FM1230::ssl_ctx_load_cert()` builds a brand-new `X509_STORE` containing **only** KEYI's root & intermediate CAs from the FM1230 hardware secure element, ignoring `/etc/ssl/certs`. | **No:** Without trusting your own CA inside `MII_app`'s `X509_STORE`, `MII_app` rejects the proxy cert (`X509_V_ERR_DEPTH_ZERO_SELF_SIGNED_CERT`) and fails login/STT/intents. |

To replace **all** APIs cleanly without patching the `1.2.82.MII_app` binary, this PoC installs a tiny, thread-safe `LD_PRELOAD` shim ([`mii_local_ca.c`](../examples/stock_api_gateway/robot/mii_local_ca.c)) that appends **only your own Private Root CA** into OpenSSL's `X509_STORE` while keeping strict hostname verification (`CURLOPT_SSL_VERIFYHOST = 2`) and rejecting unrelated/rogue CAs.

---

## 2. Architecture (Raspberry Pi / LAN Server)

```text
[Loona Robot — Stock 1.2.82.MII_app (binary untouched) + LD_PRELOAD=libmii_local_ca.so]
        │
        │  /etc/hosts (or LAN DNS): KEYI / Weather / OpenAI domains -> <PI_LAN_IP>
        │  (Optional: router firewall blocks 100% of robot WAN egress!)
        ▼
[Raspberry Pi / LAN Server — examples/stock_api_gateway/gateway.py (0.0.0.0)]
   ├── :443    Cloud state, guide/pair status, KVS STS block (403), factory report, weather
   ├── :8001   Login JWT, /v2/key/gpt (code=1 -> :8500), /v2/key/microsoft (-> :8001/inference/stt),
   │           OTA freeze, privacy upload gates, /inference/stt, /inference/intent, /inference/resolveintent
   ├── :8500   Unified AI Proxy (X-target router):
   │             • /v1/chat/completions (SSE stream + JSON + Vision image_url) -> OpenAI / Ollama
   │             • Azure SSML TTS -> OpenAI /v1/audio/speech (resampled to 16 kHz PCM) or local CLI (piper)
   │             • /v1/images/generations -> OpenAI Images or mock JPEG
   │             • /v1/audio/transcriptions -> OpenAI Whisper or local Whisper
   │             • /v1/embeddings -> OpenAI Embeddings or mock
   ├── :8701   Remote cloud KVS/Agora credential block (403)
   ├── :10088  Wakeauth token issuance
   └── :5050   Plain-TCP binary BotClient (cmd=1 auth, cmd=4 heartbeat echo, cmd=2 wakeup)
```

---

## 3. Complete Replaced API Contract Table

Every JSON key, value type, and HTTP header below is verified against `1.2.82.MII_app`:

### Port `:8001` — Core API, Keys, Privacy Gates, STT & Intents
| Endpoint | Local Response Contract | Purpose / Note |
|---|---|---|
| `POST /ping` | `"pong"` | Connectivity probe |
| `POST /loona/login` | `{"code":0,"data":{"token":"<HS256 JWT>"},"msg":"成功"}` | Local 30-day JWT for `x-loona-token` |
| `POST /v2/key/gpt` | `{"code":0,"data":{"apikey":"...","gptModel":"gpt-5-mini","code":1,"proxyInfo":[{"ping":"https://<host>:8500/ping","proxy":"https://<host>:8500"}]},"msg":"获取成功"}` | **`code=1` + valid `proxyInfo` is critical:** forces `MII_app` into `:8500` proxy mode instead of direct cloud SDKs |
| `POST /v2/key/microsoft` | `asr.info.uri = "https://<host>:8001/inference/stt"` | Forces both `AzureSttClient` code paths to hit our local STT endpoint |
| `POST /key/google` | `{"code":0,"data":{"apikey":"","proxy":""},"msg":"获取成功"}` | Keeps built-in Google agent dormant |
| `POST /aiJoyinside/key` | `{"code":0,"data":{"active":false,...},"msg":"获取成功"}` | Disables JD JoyInside |
| `POST /check/loona` | Returns robot's current version with `full:false, force:false, list:[]` | Freezes OTA updates so factory updates cannot wipe SSH/hooks |
| `POST /switch/hellollona` | `{"code":0,"data":{"flag":false},"msg":"成功"}` | Disables wake-word audio upload (`WakeupVoiceUpload`) |
| `POST /snapshot/need` | `{"code":0,"data":false,"msg":"成功"}` | **Bare boolean required** (an object throws `nlohmann::json::type_error`); disables snapshot upload |
| `POST /loonaLog/whisper` | `{"code":0,"data":{"whisper":false},"msg":"成功"}` | Disables Whisper audio log upload |
| `POST /upload/check` | `{"code":0,"data":{"status":true,"index":[]},"msg":"成功"}` | `status:true` makes `FileUpload` skip uploading chat logs/snapshots |
| `POST /datapoint/loona`, `/datapoint/loonacount` | Local sink (`code:0`) | Telemetry sink |
| `POST /tools/ip2region` | Static configured city/lat/lng (`country_id != "CN"`) | Non-`CN` `country_id` avoids CN-only fallback paths |
| `POST /inference/stt` | Header `X-Audio: audio/wav` + `{"combinedPhrases":[{"text":"..."}]}` | Multipart WAV/OGG → OpenAI Whisper (with 10s SHA-256 dedup for VariableVAD) |
| `POST /inference/resolveintent`, `/ai/intent` | `{"code":0,"data":{"intent":"...","dis":0.99},"msg":"成功"}` | Built-in exit phrases (`EndGPT`) + optional local `intent.sqlite3` exact lookup (`type=0` negatives filtered) |
| `POST /ai/faq` | `{"code":0,"data":{"dis":0.0,"q":"","a":""},"msg":"成功"}` | Local stub |
| `POST /inference/intent` | OpenAI `chat.completion` with `{"Best_agent":"...","Tool_requirement":"..."}` | Fast `<1 ms` heuristic router (or optional OpenAI call `<1.8s`, under `MII_app`'s 2.0s abort) |

### Port `:8500` — Unified AI Proxy (`X-target` Router)
| `X-target` / Path | Response Format | Backend |
|---|---|---|
| `POST /ping` | `"pong"` | Local |
| `.../v1/chat/completions` (`stream: true` / `false`) | OpenAI SSE (`text/event-stream`, `data: [DONE]`) or OpenAI JSON | OpenAI ChatGPT / Ollama `/v1` / any OpenAI-compatible server / mock |
| `...tts.speech.microsoft.com/cognitiveservices/v1` (`application/ssml+xml`) | `Content-Type: audio/basic`, **raw 16 kHz 16-bit signed LE mono PCM** | OpenAI `/v1/audio/speech` (`pcm` 24 kHz resampled to 16 kHz in stdlib Python), local CLI command (`piper`), or mock |
| `.../v1/images/generations` | `{"created":...,"data":[{"b64_json":"..."}]}` | OpenAI Images or mock minimal JPEG |
| `.../v1/audio/transcriptions` | `{"text":"..."}` | OpenAI Whisper or mock |
| `.../v1/embeddings` | OpenAI embedding list | OpenAI Embeddings or deterministic mock |
| `...api.weatherapi.com/...` | WeatherAPI JSON | Open-Meteo (keyless, cached) or static offline |

### Ports `:443`, `:10088`, `:8701`, `:5050` & External Domains
| Domain / Port | Path(s) | Local Behavior |
|---|---|---|
| `<region>loona.keyirobot.cn:443` | `/api/v1/robotinfo/guideinfo`, `ispaired` (`data:null`), `routelexjs`, `updssid`, `updgptimg`, telemetry sinks | Verified local responses; `/api/v1/Videoverify/cutests` returns **HTTP 403** (blocks AWS KVS STS) |
| `<region>loona.keyirobot.cn:8701` | `/loona/v2/getremoteinfo`, etc. | **HTTP 403** (blocks remote cloud KVS/Agora); `/loona/v2/kvsended` returns `200` |
| `<region>loona.keyirobot.cn:10088` | `/api/v2/loona/wakeauth` | Mints local token registered with local `:5050` BotClient |
| `<region>loona.keyirobot.cn:5050` | Plain TCP `[u32 len][u32 cmd][body]` | Accepts `cmd=1` auth JSON, echoes `cmd=4` heartbeats, supports `cmd=2` wakeup |
| `factory.loonaai.com:443` | `/loona/report` | `{"message":"Loona self report OK","status":"success"}` |
| `api.weatherapi.com:443` | `/v1/current.json`, `/v1/forecast.json` | Open-Meteo (static config lat/lon) or offline static JSON |
| `joyinside.jd.com:443` | `/device/register`, `/auth/*` | Disabled stub (`code: 0`) |
| `loonaotacdn.keyirobot.cn:443` | `/*` | **HTTP 404** (OTA CDN frozen) |

---

## 4. Step-by-Step Setup (Raspberry Pi / LAN Host)

### Prerequisites
1. **Unlock SSH on your stock Loona** and **pull your own minimal rootfs** (needed once so `build_shim.sh` links strictly against Loona's `glibc 2.28` ABI):
   Follow **Step 1** (`tools/bootstrap_ssh.py`) and **Step 2** (`bash tools/pull_robot_rootfs.sh --minimal`) in [First-Time Setup](FIRST_TIME_SETUP.md).
2. **A LAN host** (Raspberry Pi, Linux, or macOS) with Python 3.8+ and `openssl`.
3. **Docker** (`linux/arm64`) on your workstation (or native `gcc` on a 64-bit Raspberry Pi) to build `libmii_local_ca.so`.

### Step 1 — Build & verify the AArch64 `LD_PRELOAD` shim
From the repository root:

```bash
bash examples/stock_api_gateway/robot/build_shim.sh
```

This compiles [`mii_local_ca.c`](../examples/stock_api_gateway/robot/mii_local_ca.c) with `-nostdlib` against your robot's `glibc 2.28` (`GLIBC_2.17` symbols only), verifies all 8 security assertions (FM1230 custom store accepted, rogue self-signed cert rejected, hostname mismatch rejected, `SAFE_MODE=1` bypass, 16-thread stress, and robot `curl`), and writes `examples/stock_api_gateway/robot/libmii_local_ca.so`.

### Step 2 — Configure the gateway & generate your Private Root CA
On your Raspberry Pi / LAN server:

```bash
cd examples/stock_api_gateway
cp config.example.json config.json
```

Edit `config.json`:
- Set `robot.advertised_host` to your robot's regional KEYI host (`euloona.keyirobot.cn` for EU, `apiusloona.keyirobot.cn` or `usloona.keyirobot.cn` for US, `bjloona.keyirobot.cn` for CN, etc.).
- Set `tls.extra_ips` to include your Raspberry Pi's LAN IP (e.g. `["127.0.0.1", "192.168.1.50"]`).
- Configure `providers`:
  - **OpenAI / ChatGPT (default):** export `OPENAI_API_KEY="sk-..."` in your shell; adjust `chat.model` (e.g. `gpt-4o-mini` or `gpt-5-mini`), `stt.model` (`whisper-1`), and `tts.voice` (`nova`, `alloy`, etc.).
  - **100% local / Ollama on LAN:** set `chat.base_url` to `"http://127.0.0.1:11434/v1"`, `chat.model` to e.g. `"llama3.2"`, `tts.backend` to `"command"` (e.g. `"piper --model /path/to/voice.onnx --output-raw"` with `input_sample_rate: 22050`), and `weather.backend` to `"static"`.
  - **Optional stock voice commands (`intent.sqlite3`):** point `providers.resolve_intent.intent_sqlite_path` at your own extracted `intent.sqlite3` (pulled by `tools/pull_robot_rootfs.sh`).
  - **Offline smoke test (no API keys):** set `chat.backend`, `stt.backend`, `tts.backend`, `image.backend`, `embeddings.backend` to `"mock"` and `weather.backend` to `"static"`.

Generate your Private Root CA and multi-SAN server certificate:

```bash
python3 gateway.py init-ca --config config.json --gateway-ip <PI_LAN_IP>
```

### Step 3 — Start the gateway on your Raspberry Pi / LAN host
Port `443` requires root privileges (or `CAP_NET_BIND_SERVICE` on Linux):

```bash
export OPENAI_API_KEY="sk-..."
sudo -E python3 gateway.py serve --config config.json
```

*(On Linux you can also grant Python `setcap cap_net_bind_service=+ep $(readlink -f $(which python3))` or run it under a `systemd` unit with `AmbientCapabilities=CAP_NET_BIND_SERVICE`.)*

### Step 4 — Install the reversible hook on Loona (dry-run first)
From the workstation/Pi that has `ssh loona` configured:

```bash
cd examples/stock_api_gateway

# 1. Pre-flight check ONLY (uploads CA + shim, verifies TLS /ping from robot, changes NO system files):
bash robot/install_on_robot.sh --gateway-ip <PI_LAN_IP> --robot loona --dry-run

# 2. Activate (patches /usr/sbin/init.sh with SAFE_MODE guard + /etc/hosts, restarts stock MII_app):
bash robot/install_on_robot.sh --gateway-ip <PI_LAN_IP> --robot loona --restart-app
```

Useful optional flags:
- `--dns-mode` — skip editing `/etc/hosts` if you map the domains in your LAN DNS (Pi-hole / AdGuard Home / OpenWrt dnsmasq).
- `--ntp-ip <ROUTER_IP>` — point `/etc/chrony.conf` at your local router NTP server (needed if you block WAN access on the router).
- `--block-outbound` — also enable the optional on-robot outbound blocker described in Section 5.

Watch live traffic hitting your Raspberry Pi in stdout or `state/logs/gateway_audit.jsonl`.

### Step 5 — Instant Kill-Switch & 1-Command Rollback
- **Instant software kill-switch** (turns `libmii_local_ca.so` into a no-op on next app start):
  ```bash
  ssh loona 'touch /userdata/loona_api_poc/SAFE_MODE'
  ```
- **Complete 1-command rollback to 100% stock configuration:**
  ```bash
  bash examples/stock_api_gateway/robot/rollback_robot.sh --robot loona --restart-app
  ```
  Restores `/usr/sbin/init.sh`, `/etc/hosts`, and `/etc/chrony.conf` from backups, removes any blackhole routes and `libmii_local_ca.so`, and restarts unmodified stock `MII_app`.

---

## 5. Optional: Blocking All Remaining Outbound Traffic

Replacing the HTTP/TCP APIs above stops `1.2.82.MII_app`'s own cloud endpoints, **but `/etc/hosts` alone is not a complete network boundary** when running stock `1.2.82.MII_app`:

1. **No `iptables`/`nft` on the robot:** Loona's stock kernel (`4.14.74`) ships without `iptables`, `nftables`, or netfilter modules.
2. **24 hardcoded public IPv4 addresses inside bundled vendor `.so` libraries** that bypass DNS and `/etc/hosts` entirely:
   - `libauth_kewosi-x3m.so` (AISpeech / DuiLite): `114.114.114.114`, `119.29.29.29` (DNSPod HTTPDNS), `223.5.5.5` (AliDNS)
   - `libagora-rtc-sdk.so` (Agora RTC): `106.14.12.130`, `107.155.51.193`, `112.126.96.46`, `115.236.96.54`, `118.190.148.38`, `13.124.182.235`, `13.127.149.196`, `13.209.247.137`, `15.206.47.129`, `193.118.34.186`, `199.190.44.132`, `23.98.43.152`, `35.178.208.187`, `47.107.39.93`, `50.171.126.121`, `52.194.158.59`, `52.52.84.170`, `52.58.56.244`, `54.65.86.72`, `58.220.220.196`, `61.147.236.154`
3. **Additional vendor SDK domains** (`*.dui.ai`, `*.duiopen.com`, `*.agora.io`, `*.agoraio.cn`, `stun.kinesisvideo.*.amazonaws.com`) and stock public NTP servers.

You can layer any combination of the following **optional** controls:

### Option A (Strongest — Recommended for Raspberry Pi / LAN Server): 1-Rule Router WAN Block
Because your Raspberry Pi handles 100% of the robot's API calls on the LAN, **Loona needs zero internet access**. Give Loona a DHCP static lease (e.g. `192.168.1.100`) and block all WAN forwarding from that IP on your router:

| Direction | Destination | Ports / Protocol | Policy |
|---|---|---|---|
| **ALLOW** | `<PI_LAN_IP>` | TCP `443, 8001, 8500, 8701, 10088, 5050` | Stock API Gateway PoC |
| **ALLOW** | `<ROUTER_IP>` | UDP `123` (NTP), UDP/TCP `53` (LAN DNS) | Local time sync (`--ntp-ip <ROUTER_IP>`) & local DNS |
| **ALLOW** | `<ADMIN_IP>` → `<ROBOT_IP>` | TCP `2222` (SSH), `9676` (stock mTLS) | Admin & recovery |
| **DROP** | **`0.0.0.0/0` (WAN)** | **ALL TCP & UDP** | **Hard zero-leak kill switch** (blocks all hardcoded IPs, STUN, HTTPDNS, telemetry) |
| **DROP** *(bonus)* | Untrusted LAN/Guest → `<ROBOT_IP>` | TCP `5555` | Blocks stock Wi-Fi `adbd` from other LAN devices |

**Example — OpenWrt (`uci`):**
```sh
uci add firewall rule
uci set firewall.@rule[-1].name='Block-Loona-WAN'
uci set firewall.@rule[-1].src='lan'
uci set firewall.@rule[-1].dest='wan'
uci set firewall.@rule[-1].src_ip='192.168.1.100'
uci set firewall.@rule[-1].proto='all'
uci set firewall.@rule[-1].target='DROP'
uci commit firewall && /etc/init.d/firewall reload
```

**Example — Linux router (`nftables` / `iptables`):**
```sh
# iptables (FORWARD chain):
iptables -I FORWARD 1 -s 192.168.1.100 -o <WAN_IFACE> -j DROP

# nftables (inet filter forward):
nft insert rule inet filter forward ip saddr 192.168.1.100 oifname "<WAN_IFACE>" drop
```

### Option B (Optional On-Robot): Kernel Blackhole Routes + `/etc/hosts` Sinkholes
If you cannot add a router firewall rule (or want defense-in-depth on the robot itself), use the included opt-in script [`robot/outbound_block.sh`](../examples/stock_api_gateway/robot/outbound_block.sh) (or pass `--block-outbound` to `install_on_robot.sh`):

```bash
# Enable 24 kernel blackhole routes (/sbin/ip route replace blackhole <ip>/32) + 0.0.0.0 /etc/hosts sinkholes:
bash examples/stock_api_gateway/robot/outbound_block.sh --enable --robot loona

# Inspect active routes and sinkhole block:
bash examples/stock_api_gateway/robot/outbound_block.sh --status --robot loona

# Disable cleanly anytime:
bash examples/stock_api_gateway/robot/outbound_block.sh --disable --robot loona
```

> **Persistence note:** `/etc/hosts` sinkholes persist across reboots, while Linux kernel blackhole routes live in memory and clear on reboot. For persistent full isolation across reboots, prefer **Option A (router WAN block)** — or re-run `outbound_block.sh --enable --local` from a boot script.

### Option C (Built-in): Privacy-Gate API Responses
Even without Option A or B, `gateway.py` automatically answers `MII_app`'s own privacy-gate queries to turn off uploads cleanly at the application layer:
- `/switch/hellollona` → `flag: false` (no wake-word audio uploads)
- `/snapshot/need` → `false` (no camera snapshot uploads)
- `/loonaLog/whisper` → `whisper: false` (no Whisper audio logs)
- `/upload/check` → `status: true` (skips chat/file chunk uploads)
- `/check/loona` → freezes OTA version (`full: false, force: false`)
- `:8701` & `/api/v1/Videoverify/cutests` → HTTP `403` (blocks cloud KVS/Agora video sessions)
- `/aiJoyinside/key` → `active: false`

### Verifying Zero Leaks
1. Check active sockets on Loona over SSH — every remote peer should be your LAN IP (or `127.0.0.1`), never a public WAN IP:
   ```bash
   ssh loona 'cat /proc/net/tcp'
   ```
2. Check your router firewall counters/logs for `192.168.1.100` (verify `0` allowed WAN connections).
3. Inspect `examples/stock_api_gateway/state/logs/gateway_audit.jsonl` — confirm `/loona/login`, `/v2/key/gpt`, `/v2/key/microsoft`, `/api/v2/loona/wakeauth`, `:5050` heartbeats, `/inference/stt`, and `:8500` chat/TTS all succeed locally.
