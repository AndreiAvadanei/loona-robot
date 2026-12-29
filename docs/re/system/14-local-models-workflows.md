# 18 — Local Model Workflows: Inputs, Outputs, Classes, and What They Do

Evidence: `/app/MII/1.5.22.MII/solution_configs/**` JSONs, `/app/MII/1.5.22.MII/resource/vad_resource`, logs `vision-log.txt`, `MII_app.log`/`MII_app.1.log`. Workflow data comes from XStream/XProto configs; runtime observations are marked. No binary weight reverse engineering.

## 1. Shared runtime/input settings

- BPU (`solution_configs/bpu/bpu_config.json`): `core_engine: dual`, `engine_type: naive`, `max_task: 64`, `max_bpu_buffer: 2048`, `enable_core_num: 2`. Methods assign `core_id: 0` or `2` in configs (e.g., body multitask `core_id: 0`; crop/gesture/hand/face models `core_id: 2`).
- Camera input: BF2253L 1600×1200 raw10 30 fps; VIO pyramid layers (see `camera/README.MD`): layer 0 = 1600×1200, layer 4 = 800×600, layer 8 = 400×300; other layers via ROI/downsample formula. Configs consume:
  - layer 4: YOLOv5 object/icon/charge detectors (`608×800`/`yolov5n_608x800_nv12`),
  - layer 5: `multitask_body_kps_960x544` (input 960×544),
  - layer 6: `faceMultitask` (input 640×360),
  - layer 7: `resnet18-action_416x416_nv12` (input 416×416),
  - layer 8: `SuperPoint.bin`,
  - layer 9: display/animation (320×240).
- Coordinate base/filter image width/height in configs: `1600×1200`.
- Framework terms: `FasterRCNNMethod`, `MultitaskPredictMethod`, `Yolov5PredictMethod`, `CNNMethod`, `CnnPredictMethod`, `FilterMethod`, `MOTMethod`, `MergeMethod`, `LowPassFilterMethod`, `GestureMethod`, `ActionPredictMethod`, `ActionPostProcessMethod`, `VoteMethod`, `GradingMethod`, `SnapShotMethod`.

## 2. `facerec/` — face detection, recognition, age/gender, quality

### 2.1 `face_recog.json` (identity/recognition workflow)

Inputs: `image`. Outputs: `image`, `snap_list`, `face_feature`, `rgb_face_disappeared_track_id_list`.

| # | Method | Inputs → Outputs | Config / model |
|---:|---|---|---|
| 0 | `FasterRCNNMethod` (`multi_task`) | image → `rgb_face_box`, `rgb_lmk`, `rgb_pose` | `face_pose_lmk.json`; `faceMultitask.hbm`, input 640×360 layer6, 5 landmarks + 3D pose, `face_pv_thr: 0.98` |
| 1 | `MOTMethod` (`face_mot`) | `rgb_face_box` → `face_bbox_list`, disappeared track IDs | `iou_method_param.json` (IOU tracker, max 512, vanish 4, gap 40) |
| 2 | `CNNMethod` (`face_quality`) | `face_bbox_list`, image → 14 attrs (`blur`, `brightness`, `eye_abnormalities`, `mouth_abnormal`, eye/brow/forehead/cheek/nose/mouth/jaw occlusion) | `face_quality.json`; `faceQuality.hbm` (v x2.0.5, threshold 0.5, expand 1.2, `norm_by_lside_length`) |
| 3 | `FilterMethod` (`filter`) | tracks + pose/lmk/quality attrs → filtered boxes/attrs | `filter_config.json`: face_size_thr 100, face/head/body/hand pv 0.9, quality_thr 0.9, lmk_thr 0.6, frontal pitch/yaw/roll 30/40/20, occlusion thresholds ~0.8, brightness 0–4 |
| 4 | `GradingMethod` (`grading`) | filtered boxes/pose/lmk/blur → `select_score_list` | `grading.json`: size/pose/lmk/quality weights 0.2/0.3/0.3/0.2, size 20–1000 |
| 5 | `SnapShotMethod` (`snapshot`) | image + boxes + score + disappeared tracks → `snap_list` | `snapshot.json`: best-of-track (`first_num_best`), 128×128 output, 1 snap/track, max 256 tracks, smoothing 10 frames, resize 1.6 |
| 6 | `CNNMethod` (`feature`) | `snap_list` → `face_feature` | `feature.json`; `faceID.hbm` (model_version `X2_1.6`, `in_msg_type: lmk`, output_size 1, `post_fn: face_feature`) |

Purpose: detect/track faces, reject poor/occluded/poor-quality faces, pick the best crop per track, compute a face embedding for identity matching against `LoonaFaceID_v0.0.1.db` / master-vs-stranger recognition.

### 2.2 `face_snapshot.json` (face snapshot + age/gender workflow)

Inputs `image`; outputs `image`, `face_bbox_list`, `snap_list`, `age`, `gender`.

| # | Method | Outputs | Config / model |
|---:|---|---|---|
| 0-1 | `MultitaskPredictMethod` + `MultitaskPostProcessMethod` | `rgb_face_box`, `rgb_lmk`, `rgb_pose` | `predict_face_pose_lmk.json` / `postprocess_face_pose_lmk.json`; `faceMultitask.hbm` |
| 2 | `MOTMethod` | `face_bbox_list`, disappeared IDs | `iou_method_param.json` |
| 3 | `CNNMethod` (`age_gender`) | `age_list`, `gender_list` | `age_gender.json`; `faceAgeGender.hbm` (v1.0.4, output_size 2) |
| 4-5 | `VoteMethod` (`age_voting`, `gender_voting`) | `age`, `gender` | `age_voting.json` window 15; `gender_voting.json` window 7 (time-window voting over tracks) |
| 6-9 | `faceQuality` → `filter` → `grading` → `snapshot` | best face snaps | same configs as `face_recog` |

`face_solution.json` still references a legacy path `./face_solution/configs/face_snapshot.json`; actual packaged workflow is `face_snapshot.json`. `faceMask.hbm` (+ `face_mask.json`) is present for a binary mask classifier (`binary_classify`, v1.0.0, rect input) but is **not referenced** by `face_recog.json`/`face_snapshot.json`; likely optional/standalone.

## 3. `personinfo/` — person, body, hands, gestures, actions, pose

`solution.json`: task `persondet`; workflow `personinfo/workflow.json`; inputs `image`; outputs `image`, `face_final_box`, `head_final_box`, `body_final_box`, `hand_final_box`, `lowpassfilter_body_kps`, `action_cls`, `foot_detect_box`, `face_pose`, `face_lmk_106pts`, `is_speaking`.

Workflow sequence:

1. **Foot detector:** `Yolov5PredictMethod` + `Yolov5PostProcessMethod` using `personinfo/models/yolov5n_608x800_nv12.bin`, layer 4, 1 class `foot`, `score_threshold: 0.65`, NMS 0.45/topK 500.
2. **Body detection + 19 keypoints:** `FasterRCNNMethod multi_task` → `multitask_body_kps_config.json`; `multitask_body_kps_960x544.hbm` (v0.0.5, input 960×544, layer5, 19 kps, core 0).
3. **Crop head/face/hand:** `FasterRCNNMethod crop_multi_task` → `crop_multitask_config_dual_model.json`; uses `croppersonMultitask_w192h384.hbm` or horizontal `w384h192.hbm` based on body aspect (`horizon_crop_model_file_path`), v0.0.5, outputs `head_box`, `face_box`, `hand_box`, core 2.
4. **Box filter:** `box_filter_config.json` (face/body/hand size thresholds 15/42/15, pv 0.8/0.5/0.8, quality 0.5, lmk_thr 1.0, age 0–100).
5. **Trackers:** `face_mot`, `head_mot`, `body_mot` with IOU2 (`iou2_method_param.json`/`_body.json`, Kalman, min_score 0.7, iou 0.2, euclid 200, max trajectories 3), `hand_mot` with basic IOU.
6. **Merge head/body:** `merge_head_body.json` (`use_kps`, match 0.4, valid kps 0.2, head extend 0.05) → final face/head/body boxes.
7. **Body smoothing:** `LowPassFilterMethod` (`lowpassfilter_body_config.json`: beta 0.02, mincutoff 0.01, 120 Hz) → `lowpassfilter_body_kps`, `body_lowpassfilter_box`.
8. **Hand landmarks:** `handLMKs.hbm` (v1.0.0, 21 landmarks, rect input, expand 1.25, `norm_by_lside_ratio`).
9. **Gesture:** `GestureMethod gesture_manual` (no model config file in workflow; likely integrates hand landmarks/gesture configs).
10. **Action recognition:** `CnnPredictMethod action_cnn_predict` → `resnet18-action_416x416_nv12.bin` (layer7, 416×416) → `action_classification.bin` via `ActionPredictMethod` → `ActionPostProcessMethod` (`trigger_interval_time: 1`, per-class thresholds) → `ActionFilterMethod` combines body/hand/gesture → `action_cls`.
11. **Face landmarks/pose:** `faceLandmark106pts.hbm` (106 points, v0.0.1), `facePose.hbm` (3D pose from 13 landmarks, X2_1.6), `IsSpeakingMethod` (`is_speaking` from face landmarks).

### Action classes (`personinfo/action/action_post_process_method.json`)

32 classes (ID-label, threshold):

`0-其它 0.6`, `1-过来 0.9`, `2-碰拳 0.9`, `3-爱你 0.9`, `4-比心 0.9`, `5-弹脑瓜 0.95`, `6-棒 0.9`, `7-耶 0.9`, `8-向上 0.9`, `9-向下 0.9`, `10-向左 0.9`, `11-向右 0.9`, `12-气功波 0.9`, `13-竖中指 0.9`, `14-摸下巴 0.9`, `15-踩 0.95`, `16-安静 0.95`, `17-打招呼 0.9`, `18-鼓掌 0.9`, `19-蹲下 0.9`, `20-俯身 0.9`, `21-转圈 0.9`, `22-呆着别动 0.85`, `23-戳戳 0.9`, `24-摇滚 0.9`, `25-握右手 0.9`, `26-打枪 0.9`, `27-向后指 0.8`, `28-握左手 0.9`, `29-关门出去 0.9`, `30-开门进来 0.9`, `31-手拿球 0.9`.

Runtime evidence: `vision-log.txt` lines `MODEL PREDICT ACTION: 14-摸下巴, 0.xxxx`, `29-关门出去`, `15-踩`, `5-弹脑瓜`, `2-碰拳`, `19-蹲下`, etc.; `vision_ctrl` toggles `{"type":"action","on":true/false}` and `{"type":"foot",...}`; `PERSONDET: 0/1/2` lines; `init/start/stop objdet, persondet, facerec, video` entries.

### Gesture model variants

- `gesture_det.json`: `gestureDet.hbm`, sequence length 16, 21 hand keypoints, `threshold 0.95`, `window_size 0.5`, `stride 33.3`, `buf_len 100`, `skip_hand_predict: false`.
- `static_seq_gesture_det.json`: `gestureDet_8x21.hbm`, `seq_len: 8`, `skip_hand_predict: true`, same threshold/merge groups.
- `dynamic_seq_gesture_det.json`: `gestureDet_32x21.hbm`, `seq_len: 32`, `skip_hand_predict: true`, `window_size: 0.5`.
- `gesture_strategy_config.json`: filter enable, one-line ratio 0.215, victory finger angle 10°, 2-points-close threshold 0.5; `gesture_voting.json`: time interval 0.25 s.
- `merge_groups` list maps 21 hand kps to gesture feature groups; config has 18 threshold entries. Display gesture label mapping (from display config) includes Finger Heart, Thumb Up, Victory, Mute, Palm Move, IndexFinger CW/CCW, Pinch, Palmpat, Palm, Okay, ThumbRight/Left, Awesome, PinchMove, PinchCW/CCW; exact ID mapping is not in the config.

### Matting (`matting_trimapfree.json`)

- 4 model files: `matting_trimapfree.bin` (= `-1-3-256-256.bin`), `-1-3-256-128.bin`, `-1-3-128-256.bin`; model_vector chooses aspect variant based on `body_h_w_vertical: 1.5`, `body_h_w_lie: 0.66`; thresholds 80/240, expansion 0.05.
- Not included in `personinfo/workflow.json`, though `method_ability.json` sets `matting_predict: 1`; likely used by a separate/higher-level person effect path; exact feature not observed in logs.

## 4. `charge/` — charging station detection and alignment

Workflow input `image`; outputs `charge_box`, `final_landmark`, `final_kps_box`, `sign_box` (or `other_box` in `workflow_2.json`).

1. `Yolov5PredictMethod` + `Yolov5PostProcessMethod`: `yolov5n_608x800_nv12_charge_station.bin` (layer4, 3 classes `chargeStation`, `signA`, `signB`, score 0.45, NMS 0.45, topK 300).
2. `ChargeStationVoteMethod`: `boxheight_thresh: 100` (filters boxes with height <100), then selects charge box/sign or other box (workflow vs workflow_2).
3. `YoloPointsPredictMethod` + `YoloPointsPostProcessMethod`: `chargepoints.bin` (score 0.15, NMS 0.45, topK 500, 2 classes `p1`, `p2`, strides 8/16/32) → `landmark`, `kps_box`.
4. `ChargePoseVoteMethod` fuses landmark + charge/sign box → `final_landmark`, `final_kps_box`.
- Missing config: `charge_station_pose_method.json` referenced by both workflows but absent; pose fusion likely falls back to built-in defaults.
- Unreferenced files in charge dir: `yolov5n_608x800_nv12.bin` (generic), `yolopoints.bin`; charge uses `..._charge_station.bin` + `chargepoints.bin`.
- Runtime: `VisionReadCharge::init` logs; used by charging/docking (`libapproach_station`, `libfollow_station`, `libself_charging`, `libdetect_station_charge` names; exact call path inferred from libs/logs).

## 5. `objdet/` — object/game ball/obstacle-fight detection

Workflow input `image`; outputs `gameball_box`, `fightmer_det_type`, `fightmer_posdev`, `fightmer_distance`, `objects_filter_box`, `err`.

1. `Yolov5PredictMethod` + `Yolov5PostProcessMethod`: `objects.bin` layer4, 6 classes `cat`, `dog`, `loona`, `gameball`, `redcape`, `sign-bull`; score 0.4, NMS 0.45, topK 100.
2. `ObjectFilterMethod`: `objects_filter_config.json`: cat/dog confidence 0.6 + size filter w/h 200; loona conf 0.45.
3. `GameBallFilterMethod`: `gameball_box`.
4. `FightMerMethod`: `fightmer_method_cfg.json` uses template `fightmer.png`; outputs det type/posdev/distance.
5. `StuckMethod`: `being_stuck` → `err`.
- Runtime: `VisionReadGameBall() init/over`, `vision_bullfight`, `gameball` algorithm restart; used in ball-following/game modes (`libdetect_vision_code_ball`, `libfollow_code_ball`, etc.).

## 6. `icon/` — toy icon detection

Input `image`; outputs `objects_box`.

- `Yolov5PredictMethod` + postprocess via `icon.bin` (layer4), 4 classes `icon-bone`, `icon-bell`, `icon-footprint`, `icon-ball`; score 0.5, NMS 0.45, topK 100.
- Used for icon-following/recognition (`libdetect_vision_icon`, `libfollow_icon`; inferred from library names and output names).

## 7. `kws/` — keyword spotting / wake word

- Input `spectrogram`; output `kws_result`.
- `KWSPredictMethod` (`kws_model.bin`, channels 1) → `KWSPostProcessMethod` (empty config).
- Local runtime logs: `*** KWS TRIGGERED! *** , 474` / `6` / `7` / `158`; `Wakeup!` score logs (`wake up threshold 0.85/0.9`, `wake up threshold---> 0.85`). DUI/Kewosi library `libduilite-kewosi-x3m...so` is loaded in MII_app alongside VAD model; exact link between KWS config and DUI engine not proven without binary RE.

## 8. `superfeat/` — SuperPoint features / relocalization

- Input `image`; outputs `keypoints`, `descriptors`.
- `SuperPointPredictMethod` (`SuperPoint.bin`, layer8) → `SuperPointPostProcessMethod`.
- Runtime logs `VisionReadSuperFeat::start/init`; likely used with `libVisionMatch`/`libdetect_vision_relocalization` for visual relocalization/navigation.

## 9. `lasertrack/` and `logo/` — non-neural / template vision

- `lasertrack`: `LaserTrackMethod` (`lasertrack_detection.json`, input `image`, output `postion` [sic]); **no neural model file** in the directory; algorithmic laser-spot tracking for laser game, likely in `libvision_control`/plugin.
- `logo`: `LogoDetMethod` (`logo_detection.json`, output `logo_type`; `logo_method_cfg.json` points to template `keyilogo_flip.jpg`); **no neural model file**; template-matching logo detection (Keyi logo), likely used for logo/loona recognition (`libdetect_vision_loona`).
- `fightmer_method_cfg.json` similarly uses template `fightmer.png` for fight-mer game.

## 10. VAD and voice pipeline

- `/app/MII/1.5.22.MII/resource/vad_resource/vad_aihome_v0.12c_noDither.bin` (370,921 bytes; format magic `03 00 00 00 10 00 00 00`).
- Runtime log: `VariableVAD cfg {"fullMode":1,"pauseTime":100,"resBinPath":".../vad_aihome_v0.12c_noDither.bin"}`; events `检测到用户开始说话`, `检测到用户停止说话`, audio saved (`音频数据大小:21760`) and sent to `AzureSttClient`/Whisper/ky-asr (`https://euloona.keyirobot.cn:8001/inference/stt`).
- Paired with `KWS TRIGGERED!` wake logs and `libduilite-kewosi` voice engine.

## 11. Config completeness notes

- `personinfo/workflow.json` does not include `age.json`, `matting_trimapfree.json`, `face_mask.json`, or gestureD det configs explicitly; these may be invoked by separate features/dynamic capability flags (`method_ability.json` flags all enabled) or legacy configs.
- `charge_station_pose_method.json` is missing while referenced; likely built-in defaults.
- `method_ability.json` lists enabled capabilities: multi_task, crop_multi_task, box_filter, face/head/body/hand MOT, merge_method, lowpassfilter_method, lmk_106pts, hand_lmk, handid_merge_method, static/dynamic gesture, gesture_voting, lowpassfilter hand/face/head, age, age_voting, matting_predict/postprocess.
