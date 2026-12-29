# 03 — Transport, Framing, Heartbeat, and Connection Lifecycle

## 1. Connection Parameters

| Item | Value | Source |
|---|---|---|
| Normal robot host | mDNS `serviceHost` / UDP sender IP / cached `RobotInfoX.last_local_ip` | `DeviceUtils`, `MonitorDeviceUtils` |
| Normal port | `9676` | mDNS `servicePort`, `Constant.TCP_PORT`, cached-path hardcode |
| Provisioning host | `192.168.14.1` default AP IP | `Constant.DEFT_IP`, `MmkvManager.getApIP()` |
| Provisioning port | `9677` | `RobotNetworkingViewModel.configureNetConnect()` |
| Connect timeout | 10 s from discovery/provisioning; 3 s cached-IP path | `DeviceUtils.connectSocket`, `ipConnectTcp` |
| Transport protocol | TCP over TLS | `SocketManager.initSocketConnection` |
| Library | OkSocket (`com.xuhao.didi.socket`) with custom `MyHeaderProtocol` | `SocketManager` |
| Read byte order | `LITTLE_ENDIAN` | `OkSocketOptions.Builder.setReadByteOrder` |
| Pulse frequency | 5000 ms | `setPulseFrequency(5000)` |
| Pulse feed lost times | 3 | `setPulseFeedLoseTimes(3)` |
| Write package bytes | 1024 | `setWritePackageBytes(1024)` |
| Read package bytes | 1024 | `setReadPackageBytes(1024)` |
| Max read data | 100 MB | `setMaxReadDataMB(100)` |
| Reconnect manager | `NoneReconnect` | `setReconnectionManager(new NoneReconnect())` |
| Idle timeout | 15000 ms | `SocketManager$4.onPulseSend` |

### 1.1 TLS / mutual authentication

`SocketManager.getSSLCertifcation(Context)`:

```java
KeyStore client = KeyStore.getInstance("BKS");
KeyStore server = KeyStore.getInstance("BKS");
client.load(assets.open("ssl/app_socket.bks"), "123456".toCharArray());
server.load(assets.open("ssl/server_socket.bks"), "123456".toCharArray());

SSLContext ctx = SSLContext.getInstance("TLS");
TrustManagerFactory tmf = TrustManagerFactory.getInstance("X509");
KeyManagerFactory kmf = KeyManagerFactory.getInstance("X509");
tmf.init(server);          // server_socket.bks is the trust store
kmf.init(client, "123456".toCharArray());
ctx.init(kmf.getKeyManagers(), tmf.getTrustManagers(), new SecureRandom());
return ctx.getSocketFactory();
```

- `ssl/app_socket.bks` = client key material.
- `ssl/server_socket.bks` = robot server trust store.
- Both BKS files are present under `assets/ssl/` in the base APK.
- The same BKS setup is reused by the local AndServer service (`CoreService`, port 23031).

### 1.2 Connection lifecycle

`SocketManager.initSocketConnection(host, port, timeoutSeconds)` sets:

- `connectIp`, `connectPort`, `socketConnectTimeOut`
- `ConnectionInfo(host, Integer.parseInt(port))`
- OkSocket options with custom `SSLSocketFactory`, `NoneReconnect`, `MyHeaderProtocol`, `LITTLE_ENDIAN`, pulse 5000 ms, pulse feed lost 3, read/write 1024, max read 100 MB, connect timeout

`SocketManager.connect()` opens OkSocket with `ConnectionInfo` and registers `SocketManager$4` as the `SocketActionAdapter`.

`SocketManager.disConnect()` / `recycle()` disconnects and unregisters the receiver.

---

## 2. Frame Format

All normal robot application traffic uses the same inner frame:

```text
+-----------------------+-------------------------+-------------------------+
| length: uint32 LE     | command: uint32 LE      | payload: N bytes        |
+-----------------------+-------------------------+-------------------------+
```

For normal frames:

```text
length = 4 + payload.length
body   = LE32(command) || payload
frame  = LE32(length) || body
```

All multi-byte integer fields are little-endian (`ByteUtils.intToBytes`, `shortToBytes`, `bytesToInt`, `bytesToShort`). Strings and JSON are UTF-8 unless a method explicitly uses `Charset.defaultCharset()` (Android default is UTF-8).

### 2.1 `MyHeaderProtocol`

`MyHeaderProtocol implements IReaderProtocol`:

- `getHeaderLength()` returns `4`.
- `getBodyLength(byte[] header, ByteOrder order)`:
  - Copies the first 4 bytes.
  - If passed `order` is `BIG_ENDIAN`, uses `ByteUtils.bytesToInt2`.
  - Otherwise uses `ByteUtils.bytesToInt` (little-endian).
- Because `SocketManager` sets `setReadByteOrder(ByteOrder.LITTLE_ENDIAN)`, the length prefix is decoded little-endian.

### 2.2 `SendDataBean` constructors / fields

Fields:

| Field | Type | Meaning |
|---|---|---|
| `command` | int | Robot command ID (or `-1` when using raw `type != 0` mode) |
| `body` | byte[] | Payload bytes |
| `length` | int | `body.length` (set by constructors; for command mode `parse()` computes 4 + length) |
| `type` | int | `0` = normal command frame; non-zero = raw inner-body frame |

Constructors observed:

| Constructor | Sets |
|---|---|
| `SendDataBean()` private | `command=-1`, `length=0`, `type=0` |
| `SendDataBean(int command)` | `command`, `length=0`, `type=0` |
| `SendDataBean(int command, byte[] body)` | `command`, `body`, `length=body.length`, `type=0` |
| `SendDataBean(int command, String body)` | Converts string via `Charset.defaultCharset()`, then `command+body` |
| `SendDataBean(byte[] body, int type)` | `command=-1`, `body`, `length=0` (note: `length` stays 0), `type` |

### 2.3 `SendDataBean.parse()` exact behavior

**If `type == 0`:**

```java
cmd = ByteUtils.intToBytes(command);           // 4-byte LE
combined = new byte[cmd.length + length];       // length == body.length
System.arraycopy(cmd, 0, combined, 0, 4);
if (body != null) System.arraycopy(body, 0, combined, 4, body.length);

ByteBuffer buf = ByteBuffer.allocate(combined.length + 4).order(LITTLE_ENDIAN);
buf.putInt(combined.length);                  // length prefix = 4 + body.length
buf.put(combined);
return buf.array();
```

**If `type != 0`:**

```java
ByteBuffer buf = ByteBuffer.allocate(body.length + 4).order(LITTLE_ENDIAN);
buf.putInt(body.length);                     // prefix = body.length (body already starts with command)
buf.put(body);
return buf.array();
```

**Important distinction:**

- Normal command frame: prefix counts the 4-byte command + payload.
- Raw `type=1` frame: caller supplies `[4-byte LE command][payload]`; prefix is `body.length`, which equals `4 + payload.length`.

`parseByteBuffer()` produces the same bytes as a `ByteBuffer` (used by WebRTC data-channel send in `KvsUtilsImpl`).

### 2.4 Receive path and `ReceiveDataBean`

`SocketManager$4.onSocketReadResponse(ConnectionInfo, String, OriginalData)`:

1. `headBytes = data.getHeadBytes()` (4 bytes)
2. Copies to a 4-byte buffer and calls `ByteUtils.bytesToInt(...)` -> `headLength`
3. `bodyBytes = data.getBodyBytes()`
4. Copies first 4 bytes of `bodyBytes` to a buffer -> `ByteUtils.bytesToInt(...)` -> `command`
5. Copies `bodyBytes[4:]` -> `payload`
6. Calls `SocketManager.responseParse(command, payload, headLength, 4)`

`responseParse(int command, byte[] payload, int headLength, int headerLen)`:

- If `command != 2`, logs `command : <command>`.
- Updates `oldSystemTime = System.currentTimeMillis()`.
- If `command == 2`, returns (heartbeat response, never emitted).
- If `headLength == payload.length + 4`, creates `new ReceiveDataBean(command, payload)` and emits it on `EVENT_SOCKET_RECEIVE_DATA` (`PublishSubject<ReceiveDataBean>`).

`ReceiveDataBean` fields:

| Field | Type | Meaning |
|---|---|---|
| `command` | int | Command ID from inner frame |
| `body` | byte[] | Payload after command |
| `length` | int | Body length / metadata (constructor uses body bytes) |

`MonitorDeviceUtils.monitorDeviceData()` returns:

```text
SocketManager.getSocketReceiveDataEvent()
    .observeOn(AndroidSchedulers.mainThread())
```

Subscribers get `ReceiveDataBean` on the Android main thread.

### 2.5 Heartbeat and timeout

`PulseData.parse()`:

```text
ByteBuffer.allocate(8).order(LITTLE_ENDIAN)
  .putInt(4)
  .putInt(2)
  .array()
```

Exact bytes: `04 00 00 00 02 00 00 00`.

On `onSocketConnectionSuccess`:

- Starts `CommQueueManageThread` and `SendCommThread` with `SocketManager.mSendDataDeque`.
- Calls `mManager.getPulseManager().setPulseSendable(new PulseData()).pulse()`.

`SocketManager.sendData(SendDataBean bean)`:

```text
if mManager != null && mManager.isConnect():
    if bean.command != 2:
        mManager.send(bean)
    else:
        mManager.getPulseManager().feed()
```

`SocketManager$4.onPulseSend(...)`:

- If `System.currentTimeMillis() - oldSystemTime` exceeds 15000 ms:
  - Logs `心跳包超时主动断开连接...`
  - Uploads crash marker and calls `disConnect()`
- Otherwise calls `getPulseManager().feed()` again.

`SendCommThread` also exists and reads queued `SendDataBean`s from `mDataDeque`, calling `SocketManager.sendData(bean)`. It increments a `currentIndex` short for non-command-2 frames (the value appears unused elsewhere; likely legacy/debug).

### 2.6 Send queue and priorities

`CommQueueManageThread` fields:

- `mDataDeque` — blocking deque shared with `SendCommThread`
- `mImmediateAsyncQueue` — `LinkedBlockingDeque`
- `mSequenceAsyncQueue` — `LinkedBlockingDeque`
- `sendDataCreateExecutor` — single-thread executor to run async `Callable<SendDataBean>` creators
- `mCallBack` — `CommandManageCallBack` with `onCreateSendDataSuccess` / `onCreateSendDataFail`

Priority constants from `CommDataFactory`:

| Value | Name | Sync (`addDataSync`) | Async (`addDataAsync`) |
|---:|---|---|---|
| `-2` | `PRIORITY_IMMEDIATE` | `mDataDeque.addFirst(bean)` | submit callable to immediate queue, ahead of sequence |
| `-1` | `PRIORITY_COVER` | clear sequence queue and data deque, then `addFirst(bean)` | clear queues then add callable to sequence queue |
| `0` (default) | `PRIORITY_SEQUENCE` | `mDataDeque.addLast(bean)` | add callable to sequence queue |

`run()` loop:

1. If immediate queue has size > 0: submit/take callable, `Future.get()`, callback, add result to front of `mDataDeque`.
2. Else if sequence queue has size > 0: submit/take callable, callback, add result to back of `mDataDeque`.
3. On interrupt/error, shuts down executor and clears queues.

Standard `CommDataFactory` builders use `SocketManager.addDataSync(bean)` (which delegates with default priority `0`).

---

## 3. Connection-State Events

`SocketManager.EVENT_SOCKET_STATE` emits integers:

| Value | Source in `SocketManager$4` | Meaning |
|---:|---|---|
| `1` | `onSocketConnectionSuccess` | Socket connected |
| `2` | `onSocketConnectionFailed` | Connection failed |
| `3` | `onSocketDisconnection` when `exception == null` | App normal disconnect |
| `4` | `onSocketDisconnection` with non-null exception not matching normal server disconnect | Abnormal disconnect |
| `6` | `onSocketDisconnection` with `ReadException` / message `"this socket is disconnected by server"` | Robot-side normal disconnect |

`MonitorDeviceUtils.monitorDeviceConnectState()` exposes this event stream. `MonitorDeviceUtils.disposableConnectState()` handles it.

On state `1`:

- `osTextStateChange = OSTYPEZERO`.
- If `isSwitchLoonaConnect == 1` and `BRAIN_MODEL != 14000`, calls `startAuthentication()`.
- For provisioning (`BRAIN_MODEL = 14000`), the normal auth path is not invoked.

On state `2`:

- If `isSwitchLoonaConnect == 1` and `BRAIN_MODEL != 14000`, calls `connectPoint(100)`.
- If cached IP path conditions match, shows connection-failure toast; otherwise proceeds to fallback/UI handling.

On states `3`, `4`, `6`, `MonitorDeviceUtils` shows disconnect dialogs or exits active game/program/photo screens depending on top activity. State `6` is treated as robot-side normal disconnect; state `4` as abnormal.

### 3.1 Socket success setup details

`onSocketConnectionSuccess` also:

- Removes all handler callbacks/messages.
- Sets `oldSystemTime = System.currentTimeMillis()`.
- Emits `EVENT_SOCKET_STATE(1)`.
- Creates `CommQueueManageThread` and `SendCommThread`.
- Starts both threads.
- Installs `PulseData` and starts pulsing.

### 3.2 Socket failure details

`onSocketConnectionFailed`:

- Clears app contrast version and resets `BRAIN_OS_ID = ""`, `BRAIN_ELECTRICITY = 0`, `GPT_MESSAGE = null`.
- If `BRAIN_MODEL != 14000`, sets `BRAIN_MODEL = 0`.
- Calls `yuanchengCeShiTcp(message)` on failure (spawns a thread; likely a remote diagnostic ping/connect test).
- Emits `EVENT_SOCKET_STATE(2)`.

---

## 4. Byte-Order Reference

| Method | Endianness | Notes |
|---|---|---|
| `ByteUtils.intToBytes(int)` | little-endian | bytes[0]=LSB, bytes[3]=MSB |
| `ByteUtils.intToBytes2(int)` | big-endian | bytes[0]=MSB, bytes[3]=LSB |
| `ByteUtils.shortToBytes(short)` | little-endian | bytes[0]=LSB, bytes[1]=MSB |
| `ByteUtils.shortToBytes2(short)` | big-endian | bytes[0]=MSB, bytes[1]=LSB |
| `ByteUtils.bytesToInt(byte[], off)` | little-endian | used by framing and most payload readers |
| `ByteUtils.bytesToInt2(byte[], off)` | big-endian | used only if `MyHeaderProtocol` gets BIG_ENDIAN order |
| `ByteUtils.bytesToShort(byte[], off)` | little-endian | used for battery and command 7 status |
| `ByteUtils.bytesToLong(byte[], off)` | little-endian | |
| `ByteUtils.longToBytes(long)` | big-endian | Shifts value by 56..0 so bytes[0]=MSB, bytes[7]=LSB |
