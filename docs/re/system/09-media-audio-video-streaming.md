# 09 — Audio, Video, Camera, Display, Streaming, and Recordings

Evidence: `/etc/asound.conf`, `/etc/init.d/appinit.sh`, `/usr/sbin/loop2jack`, `/usr/sbin/spk_vol.sh`, `/usr/sbin/mic_vol.sh`, `/app/MII/1.5.22.MII/resource/`, `/app/MII/1.5.22.MII/solution_configs/{streamer,video,display,camera,control/vivideyes}/`, `MII_python/module.py`, `/lib/hbmedia`, `/lib/sensorlib`, `/lib/modules/4.14.74`.

## 1. Audio architecture (OBSERVED)

### Boot/runtime setup

`appinit.sh`:

1. Starts `/usr/sbin/spk_softvol &` and `/usr/sbin/mic_softvol &` (vendor binaries; volume control helpers).
2. Reads `/userdata/configs/settings.ini` `volume` (shipped file value 80; `appinit.sh` falls back to 60 if missing/invalid; validated 0–100), computes `vol*255/100`, and runs:
   - `amixer cset numid=4,iface=MIXER,name='Master Playback Volume' <0..255>`
   - `amixer cset numid=5,iface=MIXER,name='Digital Capture Volume' 120`
3. Starts `jackd -d alsa -d default -i 1 -o 1 -r 16000 -p 320 -n 4 -S &` (JACK, 16 kHz, period 320 frames, 4 periods, software mode).
4. `/usr/sbin/init.sh` starts `/usr/sbin/loop2jack` after app launch.
5. `/usr/sbin/loop2jack`:

```sh
/usr/bin/alsa_out -j ploop -dploop -q 1 &
/usr/bin/alsa_in  -j cloop -dcloop -q 1 &
sleep 1
jack_connect cloop:capture_1 system:playback_1
jack_connect system:capture_1 ploop:playback_1
```

Live processes: `alsa_out -j ploop -dploop -q 1`, `alsa_in -j cloop -dcloop -q 1` (PIDs 1939/1940).

### ALSA loopback config (`/etc/asound.conf`)

Defines:
- `loophw00` (`hw Loopback`, card 0/device 0), `loophw01` (card Loopback device 0/subdevice 1)
- `cloop` (card Loopback device 1), `ploop` (card Loopback device 1/subdevice 1)
- `aduplex` asymmetric duplex combining `loophw00` playback + `loophw01` capture
- `pcm.!loop2jack` plug alias with description "Duplex Loopback"

Kernel modules: `snd-aloop.ko`, `snd-soc-th1520.ko`, `hobot-snd-96.ko`, `hobot-snd-7210.ko`, `es7210.ko`, `hobot-dma.ko`, `hobot-cpudai.ko`.

### Volume controls

- `/usr/sbin/spk_vol.sh <0..100>`: validates numeric/range, computes `vol*255/100`, runs `amixer cset numid=4 Master Playback Volume`.
- `/usr/sbin/mic_vol.sh <0..100>`: validates, computes `vol*120/100`, runs `amixer cset numid=5 Digital Capture Volume`.
- Settings persisted in `/userdata/configs/settings.ini`: `brightness = 80`, `volume = 80`.
- `spk_softvol` (ELF aarch64, 33,680 bytes, not stripped) / `mic_softvol` (ELF aarch64, 109,960 bytes, BuildID, debug_info) are started in background by `appinit.sh`; their internal behavior was not reverse engineered. Explicit volume changes are done by `/usr/sbin/spk_vol.sh` and `mic_vol.sh` via `amixer`.

### Sound assets and APIs

- `/app/MII/1.5.22.MII/resource/sound_source/`: `Sound_effective.aac`, `Sound_invalid.aac`, `start_listen.aac`.
- `/app/MII/1.5.22.MII/resource/vad_resource/vad_aihome_v0.12c_noDither.bin` (VAD model).
- `/app/MII/1.5.22.MII/resource/factory_resource/dynamic_sound/dynamic_sound.mp4` (225,191 bytes) and `dynamic_sound.txt` (99,472 bytes); no separate `/userdata/MII/audio` directory was found in the dump.
- `solution_configs/display/*.json` has mic/UAC settings (micphone disabled in config: `micphone_enable: 0`, `uac_playback_enable: 0`).
- `MII_python/module.py`: `play_audio(path, is_end)`, `play_video(path, is_end)`, `execute_play_recording(path, is_end)`, `execute_screen_animation(name, is_end)`, `execute_svg(path)` (see [10](10-graphical-python-runtime.md)).
- App side handles TTS/voice prompts/audio files; recorded voice messages stored app/cloud side (not a dedicated local recorder service).

## 2. Video / camera pipeline

- Sensor: BF2253L MIPI, raw10, 1600×1200 at 30 fps (`/app/MII/1.5.22.MII/solution_configs/camera/iot_vio_x3_bf2253l.json`, `vio_config.json`; `/etc/cam/hb_mipi_bf2253l_raw10_30fps_1200P.json`); `sensor.sh` toggles GPIO 48/51 and 24 MHz sensor clock on `/sys/class/vps/mipi_host0`.
- VIO/ISP stack: `libvio.so`, `libisp.so`, `libisp_algo.so`, `libmultimedia.so`, `libhbmedia.so`, `libiar.so`; kernel `hobot_isp`, `hobot_vio/pym/gdc/sif/sns_bridge/ipu/vpu/jpu/codec`, `videobuf2-*`.
- Image pyramid: 24 layers; layer 0 = 1600×1200, layer 4 = 800×600, layer 8 = 400×300; layer 9 configured for 320×240 display (see `solution_configs/camera/README.MD`); `video/frame.json` `pyramid_layer: 9`.
- Camera tools: `/usr/bin/hrut_camt_*` (exposure/gain/FPS/readback/temperature), `check_camera_type.sh`, `set_camera_fps.sh`, `hrut_390camtype`, `api_cmd_camquery`; some board init scripts reference `/bin/vio_service`, which is not present in the Loona dump.
- Supported sensor libraries under `/lib/sensorlib` cover many platform sensors (IMX327/390/385/290, OV5648/10635/13855, AR0143/0144/0230/0231/0233/0239/0820, OS8A10, S5KGM1SP, GC02M1B, BF2253L, virtual/dummy, etc.); Loona uses BF2253L.

## 3. Display and UI

- Physical panel: MIPI 320×240 (`video=hobot:x3sdb-mipi320p`, `/etc/iar/iar_xj3_mipi320p.json`, `/etc/iar/iar_xj3_mipi320p.json`, `iar.ko`/`iar_cdev`/`iar_mmap`/`hobot-fb`, `x3dispinit.sh`).
- `appinit.sh` sets backlight `/sys/devices/virtual/graphics/iar_cdev/iar_backlight` from settings brightness; `x3dispinit.sh` handles recovery reset reason and OTA display mode.
- `/app/MII/1.5.22.MII/solution_configs/display/visualplugin.json` (vendor display plugin config, not running as separate service in live snapshot):
  - `display_mode: 1`, description `0:QT 1:WEB 2:UVC 3:ZMQ`; `user: admin`, `password: 123456`
  - 1600×1200, image buffer, `packet_size: 102400`, `jpeg_quality: 80`, `frame_buf_depth: 3`, `use_vb: 0`, H264 `is_cbr: 1`, `bitrate: 6000`, `smart_transfer_mode: 1` (1: rndis), `rndis_port: 9999`, `zmq_ipc_link: /userdata/zmq_ipc_communication_file`, `vlc_support: 1`, `microphone`/`uac` disabled.
- `/app/MII/1.5.22.MII/solution_configs/display/webservice/` contains HTML/JS/web UI assets; `start_nginx.sh` helper; `websocketplugin_attribute.json` maps vehicle types, colors, gender, gestures (Finger Heart, Thumb Up, Victory, Mute, Palm Move, IndexFingerAntiClockwise/Clockwise, Pinch, Palmpat, Palm, Okay, ThumbRight/Left, Awesome, PinchMove, PinchAntiClockwise/Clockwise).
- `/app/MII/1.5.22.MII/solution_configs/control/vivideyes/` contains eye expression assets (`black.bmp`, `eyeball.jpg`, `happy_mask_0..9.bmp`, `mask.bmp`, `pupil.bmp`, `highlight.tif`).
- Resource UI assets: `/app/MII/1.5.22.MII/resource/ui_source/` (images, mp4 dir, etc.), font `/app/MII/1.5.22.MII/resource/font/loona_font.otf` (8,326,204 bytes), language `/app/MII/1.5.22.MII/resource/font/loona_language.json` (47,454 bytes).

## 4. Video streaming configuration

- `/app/MII/1.5.22.MII/solution_configs/streamer/streamer_config.json`:
  ```json
  {
    "layer": 0,
    "image_width": 1600,
    "image_height": 1200,
    "frame_buf_depth": 5,
    "use_vb": 1,
    "is_cbr": 1,
    "bitrate": 4000,
    "framerate": 20,
    "payload_type": "h264"
  }
  ```
  This is the local H264 streaming encoder configuration (1600×1200@20fps, 4 Mbps CBR, H264) used by vendor streamer/display plugin stack.
- `/app/MII/1.5.22.MII/solution_configs/display/visualplugin.json` separately configures H264 6000 kbps, 1600×1200, WEB mode, RNDIS port 9999, ZMQ IPC path, VLC support.
- Live robot services `MII_app` listen TCP 9676/13579/24680/49152 and UDP 9688/10001; purpose of 13579/24680/49152 not yet traced in binary (possible control/streaming/auxiliary). No separate `streamer`/`nginx`/`visualplugin` process was observed in live snapshot.
- Phone app remote control/video uses app-side cloud/WebRTC/streaming integration (see `docs/loona-api`), while robot camera pipeline/AI consumes VIO feed.

## 5. Recordings and media files

- `MII_python/module.py` supports `execute_play_recording(path, is_end)` — likely plays a recorded audio/video file through MII_app; path must be accessible on robot.
- Factory calibration/training assets under `/app/factory_resource/`:
  - `Loona_Fatigue/Loona_Fatigue.mp4` (31.96MB) + `.txt` (1.2MB)
  - `Loona_Motion_Integrity/Loona_Motion_Integrity.mp4` (4.27MB) + `.txt` (105KB)
  - `Loona_pilao/Loona_pilao.mp4` (4.09MB) + `.txt` (1.2MB)
  - `Loona_Gyro_Calib/Loona_Gyro_Calib.txt` (192KB), `Loona_Wheel/Loona_Wheel.txt` (72KB)
- Resource audio: `resource/sound_source/*.aac`; `solution_configs` contains many audio assets (26 OGG, 21 M4A) used for UI/expressions.
- Log/video capture: `/userdata/log/` (logcat messages, reset_reason, coredump), `/userdata/MII/log/algorithm/*.txt`, `/userdata/MII/log/MII_app*.log`; no continuous local video recorder service observed.
- `ffmpeg`/`ffprobe` binaries present in `/usr/bin` for conversion/playback/testing; `libhbplayer.so`/`libmultimedia.so` for media playback; `aplay`/`alsa_*`/JACK for audio.

## 6. Media/AI interaction summary

- Camera frames feed VIO pyramid layers; BPU runs face/person/gesture/object/charge/logo/KWS workflows; app uses results for autonomous reactions/games/charging.
- Audio from mic flows ALSA capture → JACK/ALSA loopback → MII_app (KWS/voice/cloud), while playback from MII_app/UI flows through JACK → ALSA to speaker; `loop2jack` creates both capture/playback loopback bridges.
- `display`/`streamer` configs reflect vendor platform capabilities (H264 IP camera/UVC/RNDIS/WEB) that exist in firmware libraries; whether enabled depends on MII_app/feature flags; currently no separate display server process observed.
- To verify actively (future): `arecord`/`jack_lsp`/`jack_connect` graph, `amixer contents`, camera VIO device nodes, `cat /proc/asound/*`, and network streaming tests against port 13579/24680/49152.
