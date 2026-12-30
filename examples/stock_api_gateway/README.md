# Stock Loona (`1.2.82.MII_app`) Full-API Gateway PoC

Minimal, zero-dependency Python 3.8+ PoC that replaces **all** cloud APIs called by stock `1.2.82.MII_app` (ChatGPT/OpenAI, STT, TTS, intents, images, weather, OTA/privacy gates, wakeauth, and `:5050` BotClient) from a Raspberry Pi or LAN server — without modifying the `1.2.82.MII_app` binary or losing stock movement/autonomy.

👉 **Read the full guide (architecture, contracts, setup, and optional outbound blocking):** [`../../docs/STOCK_APP_API_GATEWAY.md`](../../docs/STOCK_APP_API_GATEWAY.md)

## Quickstart (LAN Server / Raspberry Pi)

```bash
# 1. Build & verify AArch64 LD_PRELOAD Private-CA shim (requires your pulled robot rootfs)
bash robot/build_shim.sh

# 2. Configure providers (OpenAI / ChatGPT, Ollama, or mock) and generate Private Root CA
cp config.example.json config.json
python3 gateway.py init-ca --config config.json --gateway-ip <PI_LAN_IP>

# 3. Start the gateway on the Raspberry Pi / LAN host
export OPENAI_API_KEY="sk-..."
sudo -E python3 gateway.py serve --config config.json

# 4. Pre-flight check & install reversible hook on Loona (add --block-outbound for optional on-robot blocking)
bash robot/install_on_robot.sh --gateway-ip <PI_LAN_IP> --robot loona --dry-run
bash robot/install_on_robot.sh --gateway-ip <PI_LAN_IP> --robot loona --restart-app

# 5. Roll back to 100% stock anytime
bash robot/rollback_robot.sh --robot loona --restart-app
```

## Files

| Path | Role |
|---|---|
| `gateway.py` | CLI entrypoint (`init-ca`, `serve`) |
| `config.example.json` | Config template (OpenAI / Ollama / mock / weather / privacy gates) |
| `stock_api_gateway/` | Pure-stdlib Python 3.8+ TLS server, SNI CA manager, `:5050` BotClient, verified endpoint router, OpenAI/Open-Meteo/mock providers |
| `robot/mii_local_ca.c` | Thread-safe `LD_PRELOAD` Private-CA trust shim (bypasses FM1230 CA pinning safely) |
| `robot/test_shim_openssl.c` | OpenSSL verification harness for `mii_local_ca.c` |
| `robot/build_shim.sh` | Reproducible AArch64 Docker build & 8-check verification |
| `robot/install_on_robot.sh` | Pre-flight-checked, `SAFE_MODE`-guarded robot installer |
| `robot/outbound_block.sh` | Optional on-robot outbound blocker (24 kernel blackhole routes + `/etc/hosts` sinkholes) |
| `robot/rollback_robot.sh` | 1-command full rollback to stock |
