# 15 — Robot Firmware/ADB Access Lead (External, Unverified)

**Status: CONFIRMED STATICALLY; LIVE LISTENER CONFIRMED, STOCK-CLIENT FLOW UNTESTED.** Live robot testing on 2026-12-25 confirmed an `adbd` listener on `0.0.0.0:5555` (plus `13579`, `24680`, `49152`), and root access to the robot was obtained through graphical Python execution and a subsequently installed OpenSSH server on port `2222`. A subsequent static analysis of the extracted `adbd` confirmed the vendor public-key-content comparison path. No live ADB authentication exchange has yet been completed, so interoperability with a stock host `adb` client remains unverified.

## 1. Claim Recorded

Reported claim:

> “There is vendor access via ADB, which works not with a key, but by a simple comparison of the key’s contents. I created this utility when I accidentally bricked my phone. ADB allows you to unbrick it because it works before the main firmware application loads.”

Two interpretations are possible:

1. **Robot-side firmware access:** the Loona robot brain exposes an ADB interface (USB-C or Wi-Fi port 5555 on some firmware) and a vendor/recovery service authenticates by comparing key contents rather than verifying an RSA signature.
2. **Phone-side vendor recovery:** the claim refers to an Android phone vendor recovery/unbrick utility, not to Loona firmware. In that case it is a general technique and does not establish anything about Loona.

## 2. What the Phone-App Artifacts Show

Checked in the Android 3.0.1 and iOS 3.0.0 apps:

- No `adb`, `adbd`, `adb_keys`, `authorized_keys`, `fastboot`, USB-debugging, or vendor-key comparison code in the decompiled app classes or Dart/Flutter strings.
- No Bluetooth/BLE permissions or APIs; robot transport is TCP/TLS (`9676` normal, `9677` provisioning), UDP discovery (`9688`), and the local AndServer API (`23031`).
- No ADB-related Android permission or manifest component in the decoded manifest.

Therefore the phone apps do **not** document or implement the claimed ADB/vendor access. Any such mechanism would live in the **robot firmware/recovery environment**, which is not present in `loona.ipa` or `Loona_3.0.1_APKPure.xapk`.

## 3. How the Claim Maps to Known ADB Mechanics

### 3.1 Standard ADB authentication

Normal Android ADB authentication is challenge/response:

1. Host connects and requests authentication.
2. Device sends a random token.
3. Host signs the token with its RSA private key.
4. Device verifies the signature against authorized public keys (for example entries derived from `adb_keys` / vendor key configuration).

No private key is sent to the device; possession of the public key string alone is not meant to be sufficient.

### 3.2 What a “simple comparison of the key’s contents” would mean

If a vendor implementation instead compares the key’s bytes/string against a stored value—or accepts a key file by content equality—without checking a signature over the ADB token, it is a **weaker custom authentication check**. In that case:

- copying the expected public-key content (or the expected key string/token) may be enough to pass;
- this is a firmware/recovery implementation issue, not normal AOSP ADB behavior;
- to confirm it, one must inspect the utility/binary or capture the ADB authentication exchange on the target device.

### 3.3 “Works before the main firmware application loads”

This is consistent with an early-boot recovery/initramfs `adbd` or fastboot environment: early-boot services can run even when the main app or root filesystem fails to boot, so ADB/fastboot can be used to repair partitions or restore software. That explains why an ADB-based unbrick path could work when the normal OS app does not.

## 4. Publicly Reported Loona-Side Information (External, Unverified)

Publicly available community reports (not verified by this workspace) include:

- Loona hardware is reported to be based on a Horizon Robotics Journey 3 / Rockchip-class platform, with Linux/Android-adjacent firmware.
- A community repository (`sandraschi/loona-mcp`) claims live USB-C or Wi-Fi ADB access to Loona firmware and ADB on port `5555`, plus separate binary protocol ports (`13579`/`24680`/`49152`) and mTLS on `9676`.
- An Indiegogo GPLv3 comment thread reports that Loona’s image can be reflashed with Horizon Hobot tooling via fastboot or ADB, but that the vendor key required to pass hardware checks/reflash was not published.
- Public sources do **not** publish a Loona vendor key or a documented ADB key-content comparison implementation.

These points are external context only; do not treat them as verified Loona firmware facts without direct firmware/device evidence.

### External references

- Indiegogo PetBot Loona comments (GPLv3 / Horizon Journey 3 / ADB & fastboot discussion): https://www.indiegogo.com/en/projects/jianboyang/petbot-loona-a-pet-robot-friend-with-chatgpt/comments
- `sandraschi/loona-mcp` (unverified community hardware/ADB toolkit): https://github.com/sandraschi/loona-mcp
- `exekias/project_loona` (community protocol reimplementation): https://github.com/exekias/project_loona

## 5. What Would Be Needed to Verify or Use This Lead

1. **The utility itself** — path, script, binary, or repository. Static analysis can show exactly what it compares and what protocol it speaks.
2. **An ADB handshake trace** — `adb devices`, `adb connect <robot-ip>:5555`, and a USB/Wi-Fi capture while the vendor key file is provided.
3. **The key material / expected key file** — public key contents, filename, format, and where it would be stored on the target.
4. **Target firmware / boot stage** — whether the ADB service runs in normal boot, recovery, initramfs, or fastboot, and whether it is exposed only on USB-C, Wi-Fi, or both.
5. **Authorization** — test only on a robot/phone you own or are authorized to recover.

If confirmed, an early-boot ADB shell on the robot would allow direct inspection of:

- the actual robot firmware binary that parses commands `1`–`100600`;
- files backing `RobotSystemInfoBean`, OTA, auto-recharge, and language/voice settings;
- exact semantics of currently opaque game/control responses and unobserved command IDs (`102000`, `102100`, `102200`, `102500`, `111300`–`111303`);
- implementation of the local `23031` program download/execution flow (including whether `graphical.py` is executed by a Python runtime).

This would resolve most of the UNKNOWN items in `13-verification-gaps.md`.

## 6. Live Update (2026-12-25)

Live testing against robot `<ROBOT_IP>:9676` (firmware `1.0.72.MII.image`, app `1.2.82.MII.program`) confirmed:

- **Listeners:** `9676` (mTLS protocol), `9679`, `13579`, `24680`, `49152`, `5555` (`adbd` on `0.0.0.0`), `5037` (localhost). The community-reported protocol ports `13579`/`24680`/`49152` and ADB port `5555` exist as listeners; actual ADB authorization/vendor-key behavior was not exercised.
- **OS/runtime:** hostname `loona`, Linux `4.14.74` aarch64, glibc 2.17, BusyBox `1.29.2`; Python `3.8.12` at `/usr/bin/python3`; entry `/app/MII/1.5.22.MII/MII_python/main.py`; cwd `/app/MII/1.5.22.MII`; `uid=0(root)` full capabilities; `/app`=`mmcblk0p13`, `/factory`=`mmcblk0p14`, `/userdata`=`mmcblk0p15`; Android-style `/init.rc` boot.
- **Root access obtained without vendor ADB key:** uploaded `graphical.py` runs arbitrary Python as root (`101200` flow); live tests started a detached `/bin/sh` shell server and installed persistent key-based OpenSSH `7.8p1` on port `2222` (`ssh loona`). The unauthenticated `44445` shell hook was removed/closed; dormant `/etc/init.d/loona_shell` and `/userdata/loona_shell_server.py` remain. `/sbin/reboot` is a vendor wrapper that kills `MII_app`; use `sync; /bin/busybox reboot -f` for test reboots.
- **Firmware/flow inspection now possible:** `/app/MII/1.5.22.MII`, `/factory`, `/userdata` and `module.py`/`module.Module()` runtime can be inspected over SSH; the graphical-program unpack path/runner and other unknown command semantics can now be resolved directly.

The vendor-key/ADB authentication claim was subsequently confirmed by static analysis; root access via graphical Python did not validate that claim. See §7.

## 7. Static `adbd` Analysis (2026-12-25)

Target: `system/rootfs/usr/bin/adbd`, SHA-256 `4b90de80185fbf6645ff944cbe93d4078447ed253bae0216888a8a33a8d13c59`, stripped ARM64 PIE, built from Android-tools 4.2.2 with vendor modifications.

### Observed startup and transport behavior

- `/init.rc` declares the `adbd` service; `/etc/init.d/usbsel.sh` sets `adbd.start=1`, and `/etc/init.d/adbd` configures the USB FunctionFS gadget before launching `/usr/bin/adbd`.
- The daemon entry point calls its main routine in server mode with smart-socket port `5037`; USB-capable startup also calls the local transport initializer with `0x15b3` = `5555`. This matches the previously observed `5037` loopback and `5555` all-interface listeners. Remote ADB clients should target `5555`, not `5037`.
- Startup sets the authentication-enabled global unconditionally. A fresh unauthenticated connection is sent an `AUTH TOKEN` challenge.
- Evidence: `ev_e8b525723c4368d8f2c6d3a11e8846c372ca10c48261034032d0a190bf3043ca`, `ev_b5fed0c179cf97df41aa31fed81a41d8f4c0db54450d414ec05c6cb2079ed171`, `ev_97a9db5d4f82e5764d5982787aef0881fbc4daf4e63f80825d35bc5ce51dba66`, `ev_95f484099fea9de5820f30bb3624c812a81b11e753b65816aed321c082f34f0f`.

### Observed authentication paths

1. **`AUTH SIGN` / signed token:** requires a 256-byte signature and loops through loaded RSA keys using `RSA_verify`. The loader checks exactly `/adb_keys` and `/data/misc/adb/adb_keys`; neither file exists in the extracted rootfs. Runtime-created files remain possible. Evidence: `ev_db9f4057edc4ee4a5e33edf13a7a403e9b148cbd3b38af03883e389551e7caf4`, `ev_14fbbbb78b4727b19425d699c80f4a91296060f91e69ea1109df70c9f49c364a`.
2. **`AUTH RSAPUBLICKEY` / vendor fallback:** calls the vendor `adb_auth_confirm_key` routine. That routine reads the first line of `$ADBD_RSA_KEY_FILE` (default `/etc/adbkey.pub`) and accepts when `strcmp(client_supplied_text, stored_first_line) == 0`. This path does not verify a signature or prove possession of the corresponding private key. Evidence: `ev_63ad26e98a185b5f7e4ac572ca9b6db8cfe2bc8f59ad6a73bc0e21d03dbb2dfe`, `ev_95f484099fea9de5820f30bb3624c812a81b11e753b65816aed321c082f34f0f`.

The shipped `/etc/adbkey.pub` is a single ADB public-key line labelled `developer@bionic`. `/etc/profile.d/adbd.sh` also exports `ADBD_RSA_AUTH_ENABLE=1`, but that variable name does not occur in the analyzed daemon's string inventory; only `ADBD_RSA_KEY_FILE` was observed. Therefore the enable variable has no demonstrated effect on this binary.

The daemon contains a secondary `login with "adb shell auth" to continue.` message, and `/usr/bin/adb_auth.sh` implements a separate password/marker mechanism using `/tmp/.adb_auth_verified`. Whether the current live shell flow reaches this gate was not tested.

### Connection implications

- A stock `adb connect <robot-ip>:5555` can reach the daemon, but an arbitrary newly generated key is expected to remain `unauthorized`: no signed-auth key files were present, and the client's own public key will not match the vendor line.
- An isolated host ADB home can retain a generated private key while using a copy of the firmware public-key line as `adbkey.pub`. This is the most promising way to make an unmodified stock client eventually exercise its normal `AUTH RSAPUBLICKEY` fallback, but it is **not live-confirmed**. Do not overwrite an existing `~/.android` keypair.
- For an Internet connection, use a VPN or SSH tunnel; do not expose TCP `5555` directly. Authentication still applies inside the tunnel.

Overview evidence: `ev_58a401a34e90cb3c402ac3751518a31af261ec09f66dfa1f680cf6c0671f2181`. Full saved overview: `sessions/`.

## 8. Current Conclusion

- **Phone-app evidence:** no ADB/vendor-key mechanism exists in the XAPK/IPA.
- **Firmware evidence:** ADB listener `5555`, normal signed-token code, and the claimed custom public-key-content comparison path are confirmed statically. The signed path has no authorized-key files in the extracted rootfs.
- **Remaining unknown:** a live handshake must verify stock-client behavior and any secondary shell-auth gate. The robot's saved address `<ROBOT_IP>` was unreachable during this analysis.
- **Remote administration:** prefer the existing key-based SSH service on port `2222`; use an SSH tunnel when ADB-specific tools are required.
