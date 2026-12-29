# 11 — Robot OTA and App Updates

## 1. Robot Version Query (Command `8`)

### 1.1 Request

`CommDataFactory.sendAskVersionCommand()`:

```text
if (isBrainConnect()) addDataSync(8)      // no payload
else requestBrainConnect()
```

Sent during handshake and by `ControlRemoteNewViewModel.sendAskVersionCommand()`.

### 1.2 Response

Command `8`, body UTF-8 JSON. Parsed by `MonitorDeviceUtils.backLoonaVersionData(byte[])` into `AskVersionBean`:

| Field | Type | Meaning |
|---|---|---|
| `local_version` | String | Robot firmware version string |
| `local_version_real` | String | Real/internal version string |
| `pre_host` | String | Pre-host identifier / host hint |
| `face` | boolean | Face/device variant flag |

Handler behavior:

- If JSON parse fails: logs/clears stored robot version JSON.
- Stores raw JSON in `MmkvManager.setRobotVersionJson(...)`.
- Triggers update-check coroutine `MonitorDeviceUtils$backLoonaVersionData$1$1`.
- If `isGetUpdate` condition holds, proceeds to call cloud `api/v1/robot/versionInfo`.

### 1.3 Timers

`MonitorDeviceUtils.startUpdateCommandTimer` / `stopUpdateCommandTimer` (CountDownTimer) limit how long the app waits for command `9` update responses.

---

## 2. Cloud Version Check: `POST /api/v1/robot/versionInfo`

### 2.1 Request

`MonitorDeviceUtils.getRotUpdateInfo(activity, robotVersion, preHost, continuation)` builds:

```json
{
  "robot_version": "<local_version>",
  "sn": "<MmkvManager.getApSN()>",
  "pre_host": "<pre_host from AskVersionBean>"
}
```

and posts to `api/v1/robot/versionInfo` using the signed `SecureRequest` protocol.

### 2.2 Response: `RobotVersionInfoBean`

Fields (OBSERVED from `com.keyitech.cutedogbot.setting.account.bean.RobotVersionInfoBean`):

```text
RobotVersionInfoBean {
  list: ListDTO
  app:  AppDTO
}
```

`ListDTO`:

| Field | Type |
|---|---|
| `create_time` | long |
| `force` | int |
| `is_full` | boolean |
| `low_google` | String |
| `low_ios` | String |
| `newest_robot_desc` | String |
| `newest_robot_force` | int |
| `newest_robot_is_alive` | int |
| `newest_robot_version` | String |
| `robot_desc` | String |
| `robot_version` | String |
| `update_desc` | ArrayList |

`AppDTO`:

| Field | Type |
|---|---|
| `app_desc` | String |
| `app_url` | String |
| `app_version` | String |
| `force` | int |
| `newest_app_desc` | String |
| `newest_app_version` | String |
| `newest_force` | int |
| `robot_version` | String |
| `version_type` | String |

### 2.3 Update decision logic

`MonitorDeviceUtils.isContrastVersion` / `contrastUpdateLoona`:

- Reads `list.newest_robot_is_alive`; if not alive/running, skip robot update.
- Checks `low_google` / `low_ios` vs app version (`AppUtils.checkVersionUpdate`) to decide app compatibility.
- Checks `app.newest_app_version` vs current app version and app `app_url`; may show app update dialog (`appUpdateDialog` with tag `APP_UPADTE_DIALOG_CLOSE_TAG`).
- Checks robot version:
  - Compares `list.robot_version` with `list.newest_robot_version`.
  - Uses `list.newest_robot_force` and `list.force` / `is_full`.
  - `is_full` changes dialog wording (full vs incremental update).
- `showLoonaUpdateTipDialog(int, String)` displays robot update dialog; `update_desc` list provides changelog lines.
- `MonitorDeviceUtils.disposableDialogState` handles dialog clicks; when user confirms robot update, calls `sendUpdateCommand()`.
- If remote and not forced update, logs `远程且不是强制更新，不做更新处理` and returns without action (observed in `contrastUpdateLoona`).

### 2.4 Command `9` — trigger update

- Request: `CommDataFactory.sendUpdateCommand()` -> `SendDataBean(9)` with no payload.
- Response: command `9`, body 4-byte LE int status.
  - `0`: success; `MonitorDeviceUtils` shows update tip dialog (`showLoonaUpdateTipDialog(1, newest_robot_version)`).
  - non-zero: toast `set_try_again`.
- The app does not transmit firmware bytes; the robot performs the download/install using the configured cloud/pre-host. Exact robot-side transfer is not in the app.

### 2.5 Related constants

- `COMM_ASK_VERSION = 8`
- `COMM_UPDATE_VERSION = 9`
- `COMM_SUBPACKAGE = 401` (constant only; no direct caller found; might be used by firmware/Flutter raw path or legacy)
- `COMM_COMMAND_407 = 407` (logged diagnostic)
- `COMM_LOONA_LOG = 10` (log trigger, separate)

---

## 3. Remote-Control Update Variant

`ControlRemoteNewViewModel`:

- `sendAskVersionCommand()`:
  - `CommDataFactory.sendAskVersionCommand()`
  - `sendControlCommandRemote(500, 2)` -> command `100900` subop `500` (`CONTROL_REMOTE_CHECK_UPDATE`) over KVS/Agora.
- `sendUpdateCommand()`:
  - `CommDataFactory.sendUpdateCommand()`
  - `sendControlCommandRemote(600, 2)` -> command `100900` subop `600` (`CONTROL_REMOTE_UPDATEING`).

Remote `100900` responses are handled by `receiveDataObserve` (see [08-control-remote.md](08-control-remote.md)).

---

## 4. App Update

- `RobotVersionInfoBean.app` fields supply `newest_app_version`, `newest_app_desc`, `app_url`, `force`, `newest_force`, `version_type`.
- `MonitorDeviceUtils.showAppUpdateDialog(SettingSystemBean.ListDTO.AppDTO)` / `contrastUpdateLoona` show app update dialog.
- `com.keyitech.cutedogbot.utils.AppUpdateUtils.downloadNewApk(Activity, String url)`:
  - If device brand is `xiaomi` or store package `yingyongbao`, launches browser/store path; otherwise opens `Intent.ACTION_VIEW` with URL.
  - Strings include `https://sj.qq.com/appdetail/` and `https://play.google.com/store/apps/details?id=`.
  - `downloadNewApk` logs `版本更新弹窗 浏览器`.
- App update is URL/store based; APK is not downloaded through a robot command.
- `api/v1/resource/appresource` and `api/v1/Appindex/appblocklyApi` provide app resource/blockly update metadata separately.

---

## 5. Server Switch / Configuration Updates

`DebugActivity` (hidden debug) can switch the robot’s cloud environment with command `405`:

```json
{"host":"tsloona.keyirobot.cn"}
```

or

```json
{"host":"usloona.keyirobot.cn"}
```

`sendSwitchLoonaServer(json)` sends command `405` with UTF-8 JSON. No response handler in `MonitorDeviceUtils`; debug UI logs success/failure (`服务器切换成功/失败`). See [12-hidden-debug-security.md](12-hidden-debug-security.md).

---

## 6. Update-Related Cloud Paths

| Constant | Path | Role |
|---|---|---|
| `ROBOT_VERSION_INFO` | `api/v1/robot/versionInfo` | robot/app version and force flags |
| `APIVERSION` | `api/v1/tsversion/apiversion` | API version check |
| `APPRESOURCE` | `api/v1/resource/appresource` | app resource metadata |
| `UPDATE_APP_AND_BAC` | `api/v1/Appindex/appblocklyApi` | blockly/app update config |
| `APP_HOME` | `api/v1/Appindex/index` | app home/config |
| `GETSERVERLIST` | `api/v1/Appindex/getServerListV2` | server configuration |

---

## 7. Unknowns

- Exact version comparison rules inside `AppUtils.checkVersionUpdate` and all branches of `contrastUpdateLoona` were not fully decompiled.
- Meaning of `newest_robot_is_alive` values other than the observed checks (e.g., value `2` branch) is partially unknown.
- OTA download protocol between robot and cloud is outside the app.
