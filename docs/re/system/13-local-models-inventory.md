# 17 — Local Models Inventory, Formats, and Versions

Scope: local/on-device model files only. Based on `/app/MII/1.5.22.MII/solution_configs`, `/app/MII/1.5.22.MII/resource/vad_resource`, `/app/MII/1.4.78.MII`, file headers/hashes, and live process maps. **No binary weight reverse engineering**; format notes come from file headers/first strings only.

## 1. Summary

- **31 model files** in `1.5.22.MII` = **94,854,346 bytes (90.46 MiB)**.
- **30 unique content hashes**; `matting_trimapfree.bin` and `matting_trimapfree-1-3-256-256.bin` are identical. All unique model binaries also occur unchanged in the older `1.4.78.MII` app version (61 files total across both versions, all 30 unique hashes duplicated between versions).
- Groups: `facerec` 5 files / 20.76 MiB; `personinfo` 17 files / 51.07 MiB (including action + matting); `charge` 4 / 10.45 MiB; `objdet` 1 / 2.88 MiB; `icon` 1 / 2.88 MiB; `kws` 1 / 0.50 MiB; `superfeat` 1 / 1.57 MiB; VAD 1 / 0.35 MiB.
- No model weights under `/factory` or `factory_resource`; all local neural models are under `/app/MII/<ver>.MII`.
- Format types: 15 `.hbm` files, 15 neural `.bin` files, 1 VAD `.bin`:
  - `.hbm`: header magic `#X2Ahbm` (Horizon X2A BPU compiled model), embedded version strings such as `3.5.3`, `3.7`, `3.9.1`, `3.11.3`, `3.12.x`.
  - neural `.bin`: starts `08 01 10 01 2a ...` (protobuf-like graph), embedded names such as `input.1`, `convPb/...`, `torch-jit-export`, `..._quantized`, `BPU` and layer paths (`model.24/m.0/Conv_output_0_quantized`); quantized BPU models compiled from PyTorch/ONNX.
  - VAD `.bin`: separate format (`03 00 00 00 10 00 00 00 ...`), not `.hbm`/`.bin` neural graph.
- Full machine-readable inventory (all rows, sizes, full SHA-256, header ASCII): `raw/local_models_inventory.tsv`; earlier listing: `raw/local_models_1522_files.txt`.

## 2. Complete inventory (1.5.22.MII)

| Path (under `solution_configs/` unless noted) | Size (bytes) | SHA-256[:12] | Role / config notes |
|---|---:|---|---|
| `resource/vad_resource/vad_aihome_v0.12c_noDither.bin` | 370,921 | `39ff48cc84b8` | Voice Activity Detection model (VariableVAD; DUI/Kewosi) |
| `charge/models/chargepoints.bin` | 2,493,035 | `7b443ac2a08f` | Charge keypoint detector (classes p1/p2; score 0.15; YoloPoints) |
| `charge/models/yolopoints.bin` | 2,427,493 | `fe7edbf6a656` | Unreferenced keypoint model (chargepoints.bin is referenced) |
| `charge/models/yolov5n_608x800_nv12.bin` | 3,017,367 | `8d57c671c45a` | Generic/unreferenced in charge workflows (older/alternate) |
| `charge/models/yolov5n_608x800_nv12_charge_station.bin` | 3,017,427 | `ed856829fdea` | Charge-station detector YOLOv5n (classes chargeStation/signA/signB; score 0.45) |
| `facerec/models/faceAgeGender.hbm` | 2,024,128 | `ab269b1ca951` | Age + gender classification (2 outputs; v1.0.4) |
| `facerec/models/faceID.hbm` | 12,484,000 | `505b9c5a1b87` | Face feature/identity embedding (v X2_1.6; input aligned by landmarks) |
| `facerec/models/faceMask.hbm` | 1,677,616 | `e0f8dce38b28` | Face-mask binary classifier (v1.0.0; standalone config, not in main workflow) |
| `facerec/models/faceMultitask.hbm` | 5,126,880 | `5b54dc095eba` | Face detection + 5 landmarks + 3D pose (v0.1.2; 640x360 layer6) |
| `facerec/models/faceQuality.hbm` | 458,752 | `475f2c6b45c9` | Face quality/occlusion attributes (14 outputs; blur/brightness/parts; v x2.0.5) |
| `icon/models/icon.bin` | 3,017,418 | `8471f2b924d9` | Icon YOLOv5n (icon-bone/icon-bell/icon-footprint/icon-ball; score 0.5) |
| `kws/models/kws_model.bin` | 526,153 | `909effbf549f` | Keyword spotting on spectrogram (1 channel; KWS predict/post) |
| `objdet/models/objects.bin` | 3,017,486 | `9fad8be86890` | Object YOLOv5n (cat,dog,loona,gameball,redcape,sign-bull; score 0.4) |
| `personinfo/action/models/action_classification.bin` | 264,688 | `fd089bda8a2c` | Action classifier head, 32 classes (other/come/fist/heart/brain-flick/.../hold-ball) |
| `personinfo/action/models/resnet18-action_416x416_nv12.bin` | 11,538,658 | `dfefd47c67d0` | ResNet18 backbone for action classification (416x416 layer7) |
| `personinfo/models/croppersonMultitask_w192h384.hbm` | 2,818,048 | `75cb227e2249` | Crop head/face/hand from body (192x384, v0.0.5) |
| `personinfo/models/croppersonMultitask_w384h192.hbm` | 2,818,048 | `cf3aab420dfc` | Crop head/face/hand horizontal variant (384x192, v0.0.5) |
| `personinfo/models/faceAge.hbm` | 2,031,616 | `16542ac31ee7` | Age classification (1 output; standalone personinfo/age.json) |
| `personinfo/models/faceLandmark106pts.hbm` | 3,014,656 | `2a6d347b38e2` | 106-point face landmarks (v0.0.1) |
| `personinfo/models/facePose.hbm` | 327,680 | `12c98ceea6f7` | Head/face 3D pose from 13 landmarks (X2_1.6) |
| `personinfo/models/gestureDet.hbm` | 2,686,976 | `a8755f692571` | Temporal gesture model, 16-frame hand-kps sequence (v3.0.0) |
| `personinfo/models/gestureDet_32x21.hbm` | 2,686,976 | `657e99d2ec90` | Dynamic gesture model, 32-frame x21 hand kps (v3.0.0) |
| `personinfo/models/gestureDet_8x21.hbm` | 2,686,976 | `fea6ed5d1d24` | Static gesture model, 8-frame x21 hand kps (v3.0.0) |
| `personinfo/models/handLMKs.hbm` | 3,342,336 | `ba6026a492eb` | 21-point hand landmarks (v1.0.0) |
| `personinfo/models/matting_trimapfree-1-3-128-256.bin` | 2,818,441 | `c211974e6a13` | Matting 128x256 variant |
| `personinfo/models/matting_trimapfree-1-3-256-128.bin` | 2,818,441 | `072c5350a779` | Matting 256x128 variant |
| `personinfo/models/matting_trimapfree-1-3-256-256.bin` | 2,949,513 | `8cc562462888` | Matting 256x256 (identical hash to matting_trimapfree.bin) |
| `personinfo/models/matting_trimapfree.bin` | 2,949,513 | `8cc562462888` | Trimap-free human matting (256x256 default; standalone config) |
| `personinfo/models/multitask_body_kps_960x544.hbm` | 4,784,128 | `a6463be694a6` | Body box + 19 keypoints (960x544 layer5, v0.0.5) |
| `personinfo/models/yolov5n_608x800_nv12.bin` | 3,017,289 | `fff8d4728da9` | Foot detector YOLOv5n (class foot, score 0.65) |
| `superfeat/models/SuperPoint.bin` | 1,641,687 | `1d0ad72e58e3` | SuperPoint keypoints + descriptors (pyramid layer8; relocalization) |

## 3. Referenced vs unreferenced / legacy files

- Unreferenced by any current `workflow.json` / solution config:
  - `charge/models/yolov5n_608x800_nv12.bin` (charge workflow uses `..._charge_station.bin`; `personinfo` has its own referenced copy)
  - `charge/models/yolopoints.bin` (charge workflow references `chargepoints.bin`)
  - `facerec/models/faceMask.hbm` (only `facerec/face_mask.json` refers to it; not in `face_recog.json`/`face_snapshot.json`)
  - `personinfo/models/matting_trimapfree*.bin` (only `personinfo/matting_trimapfree.json`; not in `personinfo/workflow.json`, though `method_ability.json` enables `matting_predict`)
  - `personinfo/models/faceAge.hbm` (only standalone `personinfo/age.json`; `personinfo/workflow.json` does not include it; `facerec` uses `faceAgeGender.hbm`)
- Missing referenced file: `charge/workflow.json` and `charge/workflow_2.json` reference `charge_station_pose_method.json`, which is not present in `/app/MII/1.5.22.MII/solution_configs/charge/` (likely built-in default or packaging omission; pose fusion may use defaults).
- Identical model copies exist under `/app/MII/1.4.78.MII`; older app version does not introduce different weights.

## 4. Config-level model hints (short)

- BPU runtime: `bpu/bpu_config.json`: `core_engine: dual`, `engine_type: naive`, `max_task: 64`, `max_bpu_buffer: 2048`, `enable_core_num: 2`.
- Face models use `v0.1.2` (faceMultitask), `X2_1.6` (faceID/facePose), `x2.0.5` (faceQuality), `v1.0.4` (faceAgeGender), `v1.0.0` (faceMask).
- Person models: `multitask_body_kps_960x544` v0.0.5, `croppersonMultitask` v0.0.5 (two orientations), `gestureDet` v3.0.0 (three sequence variants), `faceLandmark106pts` v0.0.1, `handLMKs` v1.0.0, `faceAge` v0.0.1.
- Detection models: `yolov5n_608x800_nv12` variants (3.0 MB) used for foot, charge station, charge points; `objects.bin`/`icon.bin`/`superfeat/SuperPoint.bin`/`kws_model.bin`.
- Model files are all local assets; consumers/runtime details in [18-local-models-workflows.md](14-local-models-workflows.md) and [19-local-models-runtime.md](15-local-models-runtime.md).
