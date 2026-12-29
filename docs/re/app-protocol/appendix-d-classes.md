# Appendix D — Key Class and File Index

## 1. Robot Transport / Protocol

| Class | Purpose |
|---|---|
| `com.keyitech.cutedogbot.socket.SocketManager` | Singleton TCP/TLS transport; connect/disconnect; OkSocket options; response parse; event subjects |
| `SocketManager$4` | `SocketActionAdapter`: connection success/failure/disconnect/read/write callbacks |
| `SocketManager$1`, `$2`, `$3` | Handler / async bean callables |
| `SocketManager$CommandManageCallBack` | Queue callback logging |
| `com.keyitech.cutedogbot.socket.MyHeaderProtocol` | 4-byte header length/read protocol |
| `com.keyitech.cutedogbot.socket.CommQueueManageThread` | Priority queue for outgoing commands |
| `com.keyitech.cutedogbot.socket.SendCommThread` | Deque consumer calling `SocketManager.sendData` |
| `com.keyitech.cutedogbot.socket.CommDataFactory` | All robot command IDs and payload builders |
| `socket.bean.SendDataBean` | Outgoing bean; `parse()` creates frame |
| `socket.bean.ReceiveDataBean` | Incoming `{command, body, length}` |
| `socket.bean.PulseData` | Heartbeat frame `[4][2]` |
| `socket.bean.Publish` / `customize.ReceiveByteTypeContentBean` | Typed response bean `{commandTypeByte, commandContentByte}` |
| `utils.ByteUtils` | LE/BE int/long/short conversions |

## 2. Discovery / Provisioning / Session

| Class | Purpose |
|---|---|
| `utils.device.DeviceUtils` | `DeviceInfo` conversion, TXT parse, SHA-256 `did` check, socket connect |
| `utils.device.NsdManagerUtil` | NsdManager `_MII._tcp.` discovery |
| `utils.device.FindBonjourTool` | Alternative NsdManager helper |
| `utils.device.RxDnssdUtil` | RxDNSSD browse helper |
| `utils.UdpMultiCastManager` (+ `UdpMultiSend`, `UdpMultiReceive`, `SearchLoonaHostListener`, `SearchTestHostListener`) | UDP multicast discovery `239.168.1.16:9688` commands `888/889` |
| `utils.device.MonitorDeviceUtils` | Connection-state/data state machines, auth, init sequence, mode handling, version/update checks |
| `utils.device.CertificationBean` | Auth response `{res, sn, model}` |
| `utils.device.RobotSystemInfoBean` (+ `VoiceBean`) | GET_INFO response model |
| `utils.device.AskVersionBean` | Version response model |
| `utils.device.RobotSystemInfoBean` | settings/system info fields |
| `setting.account.bean.RobotInfoX` | Cloud robot info |
| `setting.account.bean.RobotInfo` | Cloud robot info wrapper `{list, robot_info, finish_guide}` |
| `device.viewmodel.RobotNetworkingViewModel` | Provisioning connect/7/scan_sn polling |
| `device.activity.RobotNetworkingActivity` | `sendWifiInfo`, AP checks, provisioning UI |
| `device.viewmodel.SetRobotWifiViewModel` | `/api/v1/user/cutebindapp` |
| `device.viewmodel.CheckRobotStatusViewModel` | robot info checks |
| `device.viewmodel.ChangeBindingViewModel` | `snIsBind`/`isallow` |
| `device.bean.CuteBindApp` | `{user_id, bind_token, timestamp}` |

## 3. Settings / Games / UI Logic

| Class | Purpose |
|---|---|
| `setting.home.viewmodel.SettingRbFgViewModel` | settings commands, calibration/IMU, robot name/userrobot, response handlers |
| `setting.home.viewmodel.AutoRechargeViewModel` | `100600/9`, `100600/20`, `102900` forwarding/state |
| `setting.home.viewmodel.BehaviorSettingViewModel` | `100600/13` |
| `setting.home.viewmodel.GptSettingViewModel` | `100600/14` |
| `setting.home.viewmodel.InitiativeListenViewModel` | `100600/12` |
| `setting.home.viewmodel.LoonaVisionViewModel` | `100600/18` |
| `setting.home.viewmodel.RestoreFactorySettingViewModel` | reset `100600/1`, unbind cloud |
| `setting.home.viewmodel.RobotCalibrationViewModel` | `101900` angle calibration responses |
| `setting.home.viewmodel.RobotIMUCalibrationViewModel` | `100300` IMU calibration responses |
| `setting.home.viewmodel.NetworkEnvironmentDiagnosisViewModel` | robotInfo/network diagnosis |
| `game.*.ViewModel/Model` | game mode senders and cloud score/task wrappers |
| `game.control.viewmodel.ControlRemoteNewViewModel` | remote control commands/responses |
| `game.control.kvsimpl.KvsUtilsImpl` | KVS WebRTC signaling/data channel |
| `game.control.agora.AgoraManager` | Agora RTC/RTM |
| `game.control.signaling.*` | signaling `Message`/`Event`, Tyrus WebSocket |
| `game.control.bean.ControlRemoteBean`, `AgoraBean`, `ControlKvsBean`, `ControlStsBean`, `SendStartVideoBean` | remote credentials and video payload |

## 4. Cloud

| Class | Purpose |
|---|---|
| `com.keyitech.cutedogbot.http.ApiHelper` | All cloud endpoint methods, request signing/param building |
| `com.mvvm.lib.http.ApiUrl` | Regional base URLs, COS hosts, server config mapping |
| `com.mvvm.lib.http.HttpManager` | Token/cookie, point tokens, request helpers |
| `com.mvvm.lib.parser.ResponseParser` | `BaseResponse` parse/validation |
| `com.mvvm.lib.base.response.BaseResponse` | `{code,result,msg,data,title,type,url}` |
| `com.mvvm.lib.base.response.SecureRequest` | `{app_token, arg}` |
| `com.keyitech.cutedogbot.skin.SkinManager` | skin listener used by Flutter manager |

## 5. Flutter Bridge

| Class | Purpose |
|---|---|
| `com.keyitech.cutedogbot.flutter.FlutterMessageChannelManager` | MethodChannel/JSON/Binary channels; send helpers; channel string table |
| `FlutterMessageChannelManager$MessageChannelListener` | Listener interface with no-op default methods |
| `FlutterMessageChannelManager$MessageChannelListener$DefaultImpls` | Default no-op implementations |
| `*Activity$initView$1`, `*Fragment$initMessageFlutter$2` | Per-screen listeners; raw byte forwarding and method handling |
| `SkillHomeActivity$JavaScriptInterface` | WebView `voiceCommand` JS bridge |
| `FlutterMessageChannelManager$$ExternalSyntheticLambda*` | Message-channel handler wiring |

## 6. Debug / Hidden

| Class | Purpose |
|---|---|
| `debug.DebugActivity` | server list, server switch, photoDebug, local blockly config |
| `debug.DeBugAllActivity` | extended debug menu, logs, TCP/Ping tests, guide resets |
| `debug.DebugSocketManager` | debug transport copy |
| `debug.TcpConnectActivity`, `TcpPingActivity` | manual TCP diagnostics |
| `debug.DebugNsdManagerUtil`, `DebugRxDnssdUtil` | mDNS debug tools |
| `account.login.LoginActivity` | hidden `Debug` button layout/logic |
| `program.andserver.CoreService`, `ServerManager`, `DownController`, `DownControllerAdapter` | local AndServer on port 23031, `/down/connection`, `/down/downloadFile` (observed `http://`; TLS code appears stubbed) |
| `gamephoto.creative.ControlIntranetActivity`, `gamephoto.VideoControlIntranetActivity` | exported intranet camera/control surfaces |
| `setting.home.activity.*` exported list | see [12-hidden-debug-security.md](12-hidden-debug-security.md) |

## 7. Graphical Programming

| Class / File | Purpose |
|---|---|
| `program.activity.GraphicalProgramActivity` | Hosts BlockPy `BridgeWebView`, builds `phoneUrl`/`mRootUrl`, starts/stops local server, handles `101200` responses, sends jump/exit commands |
| `program.viewmodel.GraphicalProgramViewModel` | Generates/packages `graphical.py`, `graphical.json`, `extend_fields.json`, media; sends `101200` sync/exit; controls server zip preview |
| `program.bean.GraphicalJsData` | Current program data model (`python_code`, `code_string`, `res`, `extend_fields`, `var_list`, `guiType`, `org_lan`, `win_height`) |
| `program.activity.GraphicalProgramActivity$JavaScriptInterface` | `AndroidInterface.nativeInject` bridge; receives JS callbacks |
| `program.andserver.CoreService` / `ServerManager` / `DownController` | Local port `23031` server serving `/down/connection` and `/down/downloadFile` |
| `assets/graphicalprogram/bac.zip` | BlockPy/Blockly front-end; contains `Blockly.Python` and custom Loona block generators in `973.bundle.js` |
| `assets/graphicalprogram/local_program.json` + sample zips | Legacy 2022 internal sample programs (`lonna_A`, `lonna_B`) using old `clicbot` format |
| `home.activity.SplashActivity` / `home.viewmodel.SplashViewModel` | `updateBlockly` / `downBlocklyZip` refresh `bac.zip` |
| `bac/blockpy/bundle.js` + `973.bundle.js` (inside `bac.zip`) | Blockly Python generator; emits `import module`, `def start():`, `module_obj = module.Module()`, and 33 `module_obj.*` robot APIs |
