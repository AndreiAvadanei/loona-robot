# 11 — Security Observations and Open Questions

## 1. Security-relevant observations (static / runtime evidence)

- **Runs as root**, with full network listeners on `0.0.0.0`: TCP 9676 (TLS app protocol), TCP 13579, TCP 24680, TCP 49152 (library-owned; purpose unresolved), UDP 9688/10001; plus ADB/SSH elsewhere on robot.
- **TLS trust behavior:** `TcpServerSocket::verify_callback` (disassembly `0xdb54c0`) accepts preverified certs and **explicitly returns success for X.509 error codes 9 (`CERT_NOT_YET_VALID`) and 10 (`CERT_HAS_EXPIRED`)**; other verify errors log/fail. Cert/key materials referenced: `/mii_key.pem`, `/mii_pubkey.pem`, `/mii_cert.der`, `/intermediate_cert.der`, `/root_cert.der`, `../cert/cert.pem` (KVS credential provider). Which CA/client-cert settings are loaded in `TcpServerSocket::init_ssl`/`TcpAcceptClient::init_ssl` still needs decompilation; earlier app protocol analysis showed mTLS with BKS-derived client cert.
- **Auth timer / gating (verified):** `filter_msg_read` allows only command 1 (`TcpAuth`) while unauthenticated; all commands allowed after auth flag set; `filter_msg_send` follows the same flag; `start_auth_timer` sets a **10 s** alarm (`0x2710` ms). Whether TLS client certificate verification adds identity binding beyond this application auth still needs `TcpServerSocket::init_ssl`/`verify_callback` pseudocode review.
- **Graphical 9679 bridge:** plain TCP without TLS, **bound to 0.0.0.0:9679** while graphical mode is active (`TcpGraphicCodeServer::bind` zeroes `sin_addr`), not loopback-only; any local or LAN host able to reach port 9679 can issue graphical commands. Combined with graphical code execution, root code execution via app flow was already demonstrated. `TcpGraphicAcceptClient` has no auth callbacks in symbols.
- **Cloud/API secrets:** plaintext files in `/userdata/MII/config/openaikey`, `/userdata/MII/config/x-loona-token`, `/userdata/MII/config/googlekey`; embedded third-party WeatherAPI key in `.rodata` (`e9bf...`); tokens sent via `X-loona-token` and `Ocp-Apim-Subscription-Key` headers to Azure proxy; `CURLOPT_SSL_VERIFYPEER, 0L` for proxy request disables TLS verification on that path.
- **Debug/test endpoints & backdoors:** strings show local test endpoints `http://192.168.1.99:8080` and `https://192.168.0.152:10088/api/v1/loona/hwstat`, debug paths `/userdata/keyi-debug/*`, `/tmp/*`, factory/test mode commands (`TcpTestMode`, `TcpFactory` 999999 with FM1230 AES), and error log exfiltration (`TcpErrorLog` runs `tar -zcvf loona.tar.gz /userdata/MII/log/*`).
- **LAN control:** `TcpLanControl` (100900) supports KVS LAN/WAN modes, `APP_KVS_LAN_FUN_RACING`, `APP_KVS_LAN_CUT_WH`, `APP_KVS_WAN_CUT_WH`; remote-control path over KVS/Agora; Zyre peering for LAN messaging.
- **OTA/update:** `TcpUpgrade`/`VersionManager` plus `/mii_key.pem`, `/mii_pubkey.pem`, cert DER files; verify signature/rollback checks in decompilation. Paths `/userdata/...`, A/B slot handling via platform `hrut_ota*`.
- **Configuration/state:** `TcpSystemSettings` changes brightness/volume, voice/locale, auto-recharge/behavior; `TcpDistributeNetwork` can write `wpa_supplicant.conf`/`hostapd.conf` and switch AP/STA; `TcpChangeHost` can alter server host.

## 2. Decompilation status / unknowns

At time of writing, the deep analysis was still running; the following require finalized pseudocode and are listed so they are not treated as proven:
- Exact per-command request/response schemas and subcommand IDs for all 41 TCP handlers: `process_msg` pseudocode is now captured in `../raw/decompiled/process_msg/functions/`; remaining uncertainty is mainly semantic naming of enum/status codes and fields inside controller/event handlers not in this decompile set.
- Exact TLS verification/CA paths and auth timer duration/behavior.
- Exact local 9679 JSON schema, `init_algo_map` entries, and response/error fields.
- Exact upgrade URL/format, signature checks, rollback behavior.
- Ownership of TCP 13579/24680/49152 (likely linked third-party SDKs; not created by `NetManager::init`).
- Exact timing/lifecycle of the 9679 listener (bind is verified to 0.0.0.0; live idle snapshot had no listener, active graphical mode expected to open it).
- Cloud token refresh endpoints and request signing details (`ServerTokensManager::calculateAccessSign`).
- Any hidden/debug/factory commands in `TcpFactory`/`TcpTestMode` beyond visible strings.
