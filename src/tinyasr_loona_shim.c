/*
 * Thin C helper linked together with libtinyasr.a into libtinyasr_loona.so
 * for zero-copy int16 PCM -> float32 streaming from Python 3.8 ctypes on Loona
 * (Horizon X3M, 4x ARM Cortex-A53, glibc 2.28, no numpy).
 */
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "tinyasr.h"

#define SHIM_CHUNK 4096

static void push_silence(tinyasr_file *f, size_t n_samples) {
    if (!f || n_samples == 0) return;
    float zeros[SHIM_CHUNK];
    memset(zeros, 0, sizeof(zeros));
    while (n_samples > 0) {
        size_t take = n_samples > SHIM_CHUNK ? SHIM_CHUNK : n_samples;
        tinyasr_file_push(f, zeros, take);
        n_samples -= take;
    }
}

void tinyasr_file_push_pcm16(tinyasr_file *f,
                             const int16_t *pcm16,
                             size_t n_samples,
                             size_t pad_lead_samples,
                             size_t pad_trail_samples) {
    if (!f) return;
    push_silence(f, pad_lead_samples);
    if (pcm16 && n_samples > 0) {
        float buf[SHIM_CHUNK];
        const float inv = 1.0f / 32768.0f;
        size_t off = 0;
        while (off < n_samples) {
            size_t take = n_samples - off;
            if (take > SHIM_CHUNK) take = SHIM_CHUNK;
            for (size_t i = 0; i < take; ++i) {
                buf[i] = (float)pcm16[off + i] * inv;
            }
            tinyasr_file_push(f, buf, take);
            off += take;
        }
    }
    push_silence(f, pad_trail_samples);
}
