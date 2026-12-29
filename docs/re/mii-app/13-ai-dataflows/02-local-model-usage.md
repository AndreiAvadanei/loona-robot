# 02 — Local Model Usage (Verified Only)

**Evidence labels:** `VERIFIED-FILE` = file/config inspected locally; `VERIFIED-CODE` = decompiled/disassembled binary code; `VERIFIED-STRING` = exact binary string or symbol; `VERIFIED-LOG` = exact line in dumped `/userdata/MII/log`; `NOT VERIFIED` = not established by evidence in this pass. No inferred conclusions are presented as facts.

## 1. Inventory (VERIFIED-FILE)

Path base: `/app/MII/1.5.22.MII/` on the robot; local copy `system/rootfs/app/MII/1.5.22.MII/`.

- `solution_configs` contains **30** files ending in `.hbm` or `.bin`: **94,483,425 bytes** total.
- `resource/vad_resource/vad_aihome_v0.12c_noDither.bin`: **370,921 bytes**.
- Combined local neural/audio model assets: **31 files, 94,854,346 bytes**.
- Existing detailed inventory with SHA-256 values: `firmware/raw/local_models_inventory.tsv` and `firmware/17-local-models-inventory.md`.

| Group / directory | Exact files (VERIFIED-FILE) |
|---|---|
| `resource/vad_resource` | `vad_aihome_v0.12c_noDither.bin` |
| `kws/models` | `kws_model.bin` |
| `facerec/models` | `faceID.hbm`, `faceMultitask.hbm`, `faceAgeGender.hbm`, `faceMask.hbm`, `faceQuality.hbm` |
| `personinfo/models` | `multitask_body_kps_960x544.hbm`, `croppersonMultitask_w192h384.hbm`, `croppersonMultitask_w384h192.hbm`, `faceLandmark106pts.hbm`, `facePose.hbm`, `faceAge.hbm`, `handLMKs.hbm`, `gestureDet.hbm`, `gestureDet_8x21.hbm`, `gestureDet_32x21.hbm`, `yolov5n_608x800_nv12.bin`, `matting_trimapfree.bin`, `matting_trimapfree-1-3-128-256.bin`, `matting_trimapfree-1-3-256-128.bin`, `matting_trimapfree-1-3-256-256.bin` |
| `personinfo/action/models` | `resnet18-action_416x416_nv12.bin`, `action_classification.bin` |
| `charge/models` | `yolov5n_608x800_nv12.bin`, `yolov5n_608x800_nv12_charge_station.bin`, `chargepoints.bin`, `yolopoints.bin` |
| `objdet/models` | `objects.bin` |
| `icon/models` | `icon.bin` |
| `superfeat/models` | `SuperPoint.bin` |

No model weight files were found under `/factory/` or `factory_resource` (existing audit `firmware/17-local-models-inventory.md`).

## 2. Verified workflow/config facts (VERIFIED-FILE)

### Face (`solution_configs/facerec/`)

- `face_recog.json` workflow methods, in order: `FasterRCNNMethod` -> `MOTMethod` -> `CNNMethod` (`face_quality`) -> `FilterMethod` -> `GradingMethod` -> `SnapShotMethod` -> `CNNMethod` (`feature`).
- Model references in that workflow: `faceMultitask.hbm` (detection + landmarks/pose), `faceQuality.hbm` (quality/occlusion), `faceID.hbm` (feature embedding).
- `face_snapshot.json` references `faceMultitask.hbm`, `faceAgeGender.hbm` (age/gender), plus quality/filter/grading/snapshot methods.
- `faceMask.hbm` is referenced by `facerec/face_mask.json`; it is **not** referenced by `face_recog.json` or `face_snapshot.json` (VERIFIED-FILE).

### Person / gesture / action (`solution_configs/personinfo/`)

- `personinfo/workflow.json` references in order: `yolov5n_608x800_nv12.bin` (foot detector), `multitask_body_kps_960x544.hbm` (body + 19 keypoints), `croppersonMultitask_w192h384.hbm` / `croppersonMultitask_w384h192.hbm` (head/face/hand crop), trackers/filters, `handLMKs.hbm` (21 hand keypoints), `GestureMethod`, `resnet18-action_416x416_nv12.bin` + `action_classification.bin` (action classification), `faceLandmark106pts.hbm`, `facePose.hbm`, `IsSpeakingMethod`.
- `personinfo/action/action_post_process_method.json` defines **32 action classes** (IDs 0–31).
- Gesture configs reference `gestureDet.hbm` (sequence 16), `gestureDet_8x21.hbm` (sequence 8), `gestureDet_32x21.hbm` (sequence 32).
- `matting_trimapfree*.bin` files are referenced only by `personinfo/matting_trimapfree.json`; `personinfo/workflow.json` does not reference that file (VERIFIED-FILE). `personinfo/age.json` references `faceAge.hbm`; `personinfo/workflow.json` does not reference `age.json`.

### Charge, object, icon, superfeat, KWS

- `charge/workflow.json` / `workflow_2.json` reference `yolov5n_608x800_nv12_charge_station.bin` and `chargepoints.bin`; `charge/models/yolov5n_608x800_nv12.bin` and `yolopoints.bin` are not referenced by those workflows.
- `objdet/workflow.json` references `objects.bin` (6 classes: `cat`, `dog`, `loona`, `gameball`, `redcape`, `sign-bull`).
- `icon/workflow.json` references `icon.bin` (4 classes: `icon-bone`, `icon-bell`, `icon-footprint`, `icon-ball`).
- `superfeat/workflow.json` references `SuperPoint.bin`.
- `kws/workflow.json` defines input `spectrogram`, `KWSPredictMethod` using `kws_model.bin`, and `KWSPostProcessMethod`.
- `lasertrack/` and `logo/` configs use `LaserTrackMethod` and `LogoDetMethod`; `logo_method_cfg.json` references template `keyilogo_flip.jpg`. No neural model file is present in those directories (VERIFIED-FILE).

### BPU / camera config

- `bpu/bpu_config.json`: `core_engine: dual`, `engine_type: naive`, `max_task: 64`, `max_bpu_buffer: 2048`, `enable_core_num: 2`.
- `camera/iot_vio_x3_bf2253l.json` configures BF2253L raw10 1600x1200 30 fps input; VIO pyramid layer assignments are referenced by workflow configs (for example layer 4 for YOLOv5 detectors, layer 5 for body multitask, layer 6 for faceMultitask, layer 7 for action ResNet18, layer 8 for SuperPoint).

## 3. Runtime evidence (VERIFIED-LOG)

Log base: `system/rootfs/userdata/MII/log/` (dump) / `/userdata/MII/log/` (robot).

- `vision-log.txt:25`: `[entry] init facerec`; `vision-log.txt:94`: `[entry] init persondet`; `vision-log.txt:113`: `MODEL PREDICT ACTION: 18-鼓掌, 0.77058256`.
- `vision-log.txt` contains **32,509** `MODEL PREDICT ACTION` lines and **6,212** `PERSONDET` lines in the local dump; observed action labels match `personinfo/action/action_post_process_method.json` (for example `14-摸下巴`, `29-关门出去`, `15-踩`, `2-碰拳`).
- `MII_app.log:17`: `VisionReadGameBall() init over`; `MII_app.log:355`: `VisionReadCharge::init start.`; `MII_app.log:356`: `VisionReadSuperFeat::start start.`; `MII_app.log:380`: `VisionReadSuperFeat::stop start.`.
- `MII_app.log:1009`: `/app/MII/1.5.22.MII/resource/vad_resource/vad_aihome_v0.12c_noDither.bin` loaded; log line 12399: `VariableVAD stop in!`.
- `MII_app.1.log:11396`: `*** KWS TRIGGERED! *** , 474`; additional KWS trigger lines appear at 11532, 11663, 15732, 16135, 16612, 17398, 18485, 19649, 21405, 24503, 47903.
- `MII_app.log:985`: `LocalEvent 启动数据库路径:/app/MII/1.5.22.MII/resource/material/intent.sqlite3, 不存在则创建`; line 986: `LocalEvent 数据表创建成功或已存在`.
- `MII_app.log:1180`: `Wakeup!`; line 1517: `wake up threshold---> 0.85`.

## 4. Process/library ownership (VERIFIED from prior live capture, see firmware/16 and firmware/19)

- The single process `/app/MII/1.5.22.MII/1.2.82.MII_app` loaded `libvision_control.so`, `libsmartplugin.so`, `libvioplugin.so`, `libstreamerplugin.so`, `libvisualplugin.so`, `libwebsocketplugin.so`, `libalgorithm_fastdds.so`, `libalgorithm_graphical.so`, `/dev/shm/libcnn`, `/lib/hbbpu/libcnn_intf.so.1.3.1`, `/lib/libbpu_predict.so`, `/lib/hbmedia/libhbmedia.so`, `/lib/hbmedia/libvio.so.2`, and `libduilite-kewosi-x3m-1.54.1-4-20230525163308-Release.so`.
- `MII_python` is a separate on-demand process that calls `MII_app` on `127.0.0.1:9679`; no model-loading evidence for `MII_python` was reported.
- No other process was reported to load these vision/BPU/voice libraries in the live process-map scan (`firmware/16-ai-calls-and-owners.md`, `firmware/19-local-models-runtime.md`).

## 5. What is NOT verified

- Weight-level architecture, layer counts, quantization parameters and dataset provenance were not reverse engineered.
- Exact runtime activation paths for `faceMask.hbm`, `matting_trimapfree*.bin`, `faceAge.hbm`, `yolopoints.bin`, and `charge/models/yolov5n_608x800_nv12.bin` were not observed in local logs; their configs exist but the main observed workflows do not reference them.
- No local LLM weight file was found in the model inventory; cloud LLM/agent classes and endpoints are documented in `01-ai-usage.md` and `03-remote-destinations.md`. The claim that no local LLM exists is based on the inspected model inventory and absence of local LLM files/classes, not on exhaustively disassembling every binary function.
- Exact model-to-UI-feature mapping beyond the config outputs and log lines above was not verified.
