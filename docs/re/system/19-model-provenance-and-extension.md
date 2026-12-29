# 23 — Local Model Provenance, Open-Source Likelihood, and Decoupling/Extension Guide

Scope: model provenance from embedded compile metadata/strings and known upstream projects; no weight-level reverse engineering. License statements are engineering observations, not legal advice — verify with vendor/upstream before redistribution.

## 1. Embedded build metadata found in model files

Horizon BPU models embed original compiler commands and version strings. Examples read from model headers/strings:

- `--march bernoulli2` (Horizon X3-series BPU), tool versions `TC3.4.0` / `3.7.10`, runtime `3.5.3`, etc.
- Source paths under `/gpfs/plat_aidi/model/<id>/IntInference/...` — Horizon Robotics **AIDI** model build tree; `AIDI<id><name>-V<ver>-Mono<date>` names (e.g. `AIDI3967hand_gesture_recog-V1.0.10-Mono20210329`, `AIDI5579multitask_960x544-V0.1.10-Mono20210923`, `AIDI4273handLMKs-V1.0.12-Mono20210429`, `AIDI4478facePose-V0.0.1-Mono20210527`, `AIDI3946faceAge-V0.0.1-Mono20210327`).
- `faceID.hbm`: source `model-wo-bn-b8bit-pred-X2_1.6.json`, input `1x112x112x3`, layer names `vargnetstage_*` → **VarGNet/VarGFaceNet** backbone lineage (Horizon Robotics open-source face-recognition family).
- `faceMultitask.hbm`: source `multitask-3-lmks_pose_120_v2_75-x2-hobot-predict`, input `1x352x640x3`, outputs `rpp`, `lmk_label_pred`, `lmk_pos_offset_pred`, `lmk_reg_pred`, `face_pose_pred`, `fpn_p5` → FPN/two-stage multi-task detector, Horizon AIDI build.
- `faceAgeGender.hbm`: `model-absorb-bn-ft-hobot-predict`, input `1x128x128x3`, outputs `pred_age_output`, `pred_gender_output`.
- `faceQuality.hbm`: `quality_x2.0.5`, input `1x128x128x3`, outputs `pred_regress_conv`, `pred_class_conv`.
- `faceMask.hbm`: `model_x2_infer`, input `1x128x128x3`, group/separable conv stages.
- `faceLandmark106pts.hbm`: `model_x2_infer`, input `1x128x128x3`, outputs `vector_x_pred_conv`, `vector_y_pred_conv`.
- `facePose.hbm`: `pnp_net_infer`, input `1x1x1x29`, outputs quantized conv/PnP pose.
- `handLMKs.hbm`: `AIDI4273handLMKs-V1.0.12`, input `1x128x128x3`, output conv (21 keypoints).
- `gestureDet*.hbm`: `AIDI3967/4978/4980 hand_gesture_recog`, inputs `1x16x21x3`, `1x8x21x3`, `1x32x21x3`, separable CNN stages + `out_fc`; temporal gesture classifier on 21 hand keypoints.
- `multitask_body_kps_960x544.hbm`: `AIDI5579multitask_960x544-V0.1.10`, input `1x544x960x3`, layer names `fasterrcnn0_backbone_fpn...`, `twostagebranch0`, `rcnn_box/score`, `xkpsoutput` → Faster R-CNN + FPN two-stage body detector + 19 keypoints.
- `croppersonMultitask_w192h384/w384h192.hbm`: `AIDI5106/5108 crop_detection-V0.0.16/17`, inputs `1x384x192x3` / `1x192x384x3`, `rcnn0/1/2` heads → two-stage crop detector (head/face/hand).
- `resnet18-action_416x416_nv12.bin`: layer names `backbone/layer4/layer4.1`, `avg_pool/GlobalAveragePool`, `resnet18` → **ResNet18**; `action_classification.bin`: `fc_cls/Gemm`, `replaced_cls_score` → custom classification head.
- `matting_trimapfree*.bin`: `torch-jit-export_subgraph_0` / `3547_quantized` / `Sigmoid_1238`, compiled `-f hbir ... --march bernoulli2 --O3`; input 1x3x256x256 / 1x3x256x128 / 1x3x128x256 → TorchScript-exported trimap-free matting model.
- `kws_model.bin`: ONNX names `input.1`, `Head/Head.1/Gemm`, `Gemm_reshape`, `kws_model`; contains `#X2Ahbm` header; input spectrogram, 1 channel.
- `SuperPoint.bin`: layer names `convPb`, `convDb`, `SuperPoint` → **SuperPoint** encoder/descriptor export.
- `vad_aihome_v0.12c_noDither.bin`: header `FSMN_NNET VER=1.I8 [BEGIN]` → **FSMN** neural VAD architecture.
- YOLOv5 models (`objects.bin`, `icon.bin`, `charge` models, `foot`): `torch_jit_subgraph`, `model.24/m.0/Conv_output_0_quantized`, `yolov5n_608x800_nv12`; `icon.bin` metadata string says `yolov5s_608x800_nv12_icon` (possible YOLOv5s source name; verify).

## 2. Provenance assessment

| Model family | Likely origin / upstream | Custom-trained? | Evidence / licence notes |
|---|---|---|---|
| `objects.bin`, `icon.bin`, charge `yolov5n_*`, personinfo foot `yolov5n` | **Ultralytics YOLOv5** (open source, AGPL-3.0; Enterprise license available) or YOLOv5s for icon metadata | **Yes** — class sets are Loona-specific (`cat/dog/loona/gameball/redcape/sign-bull`; `icon-bone/bell/footprint/ball`; `chargeStation/signA/signB`; `foot`); likely fine-tuned from YOLOv5n/s pretrained weights | Open-source architecture/lineage; AGPL/commercial licence applies to YOLOv5 code/weights; `.hbm` BPU conversion vendor-built. |
| `resnet18-action_416x416` + `action_classification` | **Torchvision ResNet18** (BSD-3) backbone + custom head | **Yes** — 32 Loona action classes (摸下巴, 关门出去, 蹲下, 手拿球...); action head separate model | Open-source lineage high confidence (layer names resnet18); training data/weights custom. |
| `SuperPoint.bin` | **Magic Leap SuperPoint** (`convPb`/`convDb`) | Likely converted/possibly fine-tuned for Loona scene; not proven | Magic Leap SuperPoint repo is **noncommercial research-only custom licence** (not Apache); vendor may hold separate licence. Do not redistribute without checking. |
| `matting_trimapfree*.bin` | Most likely **MODNet**-style trimap-free portrait matting (Apache 2.0 after AAAI 2022) or derivative; TorchScript export | Possibly fine-tuned/quantized; exact upstream weights not proven | Config name + TorchScript + 3 aspect-ratio inputs strongly match trimap-free portrait matting; no MODNet identifier string in file. |
| `faceID.hbm` | **VarGNet/VarGFaceNet** Horizon Robotics lineage (`vargnetstage_*`, source `...model-wo-bn-b8bit-pred-X2_1.6`) | Likely trained/fine-tuned on Loona/Keyi face data; exact weights not public | VarGFaceNet repo: MIT/Apache-2.0 statements; architecture family open-source; `.hbm` weights vendor/unknown. |
| `faceMultitask.hbm`, `faceQuality.hbm`, `faceMask.hbm`, `faceLandmark106pts.hbm`, `facePose.hbm`, `handLMKs.hbm`, `gestureDet*.hbm`, `multitask_body_kps`, `croppersonMultitask`, `faceAge`/`faceAgeGender` | **Horizon Robotics AIDI / TROS model family**; some match public D-Robotics TROS sample models (`handLMKs.hbm`, `faceAge.hbm`, `multitask_body_kps_960x544.hbm`), newer TROS uses combined `multitask_body_head_face_hand_kps_960x544.hbm`; architectures are FPN/FasterRCNN-like, separable/group-conv CNNs, PnP net, temporal CNN | **Yes/custom or vendor-specific** — class heads/labels/outputs tuned for Loona (face quality 14 outputs, 19-kp body+crop, 106 landmarks, 18 gesture thresholds, separate 8/16/32-frame variants, 32 action classes, etc.) | TROS sample **code** repos are Apache-2.0, but `.hbm` binaries and model weights are distributed separately with Horizon/D-Robotics terms; AIDI source paths indicate Horizon-internal builds. Treat weights as vendor-licensed, not proven open source. |
| `kws_model.bin` | Likely custom/unknown KWS CNN (Gemm/Head); architecture may resemble open-source KWS (DS-CNN/BC-ResNet/TC-ResNet) but no name evidence | Yes — Loona wake-word/phrase training likely | No decisive upstream string; model 526 KB, spectrogram input. |
| `vad_aihome_v0.12c_noDither.bin` | **FSMN** VAD architecture (`FSMN_NNET VER=1.I8`); public FunASR FSMN-VAD weights are Apache-2.0/MIT-code, but `vad_aihome` is DUI/Kewosi vendor build | Likely vendor-trained/customized | Architecture open-source lineage; this exact `aihome` model licence unknown; DUI/Kewosi library is proprietary vendor. |
| `lasertrack`, `logo` | Algorithmic/template (no neural weights) | — | `LogoDetMethod` uses `keyilogo_flip.jpg` template; `LaserTrackMethod` algorithm; `fightmer` template `fightmer.png`. |

**Overall:** mixed stack — open-source-derived architectures/backbones (YOLOv5, ResNet18, VarGFaceNet, MODNet-like matting, SuperPoint, FSMN) with Loona-specific fine-tuned/custom weights and Horizon BPU compilation; much of the face/body/gesture/hand model zoo is Horizon AIDI/TROS vendor family with separate binary licensing.

## 3. How to decouple and add/replace models

### 3.1 Model-swap at the config layer (same task/output contract)

Existing XStream-style `solution_configs/<task>/solution.json` + `workflow.json` + method JSONs are data-driven. A replacement model can be dropped in if it matches:
- input tensor shape/layout/data type expected by method config (`layer 4/5/6/7/8`, NV12/pyramid/resizer, `data_type: img_nv12_separate`, etc.);
- output tensor count/order/shape expected by postprocess (`Yolov5PostProcessMethod`, `CNNMethod`, `FasterRCNNMethod`, etc.);
- BPU target `--march bernoulli2` (X3) and quantized format (HBDK/OpenExplorer `.hbm`/`.bin`);
- class count/labels/thresholds in config updated to match;
- for end-to-end behavior, new classes must be understood by `MII_app` consumers (hard-coded response/behavior mapping remains in binary).

Examples:
- Fine-tune a new YOLOv5n/s at 608×800 NV12 and replace `objdet/models/objects.bin`, `charge/models/yolov5n_608x800_nv12_charge_station.bin`, `icon/models/icon.bin`, or `personinfo/models/yolov5n_608x800_nv12.bin`; update `class_num`, `class_names`, `score_threshold` in method JSON. Keep backup and verify via `vision-log.txt`/`MII_app.log`.
- Retrain ResNet18 action model/head with 32+ classes at 416×416; replace `resnet18-action_416x416_nv12.bin` + `action_classification.bin`; update `action_post_process_method.json` class_info.
- Retrain faceID/VarGFaceNet embedding at 112×112 with same output feature semantics; replace `faceID.hbm` + `feature.json`; re-enroll faces in `LoonaFaceID_v0.0.1.db`.
- Replace face/person AIDI models only if input/output contract matches the `CNNMethod`/`FasterRCNNMethod` output names and postprocess; otherwise you need new method types/C++ support.

### 3.2 Adding an entirely new local model

**Config-only is limited to combinations of existing method types and consumers.** For a genuinely new model/perception:
1. **Sidecar process on robot or LAN (recommended for decoupling without binary RE):**
   - Run a separate service (Python 3.8/C++/ONNX Runtime/NCNN/TFLite; BPU needs Horizon HBDK/OpenExplorer conversion) that reads camera frames (VIO device/`libvio`/`ffmpeg`/V4L2) or audio, runs the new model, and exposes a simple local API (Unix socket/TCP/HTTP).
   - Integrate through `MII_python` graphical runtime: upload a `graphical.py` that calls the sidecar and uses existing `module.Module` execute/percept APIs (`execute_head_angle`, `execute_set_head_angle`, `play_audio`, etc.) plus local 9679 API; arbitrary Python can also spawn subprocesses/read sensors with root.
   - `MII_python/main.py` supports helper threads named `test1`, `test2`, ... (subclasses of `other_th`); use them for sidecar polling/control.
   - Persistence: start sidecar from `/etc/init.d/` hook/our `appinit` pattern (root required); keep out of `/etc/init.d` if you want clean rollback.
2. **Custom MII_python module/shim:** ship/override `module.py`/new module in `/tmp/graphic/code` or a Python package; call your sidecar and/or original 9679; note `MII_python` imports `module` from its own path and `/tmp/graphic/code` is in `sys.path`—test import precedence; a custom `graphical.py` can simply use your own socket client.
3. **Vendor plugin path:** `MII_app` loads `libsmartplugin.so`, `libvioplugin.so`, `libstreamerplugin.so`, `libvisualplugin.so`, `libwebsocketplugin.so`; a plugin may be an extension point, but ABI/loader details are not documented/RE'd — requires binary analysis/vendor SDK. `solution_configs` is the data-driven extension surface; C++ task behavior and motor/response mapping remain in `MII_app`.
4. **Replace entire app stack (hard):** motor/servo, IMU, audio, BPU, display are driven by `MII_app` + local libs (`libvio`, `libhbmedia`, `libbpu_predict`, DUI); full replacement requires reverse-engineering motor/sensor protocols and losing vendor behavior/response assets — not recommended unless goal is full reimplementation.

### 3.3 Decoupling from vendor cloud AI

Use the local TLS relay described in `15-models-and-proxy-bypass.md`:
- redirect `euloona.keyirobot.cn` (all ports or selective port forwarding) to a local relay;
- forward/translate `POST /` + `X-target: https://api.openai.com/v1/chat/completions` to your own OpenAI/Azure/llama.cpp/vLLM endpoint; keep `X-loona-token` optional for your own relay; stream SSE;
- ImageAgent `X-target: https://api.openai.com/v1/images/generations` → your image model;
- TTS/STT (`azure.proxy`/`ssml.proxy`, `:8001/v2/key/microsoft`, `:8001/inference/stt`) → pass through to vendor or replace with own Whisper/Piper/Azure Speech; update TTS voice/SSML conventions (`en-US-AvaNeural` etc);
- local ASR/TTS voice loop requires matching audio formats (16 kHz, Ogg/Opus upload, SSML audio stream); test via `loona_lab` or voice mode.
- AgentIntent (`llama31-chat`) and AgentBase (`bert`/`intent`) endpoints are not logged/captured; to route them to your own models, you will need to capture their HTTP request (network trace/hosts redirect) or reverse the client to learn paths/auth; then translate to your own router/embedding service. Their outputs are simple JSON (`{"Best_agent":..., "Tool_requirement":...}`, `{"intent":..., "dis":...}`).

### 3.4 Extending voice/behavior without replacing models

- `intent.sqlite3`: add SQLite rows (`data`, `intent_name`, `type`) to map new phrases to existing intents; only existing `intent_name` behavior paths work because response/controller logic is in `MII_app`.
- Add new voice responses/animations: no public behavior-table format; material folders/scripts are in `/app/MII/resource/material/<version>.material` (MP4 + numeric `.txt` keyframe tracks); response ids are in app binary; adding completely new responses requires binary RE or using existing material ids.
- Use app/protocol commands and `MII_python` actions for new orchestration; local 9679 APIs cover head/ear/waist/wheels/audio/video/animations/percepts.

### 3.5 Practical model requirements for a decoupled setup

- For cloud replacement: own OpenAI/Azure or local LLM/vision endpoints (see 15-models-and-proxy-bypass.md); `llama31-chat` router can be replaced by a small JSON-output instruct model; ASR/TTS replaced by Whisper/Piper/Azure Speech.
- For local replacement: convert models with Horizon OpenExplorer/HBDK (`hb_mapper`/`hbir`/`hb_model_modifier` etc) targeting `bernoulli2` (X3) and matching tensor shapes/layout; CPU-only sidecar is easier for low-rate features; BPU is needed for camera-rate models.
- Licensing: check YOLOv5 AGPL-3.0/Enterprise, SuperPoint Magic Leap noncommercial licence, MODNet Apache-2.0, VarGFaceNet MIT/Apache, Horizon toolchain/model terms before redistribution or commercial reuse.

## 4. Full-behavior cross-reference

The runtime behavior pipeline is documented in [20-autonomous-architecture.md](16-autonomous-architecture.md), [21-voice-intent-agent-routing.md](17-voice-intent-agent-routing.md), and [22-behavior-engine-evidence.md](18-behavior-engine-evidence.md); local models/workflows in [17-local-models-inventory.md](13-local-models-inventory.md)–[19-local-models-runtime.md](15-local-models-runtime.md); cloud AI in `15-models-and-proxy-bypass.md` and [16-ai-calls-and-owners.md](12-ai-calls-and-owners.md). Behavior material `.txt` scripts inspected on the robot are numeric keyframe tracks (per-frame joint/motor targets, e.g. `100 100 0 0 300 300 1306 1318 1 0 1301 0 401`) played by `PlayTool`, confirming animations are pre-authored tracks + material, not generated by LLM.

## 5. Open research questions

- Exact upstream checkpoint for `matting_trimapfree`, `kws_model`, `faceMultitask`, `faceQuality`, `gestureDet`, `faceID`: architecture lineage known, weights provenance unproven without vendor info/model hash comparison.
- Whether Loona models were trained by Keyi, Horizon AIDI, or both: AIDI paths suggest Horizon model team build; class sets and versions likely custom per Loona.
- License terms for `.hbm` model binaries from Horizon/D-Robotics sample packages vs toolchain license; not resolved.
- `icon.bin` metadata string `yolov5s_608x800_nv12_icon` vs filename/other models `yolov5n` — verify model size/architecture if replacing.
