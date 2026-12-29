# Stock Robot OS, Hardware, BPU Models & Autonomy

Sanitized on-robot system, boot, media, and local-AI analysis of stock Loona (`1.0.72.MII.image` / `1.5.22.MII`).

| Document | Topic |
|---|---|
| [01-hardware-capabilities.md](01-hardware-capabilities.md) | Live-verified SoC, CPU, RAM, BPU, camera (BF2253L), ToF (VL53L5CX), MIPI display, audio DSP (TH1520), MCU (LPC54113), battery/charger |
| [02-system-identity-and-storage.md](02-system-identity-and-storage.md) | Kernel cmdline, Horizon manifest, eMMC mounts (`/`, `/app`, `/factory`, `/userdata`), `/init` vs `/init.rc` |
| [03-services-and-ports.md](03-services-and-ports.md) | Running daemons, listening TCP/UDP sockets, Android-style `/init.rc` service graph |
| [04-startup-scripts-and-init.md](04-startup-scripts-and-init.md) | Complete boot script trace (`/init.rc`, `appinit.sh`, `/usr/sbin/init.sh`, `load_ko.sh`, `wifi_daemon.sh`) |
| [05-configuration-files.md](05-configuration-files.md) | On-robot configuration layout (`/etc/configs`, `/userdata/MII/config`, `distribute.json`, `settings.ini`) |
| [06-custom-binaries-and-libs.md](06-custom-binaries-and-libs.md) | Inventory of stock binaries, vendor shared libraries, Python 3.8 runtime, and preinstalled OpenSSH/Dropbear |
| [07-hardware-drivers-and-peripherals.md](07-hardware-drivers-and-peripherals.md) | Kernel modules, sysfs interfaces, GPIO map, SPI/UART/I2C device nodes |
| [08-networking-wifi-and-dns.md](08-networking-wifi-and-dns.md) | Wi-Fi STA/AP state machine, `distribute.json` XOR `0x65` decoding, Bluetooth, NTP (`chronyd`), DNS |
| [09-media-audio-video-streaming.md](09-media-audio-video-streaming.md) | ALSA, JACK 16 kHz routing, Horizon VIO/VOT/VENC, camera pipeline, and embedded FFmpeg build limits |
| [10-graphical-python-runtime.md](10-graphical-python-runtime.md) | `MII_python/main.py` BlockPy execution model and local `127.0.0.1:9679` JSON bridge |
| [11-outbound-connections.md](11-outbound-connections.md) | Observed stock cloud endpoints (TCP 5050, HTTPS 443/8001/8500/10088, OTA CDN, WeatherAPI, JoyInside) |
| [12-ai-calls-and-owners.md](12-ai-calls-and-owners.md) | Process-map proof that `1.2.82.MII_app` owns all cloud & local AI calls |
| [13-local-models-inventory.md](13-local-models-inventory.md) | Complete inventory of onboard Horizon `.hbm` BPU models and voice/KWS/VAD binaries |
| [14-local-models-workflows.md](14-local-models-workflows.md) | Vision workflow graphs (`solution_configs/workflow.json`) and FastDDS SHM topics |
| [15-local-models-runtime.md](15-local-models-runtime.md) | BPU inference runtime (`libbpu_predict`, `libcnn_intf`, `libsmartplugin`, `libvision_control`) |
| [16-autonomous-architecture.md](16-autonomous-architecture.md) | End-to-end architecture of stock autonomous behavior, modes, and event loops |
| [17-voice-intent-agent-routing.md](17-voice-intent-agent-routing.md) | Stock voice wake → STT → `intent.sqlite3` / `AgentIntent` → `ChatAssist` / `StorytellingMachine` routing |
| [18-behavior-engine-evidence.md](18-behavior-engine-evidence.md) | Evidence and table-level analysis of `material.db` and `ControllerRoleBase` |
| [19-model-provenance-and-extension.md](19-model-provenance-and-extension.md) | Provenance of stock Horizon BPU models and how custom models/pipelines extend the robot |
