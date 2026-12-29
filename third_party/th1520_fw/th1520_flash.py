#!/usr/bin/env python3
"""
Exact clean-room implementation of stock th1520_update (1.2.82.MII_app @ 0x109ca50..0x109e708).
Flashes ONLY the application region (offset 0x40000..end) as "update_firmware.bin" via YMODEM-1K
at 115200 8N1 over /dev/ttyS3 after GPIO25 hardware reset. Bootloader (0x000000..0x03ffff) is untouched.
"""
import argparse
import os
import select
import struct
import sys
import termios
import time

SOH = 0x01
STX = 0x02
EOT = 0x04
ACK = 0x06
NAK = 0x15
CAN = 0x18
CRC_C = 0x43  # 'C'

APP_OFFSET = 0x40000
BAUD = termios.B115200
MAX_ERRORS = 50


def crc16_kermit(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc >> 1) ^ 0x8408) if (crc & 1) else (crc >> 1)
    return crc & 0xFFFF


def crc16_xmodem(data: bytes) -> int:
    """Exact match to th1520_update::Cal_CRC16 (0x109d310)."""
    crc = 0
    for b in data:
        crc ^= (b << 8)
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def verify_th1520_image(img: bytes) -> None:
    if len(img) <= APP_OFFSET + 0x200:
        raise ValueError(f"Image too small: {len(img)}")
    hdr = img[APP_OFFSET:APP_OFFSET + 0x200]
    magic, total_len, _, entry, _, n_sec = struct.unpack_from("<IIIIII", hdr, 0)
    if magic != 0x5AA5:
        raise ValueError(f"Bad app magic: {magic:#x}")
    if entry != 0x60000000 or not (1 <= n_sec <= 28):
        raise ValueError(f"Unexpected header: entry={entry:#x}, n_sec={n_sec}")
    hdr_crc_stored = struct.unpack_from("<H", hdr, 0x1FE)[0]
    hdr_crc_calc = crc16_kermit(hdr[:0x1FE])
    if hdr_crc_stored != hdr_crc_calc:
        raise ValueError(f"Header CRC mismatch: stored={hdr_crc_stored:#06x} calc={hdr_crc_calc:#06x}")
    cur = APP_OFFSET + 0x200
    for i in range(n_sec):
        off = 0x18 + i * 16
        sz, va, crc_stored, idx = struct.unpack_from("<IIHB", hdr, off)
        name = hdr[off + 11:off + 16].decode("ascii", "replace")
        sec_data = img[cur:cur + sz]
        if len(sec_data) != sz:
            raise ValueError(f"Truncated section {i} ({name})")
        crc_calc = crc16_kermit(sec_data)
        if crc_calc != crc_stored:
            raise ValueError(f"Section {i} ({name}) CRC mismatch: stored={crc_stored:#06x} calc={crc_calc:#06x}")
        cur += sz
    if cur != len(img):
        raise ValueError(f"End of sections {cur:#x} != file len {len(img):#x}")
    print(f"[verify] OK: {n_sec} sections + header CRC-16/KERMIT valid (app payload = {len(img) - APP_OFFSET} bytes)")


def gpio25_reset() -> None:
    """Exact match to th1520::reset() @ 0x1092030."""
    dir_path = "/sys/class/gpio/gpio25/direction"
    val_path = "/sys/class/gpio/gpio25/value"
    if not os.path.exists(dir_path):
        with open("/sys/class/gpio/export", "w") as f:
            f.write("25")
        time.sleep(0.05)
        with open(dir_path, "w") as f:
            f.write("out")
    with open(val_path, "w") as f:
        f.write("0")
    time.sleep(1.0)
    with open(val_path, "w") as f:
        f.write("1")
    time.sleep(0.1)


def open_uart(dev: str) -> int:
    fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    attrs = termios.tcgetattr(fd)
    attrs[0] = 0  # iflag
    attrs[1] = 0  # oflag
    attrs[2] = termios.CS8 | termios.CLOCAL | termios.CREAD  # cflag (8N1, no flow control)
    attrs[3] = 0  # lflag
    attrs[4] = BAUD
    attrs[5] = BAUD
    attrs[6][termios.VMIN] = 0
    attrs[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


def uart_write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    sent = 0
    while sent < len(data):
        _, w, _ = select.select([], [fd], [], 2.0)
        if not w:
            raise TimeoutError("UART write timeout")
        n = os.write(fd, view[sent:])
        sent += n
    termios.tcdrain(fd)


def uart_recv_byte(fd: int, timeout_ms: int) -> int:
    r, _, _ = select.select([fd], [], [], timeout_ms / 1000.0)
    if not r:
        return -1
    b = os.read(fd, 1)
    return b[0] if b else -1


def make_packet(seq: int, payload: bytes, use_1k: bool, pad_byte: int) -> bytes:
    size = 1024 if use_1k else 128
    hdr_byte = STX if use_1k else SOH
    assert len(payload) <= size
    body = payload + bytes([pad_byte]) * (size - len(payload))
    crc = crc16_xmodem(body)
    return bytes([hdr_byte, seq & 0xFF, (~seq) & 0xFF]) + body + struct.pack(">H", crc)


def ydm_transfer(fd: int, payload: bytes, filename: str = "update_firmware.bin") -> None:
    total = len(payload)
    # 1. Wait for 'C' sync from Taihang 2nd-boot (up to 500 * 100ms = 50s, matches 0x109dbc0)
    print("[ydm] Waiting for 'C' (0x43) from TH1520 bootloader...")
    synced = False
    for attempt in range(500):
        c = uart_recv_byte(fd, 100)
        if c == CRC_C:
            synced = True
            print(f"[ydm] Synced ('C' received after {attempt + 1} polls)")
            break
        elif c != -1 and attempt < 20:
            print(f"[ydm] rx byte before sync: {c:#04x}")
    if not synced:
        raise RuntimeError("TH1520 bootloader sync failed (never received 'C')")

    # 2. Packet 0: filename + NUL + decimal size + NUL + zero padding (128B SOH)
    meta = filename.encode("ascii") + b"\x00" + str(total).encode("ascii") + b"\x00"
    pkt0 = make_packet(0, meta, use_1k=False, pad_byte=0x00)
    print(f"[ydm] Sending header packet: {filename} ({total} bytes)")
    ok = False
    for err in range(MAX_ERRORS):
        uart_write_all(fd, pkt0)
        # Consume any queued 'C's up to ACK (matches 0x109ddcc..0x109de34)
        while True:
            r = uart_recv_byte(fd, 800)
            if r == ACK:
                # Consume trailing 'C' (matches 0x109e32c)
                c2 = uart_recv_byte(fd, 2000)
                print(f"[ydm] Header ACKed (next byte={hex(c2) if c2 >= 0 else -1})")
                ok = True
                break
            elif r == CRC_C:
                continue
            elif r == CAN:
                raise RuntimeError("Receiver aborted (CAN) on header packet")
            else:
                print(f"[ydm] Header retry {err + 1} (got {r})")
                break
        if ok:
            break
    if not ok:
        raise RuntimeError("Header packet failed after max retries")

    # 3. Data packets: 1024B STX while rem >= 1024, then 128B SOH when rem < 1024 (matches 0x109de98)
    offset = 0
    seq = 1
    t0 = time.monotonic()
    last_pct = -1
    while offset < total:
        rem = total - offset
        use_1k = rem >= 1024
        chunk_len = 1024 if use_1k else min(128, rem)
        pkt = make_packet(seq, payload[offset:offset + chunk_len], use_1k=use_1k, pad_byte=0x1A)
        acked = False
        for err in range(MAX_ERRORS):
            uart_write_all(fd, pkt)
            r = uart_recv_byte(fd, 2000)
            if r == ACK:
                acked = True
                break
            elif r == CAN:
                raise RuntimeError(f"Receiver sent CAN at offset {offset}")
            else:
                if err < 5:
                    print(f"[ydm] seq={seq & 0xFF} off={offset} retry {err + 1} (got {r})")
        if not acked:
            raise RuntimeError(f"Data packet failed at offset {offset}")
        offset += chunk_len
        seq = (seq + 1) & 0xFF
        pct = int(offset * 100 / total)
        if pct >= last_pct + 5 or offset == total:
            elapsed = time.monotonic() - t0
            rate = offset / max(elapsed, 0.001) / 1024.0
            print(f"[ydm] {pct:3d}% ({offset}/{total} B) {rate:.1f} KB/s ({elapsed:.1f}s)", flush=True)
            last_pct = pct

    # 4. EOT handshake: Bootloader sends NAK on EOT #1, then ACK + 'C' on EOT #2 (verified @ 0x602d5e25..0x602d5e58)
    print("[ydm] Sending EOT...")
    eot_ok = False
    got_c_after_eot = False
    for err in range(MAX_ERRORS):
        uart_write_all(fd, bytes([EOT]))
        r = uart_recv_byte(fd, 2000)
        print(f"[ydm] EOT try {err + 1} resp={hex(r) if r >= 0 else -1}")
        if r == ACK:
            eot_ok = True
            # Consume trailing 'C' (0x43) emitted right after ACK at 0x602d5e50
            c2 = uart_recv_byte(fd, 2000)
            print(f"[ydm] Post-EOT byte={hex(c2) if c2 >= 0 else -1}")
            got_c_after_eot = (c2 == CRC_C)
            break
        elif r == NAK:
            continue
        elif r == CAN:
            raise RuntimeError("Receiver sent CAN on EOT")
    if not eot_ok:
        raise RuntimeError("EOT not ACKed")

    # 5. Empty closing SOH packet (state=3 in bootloader): wait until ACK (0x06)!
    tail = make_packet(0, b"", use_1k=False, pad_byte=0x00)
    tail_ok = False
    for err in range(10):
        print(f"[ydm] Sending empty tail packet (try {err + 1})...")
        uart_write_all(fd, tail)
        while True:
            r = uart_recv_byte(fd, 3000)
            print(f"[ydm] Tail rx={hex(r) if r >= 0 else -1}")
            if r == ACK:
                tail_ok = True
                break
            elif r == CRC_C:
                continue
            else:
                break
        if tail_ok:
            break
    print(f"[ydm] Tail ACKed={tail_ok}. Waiting 6s for bootloader flash flush + auto-reboot...")
    t_wait = time.monotonic()
    while time.monotonic() - t_wait < 6.0:
        b = uart_recv_byte(fd, 200)
        if b >= 0:
            print(f"[ydm] post-finish t={time.monotonic()-t_wait:.2f}s rx={hex(b)}")
    print("[ydm] Transfer complete!")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image", help="Path to full 1.1.26.MII.th1520 image")
    ap.add_argument("--uart", default="/dev/ttyS3")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()

    with open(args.image, "rb") as f:
        img = f.read()
    verify_th1520_image(img)
    if args.verify_only:
        return 0

    fd = open_uart(args.uart)
    try:
        print("[reset] Hardware resetting TH1520 via gpio25 (LOW 1.0s -> HIGH 0.1s)...")
        gpio25_reset()
        ydm_transfer(fd, img[APP_OFFSET:], filename="update_firmware.bin")
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
