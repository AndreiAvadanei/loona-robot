# 09 — Cloud HTTP API

## 1. Transport and Common Request Format

All robot/business APIs in `com.keyitech.cutedogbot.http.ApiHelper` use `postFormRequest(...)` (RxHttp `postForm`) with:

```http
POST {activeBaseUrl}/api/v1/... HTTP/1.1
Content-Type: application/x-www-form-urlencoded
Cookie: PHPSESSID=<session token>
x-md-global-theme: ast          # only when MmkvManager.getSkinType() == 1
param=<URL-encoded SecureRequest JSON>
```

- `activeBaseUrl` comes from `ApiUrl.getNewBaseUrl()` (selected from `getServerListV2` / regional config).
- `HttpManager.getToken()` returns the cookie value including the `PHPSESSID=` prefix (or empty if no token).
- The form body contains exactly one business field, `param`, holding a JSON-serialized `SecureRequest`.

Some other helpers use:
- `GET` (`getRequest`) with `Cookie` header for simple GET endpoints.
- `POST` JSON (`postJsonRequest`) for JSON-body APIs.
- `postPointJsonRequest` for `/datapoint/*` using `pointBaseUrl`, `X-app-token`, and JSON body.

### 1.1 Request logging / error diagnostics

`postFormRequest` logs `RxHttp==finalParam : ...`, and on error invokes the error callback with `requestUrl`, `code`, `msg`. Each API wrapper then logs its own `"postXxx err code=="` line.

---

## 2. `SecureRequest` Signing

`ApiHelper.insetLanguage(String)` and `insetLanguage(Map<String,Object>)` (via `insetLanguage2`) build the `arg` and sign it.

### 2.1 Common `arg` fields

Exact JSON keys observed in the bytecode:

| Key | Value |
|---|---|
| `lan` | `LanguageUtils.getLanguage()` |
| `plat` | `"android"` |
| `version_type` | `AppUtils.getAppFlavorName()` |
| `app_version` | app version name (`AppUtils.getAppVersionName`) |
| `sn_all` | `MmkvManager.getApSN()`, or `""` if blank |
| `api_version` | `"1"` |
| `issue_plat` | `3` if `AppUtils.isChainMark()`, else `1` |
| `region` | `MmkvManager.getUserRegion()` |
| `time_stamp` | `System.currentTimeMillis()` as a string |
| `os_version` | `Build.VERSION.SDK_INT + " " + Build.VERSION.RELEASE` |
| `app_device` | `Build.BRAND + " " + Build.MODEL` |
| `uuid` | `MmkvManager.getDeviceUUID()` |
| `time_zone` | `ApiHelper.getTimeZone()` (`GMT+08` / `GMT_08` style) |

Business parameters are merged into the same JSON object (the map variant uses `JsonTricks.getRequestString(map)` after inserting common fields; the string variant inserts common fields into the existing JSON string using `replaceFirst("{", ...)`).

### 2.2 Signature formula

```text
ts        = System.currentTimeMillis()
arg       = JSON(common fields + business fields)
app_token = MD5( str(ts) + "<REDACTED_APK_SIGNING_SECRET>" + str(ts) + arg )
param     = JSON( {"app_token": app_token, "arg": arg} )
```

`SecureRequest` bean fields:

```java
class SecureRequest {
    public String app_token;
    public String arg;
}
```

The final `param` form value is the JSON string of `SecureRequest`; `arg` is itself a JSON string containing the full metadata/business object.

**Hardcoded secret:** `<REDACTED_APK_SIGNING_SECRET>`.

### 2.3 Timezone string format

`ApiHelper.getTimeZone()`:

```java
offset = TimeZone.getDefault().getOffset(now) / 60 / 60 / 1000;
if (offset >= 0) return String.format("GMT+%02d", offset);
else return String.format("GMT_%02d", Math.abs(offset));
```

The negative-timezone format uses `_` rather than `-` as implemented.

---

## 3. Response Envelope

`com.mvvm.lib.parser.ResponseParser.onParse()` converts the response to `com.mvvm.lib.base.response.BaseResponse`:

| Field | Type | Meaning |
|---|---|---|
| `code` | int | application code |
| `result` | int | primary result code |
| `msg` | String | message |
| `data` | Object | response payload (usually JSON string) |
| `title` | String | optional title |
| `type` | int | optional type |
| `url` | String | optional URL |

Observed success/failure logic:

- `result == 200` is the normal success condition; a `code == 0` path is also accepted in the parser.
- `result == 100` or `9999` triggers `App.getLoginLiveEvent()`.
- Other non-success values throw `ParseException` with `code`/`msg`.
- `data` is parsed into the generic type via `JsonTricks.getSimpleObject` unless the target type is `String`, in which case the raw string is returned.
- For datapoint requests, HTTP 401 clears `pointToken` and `pointBaseUrl`.

---

## 4. Regional Hosts and `getServerListV2`

See [02-discovery-provisioning.md](02-discovery-provisioning.md) for full host tables and `ServerConfig` mapping.

- `GETSERVERLIST` = `api/v1/Appindex/getServerListV2`
- Wrapper: `ApiHelper.postGetServerList()`
- Response `ServerConfig` keys: `id`, `area`, `server_name`, `user_region`, `web_server`, `cos_server`, `cos_region`, `buket_name`.
- `ApiUrl.setServerConfig()` applies these to API/file/web base URLs and OSS config.

---

## 5. Robot-Related Endpoints (Detailed)

### 5.1 `POST /api/v1/user/cutebindapp`

| Property | Value |
|---|---|
| Constant | `CUTE_BIND_APP` |
| Wrapper | `ApiHelper.postCuteBindApp` |
| Business `arg` | none (common fields only) |
| Response | `CuteBindApp {user_id, bind_token, timestamp}` |
| Callers | `SetRobotWifiViewModel.postCuteBindApp`; `DialogFactory.setLoonaLexLanguage`; `DialogFactory.showLoonaTimbreDialog` |

Purpose: exchange the logged-in session for a robot-binding token used in provisioning (`command 7`) and robot language/voice commands (`100600/8`, `100600/15`).

### 5.2 `POST /api/v1/robot/robotInfo`

| Property | Value |
|---|---|
| Constant | `ROBOT_INFO` |
| Wrapper | `ApiHelper.postRobotInfo(Map)` |
| Business `arg` | normal: none; provisioning polling: `{"scan_sn":"<SN>"}`; `MonitorDeviceUtils.postRobotInfo`: `{"act_type":2}` |
| Response | `RobotInfo { list: RobotInfoX, robot_info?: List, finish_guide?: Integer }` |
| Callers | `RobotNetworkingViewModel.getNetList`, `MonitorDeviceUtils.postRobotInfo`, `HomeViewModel.postRobotInfo`, `CheckRobotStatusViewModel.postRobotInfo`, `ControlToOpenViewModel.postRobotInfo`, `NetworkEnvironmentDiagnosisViewModel.getRobotInfo`, etc. |

`RobotInfoX` fields observed in `com.keyitech.cutedogbot.setting.account.bean`:

```text
active_time: long
cute_version: String
is_update: Integer
last_active_time: long
last_bind_time: long
last_local_ip: String
last_ssid: String
model_num: String
net_type: int
robot_num: String
sn_type: int
ssid: String
timestamp: String
update_desc: ArrayList
update_ing_version: String
user_id: String
```

`last_local_ip` is used by `MonitorDeviceUtils.ipConnectTcp()` for the 3-second cached-IP connection path.

### 5.3 `POST /api/v1/robotinfo/userrobot`

| Property | Value |
|---|---|
| Constant | `USERROBOT` |
| Wrapper | `ApiHelper.postUserRobot` |
| Business `arg` | none |
| Response | `UserRobots { robot_info: List<UserRobotInfo> }` |
| Callers | `LoonasViewModel.postUserRobot`, `HomeViewModel.postUserRobot`, `AppsViewModel.postUserRobot`, `SettingRbFgViewModel.postUserRobot`, `MonitorDeviceUtils.titleConnectBrainClick...`, `RoBotInfoViewModel.postRobotInfo` |

`UserRobotInfo` fields: `robot_num`, `group_id`, `robot_name`, `last_active_time`, `last_ssid`, `ssid`, `sn_type`.

### 5.4 `POST /api/v1/robotinfo/robotpair`

| Property | Value |
|---|---|
| Constant | `ROBOTPAIR` |
| Wrapper | `ApiHelper.postRobotPair` |
| Business `arg` | `{"robot_num_one":"<master SN>","robot_num_two":"<slave SN>","type":"2"}` (from `LoonasActivity`) |
| Response | generic success (`BaseResponse`) |
| Caller | `LoonasViewModel.postRobotPair` |

Used for multi-Loona pairing; local robot pairing follows with command `13` (`sendLoonaPeiDui`).

### 5.5 `POST /api/v1/robotinfo/updRobotname`

| Property | Value |
|---|---|
| Constant | `UPDROBOTNAME` |
| Wrapper | `ApiHelper.postUpdRobotName` |
| Business `arg` | `{"robot_name":"<new name>"}` |
| Caller | `LoonasViewModel.postUpdRobotName`, `SettingRbFgViewModel.postUpdRobotName` |

### 5.6 `POST /api/v1/robot/unbindRobot`

| Property | Value |
|---|---|
| Constant | `UN_BIND_ROBOT` |
| Wrapper | `ApiHelper.postUnbindRobot` |
| Business `arg` | `{"robot_num":"<SN>","type":2}` in restore-factory flow; other flows may send only `robot_num` |
| Caller | `RestoreFactorySettingViewModel.postUnbindRobot` |

### 5.7 `POST /api/v1/robotinfo/isallow`

| Property | Value |
|---|---|
| Constant | `ISALLOW` |
| Wrapper | `ApiHelper.postIsallow` |
| Business `arg` | `{"sn":"<SN>"}` |
| Caller | `ChangeBindingViewModel.postIsallow` |

### 5.8 `POST /api/v1/robot/snIsBind`

| Property | Value |
|---|---|
| Constant | `SNISBIND` |
| Wrapper | `ApiHelper.postSnIsBind` |
| Business `arg` | `{"sn":"<SN>"}` |
| Caller | `ChangeBindingViewModel.postSnIsBind` |

### 5.9 `POST /api/v1/robot/versionInfo`

| Property | Value |
|---|---|
| Constant | `ROBOT_VERSION_INFO` |
| Wrapper | `ApiHelper.postUpdateVersion` |
| Business `arg` | `{"robot_version":"<local_version>","sn":"<AP SN>","pre_host":"<pre_host>"}` |
| Caller | `MonitorDeviceUtils.getRotUpdateInfo` |
| Response | `RobotVersionInfoBean` (`list` + `app` DTOs) |

See [11-updates-ota.md](11-updates-ota.md) for full fields and update flow.

### 5.10 `POST /api/v1/robot/voicetimbrelist`

| Property | Value |
|---|---|
| Constant | `VOICETIMBRELIST` |
| Wrapper | `ApiHelper.postVoiceTimbreList` |
| Business `arg` | `{"sn":"<SN>","voice_language":"<locale>"}` |
| Caller | `DialogFactory.showLoonaTimbreDialog` |

### 5.11 `POST /api/v1/robot/languageListApi`

| Property | Value |
|---|---|
| Constant | `LANGUAGE_LIST` |
| Wrapper | `ApiHelper.postLanguageListApi` |
| Business `arg` | none |
| Caller | `DialogFactory.createLoonaLanguageDialog` |

### 5.12 `POST /api/v1/robot/setvoicelanguage`

| Property | Value |
|---|---|
| Constant | `SETVOICELANGUAGE` |
| Wrapper | `ApiHelper.postSetVoiceLanguage` |
| Business `arg` | `{"voice_language":"<voice.locale>"}` |
| Caller | `MonitorDeviceUtils$disposableData$lambda$0$5$0...` after GET_INFO returns a `VoiceBean` |

### 5.13 `POST /api/v1/robot/bindRobot`

| Property | Value |
|---|---|
| Constant | `BIND_ROBOT` |
| Wrapper | `ApiHelper.postBindRobot(Map)` |
| Business `arg` | generic `map` (wrapper accepts Map) |
| Callers | **No live caller found in the inspected 3.0.1 DEX** |

Likely legacy or alternate binding path; actual onboarding uses `cutebindapp` + command `7`.

### 5.14 Other robot/AI endpoints in `ApiHelper`

| Constant | Path | Notes |
|---|---|---|
| `LOCKINTENT` | `api/v1/aitalk/lockintent` | AI talk lock intent |
| `AICARD` / `postVoiceCategory` | `api/v1/aitalk/aicard` | AI talk card/category |
| `LANGUAGECONTROLAPI` | `api/v1/boxtricks/languageControlApi` | box tricks language control |
| `APPRESOURCE` | `api/v1/resource/appresource` | app resource config |
| `GETLOONAAPI` | `api/v1/apperror/getLoonaapi` | error/diagnostic config |
| `APP_ERROR_OTH` | `api/v1/apperror/oth` | error reporting |
| `LOONALOGAPI` | `api/v1/Loonalog/loonaLogApi` | robot/app log upload |
| `CONTROL_ACTION` | `api/v1/Action/actionList` | control/action definitions |

### 5.15 Flutter-only cloud paths (not in `ApiHelper` constants)

Found in `libapp.so` strings:

- `api/v1/protocol/appapiloona`
- `api/v1/robot/languageListApi2`
- `api/v1/aitalk/voiceControlv22`
- `api/v1/Coursehelp/courseHelpIndexApiv3`
- `api/v1/fish/fishlist2`

Schemas not recovered from Java.

---

## 5.10 Account Login Flow (Static Analysis)

The app's normal email/mobile + password login is implemented in `LoginViewModel`:

1. `POST /api/v1/user/loginServer`
   - Business `arg` includes **only** the account identifier: `email` when the identifier contains `@` (or chain-mark build), otherwise `mobile`.
   - Response model `ServerHostBean` contains `server_info` (`ServerConfig` with `server_name`, etc.); the app calls `ApiUrl.setServerConfig()` to switch to the account's regional host.
2. `POST /api/v1/user/login` on the selected regional host
   - Business `arg` includes `email`/`mobile` and **`password` as entered** (no client-side hash observed in `LoginActivity.login` or `LoginViewModel.loginPwdRequest`).
   - Response model is `BaseResponse<UserInfo>`; `data` contains:
     - `user_info.user_id` — numeric account ID; saved by `UserInfoUtils.saveUserInfo()` into MMKV under `"USER_ID"` (`MmkvManager.getUserId()`), which is the `APP_USER_ID` sent in robot command `1`.
     - `user_info.finish_guide` — value used as `guide` in command `1`.
     - `PHPSESSID` — session cookie used for later requests (`HttpManager.getToken()`).
     - `loonadatatoken` (`{token, domain}`), `robot_info`, `reg_status`, `appbg`, etc.
3. Optional: `POST /api/v1/user/autologin` with `Cookie: PHPSESSID=<token>` returns the same `UserInfo` shape without sending a password.
4. Registration/OTP endpoints exist (`user/sendCode`, `user/codeCheck`, `user/register`, `user/passwordNew`), but their request/response schemas were not individually traced.

Both login requests use the signed `SecureRequest` form format in §2. The EU `loginServer` → `login` path with the app's mutual-TLS client certificate was confirmed in a live run; other regions, device/version metadata, captcha, rate limits, and third-party/verification-code login variants were not tested. The response models above are from app bytecode and the EU run.

### 5.11 Cloud transport — mutual TLS (live-confirmed)

The Loona cloud API requires **mutual TLS**, not ordinary server-authenticated HTTPS:

- **EU default:** `https://euloona.keyirobot.cn`, `region=eu`; the robot auth `host` is `euloona.keyirobot.cn`.
- **Trust CA:** `*.keyirobot.cn` presents a certificate issued by a private KEYI intermediate CA, shipped as `assets/ssl/server_socket.bks` (converted `server_cert.pem`). Its root is self-signed and **not** in the system trust store; ordinary system-trust validation fails with `CERTIFICATE_VERIFY_FAILED`.
- **Client identity:** `assets/ssl/app_socket.bks` contains the app client certificate/key `CN=APP` (converted `app_cert.pem` + `app_key.pem`). It is **required**: without it the EU nginx returns HTTP 400 `"No required SSL certificate was sent"`.
- **Python 3.14 notes:** load `server_cert.pem` as the CA and `app_cert.pem`/`app_key.pem` with `SSLContext.load_cert_chain()`. Set `VERIFY_X509_PARTIAL_CHAIN` (the BKS trust entry is an intermediate CA, not a self-signed root) and clear `VERIFY_X509_STRICT` (the KEYI intermediate CA omits `keyUsage keyCertSign`).
- `--insecure`/`insecure=True` disables server verification for testing only; the client certificate must still be sent.
- `loona_lab.cloud` and the `cloud-login` / `cloud-autologin` CLI commands implement this context automatically, using converted PEMs cached under `~/.cache/loona_lab/tls/` (prepared from the XAPK on first use).

### 5.12 Live EU account observations and query helpers

The `loona_lab` companion CLI was used for live EU account queries (`cloud-query` and presets `profile`, `robots`, `robot-info`, `programs`, `posts`, `messages`, `photo-share`, `habits`, `tasks`, `medals`, `game-scores`, `bull-history`). Sanitized results and downloaded public image assets are documented in `cloud_samples/README.md`.

Observed for the tested EU account (`user_id` <USER_ID>, `region=RO`, `finish_guide=100`): one bound robot (`last_local_ip <ROBOT_IP>`, `ssid <USER_WIFI_SSID>`, `cute_version 1.5.22`); zero cloud graphical programs, community posts, system messages, or personal ChatGPT records; 6 built-in habit templates; 7 task-statistics dates; 10 all-zero game score rows; 9 empty bull-history periods; 8 account medals and 38 robot medals (only "Instant Bond" earned); and 4 photo-share template entries from 2022. No private photos or recordings were found in cloud responses; the app's camera/recording capture is local to the phone. Raw live outputs are in `/tmp/loona_live_out/` and session logs in `/tmp/loona_live_sessions/` on the analysis machine.

---

## 6. Full Endpoint Catalog

See [appendix-b-cloud-endpoints.md](appendix-b-cloud-endpoints.md) for all 121 `ApiHelper` constants, exact paths, and the method→URL map extracted from the class.

Endpoint groups in that catalog:

- **Robot / binding:** `robot/*`, `robotinfo/*`, `user/cutebindapp`, `boxtricks/*`
- **Account:** `user/login`, `loginServer`, `autologin`, `register`, `sendCode`, `codeCheck`, `passwordNew`, `updateUserInfo`, `shiming`, `validateFamilyEmail`, `loginOut`, `Cancellation/delAccountApi`
- **AI / GPT:** `Chatgpt/*`, `gptrole/*`, `gptcrtimg/*`, `aitalk/*`, `boxtricks/languageControlApi`
- **Programs / graphical:** `graphical/*`, `Appindex/appblocklyApi`, `Dance/*`, `Habit/*`
- **Games / tasks:** `bullperiod/*`, `games/*`, `locktask/*`, `novicetask/*`, `medal/*`, `Dangong/*`
- **Content / community:** `community/*`, `Comment/*`, `Coursehelp/*`, `report/*`, `photo/*`, `thumb/*`, `collect/*`, `Appindex/*`
- **Media / cloud:** `Videoverify/*`, `ppt`/COS upload helper paths, `resource/appresource`
- **Telemetry:** `/datapoint/app`, `/datapoint/appcount` via point base URL and `X-app-token`

---

## 7. Unknowns / Gaps

- Exact business request/response schemas for non-robot endpoints were not individually decompiled; they are listed by exact path/constant.
- `bindRobot` helper has no observed caller.
- `RobotInfo` wrapper includes optional `robot_info` and `finish_guide` fields; exact server semantics are inferred from field names.
- Cloud robots may enforce token expiration; parser has explicit `result == 100` / `9999` login handling, but app-side refresh flow was not traced.
