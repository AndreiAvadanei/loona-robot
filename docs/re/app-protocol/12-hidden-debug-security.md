# 12 — Hidden Features, Debug Surfaces, and Security Posture

## 1. Hidden Login Debug Button

### 1.1 Layout evidence

`res/layout/activity_login.xml` (via `aapt2 dump xmltree`) contains:

```xml
<Button
    android:id="@+id/debug"
    android:visibility="2"          <!-- GONE -->
    android:text="Debug" ... />
```

### 1.2 Runtime visibility

`LoginActivity.initClick()` attaches a click listener (`LoginActivity$initClick$$inlined$setOnClickListener2$1`) that starts:

```text
com.keyitech.cutedogbot.debug.DebugActivity
```

`LoginActivity` also does:

```java
if (AppUtils.isDebugRelease(context)) {
    binding.debug.setVisibility(View.VISIBLE);   // 0
}
```

So in a normal release build the `Debug` button is hidden; when `isDebugRelease` is true it becomes visible and opens `DebugActivity`.

---

## 2. `DebugActivity` — Server/Config Debug Menu

### 2.1 Layout fields (`activity_debug.xml`)

Observed text/IDs include:

| Text / ID | Notes |
|---|---|
| `版本日期4.21上午17：50` | version/date label |
| `服务器列表` | cloud server list button |
| `blocky版本号` | blockly version |
| `切换编程服务器地址---当前是否是本地：` | local programming server toggle |
| `点击切换拍照debug，当前是否是debug` | `photoDebug` toggle |
| `region:cn`, `region:us`, `region:eu`, `region:nl` | region selectors |
| `当前Loona服务器为正式服务器` | robot server switch label |
| `重置注册表` | reset registry |
| `切换服务器` | server dialog title/button |

### 2.2 Server list / debug hosts

Strings include production and internal hosts:

- `https://bjloona.keyirobot.cn`
- `https://euloona.keyirobot.cn`
- `https://jploona.keyirobot.cn`
- `https://usloona.keyirobot.cn`
- `https://auloona.keyirobot.cn`
- `https://tsloona.keyirobot.cn`
- `https://meiguoloonatest.keyirobot.cn`
- `https://testing.keyirobot.cn`
- `https://mibao.coolphper.com`
- `https://mibaoliu.coolphper.com`
- `https://mibaowang.coolphper.com`
- `https://loonaweb.coolphper.com`

`ApiUrl` also exposes region constants (`liujian_region`, `laowang_region`, `test_region`, `ceshizong_region`, `us_test_region`, `zgy_region`).

### 2.3 Robot server switch via command `405`

`DebugActivity$initView$1.onNoDoubleClick()`:

- Requires `SocketManager.isConnect()`; otherwise toast `请先连接loona`.
- Reads `binding.switchLoonaServer.getText()`.
- If text equals `当前Loona服务器为正式服务器`, target host = `tsloona.keyirobot.cn`.
- Else target host = `usloona.keyirobot.cn`.
- Builds map `{"host": targetHost}`, serializes with `JsonTricks.getSimpleString`, calls `CommDataFactory.sendSwitchLoonaServer(json)`.
- `sendSwitchLoonaServer` sends command `405` + UTF-8 JSON. No response parser in `MonitorDeviceUtils`.
- UI strings: `服务器切换成功`, `服务器切换失败`, `当前Loona服务器为TS服务器`, `当前Loona服务器为正式服务器`.

### 2.4 `photoDebug` toggle

- `DebugActivity$initClick$$inlined$setOnClickListener2$1` calls `MmkvManager.setPhotoDebug(boolean)` and updates the `photoDebug` TextView.
- `photoDebug` is read across many classes (see [§3](#3-photodebug-hidden-test-mode)).

### 2.5 Local programming server toggle

Strings: `点击切换编程服务器地址---当前是否是本地`, `URL_GRAPHICAL_ONLINE = http://192.168.0.239/erdai/blockpy/index.html`, `URL_GRAPHICAL_ONLINE2 = http://192.168.0.237:8080`, `isBlocklyLocal` constant.

`DebugActivity` displays cloud storage bucket/region/server and blocky version; exact toggle behavior is in `DebugActivity` methods (strings `usTestUrl`, `zhanggaoyuanUrl`, `zhengshiCnUrl`, `zhengshiEuUrl`, `zhengshiJpUrl`, `zhengshiUsUrl`, `aozhouUrl`, etc.).

---

## 3. `photoDebug` Hidden Test Mode

`MmkvManager.getPhotoDebug()` is read by many classes. Groups:

### 3.1 Command/connection bypass

- `CommDataFactory.isBrainConnect()` returns true when `photoDebug` is true, even if socket is disconnected.
- `MonitorDeviceUtils.titleConnectBrainClick` checks it.
- `ControlRemoteNewViewModel.sendStartUpCommand` and `sendActionStartupCommand` return early when `photoDebug` is true.
- `BaseCurrencyGameActivity.isSockConnect` / click listener check it.
- `BaseRecordViewModel` photo/record methods check it (allow local test flows).
- `BaseRecordActivity.initRecord/onStopRecordCallback`, `VideoControlIntranetActivity`, `ControlIntranetActivity`, `ControlIntranetViewModel`, `FreedomCreationViewModel`, `BaseSteerWheelViewModel`, `ControlRemoteNewActivity`, `ControlToOpenActivity` check it.

### 3.2 Settings / UI bypass

- `GptSettingActivity`, `InitiativeListenActivity`, `LoonaVisionActivity` skip the normal `isConnect` / `BRAIN_MODEL != 18000` guard when `photoDebug` is true.
- `SettingRoBotFragment` checks `photoDebug` before opening hidden face/timbre dialogs.
- `AutoRechargeActivity` handlers and `RunPathPlanningActivity` check `photoDebug` to jump directly to local activities or send commands without connection checks.
- `LoonaProblemActivity`, `NetworkEnvironmentDiagnosisActivity`, `RobotCalibrationActivity`, `RobotIMUCalibrationActivity`, `GraphicalProgramActivity`, `GuideBaseActivity`, `NewGuide*`, `InnerWorldActivity` check it.

### 3.3 Games / photo

- `AppsFragment` dance/command paths check `photoDebug`.
- `PhotoRecordActivity` (`onCreate`), `newgamephoto` fragments (`AnswerBookFragment`, `DanGongFragment`, `FeedFragment`, `MagicFragment`, `TickleFragment`, `InnerWordOsRecordFragment`) and `BaseRecord*` check it.

> **Practical meaning:** `photoDebug` is a hidden local-test mode that suppresses normal connection/mode guards and lets parts of the app operate without a real robot connection. It is not a normal end-user feature.

---

## 4. `DeBugAllActivity` — Extended Debug Menu

Layout `activity_test_debug_all.xml` text labels include:

- `Debug模式`
- `当前服务器`
- `当前app版本`
- `当前图形化远程版本号`
- `切换服务器` (two labels)
- `当前图形化模式：`
- `点击切换图形化模式`
- `点击切换拍照模式：`
- `重置注册表`
- `日志分享`
- `读取日志`
- `删除本地日志`
- `测试搜索sn`
- `测试TCP和测试Ping`
- `进入新手引导`
- `重置新手引导`
- `Figma按钮测试`

`DeBugAllActivity` also toggles `photoDebug` and can launch `DebugActivity` and `TcpConnectActivity`/`TcpPingActivity`.

---

## 5. Debug TCP / Discovery Tools

Classes under `com.keyitech.cutedogbot.debug`:

| Class | Purpose (from code/strings) |
|---|---|
| `DebugActivity` | server list, server switch, photoDebug, local blockly config |
| `DeBugAllActivity` | extended debug toggles/logs/TCP tests |
| `DebugSocketManager` | copy of `SocketManager` with extra logging (`TAGGG`, `connect`, `disConnect`, `initSocketConnection`, `onSocketReadResponse`) |
| `TcpConnectActivity` | manual TCP connect/discovery diagnostics; logs `DebugDeviceUtils.TAG goConnect`, `did`, `ipv4` |
| `TcpPingActivity` | TCP ping UI (`ping`, `connect`, handlers) |
| `DebugNsdManagerUtil` | `_MII._tcp.` discovery with logging |
| `DebugRxDnssdUtil` | RxDNSSD browse diagnostics for `_MII._tcp.` |
| `TestUseActivity`, `DialogTestActivity`, `FigmaButtonTestActivity`, etc. | UI/flow test screens |

`DebugSocketManager` strings also include `123456`, `ssl/app_socket.bks`, `ssl/server_socket.bks`, `X509`, `TLS`, `connect  ApSN --> %s`, confirming same TLS material.

---

## 6. Exported Activities (No `android:permission`)

From decoded manifest, `android:exported="true"` with no permission:

- `setting.home.activity.InitiativeListenActivity`
- `setting.home.activity.GptSettingActivity`
- `setting.home.activity.LoonaNetworkPermissionActivity`
- `device.activity.ConnectLoonaWifiActivity`
- `game.chatgpt.activity.ChatGptCreateGameActivity`
- `game.chatgpt.activity.MyChatGptGameActivity`
- `game.chatgpt.activity.MyChatGptActivity`
- `setting.home.activity.LoonaProblemActivity`
- `setting.home.activity.RobotCalibrationActivity`
- `setting.home.activity.AutoRechargeActivity`
- `device.activity.HelpStepFiveActivity`
- `guide.NewGuideAnimationActivity`
- `guide.NewGuideFirstActivity`
- `device.activity.CheckRobotStatusActivity`
- `home.activity.SplashActivity`
- `home.activity.MainActivity2`
- `device.huawei.DefinedActivity`
- `gamephoto.video.activity.VideoWatchActivity`
- `guide.GuideTakePhotoActivity`
- `gamephoto.creative.ControlIntranetActivity`
- `gamephoto.VideoControlIntranetActivity`
- `setting.home.activity.RunPathPlanningActivity`
- `gamephoto.RunPathPlanningDemoActivity`
- `setting.home.activity.RobotIMUCalibrationActivity`

Notes:

- `SplashActivity` is the launcher activity (`MAIN`/`LAUNCHER` intent filter).
- Other exported activities have no intent filter in the manifest but can be started explicitly by component name (`adb shell am start -n com.keyitech.loona/<component>`).
- `ControlIntranetActivity` and `VideoControlIntranetActivity` are camera/control surfaces; `Custom` external launch could expose UI flows that assume normal app state.

---

## 7. Local AndServer Service (Port 23031)

Classes under `com.keyitech.cutedogbot.program.andserver`:

- `CoreService` — Android Service (`android:exported="false"`) that starts `com.yanzhenjie.andserver` web server.
- `ServerManager` — BroadcastReceiver in `GraphicalProgramActivity`; starts/stops `CoreService`.
- `DownController` / `DownControllerAdapter` — HTTP handlers.
- `ProgramNetUtils` — IPv4 helper.

### 7.1 Server configuration (OBSERVED — TLS wiring appears stubbed)

`CoreService` static constants:

```text
PORT = 23031
PROTOCOL_TYPE = "TLS"
KEYSTORE_TYPE = "BKS"
CERTIFICATE_FORMAT = "X509"
SERVER_PRI_KEY = "ssl/app_socket.bks"
TRUSTSTORE_PUB_KEY = "ssl/server_socket.bks"
SERVER_BKS_PASSWORD = "123456"
TRUSTSTORE_BKS_PASSWORD = "123456"
```

`CoreService.initSSL()` builds AndServer with:
- `port(23031)`
- `timeout(10, TimeUnit.SECONDS)`
- `sslSocketInitializer(new CoreService$$ExternalSyntheticLambda0())`
- `Server.ServerListener` callbacks broadcasting status.

**Important correction from deeper bytecode inspection:** `CoreService$$ExternalSyntheticLambda0.onCreated(SSLServerSocket)` calls `CoreService.lambda$initSSL$0`, which only logs `"该方法不写报错SSLServerSocket"` and returns. It does **not** call `getSLCCertification()` or set an `SSLContext` on the server socket. `getSLCCertification(Context)` exists and contains the BKS-loading/TLS code, but no caller was found in the inspected DEX. `GraphicalProgramActivity.onServerStart()` also builds a literal **`http://`** URL for port 23031. Therefore:

- The effective local server is most likely **plain HTTP**, matching the `http://` URL the app sends to the robot.
- The BKS/TLS code in `CoreService` is present but appears dead/stubbed in this build.
- An HTTPS server mode is not confirmed; runtime capture should verify the exact transport.

### 7.2 Routes

`DownControllerAdapter.<init>` registers:

| Method(s) | Path | Handler |
|---|---|---|
| `GET` | `/down/connection` and `/down/connection/` | `DownController.getConnection` |
| `HEAD`, `POST`, `GET` | `/down/downloadFile` and `/down/downloadFile/` | `DownController.downloadFile` |

`getConnection(HttpRequest)` returns a map:

```json
{
  "getLocalAddr": "...",
  "getLocalName": "...",
  "getLocalPort": 23031,
  "getRemoteAddr": "...",
  "getRemoteHost": "...",
  "getRemotePort": "..."
}
```

`downloadFile`:

- Looks up a file path/name (parameter/path handling in handler wrapper).
- Computes MD5 ETag, sets `ETag` and `Content-Disposition: attachment;filename=...`.
- Supports HTTP `Range` (`bytes=start-end`), `Content-Range`, `Accept-Ranges: bytes`.
- Copies requested range from source file to temp file `graphicsTmp.zip` (in cache dir), serves via `FileBody`.
- Used by `GraphicalProgramActivity` to serve graphical program zips locally.

> This is a local-only service (exported=false, started only via `startService` from the app; `http://<phone-ip>:23031` in the program flow), but it is an additional hidden API surface.

---

## 8. Security-Relevant Hardcoded Values

| Secret / setting | Value | Location |
|---|---|---|
| Cloud request signing secret | `<REDACTED_APK_SIGNING_SECRET>` | `ApiHelper.insetLanguage` |
| BKS password (client/server; dead/unused local AndServer TLS code) | `123456` | `SocketManager`, `CoreService`, `DebugSocketManager` |
| BKS assets | `assets/ssl/app_socket.bks`, `assets/ssl/server_socket.bks` | base APK |
| Cleartext permitted | `cleartextTrafficPermitted=true` | `res/xml/network_config.xml` |
| iOS arbitrary loads | `NSAllowsArbitraryLoads=true` | `Info.plist` |
| Local blockly endpoints | `http://192.168.0.239/erdai/blockpy/index.html`, `http://192.168.0.237:8080` | `Constant` |
| Debug hosts | `tsloona`, `meiguoloonatest`, `testing`, `mibao*` | `ApiUrl`, `DebugActivity` |
| Allow backup | `android:allowBackup=true` | manifest |
| Debug/verbose logging | `XLog`, `BuglyLog`, `CustomCrashUtil.uploadCrash` | throughout |

No user credentials or API keys beyond the signing secret/BKS password were recovered from the inspected code.

---

## 9. Legacy / Unused / Unknown Features

| Item | Status |
|---|---|
| `api/v1/robot/bindRobot` | Helper exists; no caller found |
| `_LoonaLocalNet._tcp` | iOS `Info.plist` only; Android uses `_MII._tcp` |
| `COMM_SUBPACKAGE = 401` / `SUIJIBBOX = 401` | constant only; no caller |
| `LOONAS_MODEL = 123456` | constant; likely test |
| `COMM_CURRENT_MODE_911..917` | constants; no explicit mode-4 handler branch |
| `CONTROL_REMOTE = 100901` | constant; no Java builder using it |
| `sendHabitCommand` | no Java caller; Flutter/raw likely |
| `sendQuizCommand` | no Java caller found |
| `UdpMultiCastManager` | alternate discovery; not used if normal Nsd path starts |
| `DebugActivity` `switchLoonaReset` | debug server reset label; exact action not fully traced |
| `DebugSocketManager` | separate debug implementation; not normal runtime transport |
