#!/bin/sh
# Wi-Fi and time sync at boot, with automatic Captive Portal AP fallback (Loona-Setup / loona123).
HAL_BASE="${LOONA_HOME:-/userdata/loona_hal}"
WEB_PORT=8095
[ ! -f "$HAL_BASE/config/stack.env" ] || . "$HAL_BASE/config/stack.env"
exec python3 "$HAL_BASE/app/tools/wifi_boot.py" --wait-sec 35 --ap-fallback --web-port "${WEB_PORT:-8095}"
