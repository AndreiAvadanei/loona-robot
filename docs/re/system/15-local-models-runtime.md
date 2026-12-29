# 19 — Local Models Runtime Use, Consumers, and Gaps

Evidence: live `/proc/1929/maps`, `ps`, `/userdata/MII/log/vision-log.txt` (13014 lines captured 14:28–14:51), `/userdata/MII/log/MII_app.log` / `MII_app.1.log`, `solution_configs`, `MII_python`, `docs/loona-api`. No binary reverse engineering.

## 1. Who runs the local models

**Single owner:** `/app/MII/1.5.22.MII/1.2.82.MII_app` (PID 1929, root). No separate AI/vision inference daemon was observed.

Loaded libraries in PID 1929 (from `/proc/1929/maps`):
- Vision/BPU/robotics: `libvision_control.so`, `libsmartplugin.so`, `libvioplugin.so`, `libstreamerplugin.so`, `libvisualplugin.so`, `libwebsocketplugin.so`, `libalgorithm_fastdds.so`, `libalgorithm_graphical.so`, `/dev/shm/libcnn`, `/lib/hbbpu/libcnn_intf.so.1.3.1`, `/lib/libbpu_predict.so`, `/lib/hbmedia/libhbmedia.so`, `/lib/hbmedia/libvio.so.2`.
- Voice: `libduilite-kewosi-x3m-1.54.1-4-20230525163308-Release.so` (DUI/Kewosi).
- Cloud/AI clients in same process: `libcurl`, `libwebsockets`, AWS SDK (`libaws-cpp-sdk-lexv2-runtime.so` etc.), `libfastrtps`.

`MII_python` (on-demand graphical runtime) is not a model owner; it calls MII_app local TCP `127.0.0.1:9679` (`percept_*`/`execute_*`) which drives perception/actions. Other daemons (`chronyd`, `mdnsd`, `sshd`, `adbd`, `wifi_daemon`, `key_monitor`) have no local AI libraries loaded.

## 2. Runtime log evidence (live `vision-log.txt`)

Captured 13,014 lines over ~23 min. Observed local model activity:

### Action classification (`personinfo/action`, `MODEL PREDICT ACTION`)

14 distinct labels observed; top counts:

| Label | Count |
|---|---:|
| `0-其它` | 7,264 |
| `14-摸下巴` | 2,209 |
| `29-关门出去` | 601 |
| `15-踩` | 152 |
| `5-弹脑瓜` | 144 |
| `2-碰拳` | 83 |
| `19-蹲下` | 72 |
| `30-开门进来` | 55 |
| `17-打招呼` | 26 |
| `31-手拿球` | 7 |
| `1-过来` | 6 |
| `12-气功波` | 5 |
| `9-向下` | 2 |
| `8-向上` | 2 |

These labels map exactly to `personinfo/action/action_post_process_method.json` (32 classes); confirms the ResNet18 + action_classification pipeline is active in normal operation. Runtime toggles observed: `{"vision_ctrl":{"type":"action","on":true}}` / `false` (66/67 times) and `{"vision_ctrl":{"type":"foot","on":true}}` / `false` (26/25 times); `alg_type: action, alg_on true/false`, `alg_type: foot, alg_on true/false`.

### Other local algorithms in `vision-log`

- `PERSONDET: 0` (558), `PERSONDET: 1` (206), `PERSONDET: 2` (11): person-detection count/status output from `personinfo` pipeline.
- Lifecycle entries: `[entry] init/start/stop` for `facerec` (6 each), `objdet` (71 each), `persondet` (74 each), `video` (2 each).
- `before filter, 14-摸下巴` / `after filter, ...`, `!exist_hand && !exist_human` (95) — action filter/gesture gating.
- `[gameball] alg restart.` (28), `objdet` lifecycle.
- No image uploads/prompts in `vision-log.txt`; inference is local.

### App-log evidence for specific model families

- `VisionReadCharge::init start/over ret:0` (12 in current log; 4 in older) — charge models active at startup/charging checks.
- `VisionReadSuperFeat::start/init/stop` (26 current; 10 older) — SuperPoint pipeline used periodically/by feature.
- `VisionReadGameBall() init start/over` (367 current; 607 older) — objdet/gameball frequently initialized.
- `*** KWS TRIGGERED! *** , <score>` (15 in older log) — local keyword/wake detection; `Wakeup!` confidence logs; `VariableVAD cfg {"fullMode":1,"pauseTime":100,"resBinPath":".../vad_aihome_v0.12c_noDither.bin"}`.
- DataTracking `model_time` entries observed only for cloud/other models (`ky-asr`, `bert`, `intent`, `gpt-5-mini`, `gpt-image-1-mini`, `vision_chat`); local BPU model timings are not reported under `model_time` in captured logs.

## 3. Feature/yield mapping (inferred from configs, libs, logs)

| Feature / library (app libs) | Local model(s) / workflow | Runtime evidence |
|---|---|---|
| Face detection / recognition / master-vs-stranger | `faceMultitask` + `faceQuality` + `faceID` + snapshot; `faceAgeGender`, `faceAge` | `init facerec`, `VisionReadGameBall`, face DB `/userdata/MII/config/LoonaFaceID_v0.0.1.db`; app `identify_facebody`/`identify_persion` |
| Face landmarks/pose/speaking | `faceLandmark106pts.hbm`, `facePose.hbm`, `IsSpeakingMethod` | configs personinfo workflow; face pose/lmk outputs |
| Person/body/head/hand detection & tracking | `multitask_body_kps_960x544`, `croppersonMultitask*`, `handLMKs`, MOT/merge/lowpass | `vision_ctrl persondet`, `PERSONDET`, `init/start/stop persondet` |
| Gesture recognition | `gestureDet*.hbm` (8/16/32 frame), `gesture_manual`, strategy/voting | `gesture` DataTracking events; `libinteraction_*`, `libdetect_hand` |
| Action recognition (32 classes) | `resnet18-action_416x416_nv12` + `action_classification` | `MODEL PREDICT ACTION` counts above; `action` on/off |
| Foot/ground contact | `personinfo/yolov5n_608x800_nv12.bin` (class foot) | `foot` on/off toggles; `libdetect_foot` |
| Charging dock/station | `yolov5n_608x800_nv12_charge_station` + `chargepoints` | `VisionReadCharge`; `libdetect_station_charge`, `libapproach_station`, `libfollow_station`, `libself_charging` |
| Game ball / bullfight / objects | `objects.bin` (6 classes), gameball filter, `fightmer.png` | `VisionReadGameBall`, `vision_bullfight`, `[gameball] alg restart`; `libdetect_vision_code_ball`, `libfollow_code_ball` |
| Icon following | `icon.bin` (4 icon classes) | `libdetect_vision_icon`, `libfollow_icon` (lib names; no explicit runtime log extracted) |
| SuperPoint relocalization | `SuperPoint.bin` layer8 | `VisionReadSuperFeat`; `libVisionMatch`, `libdetect_vision_relocalization` |
| Laser tracking | `LaserTrackMethod` (algorithmic, no neural weights) | `lasertrack` config; lib/feature name inferred |
| Logo detection | `LogoDetMethod` + `keyilogo_flip.jpg` template | `logo` config; `libdetect_vision_loona` inferred |
| Wake word / voice activity | `kws_model.bin`; `vad_aihome_v0.12c_noDither.bin`; DUI/Kewosi | `KWS TRIGGERED!`, `Wakeup!`, `VariableVAD`, ASR upload to `euloona:8001/inference/stt` |
| Person matting (segmentation) | `matting_trimapfree*.bin` variants | not in main workflow; ability flag enabled; no runtime log found |
| Face mask | `faceMask.hbm` | standalone `face_mask.json`; no runtime log found |

## 4. How models feed robot behavior

- `MII_app` internally fuses model outputs into behavior events (`vision_bullfight`, `VisionRead*`, `PERSONDET`, `action` events), mode controllers, and `DataTracking` telemetry.
- Graphical `MII_python/module.py` exposes a subset of perception results via local TCP 9679:
  - `percept_operate_check_vision(switch,type)` — enable/disable vision detector type,
  - `percept_identify_facebody(type)`, `percept_identify_persion(type)`, `percept_identify_gesture(type)` — face/human/gesture identification,
  - `percept_camera_vision_location(type,pos)`, `percept_camera_vision_angle(type,pos)`, `percept_vision_distance(type)`, `percept_obstacle()`/`percept_obstacle_distance()`/`percept_obstacle_for_distance(d)` — vision/obstacle localization,
  - action/gesture results also drive app-visible events and games/actions.
- The local model outputs feed autonomous behaviors (`libfollow_*`, `libapproach_*`, `libdetect_*`, `libinteraction_*`, `exploration_*`, `self_charging`) and `vision_ctrl` toggles from the app/robot controllers.
- All local inference is on-device BPU/CPU via `libbpu_predict`/`libcnn`; no image is sent to cloud for these models (contrast: cloud GPT/image calls in `16-ai-calls-and-owners.md`).

## 5. Gaps and things not verified

- No weight-level reverse engineering / architecture reconstruction: exact layer counts, quantization params, input tensor dtypes beyond configs/headers, and trained dataset provenance are not analyzed.
- `charge_station_pose_method.json` missing but referenced by `charge/workflow*.json`; pose vote behavior likely uses built-in defaults — unverified.
- Unreferenced/standalone assets: `charge/models/yolov5n_608x800_nv12.bin`, `charge/models/yolopoints.bin`, `facerec/models/faceMask.hbm`, `matting_trimapfree*.bin`, `personinfo/models/faceAge.hbm`, gesture configs not explicitly chained in main workflow. Their activation paths (if any) are unverified.
- `GestureMethod gesture_manual` / `ActionFilterMethod` / `IsSpeakingMethod` have no config files in the workflow; behavior is implemented in app/libs and not fully documented.
- `vision-log.txt` does not log individual model confidence for all models (only action, PERSONDET, lifecycle); local model latency/FPS not measured.
- `KWS` link between `kws_model.bin` and DUI/Kewosi engine is inferred from co-located assets/logs; no binary call graph.
- `lasertrack` and `logo` are algorithmic/template matching, not neural model files; exact algorithms not reverse engineered.
- `vision_chat` DataTracking entry (`gpt_auth status 1 type vision_chat`) is a cloud auth event, not a local model; image-bearing VLM path was not captured.
