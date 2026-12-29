"""Zero-dependency Annex-B H.264 -> Fragmented MP4 (fMP4 / ISO-BMFF) live muxer.

Designed for Python 3.8 standard library on Loona's Horizon X3M AArch64 SoC:
reads raw H.264 Annex-B packets from ``loona-perceptiond``'s hardware VENC
Unix domain socket (``/tmp/loona_cam_h264.sock``) and outputs standards-compliant
ISO-BMFF init (``ftyp`` + ``moov``) and media (``moof`` + ``mdat``) fragments
playable directly in browser MSE ``<video>`` elements (Chrome, Safari, Firefox)
and ffplay/VLC.
"""

from __future__ import annotations

import socket
import struct
from typing import Dict, Iterator, List, Optional, Tuple


_PKT_HDR = struct.Struct("<IQB")  # payload_len, pts_us, flags


def split_annexb_nals(data: bytes) -> List[bytes]:
    """Split Annex-B bitstream (00 00 01 / 00 00 00 01) into raw NAL payloads."""
    n = len(data)
    starts: List[Tuple[int, int]] = []  # (sc_start, payload_start)
    i = 0
    while i + 3 <= n:
        if data[i] == 0 and data[i + 1] == 0:
            if data[i + 2] == 1:
                starts.append((i, i + 3))
                i += 3
                continue
            if i + 4 <= n and data[i + 2] == 0 and data[i + 3] == 1:
                starts.append((i, i + 4))
                i += 4
                continue
        i += 1
    out: List[bytes] = []
    for idx, (_, pstart) in enumerate(starts):
        pend = starts[idx + 1][0] if idx + 1 < len(starts) else n
        while pend > pstart and data[pend - 1] == 0:
            # Keep single trailing zero bytes that are part of RBSP; only trim extra start-code padding
            if pend - 1 >= pstart + 1 and data[pend - 2] == 0:
                pend -= 1
            else:
                break
        if pend > pstart:
            out.append(data[pstart:pend])
    return out


def _rbsp_from_nal(nal: bytes) -> bytes:
    """Remove H.264 emulation-prevention bytes (00 00 03 -> 00 00)."""
    out = bytearray()
    n = len(nal)
    i = 0
    while i < n:
        if i + 2 < n and nal[i] == 0 and nal[i + 1] == 0 and nal[i + 2] == 3:
            out.append(0)
            out.append(0)
            i += 3
        else:
            out.append(nal[i])
            i += 1
    return bytes(out)


class _BitReader:
    def __init__(self, data: bytes):
        self._data = data
        self._bit_pos = 0
        self._bit_len = len(data) * 8

    def read_bits(self, count: int) -> int:
        if count <= 0:
            return 0
        if self._bit_pos + count > self._bit_len:
            raise EOFError("SPS truncated")
        val = 0
        for _ in range(count):
            byte_i = self._bit_pos >> 3
            bit_i = 7 - (self._bit_pos & 7)
            val = (val << 1) | ((self._data[byte_i] >> bit_i) & 1)
            self._bit_pos += 1
        return val

    def read_ue(self) -> int:
        zeros = 0
        while self.read_bits(1) == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("invalid Exp-Golomb code")
        if zeros == 0:
            return 0
        return ((1 << zeros) - 1) + self.read_bits(zeros)

    def read_se(self) -> int:
        v = self.read_ue()
        return (v + 1) >> 1 if (v & 1) else -(v >> 1)


def parse_sps(sps_nal: bytes, default_width: int = 800, default_height: int = 600) -> Dict[str, int]:
    """Parse profile/level/dimensions from a raw H.264 SPS NAL unit."""
    if len(sps_nal) < 4:
        return {
            "profile_idc": 66,
            "constraint_flags": 0xC0,
            "level_idc": 31,
            "width": default_width,
            "height": default_height,
        }
    rbsp = _rbsp_from_nal(sps_nal[1:])  # skip 1-byte NAL header
    profile_idc = rbsp[0]
    constraint_flags = rbsp[1]
    level_idc = rbsp[2]
    width = default_width
    height = default_height
    try:
        br = _BitReader(rbsp[3:])
        _sps_id = br.read_ue()
        chroma_format_idc = 1
        if profile_idc in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134):
            chroma_format_idc = br.read_ue()
            if chroma_format_idc == 3:
                br.read_bits(1)  # separate_colour_plane_flag
            br.read_ue()  # bit_depth_luma_minus8
            br.read_ue()  # bit_depth_chroma_minus8
            br.read_bits(1)  # qpprime_y_zero_transform_bypass_flag
            if br.read_bits(1):  # seq_scaling_matrix_present_flag
                cnt = 8 if chroma_format_idc != 3 else 12
                for i in range(cnt):
                    if br.read_bits(1):
                        size = 16 if i < 6 else 64
                        last_scale = 8
                        next_scale = 8
                        for _ in range(size):
                            if next_scale != 0:
                                delta = br.read_se()
                                next_scale = (last_scale + delta + 256) % 256
                            last_scale = next_scale if next_scale != 0 else last_scale
        br.read_ue()  # log2_max_frame_num_minus4
        poc_type = br.read_ue()
        if poc_type == 0:
            br.read_ue()  # log2_max_pic_order_cnt_lsb_minus4
        elif poc_type == 1:
            br.read_bits(1)
            br.read_se()
            br.read_se()
            num_ref = br.read_ue()
            for _ in range(num_ref):
                br.read_se()
        br.read_ue()  # max_num_ref_frames
        br.read_bits(1)  # gaps_in_frame_num_value_allowed_flag
        pic_w_mbs = br.read_ue() + 1
        pic_h_map_units = br.read_ue() + 1
        frame_mbs_only = br.read_bits(1)
        if not frame_mbs_only:
            br.read_bits(1)
        br.read_bits(1)  # direct_8x8_inference_flag
        crop_l = crop_r = crop_t = crop_b = 0
        if br.read_bits(1):  # frame_cropping_flag
            crop_l = br.read_ue()
            crop_r = br.read_ue()
            crop_t = br.read_ue()
            crop_b = br.read_ue()
        sub_w = 2 if chroma_format_idc in (1, 2) else 1
        sub_h = 2 if chroma_format_idc == 1 else 1
        crop_unit_x = sub_w
        crop_unit_y = sub_h * (2 - frame_mbs_only)
        w = pic_w_mbs * 16 - (crop_l + crop_r) * crop_unit_x
        h = (2 - frame_mbs_only) * pic_h_map_units * 16 - (crop_t + crop_b) * crop_unit_y
        if 64 <= w <= 4096 and 64 <= h <= 4096:
            width = w
            height = h
    except Exception:
        pass
    return {
        "profile_idc": int(profile_idc),
        "constraint_flags": int(constraint_flags),
        "level_idc": int(level_idc),
        "width": int(width),
        "height": int(height),
    }


def _box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _full_box(box_type: bytes, version: int, flags: int, payload: bytes) -> bytes:
    vf = ((version & 0xFF) << 24) | (flags & 0xFFFFFF)
    return _box(box_type, struct.pack(">I", vf) + payload)


def build_init_segment(sps: bytes, pps: bytes, timescale: int = 90000) -> bytes:
    """Build ISO-BMFF initialization segment (ftyp + moov) for H.264 MSE playback."""
    info = parse_sps(sps)
    w = info["width"]
    h = info["height"]
    profile = info["profile_idc"]
    compat = info["constraint_flags"]
    level = info["level_idc"]

    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 0x200) + b"isomiso5avc1mp41")

    # mvhd (v0): creation(4), mod(4), timescale(4), duration(4), rate(4), vol(2), res(10), matrix(36), predef(24), next_id(4)
    matrix = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
    mvhd = _full_box(
        b"mvhd",
        0,
        0,
        struct.pack(">IIII", 0, 0, timescale, 0)
        + struct.pack(">IH", 0x00010000, 0x0100)
        + (b"\x00" * 10)
        + matrix
        + (b"\x00" * 24)
        + struct.pack(">I", 2),
    )

    # tkhd (v0, flags=3: enabled + in_movie)
    tkhd = _full_box(
        b"tkhd",
        0,
        3,
        struct.pack(">IIIII", 0, 0, 1, 0, 0)
        + (b"\x00" * 8)
        + struct.pack(">HHHH", 0, 0, 0, 0)
        + matrix
        + struct.pack(">II", w << 16, h << 16),
    )

    mdhd = _full_box(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, timescale, 0, 0x55C4, 0))
    hdlr = _full_box(b"hdlr", 0, 0, struct.pack(">I4sIII", 0, b"vide", 0, 0, 0) + b"LoonaH264\x00")
    vmhd = _full_box(b"vmhd", 0, 1, struct.pack(">HHHH", 0, 0, 0, 0))
    url_box = _full_box(b"url ", 0, 1, b"")
    dref = _full_box(b"dref", 0, 0, struct.pack(">I", 1) + url_box)
    dinf = _box(b"dinf", dref)

    avcc_payload = (
        struct.pack(">BBBBBBH", 1, profile, compat, level, 0xFF, 0xE1, len(sps))
        + sps
        + struct.pack(">BH", 1, len(pps))
        + pps
    )
    avcc = _box(b"avcC", avcc_payload)
    compressor = b"\x00" * 32
    avc1_payload = (
        (b"\x00" * 6)
        + struct.pack(">H", 1)
        + (b"\x00" * 16)
        + struct.pack(">HHIIIH", w, h, 0x00480000, 0x00480000, 0, 1)
        + compressor
        + struct.pack(">Hh", 0x0018, -1)
        + avcc
    )
    avc1 = _box(b"avc1", avc1_payload)
    stsd = _full_box(b"stsd", 0, 0, struct.pack(">I", 1) + avc1)
    stts = _full_box(b"stts", 0, 0, struct.pack(">I", 0))
    stsc = _full_box(b"stsc", 0, 0, struct.pack(">I", 0))
    stsz = _full_box(b"stsz", 0, 0, struct.pack(">II", 0, 0))
    stco = _full_box(b"stco", 0, 0, struct.pack(">I", 0))
    stbl = _box(b"stbl", stsd + stts + stsc + stsz + stco)
    minf = _box(b"minf", vmhd + dinf + stbl)
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    trak = _box(b"trak", tkhd + mdia)

    trex = _full_box(b"trex", 0, 0, struct.pack(">IIIII", 1, 1, 0, 0, 0))
    mvex = _box(b"mvex", trex)
    moov = _box(b"moov", mvhd + trak + mvex)
    return ftyp + moov


def build_media_segment(
    avcc_sample: bytes,
    sequence_number: int,
    base_decode_time: int,
    duration: int,
    is_keyframe: bool,
) -> bytes:
    """Build a single-frame low-latency ISO-BMFF fragment (moof + mdat)."""
    mfhd = _full_box(b"mfhd", 0, 0, struct.pack(">I", sequence_number))
    # tfhd flags: 0x020000 (default-base-is-moof)
    tfhd = _full_box(b"tfhd", 0, 0x020000, struct.pack(">I", 1))
    # tfdt v1 (64-bit baseMediaDecodeTime)
    tfdt = _full_box(b"tfdt", 1, 0, struct.pack(">Q", max(0, int(base_decode_time))))

    sample_flags = 0x02000000 if is_keyframe else 0x01010000
    # trun flags: data_offset(0x001) | duration(0x100) | size(0x200) | flags(0x400) = 0x000701
    # Compute exact data_offset = len(moof) + 8 (mdat header).
    # moof = 8 + len(mfhd) + 8 + len(tfhd) + len(tfdt) + len(trun)
    # trun = 12 (full_box) + 4 (count) + 4 (data_offset) + 12 (duration, size, flags) = 32 bytes
    trun_len = 32
    moof_len = 8 + len(mfhd) + 8 + len(tfhd) + len(tfdt) + trun_len
    data_offset = moof_len + 8
    trun = _full_box(
        b"trun",
        0,
        0x000701,
        struct.pack(">IiIII", 1, data_offset, max(1, int(duration)), len(avcc_sample), sample_flags),
    )
    traf = _box(b"traf", tfhd + tfdt + trun)
    moof = _box(b"moof", mfhd + traf)
    mdat = _box(b"mdat", avcc_sample)
    return moof + mdat


class Fmp4Muxer:
    """Stateful Annex-B H.264 -> live fMP4 chunk generator."""

    def __init__(self, timescale: int = 90000, default_fps: int = 20):
        self.timescale = int(timescale)
        self.default_dur = max(1, int(round(self.timescale / max(1, int(default_fps)))))
        self.sps: Optional[bytes] = None
        self.pps: Optional[bytes] = None
        self.init_sent = False
        self.seen_idr = False
        self.seq = 1
        self._last_pts_us: Optional[int] = None
        self._next_dts: int = 0
        self.mime_codec: str = "avc1.42c01f"
        self.width: int = 800
        self.height: int = 600

    def feed_annexb(self, annexb: bytes, pts_us: Optional[int] = None) -> List[bytes]:
        nals = split_annexb_nals(annexb)
        if not nals:
            return []
        slices: List[bytes] = []
        is_key = False
        params_changed = False
        for nal in nals:
            nt = nal[0] & 0x1F
            if nt == 7:
                if nal != self.sps:
                    self.sps = nal
                    params_changed = True
            elif nt == 8:
                if nal != self.pps:
                    self.pps = nal
                    params_changed = True
            elif nt == 5:
                is_key = True
                slices.append(nal)
            elif nt == 1:
                slices.append(nal)
            elif nt in (6, 9):
                # Skip SEI / AUD to keep browser MSE packets clean and tiny
                continue
        out: List[bytes] = []
        if self.sps and self.pps and (not self.init_sent or params_changed):
            info = parse_sps(self.sps)
            self.width = info["width"]
            self.height = info["height"]
            self.mime_codec = (
                f"avc1.{info['profile_idc']:02x}{info['constraint_flags']:02x}{info['level_idc']:02x}"
            )
            if not self.init_sent:
                out.append(build_init_segment(self.sps, self.pps, timescale=self.timescale))
                self.init_sent = True
        if not self.init_sent or not slices:
            return out
        if not self.seen_idr:
            if not is_key:
                return out
            self.seen_idr = True
        avcc = b"".join(struct.pack(">I", len(n)) + n for n in slices)
        if pts_us is not None:
            pts_i = int(pts_us)
            if self._last_pts_us is None:
                dur = self.default_dur
            else:
                delta_ticks = ((pts_i - self._last_pts_us) * self.timescale) // 1_000_000
                min_dur = max(1, self.timescale // 60)
                max_dur = max(self.default_dur, self.timescale // 2)
                dur = max(min_dur, min(max_dur, delta_ticks)) if delta_ticks > 0 else self.default_dur
            self._last_pts_us = pts_i
        else:
            dur = self.default_dur
        dts = self._next_dts
        self._next_dts += dur
        out.append(build_media_segment(avcc, self.seq, dts, dur, is_key))
        self.seq += 1
        return out


def _recv_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def iter_h264_socket_packets(
    sock_path: str,
    *,
    connect_timeout: float = 3.0,
    read_timeout: float = 5.0,
) -> Iterator[Tuple[int, int, bytes]]:
    """Connect to perceptiond's H.264 AF_UNIX broadcaster and yield (pts_us, flags, annexb)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(connect_timeout)
    try:
        s.connect(sock_path)
        s.settimeout(read_timeout)
        while True:
            hdr = _recv_exact(s, _PKT_HDR.size)
            if hdr is None:
                break
            plen, pts_us, flags = _PKT_HDR.unpack(hdr)
            if plen == 0 or plen > (8 * 1024 * 1024):
                break
            payload = _recv_exact(s, plen)
            if payload is None:
                break
            yield int(pts_us), int(flags), payload
    finally:
        try:
            s.close()
        except OSError:
            pass
