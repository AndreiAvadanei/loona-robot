# 14 — Graphical Programming: `graphical.py` and Robot Execution

**Scope:** static analysis of the Android 3.0.1 APK, its bundled `assets/graphicalprogram/` files, the BlockPy/Blockly web editor, and the app-side protocol that delivers a program to the robot, plus live robot tests on 2026-12-25 (see §8). No phone or emulator was contacted.

**Evidence labels:** OBSERVED = in shipped APK/sample files or live robot responses; INFERRED = interpretation from app flow; UNKNOWN = requires further robot firmware/runtime testing.

---

## 1. Summary

- **`graphical.py` is generated on the phone by a Blockly Python generator**, not shipped as a fixed template for new programs.
- The current editor generates a Python file with:
  - `# coding=utf-8`
  - `import module` (plus any imports emitted by Blockly)
  - `def start():`
  - `module_obj = module.Module()` as the first body line
  - statements calling `module_obj.execute_*()` and `module_obj.percept_*()` plus normal Python control flow/variables/math/text.
- The phone packages `graphical.py`, `graphical.json`, `extend_fields.json`, and media files into a zip, serves it through a local AndServer on port `23031`, and sends command **`101200`** to the robot:
  1. `101200` + `LE32(1)` — enter graphical programming mode
  2. robot responds; app sends `101200` + `LE32(3)` + UTF-8 JSON `{"url":"<phone-url>/down/downloadFile?fileName=<zip>"}`
  3. robot responds with status; `0` means the app enters the executing state.
- **Live-confirmed 2026-12-25:** the robot downloads the zip from the URL, executes `graphical.py`, calls `start()`, and successfully runs `import module` / `module_obj = module.Module()`. The runtime is CPython **3.8.12** at `/usr/bin/python3`, launched from `/app/MII/1.5.22.MII/MII_python/main.py` (cwd `/app/MII/1.5.22.MII`) as **root (`uid=0`) with full capabilities**. Arbitrary Python and outbound LAN sockets execute (callback from robot `<ROBOT_IP>` to VM port `44444` sent `hello from robot graphical.py`). Physical actuator effects and exact sandbox/stop behavior still need operator/firmware inspection; see §6 and §8.

---

## 2. Bundled Graphical-Programming Assets (OBSERVED)

The base APK contains:

```text
assets/graphicalprogram/bac.zip                                         1,655,069 bytes
assets/graphicalprogram/2O6fb074c62a23c1cc398056b9eddb317c2d.zip          17,053 bytes
assets/graphicalprogram/WcFq5533c886eecda4e45348efd77a35c6cb.zip             788 bytes
assets/graphicalprogram/local_program.json                                   421 bytes
```

### 2.1 `bac.zip` — BlockPy/Blockly editor

`bac.zip` is the editor front-end, not a `graphical.py` template. Its entries include:

- `bac/blockpy/index.html` — page loaded into the graphical-program `BridgeWebView`
- `bac/blockpy/bundle.js` — 1,301,287-byte main bundle containing Blockly/Blockly.Python
- `bac/blockpy/973.bundle.js` — custom Loona blocks and Python code generators
- locale/chunk bundles (`101.bundle.js`, `102.bundle.js`, …)
- media under `bac/blockpy/scratch_program_media/` (`Happy.mp4`, `Sad.mp4`, `Tiger.aac`, etc.)
- images/CSS/fonts used by the block toolbox

There are **no `.py` files and no `graphical.json` files inside `bac.zip`**.

The app extracts `bac.zip` under the app file directory `program/` (`Constant.GRAPHICAL_LOCAL_HOME`). The WebView URL is:

```text
<GRAPHICAL_LOCAL_HOME>/bac/blockpy/index.html
```

`Constant.PATH_GRAPHICAL_LOCAL` is `.../program/bac/blockpy/index.html`. `SplashActivity.updateBlockly` / `SplashViewModel.downBlocklyZip` can download a replacement `bac.zip` from the cloud (`GRAPHICAL_LOCAL_HOME + "bac.zip"`, HTTP GET with the app's Cookie token) when the cloud's blockly version metadata changes. A debug constant also allows an online editor URL (`http://192.168.0.239/erdai/blockpy/index.html` / `http://192.168.0.237:8080`) and local-mode switches.

### 2.2 Bundled legacy program samples

`local_program.json` describes two internal sample programs:

```json
[
  {
    "gui_id": 0,
    "user_id": 0,
    "gui_name": "lonna_A",
    "source_path": "2O6fb074c62a23c1cc398056b9eddb317c2d.zip",
    "gui_create_time": 1660122013,
    "gui_update_time": 1660123630,
    "come_from": 0,
    "come_user_id": 0,
    "internal_gui": 2
  },
  {
    "gui_id": 1,
    "gui_name": "lonna_B",
    "source_path": "WcFq5533c886eecda4e45348efd77a35c6cb.zip",
    ...
  }
]
```

These samples are dated 2022-08-11 and use an **older format** than the current generator.

#### Sample 1 (`2O6fb...zip`) — old `clicbot` format

`graphical.json`:

```json
{
  "code_string": "<xml ...><block type=\"program_start\">...<block type=\"execute_min_radius_until\">...<block type=\"act_svg\">...",
  "model_id": 0,
  "org_lan": "en",
  "var_list": ["name"]
}
```

`graphical.py` (literal content):

```python

# coding=utf-8
import random
import sys
sys.path.append('/userdata/')
from clicbot import *
robot = Clicbot()
#开始程序
robot.execute_min_radius_until(+10°)robot.act_svg("../../source_tmp/1660122970.jpg")
robot.execute_play_recording_until("1660123005.aac", 1)
robot.execute_play_recording_until("1660123005.aac", 1)
robot.act_svg("../../source_tmp/1660122970.jpg")
,99
```

#### Sample 2 (`WcFq...zip`) — old `clicbot` format

`graphical.py`:

```python

# coding=utf-8
import random
import sys
sys.path.append('/userdata/')
from clicbot import *
robot = Clicbot()
#开始程序
"""
robot.percept_head_click(0)
"""
```

Observations:

- Both legacy samples append **`/userdata/`** to `sys.path`, then `from clicbot import *` and instantiate **`Clicbot()`**.
- Sample 1 is not valid, runnable Python as stored (`+10°`, two calls concatenated without newline, stray `,99`). These assets appear to be stale/internal seed data, not a reliable spec for current output.
- Sample 2 has a top-level block not attached to `program_start`, so the old generator wrapped it in a triple-quoted string/comment.
- Sample `graphical.json` contains workspace XML as `code_string`, plus `model_id`, `org_lan`, `var_list`. This differs from the current `GraphicalJsData` model, which has separate `python_code` and workspace/XML `code_string` fields.
- No `clicbot` string exists in the current BlockPy bundle except in these legacy sample `.py` files. The current generator uses **`import module`** and **`module.Module()`** instead.

---

## 3. Current `GraphicalJsData` Model

`com.keyitech.cutedogbot.program.bean.GraphicalJsData` fields (OBSERVED):

| Field | Type | Meaning in current flow |
|---|---|---|
| `code_string` | `String` | Serialized Blockly workspace (XML or JSON, depending on editor/version) |
| `python_code` | `String` | Generated Python source written to `graphical.py` |
| `res` | `List` | Media/resource references copied into the program bundle |
| `extend_fields` | `ExtendFieldsData` | Compatibility metadata, observed `{compatible: 2, oth: ""}` |
| `var_list` | `List` | Workspace variable list (e.g. `["name"]`) |
| `guiType` | `Integer` | UI/program type |
| `org_lan` | `String` | Original language |
| `win_height` | `double` | Editor window height |

`GraphicalProgramViewModel.localFileManage(GraphicalJsData, int)` writes the bundle:

1. Serializes the data to **`graphical.json`**.
2. Takes `GraphicalJsData.python_code` and applies two string replacements:
   - `act_skele_color_wocao` → `act_skele_color`
   - `../../source_tmp/` → `./`
3. Writes the result to **`graphical.py`**.
4. Writes **`extend_fields.json`**.
5. Copies media/resource files referenced by `res` (normalizing `../../source_tmp/` paths) into the same directory.
6. `compressFileZip(data, callback)` zips the directory; the resulting zip filename becomes `Constant.PROGRAM_PUBLISH_PATH`.

The zip is placed under `Constant.GRAPHICAL_MUTUAL_SOURCE` (an app file directory named `source_mutual` from the `program` local home).

---

## 4. How `graphical.py` Is Generated (OBSERVED, current `bundle.js`)

The JS bridge handler inside `bundle.js` receives a `runJsCallBack` message. When `jsType == 2` (save/preview/export path), it:

1. Serializes the Blockly workspace to JSON/XML for `code_string`.
2. Collects resource references from blocks (`implement_audio`, `implement_audio_until`, `implement_anim`, `implement_anim_until`, `implement_recorder`, `implement_recorder_until`, `implement_image`) for `res`.
3. Runs `Blockly.Python.workspaceToCode(workspace)`.
4. Rewrites the generated code:
   - starts with a header set containing `# coding=utf-8\n` and `import module\n`;
   - moves generated top-level `import ...` / `from ...` lines into the header;
   - normalizes commented lines;
   - indents every generated line by `Blockly.Python.INDENT` (two spaces);
   - prepends `module_obj = module.Module()\n` to the function body;
   - wraps everything in `def start():\n`;
   - if the workspace generates nothing, uses the Python generator's `PASS` output.
5. Returns a `GraphicalJsData` JSON with `code_string`, `python_code`, `var_list`, `res`, and `extend_fields`.

The effective result shape is:

```python
# coding=utf-8
import module
# plus imports emitted by Blockly blocks (e.g. random, math)

def start():
  module_obj = module.Module()
  # generated statements, indented under start()
```

The generator is **Blockly's standard Python generator** (`Blockly.Python`) plus custom Loona block generators defined mainly in `973.bundle.js`.

### 4.1 Custom robot APIs emitted by blocks

Across `973.bundle.js`, the generator emits these 33 `module_obj.*` method names (OBSERVED):

```text
execute_direction_distance
execute_direction_speed
execute_ear_angle
execute_ear_status
execute_head_angle
execute_min_radius
execute_play_recording
execute_radius_circle
execute_radius_run
execute_screen_animation
execute_setwheel_speed
execute_svg
execute_waist_angle

percept_camera_vision_angle
percept_camera_vision_location
percept_down
percept_down_up
percept_ear_angle
percept_head_caress
percept_head_pat
percept_head_waist_angle
percept_hear
percept_identify_facebody
percept_identify_gesture
percept_identify_persion
percept_obstacle_distance
percept_obstacle_for_distance
percept_operate_check_vision
percept_posture_normal
percept_up_with
percept_wheel_speed
play_audio
play_video
```

Example generated fragments from the custom generators:

```python
module_obj.percept_head_pat(0)
module_obj.percept_head_caress()
module_obj.execute_head_angle(<value>, True)
module_obj.execute_min_radius(<value>, True)
module_obj.percept_down_up()
```

The custom block set also includes standard control flow (`controls_if`, repeat/while loops, break/continue/wait), variables, math, logic, number/text, and robot-specific movement, animation, emotion, audio, image/recorder, and perception blocks.

### 4.2 Is arbitrary Python possible from the editor UI?

- No raw Python/exec/eval block was found in the inspected `bac.zip` bundles.
- `getFieldValue("TEXT")` occurrences are standard Blockly text-block generators that wrap/escape text using `quote_`/`multiline_quote_`; they are not raw code injection.
- Custom generators embed dropdown/numeric/expression values into fixed `module_obj.*` call templates.
- **However**, native code trusts the JSON `python_code` field sent from the WebView. If JavaScript running in that WebView (or an attacker able to invoke the JS bridge) sends a crafted `GraphicalJsData` with arbitrary `python_code`, the app writes it to `graphical.py` without validating that it came from the block generator. This is a separate trust-boundary issue; see [§7](#7-security-observations).

---

## 5. Delivery and Command Sequence (OBSERVED app side)

### 5.1 Local AndServer

Classes: `program.andserver.CoreService`, `ServerManager`, `DownController`, `DownControllerAdapter`.

`CoreService.initSSL()` builds AndServer with:

```text
port 23031
timeout(10, SECONDS)
sslSocketInitializer(new CoreService$$ExternalSyntheticLambda0())
listener(...)
```

**TLS wiring is stubbed in the observed bytecode:** `CoreService$$ExternalSyntheticLambda0.onCreated(SSLServerSocket)` calls `lambda$initSSL$0`, which only logs `"该方法不写报错SSLServerSocket"` and returns; it does not set an `SSLContext`. `getSLCCertification(Context)` exists and contains code to load:

```text
ssl/app_socket.bks       password 123456   -> KeyManagerFactory
ssl/server_socket.bks    password 123456   -> TrustManagerFactory
SSLContext("TLS")
```

but no caller of `getSLCCertification()` was found in the DEX. Combined with the literal `http://` URL below, the practical local server is most likely **plain HTTP**; the TLS code appears dead/stubbed in this build.

Routes:

| Method | Path | Handler |
|---|---|---|
| GET | `/down/connection` | `DownController.getConnection` |
| HEAD/POST/GET | `/down/downloadFile` | `DownController.downloadFile` |

`downloadFile` accepts a `Range` header, sets `Accept-Ranges: bytes`, `Content-Range: bytes start-end/total`, `Content-Disposition: attachment;filename=...`, and `ETag` based on MD5, copies the requested range to a temp file (`graphicsTmp.zip`), and returns it.

### 5.2 `phoneUrl` / `mRootUrl` construction

`GraphicalProgramActivity.onServerStart(String)` is called when the server starts. It reads `SocketManager.getLocalIp()` and `Constant.PROGRAM_PUBLISH_PATH`, then builds:

```text
phoneUrl = "http://" + localIp + ":" + 23031 + "/down/downloadFile?fileName="
mRootUrl = phoneUrl + Constant.PROGRAM_PUBLISH_PATH
```

**Observed discrepancy:** the URL literal is `http://`, while `CoreService` calls `sslSocketInitializer(...)`; however, the initializer lambda only logs and never sets an `SSLContext`, and `getSLCCertification()` has no caller. **Live-confirmed 2026-12-25:** the robot fetched `http://<VM>:23031/down/downloadFile?fileName=program.zip` using HEAD/Range/GET over plain HTTP, so the practical local transport is plain HTTP.

`onServerStart` then calls `sendJumpCommand()`. `GraphicalProgramActivity.sendJumpProgram()` ensures `ServerManager` is started (or restarted) before jumping.

### 5.3 Command `101200` flow

`CommDataFactory` builders:

```text
sendProgramCommand(int action)
  -> command 101200, payload LE32(action)

sendProgramSyncCommand(int type, String json)
  -> command 101200, payload LE32(type) || UTF8(json)
```

Flow inferred from `GraphicalProgramActivity.commandResult(byte[])` and `lambda$createObserver$9`:

1. App starts local server and builds `mRootUrl`.
2. `GraphicalProgramViewModel.sendJumpCommand()` sends `101200` + `LE32(1)`.
3. Robot responds with command `101200`; app parses body:
   - first LE int = response subtype
   - subtype `1`: reads a second LE int; `0` = success, nonzero = enter failure. On success and non-empty `PROGRAM_PUBLISH_PATH`, builds JSON `{"url": "<mRootUrl>"}` and calls `sendSyncDataCommand(json)` → `101200` + `LE32(3)` + JSON; sets a 20,000 ms handler timeout and `mIsStartProgram = true`.
   - subtype `2`: parses `ReceiveByteTypeContentBean`; reads JSON `error` field and logs `错误结果...`; leaves program state / dismisses loading.
   - subtype `3`: reads second LE int; `0` → `mIsExecuteProgram = true`, updates execution UI; nonzero → shows failure (`gui_download_false`), sets `mIsExecuteProgram = false`, stops local server.
4. Leaving program mode: `GraphicalProgramViewModel.sendExitCommand()` checks socket connection and sends `101200` + `LE32(2)`.

Additional observed handling in `GraphicalProgramActivity`:

- `ReceiveDataBean.command == 101200` dispatches to `commandResult(body)`.
- A top-level command `404` with body int `60000` (`0xEA60`) dismisses loading, logs `chatGpt中断游戏`, and changes the send/view state; this is a special interruption/error path.

**Live-confirmed 2026-12-25:** enter response subtype 1 with status **0 = success**; sync response subtype 3 with status **0 = success**; the robot later sent subtype 2 with body `{"error":""}` on program completion and/or immediately after `101200/2` exit. P0–P3 bundles were accepted and fetched.

### 5.4 Program bundle contents

After `localFileManage` + `compressFileZip`, the zip served by `/down/downloadFile?fileName=<zip>` contains:

```text
graphical.py            generated Python source (from GraphicalJsData.python_code)
graphical.json          serialized GraphicalJsData (code_string, python_code, var_list, res, ...)
extend_fields.json      compatibility metadata (e.g. compatible=2, oth="")
<media files>           copied image/audio/video resources referenced by blocks
```

The legacy sample zips show the same core layout (`graphical.py`, `graphical.json`, media), though their JSON and Python use the older `clicbot` format.

---

## 6. How the Robot Executes `graphical.py` (CONFIRMED LIVE 2026-12-25)

The APK contained no robot-side runtime, but live testing confirmed the execution path:

1. **Mode entry:** `101200/1` enters graphical-program mode; live robot answered subtype 1 with status `0` (success).
2. **Fetch:** `101200/3` with `{"url": ...}` causes the robot to download the zip from the supplied local HTTP URL. Live robot issued HEAD/Range/GET requests to `http://<VM>:23031/down/downloadFile?fileName=program.zip`.
3. **Unpack:** the robot extracts the zip containing `graphical.py`, `graphical.json`, `extend_fields.json`, and media. The exact unpack directory is still unknown; `/userdata` is a writable ext4 partition on `mmcblk0p15`.
4. **Entry point:** robot executes `graphical.py` and calls `start()`. Live callback test proved `# coding=utf-8`, `import module`, `module_obj = module.Module()`, and arbitrary Python code inside `start()` run.
5. **Robot API:** generated code calls `module_obj.*` methods (`execute_head_angle`, `execute_min_radius`, `execute_svg`, `percept_head_pat`, `play_audio`, etc.). `module.Module()` works on current firmware; the robot-side `module` library and method implementations were not in the APK.
6. **Runtime/privilege:** CPython `3.8.12` at `/usr/bin/python3`; process entry `/app/MII/1.5.22.MII/MII_python/main.py`, cwd `/app/MII/1.5.22.MII`; `uid=0(root)` with full capabilities. Linux `4.14.74` aarch64, glibc 2.17, BusyBox `1.29.2`, `/app`=`mmcblk0p13`, `/factory`=`mmcblk0p14`, `/userdata`=`mmcblk0p15`.
7. **Completion/exit:** sync response subtype 3 status `0` means download/execution accepted; on completion and/or exit the robot sends subtype 2 with body `{"error":""}`. `101200/2` is sent to exit program mode.
8. **Status/errors:** sync response subtype 3 with nonzero status produces the app-side download/execute failure path and stops the local server; error text may arrive in subtype 2.

**Live-confirmed capabilities:** arbitrary Python, outbound TCP sockets, and running a detached `/bin/sh` shell server (`examples/graphical_start_shell.py`) all worked; a persistent key-based SSH server on port `2222` is now installed and auto-starts at boot. Physical actuator effects (ear lights/audio/video/perception) still require human observation, and exact stop/cleanup/unpack semantics remain open.

---

## 7. Security Observations

1. **Trust boundary between WebView and native:** `GraphicalJsData.python_code` is accepted from the BlockPy WebView/bridge and written to `graphical.py` without validating that it was produced by the block generator. The WebView loads local blockpy files extracted from `bac.zip`; `SplashActivity`/`SplashViewModel` can refresh `bac.zip` from the cloud. If the WebView content or bridge is compromised, arbitrary Python can be sent through the normal program upload flow — live testing confirmed arbitrary Python runs on the robot.
2. **No raw-code blocks in current block set:** normal UI use emits structured `module_obj.*` calls and escaped Python literals; arbitrary Python is not directly selectable from the inspected editor bundle, but the native/WebView trust boundary above bypasses that restriction.
3. **Legacy `/userdata/` path (live-confirmed writable):** `/userdata` is a read-write ext4 partition (`mmcblk0p15`). The bundled legacy samples import from `/userdata/`; current bundles use `import module` / `module.Module()`. Because `graphical.py` runs as root, this is a persistence/code-loading surface (live tests installed a boot hook under `/etc/init.d` and `/userdata`).
4. **Local AndServer:** port `23031`, routes `/down/connection` and `/down/downloadFile`; `fileName` handling and Range support are implemented in `DownController`. Live robot fetched the program over **plain HTTP** (`http://<VM>:23031/...`), matching the literal URL and stubbed `CoreService` TLS initializer.
5. **Confirmed arbitrary shell/OS execution on robot:** `graphical.py` runs as `uid=0(root)` with full capabilities in CPython 3.8.12; live tests launched a detached `/bin/sh` server and installed a persistent OpenSSH server on port `2222`. There is still no direct fixed "shell command" command ID in the robot protocol; the path is arbitrary Python execution via `101200`.

---

## 8. Live Verification Results (2026-12-25)

Tested against real robot at `<ROBOT_IP>:9676` (firmware `1.0.72.MII.image`, app `1.2.82.MII.program`, TLSv1.3 mutual TLS, auth command `1` accepted with `guide=100`):

- `101200 + I32(1)` → robot responded `01 00 00 00 00 00 00 00` (subtype 1, status 0 = **success**).
- `101200 + I32(3) + UTF8({"url": "http://<HOST_IP>:23031/down/downloadFile?fileName=program.zip"})` → robot responded `03 00 00 00 00 00 00 00` (subtype 3, status 0 = **success**).
- Robot contacted the local HTTP server from `<ROBOT_IP>` with: `HEAD` (200) ×2, `GET` with `Range` (206), `HEAD` (200) ×2, `GET` (200). Tested with no-op (784 bytes), ear-light (941 bytes), complex (1044 bytes, robot and resource), and media bundles (98,107 bytes with `Cow.aac` + `Happy.mp4`).
- Robot later sent `101200` subtype `2` with body `02 00 00 00 7b 22 65 72 72 6f 72 22 3a 22 22 7d` (`{"error":""}`), observed ~2.5–7s after sync (program completion) and/or immediately after exit.
- `101200 + I32(2)` exit was accepted; robot returned mode changes and continued operating normally.
- **Execution proof (outbound socket callback):** an uploaded `graphical.py` with `socket.create_connection(("<HOST_IP>", 44444), timeout=5.0)` connected from robot `<ROBOT_IP>` to a local `nc` listener and sent `hello from robot graphical.py\n`. This confirms `start()` is invoked, `import module` / `module.Module()` works, and the robot Python runtime has socket/outbound network access.
- **Robot OS/runtime inventory (second callback):** hostname `loona`, Linux `4.14.74` aarch64 (`#5 SMP PREEMPT Tue Dec 16 17:01:00 CST 2025`), glibc 2.17, BusyBox `1.29.2`; Python `3.8.12` at `/usr/bin/python3`; entry `/app/MII/1.5.22.MII/MII_python/main.py`, cwd `/app/MII/1.5.22.MII`; `uid=0(root)` with full capabilities; rootfs ext4 rw; `/app`=`mmcblk0p13`, `/factory`=`mmcblk0p14`, `/userdata`=`mmcblk0p15`; listeners `9676`, `9679`, `13579`, `24680`, `49152`, `5555` (`adbd`), `5037` (localhost); Android-style `/init.rc` boot.
- **Remote access:** a root `/bin/sh` server was started via `graphical.py` on port `44445`; the unauthenticated hook was then removed and the port closed, leaving dormant `/etc/init.d/loona_shell` and `/userdata/loona_shell_server.py`. Daily access is now key-based OpenSSH `7.8p1` on port `2222` (`/etc/ssh/sshd_config_loona_lab`, `/home/root/.ssh/authorized_keys`, `/etc/init.d/loona_sshd` + appinit hook); verified auto-start after `/bin/busybox reboot -f`. `/sbin/reboot` is a vendor wrapper that kills `MII_app`; use `sync; /bin/busybox reboot -f` for test reboots. See `17-graphical-testing-playbook.md` §8.2–8.3.
- mDNS discovery did not find the robot from the `<HOST_SUBNET>` VM network; cloud last-known IP `<ROBOT_IP>` and manual `--host` worked. Direct HTTP from robot to VM on port 23031 worked across the routed network.

**Still requires human observation:** whether ear lights/audio/video physically changed (P1–P3 logs confirm upload, fetch, and status 0, but visual/audio confirmation needs the operator), and P4 perception requires patting the robot's head. Shell/OS access is now confirmed via arbitrary Python/root SSH.

## 9. Open Questions / Verification Plan

1. ~~Capture robot-side response bytes for `101200` subtype 1/3 and confirm status semantics.~~ **Resolved 2026-12-25:** subtype 1 status 0 = success; subtype 3 status 0 = success.
2. ~~Observe whether the robot contacts `http://<phone>:23031` or `https://`...~~ **Resolved 2026-12-25:** robot fetched `http://<VM>:23031/down/downloadFile?...` with HEAD/GET and Range on plain HTTP.
3. Unpack path: `start()` invocation and arbitrary Python execution are confirmed; exact unpack directory/cleanup semantics still unknown (inspect via SSH).
4. ~~Custom `GraphicalJsData` execution / extra imports~~ **Resolved 2026-12-25:** arbitrary Python, `socket`, and root shell execution confirmed. Physical actuator effects still need operator observation.
5. ~~Inspect robot firmware~~ **Access now available:** SSH on port `2222` and `/app`, `/factory`, `/userdata` partitions; `module`/`clicbot` library, runner, and sandbox can be inspected directly.
6. Test remaining `module_obj.percept_*`/`execute_*` methods and physical P1–P4 effects with an operator.

---

## 10. Related Documents

- [12-hidden-debug-security.md](12-hidden-debug-security.md) — local AndServer, BKS/TLS, debug surfaces.
- [08-control-remote.md](08-control-remote.md) — normal robot motion/action control commands.
- [05-command-reference.md](05-command-reference.md) — all `CommDataFactory` builders, including `101200`.
- [07-games-modes-interactions.md](07-games-modes-interactions.md) — game/program mode context.
- `17-graphical-testing-playbook.md` — full Blockly→Python call catalog and step-by-step test plan with example PoCs.
