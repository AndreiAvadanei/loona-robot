#include "loona_hal/display_player.hpp"
#include "loona_hal/face_theme_engine.hpp"
#include "loona_hal/rotating_logger.hpp"
#include "loona_hal/lpc54113_client.hpp"
#include "loona_hal/sysfs_hw.hpp"
#include "loona_hal/txt_script.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <dlfcn.h>
#include <fcntl.h>
#include <memory>
#include <mutex>
#include <thread>
#include <unistd.h>

#if defined(__aarch64__)
#include <arm_neon.h>
#endif

#ifdef __linux__
#include <linux/fb.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#endif

#ifdef LOONA_HAVE_AV
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/channel_layout.h>
#include <libavutil/imgutils.h>
#include <libswresample/swresample.h>
#include <libswscale/swscale.h>
}
#endif

#ifdef LOONA_HAVE_ALSA
#include <alsa/asoundlib.h>
#endif

namespace loona_hal {

namespace {

constexpr int kSrcW = 320;
constexpr int kSrcH = 256;
constexpr int kDstW = 256;
constexpr int kDstH = 320;
constexpr size_t kNv12Bytes = static_cast<size_t>(kSrcW) * kSrcH * 3 / 2; // 122,880 (0x1e000)

#ifdef __linux__
// Exact HB_VOT configuration structs from 1.2.82.MII_app .rodata
// (verified at 0x13fabe8, 0x13fac20, 0x13fac88, 0x13faca8)
constexpr uint32_t kVotPubAttr[14] = {
    0x108080, 0, 22, 0xd1436e, 220, 220, 60, 10, 30, 5, 0, 240, 320, 0
};
constexpr uint32_t kVotVideoLayerAttr[26] = {
    240, 320, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0
};
constexpr uint32_t kVotChnAttr[8] = {
    2, 256, 320, 0, 0, 256, 320, 0
};
constexpr uint32_t kVotChnCrop[2] = {
    240, 320
};
#endif

struct VotFrameInfo {
    void* addr;
    void* addr1;
    uint32_t size;
    uint32_t pad;
};

inline uint8_t clamp_u8(int v) {
    return static_cast<uint8_t>(v < 0 ? 0 : (v > 255 ? 255 : v));
}

#if defined(__aarch64__)
// 8x8 Y-plane CW90 block transpose using pure AArch64 NEON register instructions.
// Loads rows (y0+7) down to (y0+0) so standard 8x8 transpose produces exact CW90 rotation
// into dst_x in [dst_w_vis - 8 - y0 .. dst_w_vis - 1 - y0].
inline void neon_rotate_y_block_8x8(const uint8_t* src_y, int y_stride,
                                    int x0, int y0, uint8_t* dst_y,
                                    int dst_w_vis = kDstW) {
    const uint8_t* base = src_y + static_cast<ptrdiff_t>(y0) * y_stride + x0;
    const uint8x8_t a0 = vld1_u8(base + static_cast<ptrdiff_t>(7) * y_stride);
    const uint8x8_t a1 = vld1_u8(base + static_cast<ptrdiff_t>(6) * y_stride);
    const uint8x8_t a2 = vld1_u8(base + static_cast<ptrdiff_t>(5) * y_stride);
    const uint8x8_t a3 = vld1_u8(base + static_cast<ptrdiff_t>(4) * y_stride);
    const uint8x8_t a4 = vld1_u8(base + static_cast<ptrdiff_t>(3) * y_stride);
    const uint8x8_t a5 = vld1_u8(base + static_cast<ptrdiff_t>(2) * y_stride);
    const uint8x8_t a6 = vld1_u8(base + static_cast<ptrdiff_t>(1) * y_stride);
    const uint8x8_t a7 = vld1_u8(base);

    // Stage 1: 8-bit interleave
    const uint16x4_t t0 = vreinterpret_u16_u8(vtrn1_u8(a0, a1));
    const uint16x4_t t1 = vreinterpret_u16_u8(vtrn2_u8(a0, a1));
    const uint16x4_t t2 = vreinterpret_u16_u8(vtrn1_u8(a2, a3));
    const uint16x4_t t3 = vreinterpret_u16_u8(vtrn2_u8(a2, a3));
    const uint16x4_t t4 = vreinterpret_u16_u8(vtrn1_u8(a4, a5));
    const uint16x4_t t5 = vreinterpret_u16_u8(vtrn2_u8(a4, a5));
    const uint16x4_t t6 = vreinterpret_u16_u8(vtrn1_u8(a6, a7));
    const uint16x4_t t7 = vreinterpret_u16_u8(vtrn2_u8(a6, a7));

    // Stage 2: 16-bit interleave
    const uint32x2_t s0 = vreinterpret_u32_u16(vtrn1_u16(t0, t2));
    const uint32x2_t s1 = vreinterpret_u32_u16(vtrn2_u16(t0, t2));
    const uint32x2_t s2 = vreinterpret_u32_u16(vtrn1_u16(t1, t3));
    const uint32x2_t s3 = vreinterpret_u32_u16(vtrn2_u16(t1, t3));
    const uint32x2_t s4 = vreinterpret_u32_u16(vtrn1_u16(t4, t6));
    const uint32x2_t s5 = vreinterpret_u32_u16(vtrn2_u16(t4, t6));
    const uint32x2_t s6 = vreinterpret_u32_u16(vtrn1_u16(t5, t7));
    const uint32x2_t s7 = vreinterpret_u32_u16(vtrn2_u16(t5, t7));

    // Stage 3: 32-bit interleave -> 8 transposed rows
    const uint8x8_t b0 = vreinterpret_u8_u32(vtrn1_u32(s0, s4));
    const uint8x8_t b4 = vreinterpret_u8_u32(vtrn2_u32(s0, s4));
    const uint8x8_t b2 = vreinterpret_u8_u32(vtrn1_u32(s1, s5));
    const uint8x8_t b6 = vreinterpret_u8_u32(vtrn2_u32(s1, s5));
    const uint8x8_t b1 = vreinterpret_u8_u32(vtrn1_u32(s2, s6));
    const uint8x8_t b5 = vreinterpret_u8_u32(vtrn2_u32(s2, s6));
    const uint8x8_t b3 = vreinterpret_u8_u32(vtrn1_u32(s3, s7));
    const uint8x8_t b7 = vreinterpret_u8_u32(vtrn2_u32(s3, s7));

    uint8_t* out = dst_y + static_cast<size_t>(x0) * kDstW + static_cast<size_t>(dst_w_vis - 8 - y0);
    vst1_u8(out + 0 * kDstW, b0);
    vst1_u8(out + 1 * kDstW, b1);
    vst1_u8(out + 2 * kDstW, b2);
    vst1_u8(out + 3 * kDstW, b3);
    vst1_u8(out + 4 * kDstW, b4);
    vst1_u8(out + 5 * kDstW, b5);
    vst1_u8(out + 6 * kDstW, b6);
    vst1_u8(out + 7 * kDstW, b7);
}

// 8x8 UV-pair transpose on 16-bit elements (for both fused YUV420P->NV12 and NV12->NV12)
inline void neon_transpose_uv_8x8_store(uint16x8_t a0, uint16x8_t a1,
                                        uint16x8_t a2, uint16x8_t a3,
                                        uint16x8_t a4, uint16x8_t a5,
                                        uint16x8_t a6, uint16x8_t a7,
                                        uint8_t* out_base) {
    // Stage 1: 16-bit interleave
    const uint32x4_t t0 = vreinterpretq_u32_u16(vtrn1q_u16(a0, a1));
    const uint32x4_t t1 = vreinterpretq_u32_u16(vtrn2q_u16(a0, a1));
    const uint32x4_t t2 = vreinterpretq_u32_u16(vtrn1q_u16(a2, a3));
    const uint32x4_t t3 = vreinterpretq_u32_u16(vtrn2q_u16(a2, a3));
    const uint32x4_t t4 = vreinterpretq_u32_u16(vtrn1q_u16(a4, a5));
    const uint32x4_t t5 = vreinterpretq_u32_u16(vtrn2q_u16(a4, a5));
    const uint32x4_t t6 = vreinterpretq_u32_u16(vtrn1q_u16(a6, a7));
    const uint32x4_t t7 = vreinterpretq_u32_u16(vtrn2q_u16(a6, a7));

    // Stage 2: 32-bit interleave
    const uint64x2_t s0 = vreinterpretq_u64_u32(vtrn1q_u32(t0, t2));
    const uint64x2_t s1 = vreinterpretq_u64_u32(vtrn2q_u32(t0, t2));
    const uint64x2_t s2 = vreinterpretq_u64_u32(vtrn1q_u32(t1, t3));
    const uint64x2_t s3 = vreinterpretq_u64_u32(vtrn2q_u32(t1, t3));
    const uint64x2_t s4 = vreinterpretq_u64_u32(vtrn1q_u32(t4, t6));
    const uint64x2_t s5 = vreinterpretq_u64_u32(vtrn2q_u32(t4, t6));
    const uint64x2_t s6 = vreinterpretq_u64_u32(vtrn1q_u32(t5, t7));
    const uint64x2_t s7 = vreinterpretq_u64_u32(vtrn2q_u32(t5, t7));

    // Stage 3: 64-bit interleave -> 8 contiguous 16-byte rows (8 UV pairs each)
    constexpr size_t kDstUvStride = kDstW; // 128 pairs * 2 bytes = 256 bytes
    vst1q_u8(out_base + 0 * kDstUvStride, vreinterpretq_u8_u64(vtrn1q_u64(s0, s4)));
    vst1q_u8(out_base + 4 * kDstUvStride, vreinterpretq_u8_u64(vtrn2q_u64(s0, s4)));
    vst1q_u8(out_base + 2 * kDstUvStride, vreinterpretq_u8_u64(vtrn1q_u64(s1, s5)));
    vst1q_u8(out_base + 6 * kDstUvStride, vreinterpretq_u8_u64(vtrn2q_u64(s1, s5)));
    vst1q_u8(out_base + 1 * kDstUvStride, vreinterpretq_u8_u64(vtrn1q_u64(s2, s6)));
    vst1q_u8(out_base + 5 * kDstUvStride, vreinterpretq_u8_u64(vtrn2q_u64(s2, s6)));
    vst1q_u8(out_base + 3 * kDstUvStride, vreinterpretq_u8_u64(vtrn1q_u64(s3, s7)));
    vst1q_u8(out_base + 7 * kDstUvStride, vreinterpretq_u8_u64(vtrn2q_u64(s3, s7)));
}

inline uint16x8_t neon_zip_uv8(const uint8_t* u_ptr, const uint8_t* v_ptr) {
    const uint8x8_t u = vld1_u8(u_ptr);
    const uint8x8_t v = vld1_u8(v_ptr);
    return vreinterpretq_u16_u8(vcombine_u8(vzip1_u8(u, v), vzip2_u8(u, v)));
}
#endif // __aarch64__

void rotate_y_plane_cw90(const uint8_t* src_y, int y_stride, uint8_t* dst_y) {
#if defined(__aarch64__)
    // 32x32 super-tiling eliminates 4-way set-associative L1D conflict thrashing on Cortex-A53
    // (where kDstW=256 causes 2048B stride collisions along x0 across a full 320-wide sweep).
    for (int x00 = 0; x00 < kSrcW; x00 += 32) {
        for (int y00 = 0; y00 < kSrcH; y00 += 32) {
            for (int x0 = x00; x0 < x00 + 32; x0 += 8) {
                for (int y0 = y00; y0 < y00 + 32; y0 += 8) {
                    neon_rotate_y_block_8x8(src_y, y_stride, x0, y0, dst_y);
                }
            }
        }
    }
#else
    // 16x16 cache-tiled scalar transpose for non-ARM hosts
    constexpr int kTile = 16;
    for (int x0 = 0; x0 < kSrcW; x0 += kTile) {
        for (int y0 = 0; y0 < kSrcH; y0 += kTile) {
            for (int y = y0; y < y0 + kTile; ++y) {
                const uint8_t* row = src_y + static_cast<ptrdiff_t>(y) * y_stride + x0;
                const int dst_col = (kSrcH - 1) - y;
                for (int dx = 0; dx < kTile; ++dx) {
                    dst_y[static_cast<size_t>(x0 + dx) * kDstW + dst_col] = row[dx];
                }
            }
        }
    }
#endif
}

} // namespace

// Exact 90-degree clockwise rotation: 320x256 NV12 -> 256x320 NV12
void rotate_nv12_320x256_cw90(const uint8_t* src_nv12, uint8_t* dst_nv12) {
    if (!src_nv12 || !dst_nv12) return;
    rotate_y_plane_cw90(src_nv12, kSrcW, dst_nv12);

    const uint8_t* suv = src_nv12 + kSrcW * kSrcH;
    uint8_t* duv = dst_nv12 + kDstW * kDstH;
    constexpr int kSrcUvW = kSrcW / 2; // 160 pairs
    constexpr int kSrcUvH = kSrcH / 2; // 128 rows
    constexpr int kDstUvW = kDstW / 2; // 128 pairs

#if defined(__aarch64__)
    constexpr int kSrcUvStride = kSrcUvW * 2; // 320 bytes
    for (int ux00 = 0; ux00 < kSrcUvW; ux00 += 32) {
        for (int uy00 = 0; uy00 < kSrcUvH; uy00 += 32) {
            for (int ux0 = ux00; ux0 < ux00 + 32; ux0 += 8) {
                for (int uy0 = uy00; uy0 < uy00 + 32; uy0 += 8) {
                    const uint8_t* base = suv + uy0 * kSrcUvStride + ux0 * 2;
                    const uint16x8_t a0 = vreinterpretq_u16_u8(vld1q_u8(base + 7 * kSrcUvStride));
                    const uint16x8_t a1 = vreinterpretq_u16_u8(vld1q_u8(base + 6 * kSrcUvStride));
                    const uint16x8_t a2 = vreinterpretq_u16_u8(vld1q_u8(base + 5 * kSrcUvStride));
                    const uint16x8_t a3 = vreinterpretq_u16_u8(vld1q_u8(base + 4 * kSrcUvStride));
                    const uint16x8_t a4 = vreinterpretq_u16_u8(vld1q_u8(base + 3 * kSrcUvStride));
                    const uint16x8_t a5 = vreinterpretq_u16_u8(vld1q_u8(base + 2 * kSrcUvStride));
                    const uint16x8_t a6 = vreinterpretq_u16_u8(vld1q_u8(base + 1 * kSrcUvStride));
                    const uint16x8_t a7 = vreinterpretq_u16_u8(vld1q_u8(base));
                    uint8_t* out = duv + (static_cast<size_t>(ux0) * kDstUvW + static_cast<size_t>(kDstUvW - 8 - uy0)) * 2;
                    neon_transpose_uv_8x8_store(a0, a1, a2, a3, a4, a5, a6, a7, out);
                }
            }
        }
    }
#else
    constexpr int kTile = 16;
    for (int uy0 = 0; uy0 < kSrcUvH; uy0 += kTile) {
        for (int ux0 = 0; ux0 < kSrcUvW; ux0 += kTile) {
            for (int uy = uy0; uy < uy0 + kTile; ++uy) {
                const uint8_t* row = suv + (uy * kSrcUvW + ux0) * 2;
                const int dst_col = (kSrcUvH - 1) - uy;
                for (int dx = 0; dx < kTile; ++dx) {
                    const size_t di = (static_cast<size_t>(ux0 + dx) * kDstUvW + static_cast<size_t>(dst_col)) * 2;
                    duv[di]     = row[dx * 2];
                    duv[di + 1] = row[dx * 2 + 1];
                }
            }
        }
    }
#endif
}

// Direct 320x240 VividEyes NV12 -> 256x320 VOT NV12 CW90 rotation:
// Maps source y in [0..239] directly to visible portrait columns x' = 239 - y in [0..239]
// (exact match to kVotChnCrop = {240, 320}: zero 8px black bar, zero crop, zero intermediate copy!).
void rotate_nv12_320x240_cw90_to_256x320(const uint8_t* src_nv12_320x240, uint8_t* dst_nv12_256x320) {
    if (!src_nv12_320x240 || !dst_nv12_256x320) return;
    constexpr int kVividH = 240;
    constexpr int kVividUvH = kVividH / 2; // 120
    constexpr int kSrcUvW = kSrcW / 2;     // 160
    constexpr int kDstUvW = kDstW / 2;     // 128

    // Y plane: 320x240 -> dst columns 0..239 of 256x320
#if defined(__aarch64__)
    for (int x00 = 0; x00 < kSrcW; x00 += 32) {
        for (int y00 = 0; y00 < kVividH; y00 += 32) {
            const int y_lim = std::min(y00 + 32, kVividH);
            for (int x0 = x00; x0 < x00 + 32; x0 += 8) {
                for (int y0 = y00; y0 < y_lim; y0 += 8) {
                    neon_rotate_y_block_8x8(src_nv12_320x240, kSrcW, x0, y0, dst_nv12_256x320, kVividH);
                }
            }
        }
    }
#else
    constexpr int kTile = 16;
    for (int x0 = 0; x0 < kSrcW; x0 += kTile) {
        for (int y0 = 0; y0 < kVividH; y0 += kTile) {
            for (int y = y0; y < y0 + kTile; ++y) {
                const uint8_t* row = src_nv12_320x240 + static_cast<size_t>(y) * kSrcW + x0;
                const size_t dst_col = static_cast<size_t>((kVividH - 1) - y);
                for (int dx = 0; dx < kTile; ++dx) {
                    dst_nv12_256x320[static_cast<size_t>(x0 + dx) * kDstW + dst_col] = row[dx];
                }
            }
        }
    }
#endif

    // UV plane: 160x120 pairs -> dst UV columns 0..119 of 128x160 pairs
    const uint8_t* suv = src_nv12_320x240 + kSrcW * kVividH;
    uint8_t* duv = dst_nv12_256x320 + kDstW * kDstH;
#if defined(__aarch64__)
    constexpr int kSrcUvStride = kSrcUvW * 2; // 320 bytes
    for (int ux00 = 0; ux00 < kSrcUvW; ux00 += 32) {
        for (int uy00 = 0; uy00 < kVividUvH; uy00 += 32) {
            const int uy_lim = std::min(uy00 + 32, kVividUvH);
            for (int ux0 = ux00; ux0 < ux00 + 32; ux0 += 8) {
                for (int uy0 = uy00; uy0 < uy_lim; uy0 += 8) {
                    const uint8_t* base = suv + uy0 * kSrcUvStride + ux0 * 2;
                    const uint16x8_t a0 = vreinterpretq_u16_u8(vld1q_u8(base + 7 * kSrcUvStride));
                    const uint16x8_t a1 = vreinterpretq_u16_u8(vld1q_u8(base + 6 * kSrcUvStride));
                    const uint16x8_t a2 = vreinterpretq_u16_u8(vld1q_u8(base + 5 * kSrcUvStride));
                    const uint16x8_t a3 = vreinterpretq_u16_u8(vld1q_u8(base + 4 * kSrcUvStride));
                    const uint16x8_t a4 = vreinterpretq_u16_u8(vld1q_u8(base + 3 * kSrcUvStride));
                    const uint16x8_t a5 = vreinterpretq_u16_u8(vld1q_u8(base + 2 * kSrcUvStride));
                    const uint16x8_t a6 = vreinterpretq_u16_u8(vld1q_u8(base + 1 * kSrcUvStride));
                    const uint16x8_t a7 = vreinterpretq_u16_u8(vld1q_u8(base));
                    uint8_t* out = duv + (static_cast<size_t>(ux0) * kDstUvW + static_cast<size_t>(kVividUvH - 8 - uy0)) * 2;
                    neon_transpose_uv_8x8_store(a0, a1, a2, a3, a4, a5, a6, a7, out);
                }
            }
        }
    }
#else
    for (int uy0 = 0; uy0 < kVividUvH; uy0 += 8) {
        for (int ux0 = 0; ux0 < kSrcUvW; ux0 += 16) {
            for (int uy = uy0; uy < uy0 + 8; ++uy) {
                const uint8_t* row = suv + (static_cast<size_t>(uy) * kSrcUvW + static_cast<size_t>(ux0)) * 2;
                const size_t dst_col = static_cast<size_t>((kVividUvH - 1) - uy);
                for (int dx = 0; dx < 16; ++dx) {
                    const size_t di = (static_cast<size_t>(ux0 + dx) * kDstUvW + dst_col) * 2;
                    duv[di]     = row[dx * 2];
                    duv[di + 1] = row[dx * 2 + 1];
                }
            }
        }
    }
#endif
}

// Fused single-pass 320x256 YUV420P -> 256x320 NV12 CW90 rotation
void yuv420p_to_nv12_cw90(const uint8_t* src_y, int y_stride,
                          const uint8_t* src_u, int u_stride,
                          const uint8_t* src_v, int v_stride,
                          uint8_t* dst_nv12) {
    if (!src_y || !src_u || !src_v || !dst_nv12) return;
    if (y_stride < kSrcW || u_stride < kSrcW / 2 || v_stride < kSrcW / 2) return;
    rotate_y_plane_cw90(src_y, y_stride, dst_nv12);

    uint8_t* duv = dst_nv12 + kDstW * kDstH;
    constexpr int kSrcUvW = kSrcW / 2; // 160
    constexpr int kSrcUvH = kSrcH / 2; // 128
    constexpr int kDstUvW = kDstW / 2; // 128

#if defined(__aarch64__)
    for (int ux00 = 0; ux00 < kSrcUvW; ux00 += 32) {
        for (int uy00 = 0; uy00 < kSrcUvH; uy00 += 32) {
            for (int ux0 = ux00; ux0 < ux00 + 32; ux0 += 8) {
                for (int uy0 = uy00; uy0 < uy00 + 32; uy0 += 8) {
                    const uint8_t* bu = src_u + static_cast<ptrdiff_t>(uy0) * u_stride + ux0;
                    const uint8_t* bv = src_v + static_cast<ptrdiff_t>(uy0) * v_stride + ux0;
                    const uint16x8_t a0 = neon_zip_uv8(bu + static_cast<ptrdiff_t>(7) * u_stride, bv + static_cast<ptrdiff_t>(7) * v_stride);
                    const uint16x8_t a1 = neon_zip_uv8(bu + static_cast<ptrdiff_t>(6) * u_stride, bv + static_cast<ptrdiff_t>(6) * v_stride);
                    const uint16x8_t a2 = neon_zip_uv8(bu + static_cast<ptrdiff_t>(5) * u_stride, bv + static_cast<ptrdiff_t>(5) * v_stride);
                    const uint16x8_t a3 = neon_zip_uv8(bu + static_cast<ptrdiff_t>(4) * u_stride, bv + static_cast<ptrdiff_t>(4) * v_stride);
                    const uint16x8_t a4 = neon_zip_uv8(bu + static_cast<ptrdiff_t>(3) * u_stride, bv + static_cast<ptrdiff_t>(3) * v_stride);
                    const uint16x8_t a5 = neon_zip_uv8(bu + static_cast<ptrdiff_t>(2) * u_stride, bv + static_cast<ptrdiff_t>(2) * v_stride);
                    const uint16x8_t a6 = neon_zip_uv8(bu + static_cast<ptrdiff_t>(1) * u_stride, bv + static_cast<ptrdiff_t>(1) * v_stride);
                    const uint16x8_t a7 = neon_zip_uv8(bu, bv);
                    uint8_t* out = duv + (static_cast<size_t>(ux0) * kDstUvW + static_cast<size_t>(kDstUvW - 8 - uy0)) * 2;
                    neon_transpose_uv_8x8_store(a0, a1, a2, a3, a4, a5, a6, a7, out);
                }
            }
        }
    }
#else
    constexpr int kTile = 16;
    for (int uy0 = 0; uy0 < kSrcUvH; uy0 += kTile) {
        for (int ux0 = 0; ux0 < kSrcUvW; ux0 += kTile) {
            for (int uy = uy0; uy < uy0 + kTile; ++uy) {
                const uint8_t* ru = src_u + static_cast<ptrdiff_t>(uy) * u_stride + ux0;
                const uint8_t* rv = src_v + static_cast<ptrdiff_t>(uy) * v_stride + ux0;
                const int dst_col = (kSrcUvH - 1) - uy;
                for (int dx = 0; dx < kTile; ++dx) {
                    const size_t di = (static_cast<size_t>(ux0 + dx) * kDstUvW + static_cast<size_t>(dst_col)) * 2;
                    duv[di]     = ru[dx];
                    duv[di + 1] = rv[dx];
                }
            }
        }
    }
#endif
}

DisplayOutput::~DisplayOutput() {
    close();
}

bool DisplayOutput::init() {
    std::lock_guard<std::mutex> lk(present_mtx_);
    close_locked();
    for (int i = 0; i < 2; ++i) {
        void* ptr = nullptr;
        if (::posix_memalign(&ptr, 64, kNv12Bytes) != 0 || !ptr) {
            close_locked();
            return false;
        }
        rot_buf_[i] = static_cast<uint8_t*>(ptr);
        std::memset(rot_buf_[i], 16, kDstW * kDstH);
        std::memset(rot_buf_[i] + kDstW * kDstH, 128, kDstW * kDstH / 2);
    }
    back_idx_ = 0;

    if (init_vot()) {
        return true;
    }
    if (init_fb()) {
        return true;
    }
    close_locked();
    return false;
}

#ifdef __linux__
// libhbmedia.so has undeclared runtime dependencies on libiar.so (hb_set_video_bufaddr,
// hb_disp_*), which in turn depends on libvio.so (buf_dequeue) and libm.so.6 (pow), plus
// libtinyalsa.so (mixer_close). Preloading them with RTLD_GLOBAL allows RTLD_NOW loading
// of libhbmedia.so with zero unresolved PLT symbols.
void* open_hbmedia_with_deps(std::vector<void*>& preloaded, std::string* err_out = nullptr) {
    static constexpr const char* kDeps[] = {
        "libm.so.6", "libvio.so", "libiar.so", "libtinyalsa.so", "libisp.so", "libisp_algo.so"
    };
    for (const char* name : kDeps) {
        std::string full = std::string("/lib/hbmedia/") + name;
        void* h = dlopen(full.c_str(), RTLD_LAZY | RTLD_GLOBAL);
        if (!h) h = dlopen(name, RTLD_LAZY | RTLD_GLOBAL);
        if (h) preloaded.push_back(h);
    }
    void* hbm = dlopen("/lib/hbmedia/libhbmedia.so", RTLD_NOW | RTLD_GLOBAL);
    std::string first_err;
    if (!hbm) {
        const char* e1 = dlerror();
        if (e1) first_err = e1;
        hbm = dlopen("libhbmedia.so", RTLD_NOW | RTLD_GLOBAL);
    }
    if (!hbm) {
        if (err_out) {
            const char* e2 = dlerror();
            *err_out = !first_err.empty() ? first_err : (e2 ? e2 : "dlopen(libhbmedia.so, RTLD_NOW) failed");
        }
        // Fallback to RTLD_LAZY in case an unused non-VOT symbol is missing on another firmware
        hbm = dlopen("/lib/hbmedia/libhbmedia.so", RTLD_LAZY);
        if (!hbm) hbm = dlopen("libhbmedia.so", RTLD_LAZY);
    }
    return hbm;
}
#endif

bool DisplayOutput::init_vot() {
#ifndef __linux__
    return false;
#else
    hbmedia_dl_ = open_hbmedia_with_deps(preload_dl_);
    if (!hbmedia_dl_) {
        for (auto it = preload_dl_.rbegin(); it != preload_dl_.rend(); ++it) {
            if (*it) dlclose(*it);
        }
        preload_dl_.clear();
        return false;
    }

    auto load_sym = [this](const char* name, auto& fn_ptr) -> bool {
        void* sym = dlsym(hbmedia_dl_, name);
        if (!sym) return false;
        fn_ptr = reinterpret_cast<std::decay_t<decltype(fn_ptr)>>(sym);
        return true;
    };

    if (!load_sym("HB_VOT_SetPubAttr", fn_set_pub_attr_) ||
        !load_sym("HB_VOT_Enable", fn_enable_) ||
        !load_sym("HB_VOT_Disable", fn_disable_) ||
        !load_sym("HB_VOT_SetVideoLayerAttr", fn_set_layer_attr_) ||
        !load_sym("HB_VOT_EnableVideoLayer", fn_enable_layer_) ||
        !load_sym("HB_VOT_DisableVideoLayer", fn_disable_layer_) ||
        !load_sym("HB_VOT_SetChnAttr", fn_set_chn_attr_) ||
        !load_sym("HB_VOT_SetChnCrop", fn_set_chn_crop_) ||
        !load_sym("HB_VOT_EnableChn", fn_enable_chn_) ||
        !load_sym("HB_VOT_ShowChn", fn_show_chn_) ||
        !load_sym("HB_VOT_HideChn", fn_hide_chn_) ||
        !load_sym("HB_VOT_SendFrame", fn_send_frame_)) {
        fn_set_pub_attr_ = nullptr;
        fn_enable_ = nullptr;
        fn_disable_ = nullptr;
        fn_set_layer_attr_ = nullptr;
        fn_enable_layer_ = nullptr;
        fn_disable_layer_ = nullptr;
        fn_set_chn_attr_ = nullptr;
        fn_set_chn_crop_ = nullptr;
        fn_enable_chn_ = nullptr;
        fn_disable_chn_ = nullptr;
        fn_show_chn_ = nullptr;
        fn_hide_chn_ = nullptr;
        fn_send_frame_ = nullptr;
        dlclose(hbmedia_dl_);
        hbmedia_dl_ = nullptr;
        for (auto it = preload_dl_.rbegin(); it != preload_dl_.rend(); ++it) {
            if (*it) dlclose(*it);
        }
        preload_dl_.clear();
        return false;
    }
    load_sym("HB_VOT_DisableChn", fn_disable_chn_); // optional

    // Fresh-process init sequence matching lv_port_disp_init @ 0x11d8c20
    // (must call HB_VOT_SetPubAttr first so iar_global_init() initializes libiar globals)
    bool vot_enabled = false;
    bool layer_enabled = false;
    bool init_ok = (fn_set_pub_attr_(0, kVotPubAttr) == 0);
    if (init_ok) {
        init_ok = (fn_enable_(0) == 0);
        vot_enabled = init_ok;
    }
    if (init_ok) {
        init_ok = (fn_set_layer_attr_(0, kVotVideoLayerAttr) == 0 &&
                   fn_enable_layer_(0) == 0);
        layer_enabled = init_ok;
    }
    if (init_ok) {
        init_ok = (fn_set_chn_attr_(0, 0, kVotChnAttr) == 0 &&
                   fn_set_chn_crop_(0, 0, kVotChnCrop) == 0);
    }
    if (init_ok) {
        // Send initial black NV12 frame before enabling channel
        VotFrameInfo frame{rot_buf_[0], nullptr, static_cast<uint32_t>(kNv12Bytes), 0};
        fn_send_frame_(0, 0, &frame, -1);
        back_idx_ = 1;
        init_ok = (fn_enable_chn_(0, 0) == 0);
    }

    if (!init_ok) {
        std::fprintf(stderr, "[display] HB_VOT init failed; falling back to /dev/fb0\n");
        if (layer_enabled) fn_disable_layer_(0);
        if (vot_enabled) fn_disable_(0);
        fn_set_pub_attr_ = nullptr;
        fn_enable_ = nullptr;
        fn_disable_ = nullptr;
        fn_set_layer_attr_ = nullptr;
        fn_enable_layer_ = nullptr;
        fn_disable_layer_ = nullptr;
        fn_set_chn_attr_ = nullptr;
        fn_set_chn_crop_ = nullptr;
        fn_enable_chn_ = nullptr;
        fn_disable_chn_ = nullptr;
        fn_show_chn_ = nullptr;
        fn_hide_chn_ = nullptr;
        fn_send_frame_ = nullptr;
        dlclose(hbmedia_dl_);
        hbmedia_dl_ = nullptr;
        for (auto it = preload_dl_.rbegin(); it != preload_dl_.rend(); ++it) {
            if (*it) dlclose(*it);
        }
        preload_dl_.clear();
        return false;
    }

    fn_hide_chn_(0, 2);
    fn_show_chn_(0, 0);

    vot_ready_ = true;
    return true;
#endif
}

bool DisplayOutput::reinit_vot() {
    std::lock_guard<std::mutex> lk(present_mtx_);
#ifndef __linux__
    return false;
#else
    if (!hbmedia_dl_ || !fn_set_pub_attr_ || !fn_enable_ || !fn_disable_ ||
        !fn_set_layer_attr_ || !fn_enable_layer_ || !fn_disable_layer_ ||
        !fn_set_chn_attr_ || !fn_set_chn_crop_ || !fn_enable_chn_ ||
        !fn_show_chn_ || !fn_hide_chn_ || !fn_send_frame_ || !rot_buf_[0]) {
        return init_vot();
    }
    // Exact match to lv_port_disp_vot_reinit_perf @ 0x11d9750 after rtcwake -m mem + x3dispinit
    if (fn_disable_chn_) {
        (void)fn_disable_chn_(0, 0);
    }
    (void)fn_disable_layer_(0);
    (void)fn_disable_(0);

    bool ok = (fn_set_pub_attr_(0, kVotPubAttr) == 0);
    if (ok) ok = (fn_enable_(0) == 0);
    if (ok) {
        ok = (fn_set_layer_attr_(0, kVotVideoLayerAttr) == 0 &&
              fn_enable_layer_(0) == 0);
    }
    if (ok) {
        ok = (fn_set_chn_attr_(0, 0, kVotChnAttr) == 0 &&
              fn_set_chn_crop_(0, 0, kVotChnCrop) == 0);
    }
    if (ok) {
        std::memset(rot_buf_[0], 16, kDstW * kDstH);
        std::memset(rot_buf_[0] + kDstW * kDstH, 128, kDstW * kDstH / 2);
        VotFrameInfo frame{rot_buf_[0], nullptr, static_cast<uint32_t>(kNv12Bytes), 0};
        fn_send_frame_(0, 0, &frame, -1);
        back_idx_ = 1;
        ok = (fn_enable_chn_(0, 0) == 0);
    }
    if (ok) {
        fn_hide_chn_(0, 2);
        fn_show_chn_(0, 0);
        vot_ready_ = true;
        LOONA_LOGI("hald.display", "HB_VOT reinitialized after Suspend-to-RAM resume");
        return true;
    }
    vot_ready_ = false;
    LOONA_LOGW("hald.display", "HB_VOT post-resume reinit failed");
    return false;
#endif
}

bool verify_hbmedia_dlopen(std::string& detail) {
#ifndef __linux__
    detail = "Linux target only";
    return false;
#else
    std::vector<void*> pre;
    std::string rtld_err;
    void* hbm = open_hbmedia_with_deps(pre, &rtld_err);
    if (!hbm) {
        for (auto it = pre.rbegin(); it != pre.rend(); ++it) dlclose(*it);
        detail = rtld_err.empty() ? "dlopen(libhbmedia.so) failed" : rtld_err;
        return false;
    }
    static constexpr const char* kVotSyms[] = {
        "HB_VOT_SetPubAttr", "HB_VOT_Enable", "HB_VOT_Disable",
        "HB_VOT_SetVideoLayerAttr", "HB_VOT_EnableVideoLayer", "HB_VOT_DisableVideoLayer",
        "HB_VOT_SetChnAttr", "HB_VOT_SetChnCrop", "HB_VOT_EnableChn",
        "HB_VOT_DisableChn", "HB_VOT_ShowChn", "HB_VOT_HideChn", "HB_VOT_SendFrame"
    };
    static constexpr const char* kIarSyms[] = {
        "hb_set_video_bufaddr", "hb_disp_stop", "hb_disp_close"
    };
    int missing = 0;
    for (const char* s : kVotSyms) {
        if (!dlsym(hbm, s)) {
            ++missing;
            detail += std::string("missing:") + s + " ";
        }
    }
    for (const char* s : kIarSyms) {
        if (!dlsym(RTLD_DEFAULT, s)) {
            ++missing;
            detail += std::string("missing_global:") + s + " ";
        }
    }
    dlclose(hbm);
    for (auto it = pre.rbegin(); it != pre.rend(); ++it) dlclose(*it);
    if (!rtld_err.empty()) {
        detail = "RTLD_NOW warning: " + rtld_err;
        return false;
    }
    if (missing > 0) return false;
    detail = "RTLD_NOW OK (16/16 VOT + libiar symbols resolved, zero undefined)";
    return true;
#endif
}

// ============================================================================
// Native libjack.so.0 Audio Output Client (dlopen, lock-free SPSC ringbuffer)
// ============================================================================
bool verify_jack_dlopen(std::string& detail) {
#ifndef __linux__
    detail = "Skipped (non-Linux host)";
    return true;
#else
    dlerror();
    void* dl = dlopen("libjack.so.0", RTLD_NOW | RTLD_LOCAL);
    if (!dl) {
        dl = dlopen("/usr/lib/libjack.so.0", RTLD_NOW | RTLD_LOCAL);
    }
    if (!dl) {
        const char* err = dlerror();
        detail = std::string("dlopen(libjack.so.0) failed: ") + (err ? err : "unknown");
        return false;
    }
    static const char* kSyms[] = {
        "jack_client_open",
        "jack_client_close",
        "jack_port_register",
        "jack_set_process_callback",
        "jack_on_shutdown",
        "jack_activate",
        "jack_deactivate",
        "jack_get_sample_rate",
        "jack_get_ports",
        "jack_port_name",
        "jack_connect",
        "jack_free",
        "jack_port_get_buffer",
    };
    int missing = 0;
    for (const char* s : kSyms) {
        if (!dlsym(dl, s)) {
            if (!detail.empty()) detail += ", ";
            detail += std::string("missing ") + s;
            ++missing;
        }
    }
    dlclose(dl);
    if (missing > 0) return false;
    detail = "RTLD_NOW OK (13/13 libjack.so.0 symbols resolved, zero undefined)";
    return true;
#endif
}

JackAudioClient::JackAudioClient()
    : ring_(kRingCap, 0.0f), tts_ring_(kTtsRingCap, 0.0f), cap_ring_(kCapRingCap, 0.0f) {}

JackAudioClient::~JackAudioClient() {
    close();
}

int JackAudioClient::jack_process_cb(uint32_t nframes, void* arg) {
    auto* self = static_cast<JackAudioClient*>(arg);
    if (!self || !self->fn_port_get_buffer_) return 0;
    if (self->out_port_) {
        float* out = static_cast<float*>(self->fn_port_get_buffer_(self->out_port_, nframes));
        if (out) {
            self->pop_mixed_floats_rt(out, static_cast<size_t>(nframes));
        }
    }
    if (self->in_port_ && self->cap_enabled_.load(std::memory_order_acquire)) {
        const float* in = static_cast<const float*>(self->fn_port_get_buffer_(self->in_port_, nframes));
        if (in) {
            self->push_capture_floats_rt(in, static_cast<size_t>(nframes));
        }
    }
    return 0;
}

void JackAudioClient::jack_shutdown_cb(void* arg) {
    auto* self = static_cast<JackAudioClient*>(arg);
    if (self) {
        self->shutdown_seen_.store(true, std::memory_order_seq_cst);
        self->active_.store(false, std::memory_order_seq_cst);
        self->capture_connected_.store(false, std::memory_order_seq_cst);
        LOONA_LOGW("hald.audio", "JACK server shut down or disconnected client");
    }
}

bool JackAudioClient::ensure_open(const std::string& client_name) {
    if (is_open()) return true;
    std::lock_guard<std::mutex> lk(producer_mtx_);
    std::lock_guard<std::mutex> tlk(tts_producer_mtx_);
    std::lock_guard<std::mutex> clk(cap_consumer_mtx_);
    if (is_open()) return true;
    return open_locked(client_name);
}

bool JackAudioClient::open(const std::string& client_name) {
    std::lock_guard<std::mutex> lk(producer_mtx_);
    std::lock_guard<std::mutex> tlk(tts_producer_mtx_);
    std::lock_guard<std::mutex> clk(cap_consumer_mtx_);
    return open_locked(client_name);
}

bool JackAudioClient::open_locked(const std::string& client_name) {
    close_locked();
#ifndef __linux__
    (void)client_name;
    return false;
#else
    void* dl = dlopen("libjack.so.0", RTLD_LAZY | RTLD_LOCAL);
    if (!dl) dl = dlopen("/usr/lib/libjack.so.0", RTLD_LAZY | RTLD_LOCAL);
    if (!dl) return false;

    using ClientOpenFn    = void* (*)(const char*, int, int*, ...);
    using ClientCloseFn   = int (*)(void*);
    using PortRegFn       = void* (*)(void*, const char*, const char*, unsigned long, unsigned long);
    using SetProcCbFn     = int (*)(void*, int (*)(uint32_t, void*), void*);
    using OnShutdownFn    = void (*)(void*, void (*)(void*), void*);
    using ActivateFn      = int (*)(void*);
    using DeactivateFn    = int (*)(void*);
    using SampleRateFn    = uint32_t (*)(void*);
    using GetPortsFn      = const char** (*)(void*, const char*, const char*, unsigned long);
    using PortNameFn      = const char* (*)(const void*);
    using ConnectFn       = int (*)(void*, const char*, const char*);
    using FreeFn          = void (*)(void*);
    using PortGetBufFn    = void* (*)(void*, uint32_t);

    auto fn_open      = reinterpret_cast<ClientOpenFn>(dlsym(dl, "jack_client_open"));
    auto fn_close     = reinterpret_cast<ClientCloseFn>(dlsym(dl, "jack_client_close"));
    auto fn_port_reg  = reinterpret_cast<PortRegFn>(dlsym(dl, "jack_port_register"));
    auto fn_set_cb    = reinterpret_cast<SetProcCbFn>(dlsym(dl, "jack_set_process_callback"));
    auto fn_shutdown  = reinterpret_cast<OnShutdownFn>(dlsym(dl, "jack_on_shutdown"));
    auto fn_activate  = reinterpret_cast<ActivateFn>(dlsym(dl, "jack_activate"));
    auto fn_deact     = reinterpret_cast<DeactivateFn>(dlsym(dl, "jack_deactivate"));
    auto fn_sr        = reinterpret_cast<SampleRateFn>(dlsym(dl, "jack_get_sample_rate"));
    auto fn_get_ports = reinterpret_cast<GetPortsFn>(dlsym(dl, "jack_get_ports"));
    auto fn_port_name = reinterpret_cast<PortNameFn>(dlsym(dl, "jack_port_name"));
    auto fn_connect   = reinterpret_cast<ConnectFn>(dlsym(dl, "jack_connect"));
    auto fn_free      = reinterpret_cast<FreeFn>(dlsym(dl, "jack_free"));
    auto fn_get_buf   = reinterpret_cast<PortGetBufFn>(dlsym(dl, "jack_port_get_buffer"));

    if (!fn_open || !fn_close || !fn_port_reg || !fn_set_cb || !fn_activate ||
        !fn_deact || !fn_sr || !fn_get_ports || !fn_port_name || !fn_connect ||
        !fn_free || !fn_get_buf) {
        dlclose(dl);
        return false;
    }

    // JackNoStartServer = 0x01: never spawn a stray jackd if server isn't running!
    int status = 0;
    void* cli = fn_open(client_name.c_str(), 1 /*JackNoStartServer*/, &status);
    if (!cli) {
        dlclose(dl);
        return false;
    }

    const std::string port_nm = "output_" + client_name;
    // Exact stock format string & flag: "32 bit float mono audio", JackPortIsOutput = 2
    void* port = fn_port_reg(cli, port_nm.c_str(), "32 bit float mono audio", 2UL, 0UL);
    if (!port) {
        fn_close(cli);
        dlclose(dl);
        return false;
    }

    // Optional duplex microphone capture port (JackPortIsInput = 1 -> connects from system:capture_1)
    const std::string in_port_nm = "input_" + client_name;
    void* in_port = fn_port_reg(cli, in_port_nm.c_str(), "32 bit float mono audio", 1UL, 0UL);

    jack_dl_            = dl;
    client_             = cli;
    out_port_           = port;
    in_port_            = in_port;
    fn_deactivate_      = fn_deact;
    fn_close_           = fn_close;
    fn_port_get_buffer_ = fn_get_buf;

    shutdown_seen_.store(false, std::memory_order_seq_cst);
    capture_connected_.store(false, std::memory_order_seq_cst);
    cap_enabled_.store(false, std::memory_order_seq_cst);
    write_pos_.store(0, std::memory_order_relaxed);
    drop_target_.store(0, std::memory_order_relaxed);
    read_pos_.store(0, std::memory_order_relaxed);
    tts_write_pos_.store(0, std::memory_order_relaxed);
    tts_drop_target_.store(0, std::memory_order_relaxed);
    tts_read_pos_.store(0, std::memory_order_relaxed);
    cap_write_pos_.store(0, std::memory_order_relaxed);
    cap_read_pos_.store(0, std::memory_order_relaxed);
    duck_gain_ = 1.0f;
    duck_hold_samples_ = 0;

    const uint32_t sr = fn_sr(cli);
    sample_rate_.store((sr >= 8000U && sr <= 96000U) ? sr : 16000U, std::memory_order_release);

    if (fn_shutdown) fn_shutdown(cli, &JackAudioClient::jack_shutdown_cb, this);
    if (fn_set_cb(cli, &JackAudioClient::jack_process_cb, this) != 0 || fn_activate(cli) != 0) {
        close_locked();
        return false;
    }

    // Exact stock output connection: JackPortIsInput(1) | JackPortIsPhysical(4) = 5 -> ports[0] ("system:playback_1")
    const char** ports = fn_get_ports(cli, nullptr, nullptr, 5UL);
    bool connected = false;
    if (ports) {
        if (ports[0] && fn_port_name(port)) {
            connected = (fn_connect(cli, fn_port_name(port), ports[0]) == 0);
        }
        fn_free(const_cast<char**>(ports));
    }
    if (!connected || shutdown_seen_.load(std::memory_order_seq_cst)) {
        LOONA_LOGW("hald.audio", "JACK playback connect failed (connected=%d shutdown=%d)",
                   connected ? 1 : 0, shutdown_seen_.load(std::memory_order_acquire) ? 1 : 0);
        close_locked();
        return false;
    }

    // Connect physical mic capture: JackPortIsOutput(2) | JackPortIsPhysical(4) = 6 -> "system:capture_1"
    if (in_port && fn_port_name(in_port)) {
        const char** cap_ports = fn_get_ports(cli, nullptr, nullptr, 6UL);
        if (cap_ports) {
            const char* src_port = nullptr;
            for (int i = 0; cap_ports[i]; ++i) {
                if (std::strncmp(cap_ports[i], "system:capture", 14) == 0) {
                    src_port = cap_ports[i];
                    break;
                }
            }
            if (!src_port) src_port = cap_ports[0];
            if (src_port && fn_connect(cli, src_port, fn_port_name(in_port)) == 0) {
                capture_connected_.store(true, std::memory_order_release);
            } else {
                LOONA_LOGW("hald.audio", "JACK mic capture connect failed (src=%s)", src_port ? src_port : "null");
            }
            fn_free(const_cast<char**>(cap_ports));
        }
    }

    active_.store(true, std::memory_order_seq_cst);
    if (shutdown_seen_.load(std::memory_order_seq_cst)) {
        close_locked();
        return false;
    }
    LOONA_LOGI("hald.audio", "JACK client '%s' active: sr=%u Hz mic=%s",
               client_name.c_str(), sample_rate_.load(std::memory_order_acquire),
               capture_connected_.load(std::memory_order_acquire) ? "connected" : "none");
    return true;
#endif
}

void JackAudioClient::close() {
    std::lock_guard<std::mutex> lk(producer_mtx_);
    std::lock_guard<std::mutex> tlk(tts_producer_mtx_);
    std::lock_guard<std::mutex> clk(cap_consumer_mtx_);
    close_locked();
}

void JackAudioClient::close_locked() {
    cap_enabled_.store(false, std::memory_order_release);
    capture_connected_.store(false, std::memory_order_release);
    active_.store(false, std::memory_order_release);
    if (client_) {
        if (fn_deactivate_) fn_deactivate_(client_);
        if (fn_close_) fn_close_(client_);
        client_ = nullptr;
    }
    out_port_ = nullptr;
    in_port_  = nullptr;
    fn_deactivate_ = nullptr;
    fn_close_ = nullptr;
    fn_port_get_buffer_ = nullptr;
    if (jack_dl_) {
        dlclose(jack_dl_);
        jack_dl_ = nullptr;
    }
}

size_t JackAudioClient::push_s16(const int16_t* samples, size_t count, float gain) {
    if (!samples || count == 0) return 0;
    std::lock_guard<std::mutex> lk(producer_mtx_);
    const uint64_t w = write_pos_.load(std::memory_order_relaxed);
    // CRITICAL SPSC safety: compute free space strictly from consumer's read_pos_ (NEVER drop_target_!),
    // so clear() can never cause push_s16() to overwrite ring slots still being read by the RT callback!
    const uint64_t r_raw = read_pos_.load(std::memory_order_acquire);
    const uint64_t used = (w > r_raw) ? (w - r_raw) : 0ULL;
    const size_t avail_space = (used < kRingCap) ? static_cast<size_t>(kRingCap - used) : 0U;
    const size_t n = std::min(count, avail_space);
    if (n == 0) return 0;

    // Exact jackPlayer::push_decoded_data scaling (0xc42f00): s16 * (1/32768) * gain, clamped [-1, 1]
    const float scale = (1.0f / 32768.0f) * gain;
    constexpr uint64_t kMask = static_cast<uint64_t>(kRingCap - 1);
    for (size_t i = 0; i < n; ++i) {
        float v = static_cast<float>(samples[i]) * scale;
        if (v > 1.0f) v = 1.0f;
        else if (v < -1.0f) v = -1.0f;
        ring_[static_cast<size_t>((w + i) & kMask)] = v;
    }
    write_pos_.store(w + n, std::memory_order_release);
    return n;
}

void JackAudioClient::clear() {
    std::lock_guard<std::mutex> lk(producer_mtx_);
    const uint64_t w = write_pos_.load(std::memory_order_relaxed);
    drop_target_.store(w, std::memory_order_release);
}

size_t JackAudioClient::buffered_samples() const {
    // Load r_raw and dt BEFORE w so concurrent clear()+push() can NEVER produce a false 0!
    const uint64_t r_raw = read_pos_.load(std::memory_order_acquire);
    const uint64_t dt = drop_target_.load(std::memory_order_acquire);
    const uint64_t w = write_pos_.load(std::memory_order_acquire);
    const uint64_t eff_r = (r_raw > dt) ? r_raw : dt;
    return (w > eff_r) ? static_cast<size_t>(w - eff_r) : 0U;
}

size_t JackAudioClient::push_tts_s16(const int16_t* samples, size_t count, float gain) {
    if (!samples || count == 0) return 0;
    std::lock_guard<std::mutex> lk(tts_producer_mtx_);
    const uint64_t w = tts_write_pos_.load(std::memory_order_relaxed);
    const uint64_t r_raw = tts_read_pos_.load(std::memory_order_acquire);
    const uint64_t used = (w > r_raw) ? (w - r_raw) : 0ULL;
    const size_t avail_space = (used < kTtsRingCap) ? static_cast<size_t>(kTtsRingCap - used) : 0U;
    const size_t n = std::min(count, avail_space);
    if (n == 0) return 0;

    const float scale = (1.0f / 32768.0f) * gain;
    constexpr uint64_t kMask = static_cast<uint64_t>(kTtsRingCap - 1);
    for (size_t i = 0; i < n; ++i) {
        float v = static_cast<float>(samples[i]) * scale;
        if (v > 1.0f) v = 1.0f;
        else if (v < -1.0f) v = -1.0f;
        tts_ring_[static_cast<size_t>((w + i) & kMask)] = v;
    }
    tts_write_pos_.store(w + n, std::memory_order_release);
    return n;
}

void JackAudioClient::clear_tts() {
    std::lock_guard<std::mutex> lk(tts_producer_mtx_);
    const uint64_t w = tts_write_pos_.load(std::memory_order_relaxed);
    tts_drop_target_.store(w, std::memory_order_release);
}

size_t JackAudioClient::tts_buffered_samples() const {
    // Load r_raw and dt BEFORE w so concurrent clear_tts()+push_tts_s16() never reports false 0!
    const uint64_t r_raw = tts_read_pos_.load(std::memory_order_acquire);
    const uint64_t dt = tts_drop_target_.load(std::memory_order_acquire);
    const uint64_t w = tts_write_pos_.load(std::memory_order_acquire);
    const uint64_t eff_r = (r_raw > dt) ? r_raw : dt;
    return (w > eff_r) ? static_cast<size_t>(w - eff_r) : 0U;
}

void JackAudioClient::set_capture_enabled(bool enable) {
    std::lock_guard<std::mutex> clk(cap_consumer_mtx_);
    if (enable) {
        if (cap_enabled_.load(std::memory_order_acquire)) return; // already on: keep what is waiting to be read
        // Drain any stale pre-capture samples before enabling RT capture pushes
        const uint64_t w = cap_write_pos_.load(std::memory_order_acquire);
        cap_read_pos_.store(w, std::memory_order_release);
        cap_enabled_.store(true, std::memory_order_release);
    } else {
        cap_enabled_.store(false, std::memory_order_release);
    }
}

size_t JackAudioClient::push_capture_floats_rt(const float* src, size_t nframes) {
    if (!src || nframes == 0) return 0;
    const uint64_t w = cap_write_pos_.load(std::memory_order_relaxed);
    const uint64_t r = cap_read_pos_.load(std::memory_order_acquire);
    const uint64_t used = (w > r) ? (w - r) : 0ULL;
    const size_t avail_space = (used < kCapRingCap) ? static_cast<size_t>(kCapRingCap - used) : 0U;
    const size_t n = std::min(nframes, avail_space);
    if (n < nframes) {
        cap_overruns_.fetch_add(1, std::memory_order_relaxed);
    }
    if (n == 0) return 0;
    constexpr uint64_t kMask = static_cast<uint64_t>(kCapRingCap - 1);
    for (size_t i = 0; i < n; ++i) {
        cap_ring_[static_cast<size_t>((w + i) & kMask)] = src[i];
    }
    cap_write_pos_.store(w + n, std::memory_order_release);
    return n;
}

size_t JackAudioClient::pop_capture_s16(int16_t* dst, size_t max_samples) {
    if (!dst || max_samples == 0) return 0;
    std::lock_guard<std::mutex> clk(cap_consumer_mtx_);
    const uint64_t r = cap_read_pos_.load(std::memory_order_relaxed);
    const uint64_t w = cap_write_pos_.load(std::memory_order_acquire);
    const uint64_t avail = (w > r) ? (w - r) : 0ULL;
    const size_t take = std::min(max_samples, static_cast<size_t>(avail));
    if (take == 0) return 0;
    constexpr uint64_t kMask = static_cast<uint64_t>(kCapRingCap - 1);
    for (size_t i = 0; i < take; ++i) {
        float v = cap_ring_[static_cast<size_t>((r + i) & kMask)];
        if (v > 1.0f) v = 1.0f;
        else if (v < -1.0f) v = -1.0f;
        const int s = static_cast<int>(std::lround(v * 32767.0f));
        dst[i] = static_cast<int16_t>(std::max(-32768, std::min(32767, s)));
    }
    cap_read_pos_.store(r + take, std::memory_order_release);
    return take;
}

size_t JackAudioClient::pop_floats_rt(float* dst, size_t nframes) {
    if (!dst || nframes == 0) return 0;
    uint64_t r = read_pos_.load(std::memory_order_relaxed);
    const uint64_t dt = drop_target_.load(std::memory_order_acquire);
    if (r < dt) {
        r = dt;
        read_pos_.store(r, std::memory_order_release);
    }
    const uint64_t w = write_pos_.load(std::memory_order_acquire);
    const uint64_t avail = (w > r) ? (w - r) : 0ULL;
    const size_t take = std::min(nframes, static_cast<size_t>(avail));
    constexpr uint64_t kMask = static_cast<uint64_t>(kRingCap - 1);
    for (size_t i = 0; i < take; ++i) {
        dst[i] = ring_[static_cast<size_t>((r + i) & kMask)];
    }
    if (take < nframes) {
        std::memset(dst + take, 0, (nframes - take) * sizeof(float));
    }
    if (take > 0) {
        read_pos_.store(r + take, std::memory_order_release);
    }
    return take;
}

void JackAudioClient::set_output_boost(float anim_gain, float tts_gain) {
    anim_gain = std::max(0.25f, std::min(3.5f, anim_gain));
    tts_gain  = std::max(0.25f, std::min(4.5f, tts_gain));
    anim_boost_.store(anim_gain, std::memory_order_release);
    tts_boost_.store(tts_gain, std::memory_order_release);
}

// C1-continuous soft-knee speaker limiter: transparent below 0.65, smooth tanh knee to 0.96 ceiling
static inline float soft_limit_speaker(float x) {
    const float ax = std::fabs(x);
    if (ax <= 0.65f) return x;
    const float shaped = 0.65f + 0.31f * std::tanh((ax - 0.65f) / 0.31f);
    return (x >= 0.0f) ? shaped : -shaped;
}

size_t JackAudioClient::pop_mixed_floats_rt(float* dst, size_t nframes) {
    if (!dst || nframes == 0) return 0;
    const size_t anim_take = pop_floats_rt(dst, nframes);
    const float anim_g = anim_boost_.load(std::memory_order_relaxed);
    const float tts_g  = tts_boost_.load(std::memory_order_relaxed);
    const bool use_boost = (anim_g > 1.001f || anim_g < 0.999f || tts_g > 1.001f || tts_g < 0.999f);
    // Music from another program: her own sounds are turned down after the limiter, or only the quiet parts would be
    const float bg_goal = background_gain_.load(std::memory_order_relaxed);
    const float bg_step = 20.0f / static_cast<float>(std::max(8000U, sample_rate_.load(std::memory_order_relaxed)));
    if (anim_take == 0) background_now_ = bg_goal;
    auto next_bg = [&]() { // reaches its goal within 50 ms, without a click
        if (background_now_ < bg_goal) background_now_ = std::min(bg_goal, background_now_ + bg_step);
        else if (background_now_ > bg_goal) background_now_ = std::max(bg_goal, background_now_ - bg_step);
        return background_now_;
    };

    uint64_t tr = tts_read_pos_.load(std::memory_order_relaxed);
    const uint64_t tdt = tts_drop_target_.load(std::memory_order_acquire);
    if (tr < tdt) {
        tr = tdt;
        tts_read_pos_.store(tr, std::memory_order_release);
    }
    const uint64_t tw = tts_write_pos_.load(std::memory_order_acquire);
    const uint64_t tavail = (tw > tr) ? (tw - tr) : 0ULL;
    const size_t tts_take = std::min(nframes, static_cast<size_t>(tavail));
    // Smooth click-free per-sample ducking envelope (5 ms attack -> 0.15f, 80 ms hold, 150 ms release -> 1.0f)
    constexpr float kDuckFloor = 0.15f;
    const unsigned int sr = std::max(8000U, sample_rate_.load(std::memory_order_relaxed));
    const float attack_step  = (1.0f - kDuckFloor) / std::max(1.0f, static_cast<float>(sr) * 0.005f);
    const float release_step = (1.0f - kDuckFloor) / std::max(1.0f, static_cast<float>(sr) * 0.150f);
    const int hold_reset     = static_cast<int>(sr / 12U); // ~83 ms hold across brief inter-chunk gaps

    float anim_peak = 0.0f;
    float tts_peak = 0.0f;
    float anim_sq_sum = 0.0f;
    float tts_sq_sum = 0.0f;
    size_t anim_n = 0;
    size_t tts_n = 0;

    if (tts_take > 0 || duck_gain_ < 0.9999f || duck_hold_samples_ > 0) {
        constexpr uint64_t kTtsMask = static_cast<uint64_t>(kTtsRingCap - 1);
        anim_n = nframes;
        tts_n = nframes;
        for (size_t i = 0; i < nframes; ++i) {
            float tts_s = 0.0f;
            if (i < tts_take) {
                tts_s = tts_ring_[static_cast<size_t>((tr + i) & kTtsMask)];
                duck_hold_samples_ = hold_reset;
                if (duck_gain_ > kDuckFloor) {
                    duck_gain_ = std::max(kDuckFloor, duck_gain_ - attack_step);
                }
            } else if (duck_hold_samples_ > 0) {
                --duck_hold_samples_;
            } else if (duck_gain_ < 1.0f) {
                duck_gain_ = std::min(1.0f, duck_gain_ + release_step);
            }
            if (use_boost) {
                const float own = dst[i] * (duck_gain_ * anim_g);
                const float bg = next_bg();
                const float lim_own = soft_limit_speaker(own);
                const float tts_scaled = tts_s * tts_g;
                dst[i] = soft_limit_speaker(own + tts_scaled) - (1.0f - bg) * lim_own;
                const float ap = std::fabs(lim_own * bg);
                if (ap > anim_peak) anim_peak = ap;
                anim_sq_sum += ap * ap;
                const float tp = std::fabs(tts_scaled);
                if (tp > tts_peak) tts_peak = tp;
                tts_sq_sum += tp * tp;
            } else {
                const float own_out = dst[i] * duck_gain_ * next_bg();
                float v = own_out + tts_s;
                if (v > 1.0f) v = 1.0f;
                else if (v < -1.0f) v = -1.0f;
                dst[i] = v;
                const float ap = std::fabs(own_out);
                if (ap > anim_peak) anim_peak = ap;
                anim_sq_sum += ap * ap;
                const float tp = std::fabs(tts_s);
                if (tp > tts_peak) tts_peak = tp;
                tts_sq_sum += tp * tp;
            }
        }
        if (tts_take > 0) {
            tts_read_pos_.store(tr + tts_take, std::memory_order_release);
        }
    } else if ((use_boost || bg_goal < 1.0f || background_now_ < 1.0f) && anim_take > 0) {
        anim_n = anim_take;
        for (size_t i = 0; i < anim_take; ++i) {
            const float out_s = (use_boost ? soft_limit_speaker(dst[i] * anim_g) : dst[i]) * next_bg();
            dst[i] = out_s;
            const float ap = std::fabs(out_s);
            if (ap > anim_peak) anim_peak = ap;
            anim_sq_sum += ap * ap;
        }
    } else if (anim_take > 0) {
        anim_n = anim_take;
        for (size_t i = 0; i < anim_take; ++i) {
            const float ap = std::fabs(dst[i]);
            if (ap > anim_peak) anim_peak = ap;
            anim_sq_sum += ap * ap;
        }
    }
    // Require meaningful frame energy (peak + RMS) so tiny ticks/breaths don't keep own_audio_floor pinned,
    // and separate moderate animation audio from genuinely loud squeak bursts (which risk KWS self-triggers).
    constexpr float kAnimAudiblePeak = 0.32f;
    constexpr float kAnimAudibleRms  = 0.10f;
    constexpr float kAnimLoudPeak    = 0.72f;
    constexpr float kAnimLoudRms     = 0.24f;
    constexpr float kTtsAudiblePeak  = 0.20f;
    constexpr float kTtsAudibleRms   = 0.06f;
    const float anim_rms = (anim_n > 0) ? std::sqrt(anim_sq_sum / static_cast<float>(anim_n)) : 0.0f;
    const float tts_rms  = (tts_n  > 0) ? std::sqrt(tts_sq_sum  / static_cast<float>(tts_n))  : 0.0f;
    const bool anim_audible = (anim_peak >= kAnimAudiblePeak && anim_rms >= kAnimAudibleRms);
    const bool anim_loud    = (anim_peak >= kAnimLoudPeak    && anim_rms >= kAnimLoudRms);
    const bool tts_audible  = (tts_peak  >= kTtsAudiblePeak  && tts_rms  >= kTtsAudibleRms);
    if (anim_audible || anim_loud || tts_audible) {
        const int64_t now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                   std::chrono::steady_clock::now().time_since_epoch())
                                   .count();
        if (anim_audible) {
            last_anim_audio_ms_.store(now_ms, std::memory_order_release);
        }
        if (anim_loud) {
            last_anim_loud_ms_.store(now_ms, std::memory_order_release);
        }
        if (tts_audible) {
            last_tts_audio_ms_.store(now_ms, std::memory_order_release);
        }
    }
    return (anim_take > tts_take) ? anim_take : tts_take;
}

bool DisplayOutput::init_fb() {
#ifndef __linux__
    return false;
#else
    fb_fd_ = ::open("/dev/fb0", O_RDWR | O_CLOEXEC);
    if (fb_fd_ < 0) return false;
    struct fb_var_screeninfo vinfo {};
    struct fb_fix_screeninfo finfo {};
    if (ioctl(fb_fd_, FBIOGET_VSCREENINFO, &vinfo) < 0 ||
        ioctl(fb_fd_, FBIOGET_FSCREENINFO, &finfo) < 0 ||
        vinfo.bits_per_pixel != 32 || finfo.line_length < 4 || finfo.smem_len == 0) {
        ::close(fb_fd_);
        fb_fd_ = -1;
        return false;
    }
    fb_w_ = vinfo.xres;
    fb_h_ = vinfo.yres;
    fb_bpp_ = vinfo.bits_per_pixel;
    fb_stride_ = finfo.line_length;
    fb_size_ = finfo.smem_len;
    // Detect byte channel offsets (default BGRA = 2,1,0,3; supports RGBA fbdev too)
    fb_b_off_ = 0;
    fb_g_off_ = 1;
    fb_r_off_ = 2;
    fb_a_off_ = 3;
    if (vinfo.red.length == 8 && vinfo.green.length == 8 && vinfo.blue.length == 8 &&
        (vinfo.red.offset % 8 == 0) && (vinfo.green.offset % 8 == 0) && (vinfo.blue.offset % 8 == 0)) {
        const uint32_t ro = vinfo.red.offset / 8;
        const uint32_t go = vinfo.green.offset / 8;
        const uint32_t bo = vinfo.blue.offset / 8;
        if (ro < 4 && go < 4 && bo < 4 && ro != go && ro != bo && go != bo) {
            fb_r_off_ = static_cast<uint8_t>(ro);
            fb_g_off_ = static_cast<uint8_t>(go);
            fb_b_off_ = static_cast<uint8_t>(bo);
            fb_a_off_ = static_cast<uint8_t>(6U - ro - go - bo);
        }
    }
    const uint64_t pan_off =
        static_cast<uint64_t>(vinfo.yoffset) * static_cast<uint64_t>(fb_stride_) +
        static_cast<uint64_t>(vinfo.xoffset) * 4ULL;
    fb_pan_off_ = (pan_off < fb_size_) ? static_cast<size_t>(pan_off) : 0;
    fb_map_ = mmap(nullptr, fb_size_, PROT_READ | PROT_WRITE, MAP_SHARED, fb_fd_, 0);
    if (fb_map_ == MAP_FAILED) {
        fb_map_ = nullptr;
        fb_w_ = fb_h_ = fb_bpp_ = fb_stride_ = 0;
        fb_size_ = 0;
        fb_pan_off_ = 0;
        ::close(fb_fd_);
        fb_fd_ = -1;
        return false;
    }
    return true;
#endif
}

void DisplayOutput::close() {
    std::lock_guard<std::mutex> lk(present_mtx_);
    close_locked();
}

void DisplayOutput::close_locked() {
    if (vot_ready_) {
        clear_black_locked();
#ifdef __linux__
        if (fn_disable_chn_) fn_disable_chn_(0, 0);
        if (fn_disable_layer_) fn_disable_layer_(0);
        if (fn_disable_) fn_disable_(0);
#endif
        vot_ready_ = false;
    }
    if (hbmedia_dl_) {
#ifdef __linux__
        fn_set_pub_attr_ = nullptr;
        fn_enable_ = nullptr;
        fn_disable_ = nullptr;
        fn_set_layer_attr_ = nullptr;
        fn_enable_layer_ = nullptr;
        fn_disable_layer_ = nullptr;
        fn_set_chn_attr_ = nullptr;
        fn_set_chn_crop_ = nullptr;
        fn_enable_chn_ = nullptr;
        fn_disable_chn_ = nullptr;
        fn_show_chn_ = nullptr;
        fn_hide_chn_ = nullptr;
#endif
        fn_send_frame_ = nullptr;
        dlclose(hbmedia_dl_);
        hbmedia_dl_ = nullptr;
    }
    for (auto it = preload_dl_.rbegin(); it != preload_dl_.rend(); ++it) {
        if (*it) dlclose(*it);
    }
    preload_dl_.clear();
#ifdef __linux__
    if (fb_map_) {
        munmap(fb_map_, fb_size_);
        fb_map_ = nullptr;
    }
#endif
    if (fb_fd_ >= 0) {
        ::close(fb_fd_);
        fb_fd_ = -1;
    }
    fb_w_ = fb_h_ = fb_bpp_ = fb_stride_ = 0;
    fb_size_ = 0;
    fb_pan_off_ = 0;
    for (int i = 0; i < 2; ++i) {
        if (rot_buf_[i]) {
            std::free(rot_buf_[i]);
            rot_buf_[i] = nullptr;
        }
    }
}

bool DisplayOutput::is_ready() const {
    std::lock_guard<std::mutex> lk(present_mtx_);
    return vot_ready_ || fb_fd_ >= 0;
}

std::string DisplayOutput::backend_name() const {
    std::lock_guard<std::mutex> lk(present_mtx_);
    if (vot_ready_) return "HB_VOT (libhbmedia.so 256x320 NV12 double-buf -> 240x320 MIPI)";
    if (fb_fd_ >= 0) {
        return "/dev/fb0 (" + std::to_string(fb_w_) + "x" + std::to_string(fb_h_) + "@" +
               std::to_string(fb_bpp_) + "bpp)";
    }
    return "none";
}

bool DisplayOutput::present_rotated_buffer(const uint8_t* rot_nv12, uint32_t fb_vis_w) {
    if (vot_ready_) {
        VotFrameInfo frame{const_cast<uint8_t*>(rot_nv12), nullptr,
                           static_cast<uint32_t>(kNv12Bytes), 0};
        // Use finite 100 ms timeout instead of -1 so VOT/IAR standby can NEVER deadlock IPC/display!
        const int rc = fn_send_frame_(0, 0, &frame, 100);
        if (rc != 0) {
            static std::atomic<uint64_t> s_vot_errs{0};
            const uint64_t c = s_vot_errs.fetch_add(1, std::memory_order_relaxed) + 1;
            if (c <= 5 || (c % 50) == 0) {
                LOONA_LOGW("hald.display", "HB_VOT_SendFrame failed rc=%d (total=%llu)",
                           rc, static_cast<unsigned long long>(c));
            }
            return false;
        }
        return true;
    }

    if (fb_map_ && fb_bpp_ == 32 && fb_stride_ >= 4 && fb_size_ > fb_pan_off_) {
        const uint8_t* y_plane = rot_nv12;
        const uint8_t* uv_plane = rot_nv12 + kDstW * kDstH;
        const size_t avail_bytes = fb_size_ - fb_pan_off_;
        const uint32_t max_rows_in_buf = static_cast<uint32_t>(avail_bytes / fb_stride_);
        const uint32_t max_y = std::min<uint32_t>({fb_h_, static_cast<uint32_t>(kDstH), max_rows_in_buf});
        const uint32_t max_x = std::min<uint32_t>({fb_w_, fb_vis_w, static_cast<uint32_t>(kDstW), fb_stride_ / 4});
        uint8_t line_buf[kDstW * 4];
        for (uint32_t y = 0; y < max_y; ++y) {
            const uint8_t* y_row = y_plane + y * kDstW;
            const uint8_t* uv_row = uv_plane + (y / 2) * kDstW;
            uint32_t x = 0;
            for (; x + 1 < max_x; x += 2) {
                const int U = static_cast<int>(uv_row[x]) - 128;
                const int V = static_cast<int>(uv_row[x + 1]) - 128;
                const int dB = 516 * U + 128;
                const int dG = -100 * U - 208 * V + 128;
                const int dR = 409 * V + 128;
                const int C0 = 298 * (static_cast<int>(y_row[x]) - 16);
                line_buf[x * 4 + fb_b_off_] = clamp_u8((C0 + dB) >> 8);
                line_buf[x * 4 + fb_g_off_] = clamp_u8((C0 + dG) >> 8);
                line_buf[x * 4 + fb_r_off_] = clamp_u8((C0 + dR) >> 8);
                line_buf[x * 4 + fb_a_off_] = 255;
                const int C1 = 298 * (static_cast<int>(y_row[x + 1]) - 16);
                line_buf[(x + 1) * 4 + fb_b_off_] = clamp_u8((C1 + dB) >> 8);
                line_buf[(x + 1) * 4 + fb_g_off_] = clamp_u8((C1 + dG) >> 8);
                line_buf[(x + 1) * 4 + fb_r_off_] = clamp_u8((C1 + dR) >> 8);
                line_buf[(x + 1) * 4 + fb_a_off_] = 255;
            }
            if (x < max_x) {
                const int U = static_cast<int>(uv_row[x & ~1U]) - 128;
                const int V = static_cast<int>(uv_row[(x & ~1U) + 1]) - 128;
                const int C = 298 * (static_cast<int>(y_row[x]) - 16);
                line_buf[x * 4 + fb_b_off_] = clamp_u8((C + 516 * U + 128) >> 8);
                line_buf[x * 4 + fb_g_off_] = clamp_u8((C - 100 * U - 208 * V + 128) >> 8);
                line_buf[x * 4 + fb_r_off_] = clamp_u8((C + 409 * V + 128) >> 8);
                line_buf[x * 4 + fb_a_off_] = 255;
            }
            // Single contiguous memcpy per scanline (4x fewer bus writes to uncached /dev/fb0)
            std::memcpy(static_cast<uint8_t*>(fb_map_) + fb_pan_off_ + static_cast<size_t>(y) * fb_stride_,
                        line_buf, max_x * 4);
        }
        return true;
    }
    return false;
}

bool DisplayOutput::send_nv12_320x256_locked(const uint8_t* nv12_320x256) {
    if ((!vot_ready_ && !fb_map_) || !nv12_320x256 || !rot_buf_[back_idx_]) return false;
    uint8_t* dst = rot_buf_[back_idx_];
    rotate_nv12_320x256_cw90(nv12_320x256, dst);
    bool ok = present_rotated_buffer(dst, kDstW);
    back_idx_ ^= 1;
    return ok;
}

bool DisplayOutput::send_nv12_320x256(const uint8_t* nv12_320x256) {
    std::lock_guard<std::mutex> lk(present_mtx_);
    return send_nv12_320x256_locked(nv12_320x256);
}

void DisplayOutput::set_face_theme(FaceThemeEngine* theme) {
    std::lock_guard<std::mutex> lk(present_mtx_);
    face_theme_ = theme;
}

bool DisplayOutput::send_nv12_320x240_centered(const uint8_t* nv12_320x240) {
    std::lock_guard<std::mutex> lk(present_mtx_);
    if ((!vot_ready_ && !fb_map_) || !nv12_320x240 || !rot_buf_[back_idx_]) return false;
    uint8_t* dst = rot_buf_[back_idx_];
    // Direct zero-copy rotation into visible columns x' = 0..239 (cols 240..255 are cropped by VOT)
    rotate_nv12_320x240_cw90_to_256x320(nv12_320x240, dst);
    bool ok = present_rotated_buffer(dst, 240);
    back_idx_ ^= 1;
    return ok;
}

bool DisplayOutput::send_nv12_320x240_themed(const uint8_t* nv12_320x240) {
    std::lock_guard<std::mutex> lk(present_mtx_);
    if ((!vot_ready_ && !fb_map_) || !nv12_320x240 || !rot_buf_[back_idx_]) return false;
    const uint8_t* src = nv12_320x240;
    if (face_theme_) {
        const uint8_t* themed = nullptr;
        if (face_theme_->process_nv12_320x240(nv12_320x240, themed) && themed) {
            src = themed;
        }
    }
    uint8_t* dst = rot_buf_[back_idx_];
    rotate_nv12_320x240_cw90_to_256x320(src, dst);
    bool ok = present_rotated_buffer(dst, 240);
    back_idx_ ^= 1;
    return ok;
}

bool DisplayOutput::send_yuv420p_320x256(const uint8_t* y, int y_stride,
                                         const uint8_t* u, int u_stride,
                                         const uint8_t* v, int v_stride) {
    std::lock_guard<std::mutex> lk(present_mtx_);
    if ((!vot_ready_ && !fb_map_) || !y || !u || !v || !rot_buf_[back_idx_]) return false;
    if (y_stride < kSrcW || u_stride < kSrcW / 2 || v_stride < kSrcW / 2) return false;
    const uint8_t *use_y = y, *use_u = u, *use_v = v;
    int ys = y_stride, us = u_stride, vs = v_stride;
    if (face_theme_) {
        const uint8_t *oy = nullptr, *ou = nullptr, *ov = nullptr;
        if (face_theme_->process_yuv420p_320x256(y, y_stride, u, u_stride, v, v_stride, oy, ou, ov)) {
            use_y = oy; use_u = ou; use_v = ov;
            ys = kSrcW; us = kSrcW / 2; vs = kSrcW / 2;
        }
    }
    uint8_t* dst = rot_buf_[back_idx_];
    yuv420p_to_nv12_cw90(use_y, ys, use_u, us, use_v, vs, dst);
    bool ok = present_rotated_buffer(dst, kDstW);
    back_idx_ ^= 1;
    return ok;
}

void DisplayOutput::clear_black_locked() {
    if (vot_ready_ && rot_buf_[back_idx_]) {
        uint8_t* dst = rot_buf_[back_idx_];
        std::memset(dst, 16, kDstW * kDstH);
        std::memset(dst + kDstW * kDstH, 128, kDstW * kDstH / 2);
        VotFrameInfo frame{dst, nullptr, static_cast<uint32_t>(kNv12Bytes), 0};
        fn_send_frame_(0, 0, &frame, -1);
        back_idx_ ^= 1;
    } else if (fb_map_) {
        std::memset(fb_map_, 0, fb_size_);
    }
}

void DisplayOutput::clear_black() {
    std::lock_guard<std::mutex> lk(present_mtx_);
    clear_black_locked();
}

bool has_inprocess_av_support() {
#ifdef LOONA_HAVE_AV
    return true;
#else
    return false;
#endif
}

inline bool check_stopped(const std::atomic<bool>& stop_flag, const StopSignal* stop_signal) {
    return stop_flag.load(std::memory_order_acquire) || (stop_signal && stop_signal->stopped());
}

void sleep_until_or_stop(std::chrono::steady_clock::time_point target,
                         const std::atomic<bool>& stop_flag,
                         StopSignal* stop_signal = nullptr) {
    if (stop_signal) {
        if (!check_stopped(stop_flag, stop_signal)) {
            stop_signal->wait_until(target, stop_flag);
        }
        return;
    }
    while (!stop_flag.load(std::memory_order_acquire)) {
        const auto now = std::chrono::steady_clock::now();
        if (now >= target) break;
        const auto step = std::min(target, now + std::chrono::milliseconds(20));
        std::this_thread::sleep_until(step);
    }
}

#ifdef LOONA_HAVE_AV
namespace {

class PacketQueue {
public:
    explicit PacketQueue(size_t max_pkts) : max_pkts_(max_pkts) {}
    ~PacketQueue() { clear(); }

    bool push(AVPacket* pkt, const std::atomic<bool>& stop_flag, const StopSignal* sig = nullptr) {
        std::unique_lock<std::mutex> lk(mtx_);
        while (!check_stopped(stop_flag, sig) && !closed_ && q_.size() >= max_pkts_) {
            cv_space_.wait_for(lk, std::chrono::milliseconds(20));
        }
        if (check_stopped(stop_flag, sig) || closed_) {
            av_packet_free(&pkt);
            return false;
        }
        q_.push_back(pkt);
        cv_data_.notify_one();
        return true;
    }

    // Returns nullptr on EOF or stop_flag
    AVPacket* pop(const std::atomic<bool>& stop_flag, const StopSignal* sig = nullptr) {
        std::unique_lock<std::mutex> lk(mtx_);
        while (!check_stopped(stop_flag, sig) && q_.empty() && !eof_) {
            cv_data_.wait_for(lk, std::chrono::milliseconds(20));
        }
        if (check_stopped(stop_flag, sig) || q_.empty()) {
            return nullptr;
        }
        AVPacket* pkt = q_.front();
        q_.pop_front();
        cv_space_.notify_one();
        return pkt;
    }

    void mark_eof() {
        {
            std::lock_guard<std::mutex> lk(mtx_);
            eof_ = true;
        }
        cv_data_.notify_all();
    }

    void abort() {
        {
            std::lock_guard<std::mutex> lk(mtx_);
            closed_ = true;
            eof_ = true;
        }
        cv_data_.notify_all();
        cv_space_.notify_all();
    }

    void clear() {
        std::lock_guard<std::mutex> lk(mtx_);
        while (!q_.empty()) {
            AVPacket* p = q_.front();
            q_.pop_front();
            av_packet_free(&p);
        }
    }

private:
    size_t max_pkts_;
    std::mutex mtx_;
    std::condition_variable cv_data_;
    std::condition_variable cv_space_;
    std::deque<AVPacket*> q_;
    bool eof_ = false;
    bool closed_ = false;
};

struct SwrState {
    SwrContext* ctx = nullptr;
    int out_rate = 16000;
    int in_rate = 0;
    int64_t in_layout = 0;
    AVSampleFormat in_fmt = AV_SAMPLE_FMT_NONE;

    ~SwrState() { reset(); }
    void reset() {
        if (ctx) {
            swr_free(&ctx);
            ctx = nullptr;
        }
        in_rate = 0;
        in_layout = 0;
        in_fmt = AV_SAMPLE_FMT_NONE;
    }

    bool ensure(int rate, int64_t layout, int channels, AVSampleFormat fmt, int target_out_rate) {
        if (rate <= 0) rate = 16000;
        if (layout == 0) {
            if (channels <= 0) return false;
            layout = av_get_default_channel_layout(channels);
        }
        if (layout == 0 || fmt == AV_SAMPLE_FMT_NONE || target_out_rate <= 0) return false;
        if (ctx && in_rate == rate && in_layout == layout && in_fmt == fmt && out_rate == target_out_rate) {
            return true;
        }
        reset();
        ctx = swr_alloc_set_opts(nullptr, AV_CH_LAYOUT_MONO, AV_SAMPLE_FMT_S16,
                                 target_out_rate, layout, fmt, rate, 0, nullptr);
        if (!ctx || swr_init(ctx) < 0) {
            reset();
            return false;
        }
        out_rate = target_out_rate;
        in_rate = rate;
        in_layout = layout;
        in_fmt = fmt;
        return true;
    }
};

#ifdef LOONA_HAVE_ALSA
// Matches AudioDevicePlay::init_pcm @ 0x10b4170 (16 kHz / negotiated rate, S16_LE, mono, period=320)
// Opens in SND_PCM_NONBLOCK so preemption/stop can NEVER hang inside snd_pcm_writei or snd_pcm_drain!
snd_pcm_t* open_alsa_pcm(const std::string& preferred_dev,
                         unsigned int desired_rate,
                         unsigned int& actual_rate_out,
                         std::string& used_dev) {
    const std::string fallback = (preferred_dev == "default") ? "loop2jack" : "default";
    const char* candidates[2] = { preferred_dev.c_str(), fallback.c_str() };

    for (const char* dev : candidates) {
        snd_pcm_t* handle = nullptr;
        int rc = snd_pcm_open(&handle, dev, SND_PCM_STREAM_PLAYBACK, SND_PCM_NONBLOCK);
        if (rc < 0) {
            std::this_thread::sleep_for(std::chrono::milliseconds(30));
            rc = snd_pcm_open(&handle, dev, SND_PCM_STREAM_PLAYBACK, SND_PCM_NONBLOCK);
        }
        if (rc < 0) continue;

        snd_pcm_hw_params_t* hw = nullptr;
        if (snd_pcm_hw_params_malloc(&hw) != 0 || !hw) {
            snd_pcm_close(handle);
            continue;
        }
        unsigned int actual_rate = desired_rate;
        // Match appinit.sh jackd (-r 16000 -p 320 -n 4) so loop2jack stays low-latency & jitter-free
        snd_pcm_uframes_t period = 320;
        snd_pcm_uframes_t buf_frames = 1280; // 4 x 320 = 80 ms @ 16 kHz
        bool ok = (snd_pcm_hw_params_any(handle, hw) >= 0 &&
                   snd_pcm_hw_params_set_access(handle, hw, SND_PCM_ACCESS_RW_INTERLEAVED) == 0 &&
                   snd_pcm_hw_params_set_format(handle, hw, SND_PCM_FORMAT_S16_LE) == 0 &&
                   snd_pcm_hw_params_set_channels(handle, hw, 1) == 0 &&
                   snd_pcm_hw_params_set_rate_near(handle, hw, &actual_rate, nullptr) == 0 &&
                   snd_pcm_hw_params_set_period_size_near(handle, hw, &period, nullptr) == 0);
        if (ok) {
            // Optional tight buffer cap (non-fatal if slave PCM enforces its own buffer size)
            snd_pcm_hw_params_set_buffer_size_near(handle, hw, &buf_frames);
            ok = (snd_pcm_hw_params(handle, hw) == 0);
        }
        snd_pcm_hw_params_free(hw);
        if (ok) {
            actual_rate_out = actual_rate;
            used_dev = dev;
            return handle;
        }
        snd_pcm_close(handle);
    }
    return nullptr;
}
#endif // LOONA_HAVE_ALSA

} // namespace
#endif // LOONA_HAVE_AV

bool benchmark_mp4_decode(const std::string& mp4_path,
                          uint64_t max_video_frames,
                          Mp4BenchStats& stats,
                          std::string& err) {
    stats = Mp4BenchStats{};
#ifndef LOONA_HAVE_AV
    (void)mp4_path;
    (void)max_video_frames;
    err = "Built without LOONA_HAVE_AV (libavformat/libavcodec)";
    return false;
#else
    using Clock = std::chrono::steady_clock;
    const auto t_start = Clock::now();

    AVFormatContext* fmt = nullptr;
    if (avformat_open_input(&fmt, mp4_path.c_str(), nullptr, nullptr) < 0) {
        err = "avformat_open_input failed: " + mp4_path;
        return false;
    }
    if (avformat_find_stream_info(fmt, nullptr) < 0) {
        avformat_close_input(&fmt);
        err = "avformat_find_stream_info failed";
        return false;
    }

    int v_idx = av_find_best_stream(fmt, AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
    int a_idx = av_find_best_stream(fmt, AVMEDIA_TYPE_AUDIO, -1, -1, nullptr, 0);

    AVCodecContext* v_ctx = nullptr;
    AVCodecContext* a_ctx = nullptr;
    SwsContext* sws = nullptr;
    SwrState swr;

    if (v_idx >= 0) {
        AVCodecParameters* par = fmt->streams[v_idx]->codecpar;
        const AVCodec* dec = avcodec_find_decoder(par->codec_id);
        if (dec) {
            v_ctx = avcodec_alloc_context3(dec);
            if (v_ctx) {
                v_ctx->thread_count = 2;
                v_ctx->thread_type = FF_THREAD_SLICE;
                if (avcodec_parameters_to_context(v_ctx, par) < 0 ||
                    avcodec_open2(v_ctx, dec, nullptr) < 0) {
                    avcodec_free_context(&v_ctx);
                } else {
                    stats.video_w = v_ctx->width;
                    stats.video_h = v_ctx->height;
                }
            }
        }
    }

    int bench_audio_rate = 16000;
    if (a_idx >= 0) {
        AVCodecParameters* par = fmt->streams[a_idx]->codecpar;
        const AVCodec* dec = avcodec_find_decoder(par->codec_id);
        if (dec) {
            a_ctx = avcodec_alloc_context3(dec);
            if (a_ctx) {
                if (avcodec_parameters_to_context(a_ctx, par) < 0 ||
                    avcodec_open2(a_ctx, dec, nullptr) < 0) {
                    avcodec_free_context(&a_ctx);
                } else {
                    bench_audio_rate = a_ctx->sample_rate > 0 ? a_ctx->sample_rate : 16000;
                    swr.ensure(bench_audio_rate,
                               static_cast<int64_t>(a_ctx->channel_layout),
                               a_ctx->channels, a_ctx->sample_fmt, bench_audio_rate);
                }
            }
        }
    }

    AVPacket* pkt = av_packet_alloc();
    AVFrame* frame = av_frame_alloc();
    if (!pkt || !frame) {
        av_frame_free(&frame);
        av_packet_free(&pkt);
        swr.reset();
        if (v_ctx) avcodec_free_context(&v_ctx);
        if (a_ctx) avcodec_free_context(&a_ctx);
        avformat_close_input(&fmt);
        err = "av_packet_alloc/av_frame_alloc failed";
        return false;
    }
    std::vector<uint8_t> rot_nv12(kNv12Bytes);
    std::vector<uint8_t> fallback_nv12(kNv12Bytes);
    std::vector<int16_t> pcm_buf(8192);

    auto process_video_frame = [&](AVFrame* f) {
        if (f->width <= 0 || f->height <= 0 || f->format == AV_PIX_FMT_NONE) return;
        const auto tr0 = Clock::now();
        if ((f->format == AV_PIX_FMT_YUV420P || f->format == AV_PIX_FMT_YUVJ420P) &&
            f->width == kSrcW && f->height == kSrcH &&
            f->linesize[0] >= kSrcW && f->linesize[1] >= kSrcW / 2 && f->linesize[2] >= kSrcW / 2) {
            stats.used_fast_yuv_path = true;
            yuv420p_to_nv12_cw90(f->data[0], f->linesize[0],
                                 f->data[1], f->linesize[1],
                                 f->data[2], f->linesize[2],
                                 rot_nv12.data());
        } else {
            sws = sws_getCachedContext(sws, f->width, f->height,
                                       static_cast<AVPixelFormat>(f->format),
                                       kSrcW, kSrcH, AV_PIX_FMT_NV12, SWS_FAST_BILINEAR,
                                       nullptr, nullptr, nullptr);
            if (sws) {
                uint8_t* dst_planes[4] = { fallback_nv12.data(), fallback_nv12.data() + kSrcW * kSrcH,
                                           nullptr, nullptr };
                int dst_lines[4] = { kSrcW, kSrcW, 0, 0 };
                sws_scale(sws, f->data, f->linesize, 0, f->height, dst_planes, dst_lines);
                rotate_nv12_320x256_cw90(fallback_nv12.data(), rot_nv12.data());
            }
        }
        stats.video_rotate_ms +=
            std::chrono::duration<double, std::milli>(Clock::now() - tr0).count();
        stats.video_frames++;
    };

    auto process_audio_frame = [&](AVFrame* f) {
        if (f->nb_samples <= 0) return;
        const int frate = f->sample_rate > 0 ? f->sample_rate : bench_audio_rate;
        if (!swr.ensure(frate, static_cast<int64_t>(f->channel_layout), f->channels,
                        static_cast<AVSampleFormat>(f->format), bench_audio_rate)) {
            return;
        }
        int need = swr_get_out_samples(swr.ctx, f->nb_samples);
        if (need <= 0) return;
        if (need > static_cast<int>(pcm_buf.size())) {
            pcm_buf.resize(static_cast<size_t>(need) + 1024);
        }
        uint8_t* out_ptr = reinterpret_cast<uint8_t*>(pcm_buf.data());
        int n_out = swr_convert(swr.ctx, &out_ptr, static_cast<int>(pcm_buf.size()),
                                const_cast<const uint8_t**>(f->extended_data),
                                f->nb_samples);
        if (n_out > 0) stats.audio_samples += static_cast<uint64_t>(n_out);
    };

    while (av_read_frame(fmt, pkt) >= 0) {
        if (pkt->stream_index == v_idx && v_ctx) {
            auto td0 = Clock::now();
            int sr = avcodec_send_packet(v_ctx, pkt);
            stats.video_decode_ms +=
                std::chrono::duration<double, std::milli>(Clock::now() - td0).count();
            while (sr == 0 || sr == AVERROR(EAGAIN)) {
                bool drained = false;
                while (true) {
                    auto td1 = Clock::now();
                    int r = avcodec_receive_frame(v_ctx, frame);
                    stats.video_decode_ms +=
                        std::chrono::duration<double, std::milli>(Clock::now() - td1).count();
                    if (r != 0) break;
                    drained = true;
                    process_video_frame(frame);
                    av_frame_unref(frame);
                    if (max_video_frames > 0 && stats.video_frames >= max_video_frames) {
                        break;
                    }
                }
                if (sr != AVERROR(EAGAIN) || !drained ||
                    (max_video_frames > 0 && stats.video_frames >= max_video_frames)) {
                    break;
                }
                td0 = Clock::now();
                sr = avcodec_send_packet(v_ctx, pkt);
                stats.video_decode_ms +=
                    std::chrono::duration<double, std::milli>(Clock::now() - td0).count();
            }
        } else if (pkt->stream_index == a_idx && a_ctx) {
            const auto ta0 = Clock::now();
            int sr = avcodec_send_packet(a_ctx, pkt);
            while (sr == 0 || sr == AVERROR(EAGAIN)) {
                bool drained = false;
                while (avcodec_receive_frame(a_ctx, frame) == 0) {
                    drained = true;
                    process_audio_frame(frame);
                    av_frame_unref(frame);
                }
                if (sr != AVERROR(EAGAIN) || !drained) break;
                sr = avcodec_send_packet(a_ctx, pkt);
            }
            stats.audio_decode_ms +=
                std::chrono::duration<double, std::milli>(Clock::now() - ta0).count();
        }
        av_packet_unref(pkt);
        if (max_video_frames > 0 && stats.video_frames >= max_video_frames) {
            break;
        }
    }

    // Flush video and audio decoders if we didn't hit max_video_frames
    if (v_ctx && (max_video_frames == 0 || stats.video_frames < max_video_frames)) {
        avcodec_send_packet(v_ctx, nullptr);
        while (avcodec_receive_frame(v_ctx, frame) == 0) {
            process_video_frame(frame);
            av_frame_unref(frame);
            if (max_video_frames > 0 && stats.video_frames >= max_video_frames) break;
        }
    }
    if (a_ctx && max_video_frames == 0) {
        const auto ta0 = Clock::now();
        avcodec_send_packet(a_ctx, nullptr);
        while (avcodec_receive_frame(a_ctx, frame) == 0) {
            process_audio_frame(frame);
            av_frame_unref(frame);
        }
        while (swr.ctx) {
            uint8_t* out_ptr = reinterpret_cast<uint8_t*>(pcm_buf.data());
            int tail = swr_convert(swr.ctx, &out_ptr, static_cast<int>(pcm_buf.size()), nullptr, 0);
            if (tail <= 0) break;
            stats.audio_samples += static_cast<uint64_t>(tail);
        }
        stats.audio_decode_ms +=
            std::chrono::duration<double, std::milli>(Clock::now() - ta0).count();
    }

    stats.total_ms = std::chrono::duration<double, std::milli>(Clock::now() - t_start).count();

    av_frame_free(&frame);
    av_packet_free(&pkt);
    if (sws) sws_freeContext(sws);
    swr.reset();
    if (v_ctx) avcodec_free_context(&v_ctx);
    if (a_ctx) avcodec_free_context(&a_ctx);
    avformat_close_input(&fmt);

    if (stats.video_frames == 0) {
        err = "No video frames decoded from " + mp4_path;
        return false;
    }
    return true;
#endif
}

bool play_material_synced(const std::string& mp4_path,
                          const std::string& txt_path,
                          Lpc54113Client* mcu,
                          DisplayOutput* display,
                          const PlayOptions& opts,
                          std::atomic<bool>& stop_flag) {
    TxtScript script;
    bool have_txt = false;
    if ((opts.enable_motors || opts.enable_leds) && !txt_path.empty()) {
        std::string err;
        if (load_txt_script(txt_path, script, err)) {
            have_txt = true;
            std::printf("[play] Loaded .txt: %zu frames (%.2fs @ 100 Hz)\n",
                        script.frames.size(), script.duration_sec());
        } else {
            std::fprintf(stderr, "[play] Warning: %s\n", err.c_str());
        }
    }

    const bool do_video  = opts.enable_video && display && display->is_ready() && !mp4_path.empty();
    const bool do_audio  = opts.enable_audio && !mp4_path.empty();
    const bool do_motors = opts.enable_motors && mcu && mcu->is_running() && have_txt;
    const bool do_leds   = opts.enable_leds && have_txt;

    if (!do_video && !do_audio && !do_motors && !do_leds) {
        std::fprintf(stderr, "[play] Nothing enabled/available to play.\n");
        return false;
    }

    // Exact waist handling matching SendScriptTool::send_script_by_line @ 0xf0a490:
    //   - Queries actual physical waist angles via cmd 6 (fallback 300, 300 on timeout).
    //   - is_adjust_waist == 1: skips TransitionGenerator and shifts col[4..5] by
    //     (cur_waist_l - script[0].waist_l) on frames 0..N-2.
    //   - is_adjust_waist != 1: applies TransitionGenerator over first N frames
    //     (N=50 in mode 80 Accompany, else N=20) in-place, preserving exact A/V sync.
    if (do_motors && ((opts.is_adjust_waist == 1 && script.frames.size() >= 2) ||
                      (opts.is_adjust_waist != 1 && script.frames.size() >= 3))) {
        MotorTelemetry cur_mot{};
        int16_t wl = 300;
        int16_t wr = 300;
        if (mcu->query_motors(cur_mot, 30)) {
            if (cur_mot.waist_left_angle >= kWaistAngleMin &&
                cur_mot.waist_left_angle <= kWaistTransitionMax) {
                wl = cur_mot.waist_left_angle;
            }
            if (cur_mot.waist_right_angle >= kWaistAngleMin &&
                cur_mot.waist_right_angle <= kWaistTransitionMax) {
                wr = cur_mot.waist_right_angle;
            }
        }
        if (opts.is_adjust_waist == 1) {
            apply_waist_adjust_offset(script, wl);
        } else {
            const size_t n_trans = (opts.mode_id == 80) ? 50 : 20;
            apply_waist_transition(script, wl, wr, n_trans);
        }
    }

    auto is_stopped = [&]() -> bool {
        return check_stopped(stop_flag, opts.stop_signal);
    };
    if (is_stopped()) return true;

#ifndef LOONA_HAVE_AV
    if (do_video || do_audio) {
        std::fprintf(stderr, "[play] Binary was compiled without LOONA_HAVE_AV (libavformat/libavcodec).\n"
                             "       Use scripts/build_aarch64.sh for full robot media support.\n");
    }
    const auto t0 = std::chrono::steady_clock::now() + std::chrono::milliseconds(40);
    const auto txt_t0 = t0 + std::chrono::milliseconds(std::max(0, opts.txt_delay_ms));
    if (do_motors || do_leds) {
        SysfsLedController local_leds;
        SysfsLedController* led_ctrl = opts.shared_leds;
        if (do_leds && !led_ctrl) {
            local_leds.open();
            led_ctrl = &local_leds;
        }
        size_t sent = 0;
        for (size_t i = 0; i < script.frames.size() && !is_stopped(); ++i) {
            auto target = txt_t0 + std::chrono::milliseconds(static_cast<int64_t>(i) * 10);
            sleep_until_or_stop(target, stop_flag, opts.stop_signal);
            if (is_stopped()) break;
            const auto& f = script.frames[i];
            if (do_leds && led_ctrl) led_ctrl->set_both(f.left_led, f.right_led);
            if (do_motors) mcu->send_raw(McuCmd::ScriptLine, f.spi_payload.data(), f.spi_payload.size());
            ++sent;
        }
        const bool preempted = is_stopped();
        if (do_motors && (preempted || opts.stop_motors_on_eof)) {
            mcu->send_script_stop_line();
            mcu->flush_tx(200);
        }
        if (!preempted && opts.on_txt_eof) {
            try { opts.on_txt_eof(); } catch (...) {}
        }
        std::printf("[play] Motors/LEDs finished: %zu / %zu frames @ 100 Hz\n", sent, script.frames.size());
    }
    return (do_motors || do_leds);
#else
    struct PlayResources {
        AVFormatContext* fmt = nullptr;
        AVCodecContext* v_ctx = nullptr;
        AVCodecContext* a_ctx = nullptr;
        SwrState swr;
        unsigned int audio_out_rate = 16000;
        JackAudioClient* jack = nullptr;
        JackAudioClient local_jack;
#ifdef LOONA_HAVE_ALSA
        snd_pcm_t* pcm = nullptr;
#endif
        std::shared_ptr<PacketQueue> video_q;
        std::shared_ptr<PacketQueue> audio_q;
        std::thread demux_thr;
        std::thread video_thr;
        std::thread audio_thr;
        std::thread motor_thr;
        std::atomic<bool>* stop_ptr = nullptr;
        StopSignal* sig_ptr = nullptr;

        ~PlayResources() {
            if (sig_ptr) sig_ptr->clear_on_trigger();
            if (demux_thr.joinable() || video_thr.joinable() ||
                audio_thr.joinable() || motor_thr.joinable()) {
                if (stop_ptr) stop_ptr->store(true, std::memory_order_release);
                if (video_q) video_q->abort();
                if (audio_q) audio_q->abort();
                if (demux_thr.joinable()) demux_thr.join();
                if (video_thr.joinable()) video_thr.join();
                if (audio_thr.joinable()) audio_thr.join();
                if (motor_thr.joinable()) motor_thr.join();
            }
            if (video_q) video_q->clear();
            if (audio_q) audio_q->clear();
            swr.reset();
            local_jack.close();
#ifdef LOONA_HAVE_ALSA
            if (pcm) {
                snd_pcm_close(pcm);
                pcm = nullptr;
            }
#endif
            if (v_ctx) avcodec_free_context(&v_ctx);
            if (a_ctx) avcodec_free_context(&a_ctx);
            if (fmt) avformat_close_input(&fmt);
        }
    } res;
    res.stop_ptr = &stop_flag;
    res.sig_ptr = opts.stop_signal;

    int v_idx = -1;
    int a_idx = -1;

    if (do_video || do_audio) {
        if (avformat_open_input(&res.fmt, mp4_path.c_str(), nullptr, nullptr) < 0 ||
            avformat_find_stream_info(res.fmt, nullptr) < 0) {
            std::fprintf(stderr, "[play] Failed to open MP4: %s\n", mp4_path.c_str());
            if (res.fmt) avformat_close_input(&res.fmt);
        } else {
            if (do_video) {
                v_idx = av_find_best_stream(res.fmt, AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
                if (v_idx >= 0) {
                    AVCodecParameters* par = res.fmt->streams[v_idx]->codecpar;
                    const AVCodec* dec = avcodec_find_decoder(par->codec_id);
                    if (dec) {
                        res.v_ctx = avcodec_alloc_context3(dec);
                        if (res.v_ctx) {
                            res.v_ctx->thread_count = 2;
                            res.v_ctx->thread_type = FF_THREAD_SLICE;
                            if (avcodec_parameters_to_context(res.v_ctx, par) < 0 ||
                                avcodec_open2(res.v_ctx, dec, nullptr) < 0) {
                                avcodec_free_context(&res.v_ctx);
                                v_idx = -1;
                            }
                        } else {
                            v_idx = -1;
                        }
                    }
                }
            }
            if (do_audio) {
                a_idx = av_find_best_stream(res.fmt, AVMEDIA_TYPE_AUDIO, -1, -1, nullptr, 0);
                if (a_idx >= 0) {
                    AVCodecParameters* par = res.fmt->streams[a_idx]->codecpar;
                    const AVCodec* dec = avcodec_find_decoder(par->codec_id);
                    if (dec) {
                        res.a_ctx = avcodec_alloc_context3(dec);
                        if (res.a_ctx) {
                            if (avcodec_parameters_to_context(res.a_ctx, par) < 0 ||
                                avcodec_open2(res.a_ctx, dec, nullptr) < 0) {
                                avcodec_free_context(&res.a_ctx);
                                a_idx = -1;
                            }
                        } else {
                            a_idx = -1;
                        }
                    }
                }
            }
        }
    }

    const bool run_video = (res.fmt && v_idx >= 0 && res.v_ctx);
    bool run_audio = (res.fmt && a_idx >= 0 && res.a_ctx);

    // Open native libjack.so.0 (preferred, ~20 ms latency, matches stock jackPlayer) OR fall back
    // to ALSA (loop2jack/default) BEFORE computing t0 so audio, video, and 100 Hz motors align!
    if (run_audio) {
        const unsigned int in_rate =
            res.a_ctx->sample_rate > 0 ? static_cast<unsigned int>(res.a_ctx->sample_rate) : 16000U;
        if (opts.prefer_jack) {
            if (opts.shared_jack && opts.shared_jack->is_open()) {
                res.jack = opts.shared_jack;
                res.jack->clear();
            } else if (res.local_jack.open("loona_play_audio")) {
                res.jack = &res.local_jack;
            }
        }
        if (res.jack) {
            res.audio_out_rate = res.jack->sample_rate();
            std::printf("[play] Audio JACK connected (%u Hz <- %u Hz, float32 mono)\n",
                        res.audio_out_rate, in_rate);
            if (!res.swr.ensure(static_cast<int>(in_rate),
                                static_cast<int64_t>(res.a_ctx->channel_layout),
                                res.a_ctx->channels, res.a_ctx->sample_fmt,
                                static_cast<int>(res.audio_out_rate))) {
                res.jack = nullptr;
                res.local_jack.close();
                run_audio = false;
            }
        }
#ifdef LOONA_HAVE_ALSA
        if (run_audio && !res.jack) {
            unsigned int out_rate = 16000U;
            std::string used_dev;
            res.pcm = open_alsa_pcm(opts.audio_alsa_dev, 16000U, out_rate, used_dev);
            if (!res.pcm) {
                std::fprintf(stderr, "[play] Warning: ALSA open failed (%s/fallback); skipping audio.\n",
                             opts.audio_alsa_dev.c_str());
                run_audio = false;
            } else {
                res.audio_out_rate = out_rate;
                std::printf("[play] Audio ALSA opened: '%s' (%u Hz <- %u Hz, S16_LE, mono)\n",
                            used_dev.c_str(), out_rate, in_rate);
                if (!res.swr.ensure(static_cast<int>(in_rate),
                                    static_cast<int64_t>(res.a_ctx->channel_layout),
                                    res.a_ctx->channels, res.a_ctx->sample_fmt,
                                    static_cast<int>(out_rate))) {
                    snd_pcm_close(res.pcm);
                    res.pcm = nullptr;
                    run_audio = false;
                }
            }
        }
#else
        if (run_audio && !res.jack) {
            run_audio = false;
        }
#endif
    }

    if (is_stopped()) {
        return true;
    }
    if (!run_video && !run_audio && !do_motors && !do_leds) {
        std::fprintf(stderr, "[play] No playable streams opened.\n");
        return false;
    }

    res.video_q = std::make_shared<PacketQueue>(64);
    res.audio_q = std::make_shared<PacketQueue>(128);

    // Wire instant StopSignal preemption directly into PacketQueues via weak_ptr (zero 20 ms stall!)
    if (opts.stop_signal) {
        std::weak_ptr<PacketQueue> wv = res.video_q;
        std::weak_ptr<PacketQueue> wa = res.audio_q;
        opts.stop_signal->set_on_trigger([wv, wa]() {
            if (auto vq = wv.lock()) vq->abort();
            if (auto aq = wa.lock()) aq->abort();
        });
    }

    // Read all AVStream metadata BEFORE spawning demux_thr so demux_thr has exclusive access to res.fmt!
    auto stream_start_us = [&](int s_idx) -> int64_t {
        if (!res.fmt || s_idx < 0) return AV_NOPTS_VALUE;
        AVStream* st = res.fmt->streams[s_idx];
        if (st->start_time == AV_NOPTS_VALUE || st->time_base.den <= 0 || st->time_base.num <= 0) {
            return AV_NOPTS_VALUE;
        }
        return av_rescale_q(st->start_time, st->time_base, AVRational{1, 1000000});
    };
    const int64_t v_start_us = run_video ? stream_start_us(v_idx) : AV_NOPTS_VALUE;
    const int64_t a_start_us = run_audio ? stream_start_us(a_idx) : AV_NOPTS_VALUE;
    int64_t av_origin_us = 0;
    if (v_start_us != AV_NOPTS_VALUE && a_start_us != AV_NOPTS_VALUE) {
        av_origin_us = std::min(v_start_us, a_start_us);
    } else if (v_start_us != AV_NOPTS_VALUE) {
        av_origin_us = v_start_us;
    } else if (a_start_us != AV_NOPTS_VALUE) {
        av_origin_us = a_start_us;
    }
    const int64_t audio_lead_us =
        (a_start_us != AV_NOPTS_VALUE && a_start_us > av_origin_us)
            ? std::min<int64_t>(a_start_us - av_origin_us, 5000000LL)
            : 0;

    AVRational v_time_base{0, 1};
    bool v_valid_tb = false;
    double v_fps = (std::isfinite(opts.video_fps) && opts.video_fps > 0.0 && opts.video_fps <= 120.0)
                       ? opts.video_fps
                       : 0.0;
    if (run_video && res.fmt) {
        AVStream* vs = res.fmt->streams[v_idx];
        v_time_base = vs->time_base;
        v_valid_tb = (v_time_base.num > 0 && v_time_base.den > 0);
        if (v_fps <= 0.0) {
            double r_fps = (vs->avg_frame_rate.den > 0) ? av_q2d(vs->avg_frame_rate) : 0.0;
            if (!std::isfinite(r_fps) || r_fps <= 0.0 || r_fps > 120.0) {
                r_fps = (vs->r_frame_rate.den > 0) ? av_q2d(vs->r_frame_rate) : 0.0;
            }
            v_fps = (std::isfinite(r_fps) && r_fps > 0.0 && r_fps <= 120.0) ? r_fps : 24.0;
        }
    } else if (v_fps <= 0.0) {
        v_fps = 24.0;
    }

    // Shared monotonic start clock (50 ms lead-in so demuxer pre-fills first packets)
    const auto t0 = std::chrono::steady_clock::now() + std::chrono::milliseconds(50);
    const auto txt_t0 = t0 + std::chrono::milliseconds(std::max(0, opts.txt_delay_ms));

    try {
    // 1. Single Demuxer Thread -> pushes packets to video_q and audio_q
    if (run_video || run_audio) {
        res.demux_thr = std::thread([&]() {
            while (!is_stopped()) {
                AVPacket* pkt = av_packet_alloc();
                if (!pkt) break;
                int rc = av_read_frame(res.fmt, pkt);
                if (rc < 0) {
                    av_packet_free(&pkt);
                    break;
                }
                if (run_video && pkt->stream_index == v_idx) {
                    res.video_q->push(pkt, stop_flag, opts.stop_signal);
                } else if (run_audio && pkt->stream_index == a_idx) {
                    res.audio_q->push(pkt, stop_flag, opts.stop_signal);
                } else {
                    av_packet_free(&pkt);
                }
            }
            res.video_q->mark_eof();
            res.audio_q->mark_eof();
        });
    }

    // 2. Direct In-Process Video Thread: H.264 -> fused YUV420P CW90 NV12 -> HB_VOT_SendFrame
    if (run_video) {
        res.video_thr = std::thread([&, v_time_base, v_valid_tb, v_fps]() {
            AVFrame* frame = av_frame_alloc();
            if (!frame) {
                res.video_q->abort();
                return;
            }
            SwsContext* sws = nullptr;
            std::vector<uint8_t> fallback_nv12;

            const double frame_us = 1e6 / v_fps;
            uint64_t rendered = 0;
            uint64_t dropped = 0;
            uint64_t decoded_idx = 0;
            bool prev_dropped = false;
            int64_t base_pts_us = (v_start_us != AV_NOPTS_VALUE) ? av_origin_us : AV_NOPTS_VALUE;

            auto render_frame = [&](AVFrame* f) {
                if (f->width <= 0 || f->height <= 0 || f->format == AV_PIX_FMT_NONE) return;
                int64_t delay_us = static_cast<int64_t>(static_cast<double>(decoded_idx) * frame_us);
                if (opts.video_fps <= 0.0 && v_valid_tb && f->best_effort_timestamp != AV_NOPTS_VALUE) {
                    const int64_t cur_us =
                        av_rescale_q(f->best_effort_timestamp, v_time_base, AVRational{1, 1000000});
                    constexpr int64_t kSafePtsBound = INT64_MAX / 2;
                    if (cur_us != AV_NOPTS_VALUE &&
                        cur_us >= -kSafePtsBound && cur_us <= kSafePtsBound) {
                        if (base_pts_us == AV_NOPTS_VALUE) base_pts_us = cur_us;
                        if (base_pts_us >= -kSafePtsBound && base_pts_us <= kSafePtsBound &&
                            cur_us >= base_pts_us) {
                            const int64_t pts_us = cur_us - base_pts_us;
                            // Guard against corrupt huge (>1h) PTS jumps
                            if (pts_us >= 0 && pts_us <= 3600000000LL) {
                                delay_us = pts_us;
                            }
                        }
                    }
                }
                ++decoded_idx;
                const auto target = t0 + std::chrono::microseconds(delay_us);
                const auto now = std::chrono::steady_clock::now();
                if (target > now) {
                    sleep_until_or_stop(target, stop_flag, opts.stop_signal);
                    prev_dropped = false;
                } else if (!prev_dropped && (now - target) > std::chrono::milliseconds(45)) {
                    // Transient lag catch-up: skip at most 1 consecutive stale frame to stay A/V synced
                    prev_dropped = true;
                    ++dropped;
                    return;
                } else {
                    prev_dropped = false;
                }
                if (is_stopped()) return;

                if ((f->format == AV_PIX_FMT_YUV420P || f->format == AV_PIX_FMT_YUVJ420P) &&
                    f->width == kSrcW && f->height == kSrcH &&
                    f->linesize[0] >= kSrcW && f->linesize[1] >= kSrcW / 2 && f->linesize[2] >= kSrcW / 2) {
                    display->send_yuv420p_320x256(f->data[0], f->linesize[0],
                                                  f->data[1], f->linesize[1],
                                                  f->data[2], f->linesize[2]);
                } else {
                    sws = sws_getCachedContext(sws, f->width, f->height,
                                               static_cast<AVPixelFormat>(f->format),
                                               kSrcW, kSrcH, AV_PIX_FMT_NV12, SWS_FAST_BILINEAR,
                                               nullptr, nullptr, nullptr);
                    if (sws) {
                        if (fallback_nv12.size() != kNv12Bytes) fallback_nv12.resize(kNv12Bytes);
                        uint8_t* dst_planes[4] = { fallback_nv12.data(),
                                                   fallback_nv12.data() + kSrcW * kSrcH,
                                                   nullptr, nullptr };
                        int dst_lines[4] = { kSrcW, kSrcW, 0, 0 };
                        sws_scale(sws, f->data, f->linesize, 0, f->height, dst_planes, dst_lines);
                        display->send_nv12_320x256(fallback_nv12.data());
                    }
                }
                ++rendered;
            };

            while (!is_stopped()) {
                AVPacket* pkt = res.video_q->pop(stop_flag, opts.stop_signal);
                if (!pkt) break;
                int sr = avcodec_send_packet(res.v_ctx, pkt);
                while (!is_stopped() && (sr == 0 || sr == AVERROR(EAGAIN))) {
                    bool drained = false;
                    while (!is_stopped() && avcodec_receive_frame(res.v_ctx, frame) == 0) {
                        drained = true;
                        render_frame(frame);
                        av_frame_unref(frame);
                    }
                    if (sr != AVERROR(EAGAIN) || !drained) break;
                    sr = avcodec_send_packet(res.v_ctx, pkt);
                }
                av_packet_free(&pkt);
            }
            if (!is_stopped()) {
                avcodec_send_packet(res.v_ctx, nullptr);
                while (!is_stopped() && avcodec_receive_frame(res.v_ctx, frame) == 0) {
                    render_frame(frame);
                    av_frame_unref(frame);
                }
            }
            res.video_q->abort();
            if (sws) sws_freeContext(sws);
            av_frame_free(&frame);
            std::printf("[play] Video finished: %llu frames rendered, %llu dropped (%s)\n",
                        static_cast<unsigned long long>(rendered),
                        static_cast<unsigned long long>(dropped),
                        display->backend_name().c_str());
        });
    }

    // 3. Direct In-Process Audio Thread: AAC -> swr_convert(S16_LE mono) -> JACK (preferred) or ALSA
    if (run_audio) {
        res.audio_thr = std::thread([&]() {
            AVFrame* frame = av_frame_alloc();
            if (!frame) {
                res.audio_q->abort();
                return;
            }
            std::vector<int16_t> pcm_buf(8192);
            bool out_dead = false;
            sleep_until_or_stop(t0 + std::chrono::microseconds(audio_lead_us), stop_flag, opts.stop_signal);

            auto write_pcm = [&](const int16_t* samples, int count) {
                if (count <= 0 || out_dead) return;
                if (res.jack) {
                    int written = 0;
                    auto last_progress = std::chrono::steady_clock::now();
                    while (written < count && !is_stopped() && !out_dead) {
                        if (!res.jack->is_open()) {
                            out_dead = true;
                            break;
                        }
                        const size_t n = res.jack->push_s16(
                            samples + written, static_cast<size_t>(count - written), 1.0f);
                        if (n > 0) {
                            written += static_cast<int>(n);
                            last_progress = std::chrono::steady_clock::now();
                        } else {
                            if (std::chrono::steady_clock::now() - last_progress > std::chrono::milliseconds(1000)) {
                                out_dead = true;
                                break;
                            }
                            sleep_until_or_stop(std::chrono::steady_clock::now() + std::chrono::milliseconds(5),
                                                stop_flag, opts.stop_signal);
                        }
                    }
                    return;
                }
#ifdef LOONA_HAVE_ALSA
                snd_pcm_t* pcm = res.pcm;
                if (!pcm) { out_dead = true; return; }
                int written = 0;
                // Wall-clock stall watchdog (1000 ms): immune to 100 Hz SIGUSR1 -EINTR in snd_pcm_wait
                // AND bounds persistent -EPIPE recovery loops on a broken PCM backend!
                auto last_progress = std::chrono::steady_clock::now();
                while (written < count && !is_stopped() && !out_dead) {
                    snd_pcm_sframes_t r =
                        snd_pcm_writei(pcm, samples + written, static_cast<snd_pcm_uframes_t>(count - written));
                    if (r == -EAGAIN) {
                        int wr = snd_pcm_wait(pcm, 20);
                        if (wr < 0 && wr != -EINTR && snd_pcm_recover(pcm, wr, 1) < 0) {
                            out_dead = true;
                            break;
                        }
                        if (std::chrono::steady_clock::now() - last_progress > std::chrono::milliseconds(1000)) {
                            out_dead = true;
                            break;
                        }
                        continue;
                    }
                    if (r < 0) {
                        if (r != -EINTR && snd_pcm_recover(pcm, static_cast<int>(r), 1) < 0) {
                            out_dead = true;
                            break;
                        }
                        if (std::chrono::steady_clock::now() - last_progress > std::chrono::milliseconds(1000)) {
                            out_dead = true;
                            break;
                        }
                        continue;
                    }
                    if (r == 0) {
                        if (std::chrono::steady_clock::now() - last_progress > std::chrono::milliseconds(1000)) {
                            out_dead = true;
                            break;
                        }
                        std::this_thread::sleep_for(std::chrono::milliseconds(1));
                        continue;
                    }
                    last_progress = std::chrono::steady_clock::now();
                    written += static_cast<int>(r);
                }
#else
                out_dead = true;
#endif
            };

            auto emit_audio_frame = [&](AVFrame* f) {
                if (out_dead || f->nb_samples <= 0) return;
                const int frate = f->sample_rate > 0
                                      ? f->sample_rate
                                      : (res.a_ctx->sample_rate > 0 ? res.a_ctx->sample_rate : 16000);
                if (!res.swr.ensure(frate, static_cast<int64_t>(f->channel_layout), f->channels,
                                    static_cast<AVSampleFormat>(f->format),
                                    static_cast<int>(res.audio_out_rate))) {
                    return;
                }
                int need = swr_get_out_samples(res.swr.ctx, f->nb_samples);
                if (need <= 0) return;
                if (need > static_cast<int>(pcm_buf.size())) {
                    pcm_buf.resize(static_cast<size_t>(need) + 1024);
                }
                uint8_t* out_ptr = reinterpret_cast<uint8_t*>(pcm_buf.data());
                int n_out = swr_convert(res.swr.ctx, &out_ptr, static_cast<int>(pcm_buf.size()),
                                        const_cast<const uint8_t**>(f->extended_data),
                                        f->nb_samples);
                if (n_out > 0) write_pcm(pcm_buf.data(), n_out);
            };

            while (!is_stopped() && !out_dead) {
                AVPacket* pkt = res.audio_q->pop(stop_flag, opts.stop_signal);
                if (!pkt) break;
                int sr = avcodec_send_packet(res.a_ctx, pkt);
                while (!is_stopped() && !out_dead && (sr == 0 || sr == AVERROR(EAGAIN))) {
                    bool drained = false;
                    while (!is_stopped() && !out_dead && avcodec_receive_frame(res.a_ctx, frame) == 0) {
                        drained = true;
                        emit_audio_frame(frame);
                        av_frame_unref(frame);
                    }
                    if (sr != AVERROR(EAGAIN) || !drained) break;
                    sr = avcodec_send_packet(res.a_ctx, pkt);
                }
                av_packet_free(&pkt);
            }

            // Flush AAC decoder and SwrContext completely on normal EOF so tail isn't clipped
            if (!is_stopped() && !out_dead) {
                avcodec_send_packet(res.a_ctx, nullptr);
                while (!is_stopped() && !out_dead && avcodec_receive_frame(res.a_ctx, frame) == 0) {
                    emit_audio_frame(frame);
                    av_frame_unref(frame);
                }
                while (!is_stopped() && !out_dead && res.swr.ctx) {
                    uint8_t* out_ptr = reinterpret_cast<uint8_t*>(pcm_buf.data());
                    int tail = swr_convert(res.swr.ctx, &out_ptr, static_cast<int>(pcm_buf.size()), nullptr, 0);
                    if (tail <= 0) break;
                    write_pcm(pcm_buf.data(), tail);
                }
            }

            if (res.jack) {
                if (is_stopped() || out_dead) {
                    res.jack->clear();
                } else {
                    // Interruptible EOF ringbuffer drain (bound covers full kRingCap at any sample rate)
                    const uint64_t sr = std::max<uint64_t>(1U, res.audio_out_rate);
                    const uint64_t rem = res.jack->buffered_samples();
                    const int64_t ring_cap_ms = std::min<int64_t>(
                        35000, static_cast<int64_t>((JackAudioClient::kRingCap * 1000ULL) / sr) + 500);
                    const int64_t max_wait_ms = std::min<int64_t>(
                        ring_cap_ms, static_cast<int64_t>((rem * 1000ULL) / sr) + 250);
                    const auto drain_deadline =
                        std::chrono::steady_clock::now() + std::chrono::milliseconds(max_wait_ms);
                    while (!is_stopped() && res.jack->is_open()) {
                        const size_t left = res.jack->buffered_samples();
                        if (left == 0) break;
                        const auto now = std::chrono::steady_clock::now();
                        if (now >= drain_deadline) break;
                        const int64_t step = std::min<int64_t>(
                            20, std::max<int64_t>(2, static_cast<int64_t>((left * 1000ULL) / sr)));
                        sleep_until_or_stop(std::min(drain_deadline, now + std::chrono::milliseconds(step)),
                                            stop_flag, opts.stop_signal);
                    }
                    if (is_stopped()) {
                        res.jack->clear();
                    } else if (res.jack == &res.local_jack && res.jack->is_open()) {
                        // Let JACK flush the final 20 ms period before local_jack.close() deactivates it
                        sleep_until_or_stop(std::chrono::steady_clock::now() + std::chrono::milliseconds(40),
                                            stop_flag, opts.stop_signal);
                    }
                }
            } else {
#ifdef LOONA_HAVE_ALSA
                snd_pcm_t* pcm = res.pcm;
                if (pcm) {
                    if (is_stopped() || out_dead) {
                        snd_pcm_drop(pcm);
                    } else {
                        // Start short clips (< start_threshold) stuck in SND_PCM_STATE_PREPARED before draining!
                        if (snd_pcm_state(pcm) == SND_PCM_STATE_PREPARED) {
                            snd_pcm_start(pcm);
                        }
                        // Interruptible EOF buffer drain (bounded to <=250 ms; never blocks preemption!)
                        const auto drain_deadline =
                            std::chrono::steady_clock::now() + std::chrono::milliseconds(250);
                        while (!is_stopped()) {
                            snd_pcm_sframes_t delay = 0;
                            if (snd_pcm_delay(pcm, &delay) != 0 || delay <= 0) break;
                            const auto now = std::chrono::steady_clock::now();
                            if (now >= drain_deadline) break;
                            const int64_t wait_ms = std::min<int64_t>(
                                20, std::max<int64_t>(2, (static_cast<int64_t>(delay) * 1000LL) /
                                                             static_cast<int64_t>(std::max(1U, res.audio_out_rate))));
                            sleep_until_or_stop(std::min(drain_deadline, now + std::chrono::milliseconds(wait_ms)),
                                                stop_flag, opts.stop_signal);
                        }
                        if (is_stopped()) {
                            snd_pcm_drop(pcm);
                        }
                    }
                }
#endif
            }
            res.audio_q->abort();
            av_frame_free(&frame);
        });
    }

    // 4. Motor + Ear LED Thread: exact 100 Hz (10 ms) pacing, zero-alloc SPI + persistent pwrite LEDs
    if (do_motors || do_leds) {
        res.motor_thr = std::thread([&]() {
            SysfsLedController local_leds;
            SysfsLedController* led_ctrl = opts.shared_leds;
            if (do_leds && !led_ctrl) {
                local_leds.open();
                led_ctrl = &local_leds;
            }
            size_t sent = 0;
            for (size_t i = 0; i < script.frames.size() && !is_stopped(); ++i) {
                const auto target = txt_t0 + std::chrono::milliseconds(static_cast<int64_t>(i) * 10);
                sleep_until_or_stop(target, stop_flag, opts.stop_signal);
                if (is_stopped()) break;

                const auto& f = script.frames[i];
                if (do_leds && led_ctrl) {
                    led_ctrl->set_both(f.left_led, f.right_led);
                }
                if (do_motors) {
                    mcu->send_raw(McuCmd::ScriptLine, f.spi_payload.data(), f.spi_payload.size());
                }
                ++sent;
            }
            const bool preempted = is_stopped();
            if (do_motors && (preempted || opts.stop_motors_on_eof)) {
                // Exact match to SendScriptTool: stop-line sent on preemption (or CLI exit),
                // NOT between chained normal-EOF daemon animations so transitions stay fluid!
                mcu->send_script_stop_line();
                mcu->flush_tx(200);
            }
            if (!preempted && opts.on_txt_eof) {
                try { opts.on_txt_eof(); } catch (...) {}
            }
            std::printf("[play] Motors/LEDs finished: %zu / %zu frames @ 100 Hz\n",
                        sent, script.frames.size());
        });
    }
    } catch (...) {
        return false;
    }

    // Join demuxer, video, and audio FIRST, then fire on_mp4_eof (99998) once BOTH video and
    // audio have finished cleanly (prevents clipping trailing speech/SFX!), then join motor_thr.
    if (res.demux_thr.joinable()) res.demux_thr.join();
    if (is_stopped()) {
        res.video_q->abort();
        res.audio_q->abort();
    }
    if (res.video_thr.joinable()) res.video_thr.join();
    if (res.audio_thr.joinable()) res.audio_thr.join();
    if ((run_video || run_audio || ((opts.enable_video || opts.enable_audio) && !mp4_path.empty())) &&
        !is_stopped() && opts.on_mp4_eof) {
        if (!run_video && !run_audio) {
            LOONA_LOGW("hald.media", "MP4 missing/unopenable (%s); emitting fallback mp4_eof to prevent state wedge",
                       mp4_path.c_str());
        }
        try { opts.on_mp4_eof(); } catch (...) {}
    }
    if (res.motor_thr.joinable()) res.motor_thr.join();
    else if ((opts.enable_motors || opts.enable_leds) && !txt_path.empty() && !is_stopped() && opts.on_txt_eof) {
        LOONA_LOGW("hald.media", "TXT script missing/empty (%s); emitting fallback txt_eof to prevent state wedge",
                   txt_path.c_str());
        try { opts.on_txt_eof(); } catch (...) {}
    }
    return true;
#endif
}

} // namespace loona_hal
