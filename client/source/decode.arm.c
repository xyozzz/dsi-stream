// Block decoder. Built as ARM code in ITCM on the DSi, and as plain C on the PC.
#include "proto.h"
#ifdef ARM9
#include <nds.h>
#else
#define ITCM_CODE
#endif

typedef uint32_t __attribute__((may_alias)) u32a;
#define STRIDE (SCR_W / 2)  // in 32-bit words

static inline u32a *blk_ptr(uint16_t *fb, int b) {
    return (u32a *)(fb + (b >> 6) * (SCR_W * 4) + (b & 63) * 4);
}

ITCM_CODE void decode_blocks(const uint16_t *p, const uint16_t *end, int b, uint16_t *fb)
{
    while (p < end && b < NBLK) {
        uint32_t w = *p++;
        if (w & 0x8000) {
            int n = w & 0x3FFF;
            if (!(w & 0x4000)) { b += n; continue; }
            if (p >= end) return;
            uint32_t c = *p++;
            c |= c << 16;
            if (n > NBLK - b) n = NBLK - b;
            while (n--) {
                u32a *d = blk_ptr(fb, b++);
                for (int y = 0; y < 4; y++, d += STRIDE) d[0] = d[1] = c;
            }
            continue;
        }
        if (end - p < 2) return;
        uint32_t c1 = *p++;
        u32a *d = blk_ptr(fb, b++);
        if (!(c1 & 0x8000)) {
            uint32_t m = *p++;
            uint32_t t[4] = { w | w << 16, c1 | w << 16, w | c1 << 16, c1 | c1 << 16 };
            for (int y = 0; y < 4; y++, d += STRIDE, m >>= 4) {
                d[0] = t[m & 3];
                d[1] = t[(m >> 2) & 3];
            }
        } else {
            if (end - p < 2) return;
            c1 &= 0x7FFF;
            uint32_t m = p[0] | (uint32_t)p[1] << 16;
            p += 2;
            uint32_t t[4] = { w, c1, mix53(w, c1), mix53(c1, w) };
            for (int y = 0; y < 4; y++, d += STRIDE, m >>= 8) {
                d[0] = t[m & 3] | t[(m >> 2) & 3] << 16;
                d[1] = t[(m >> 4) & 3] | t[(m >> 6) & 3] << 16;
            }
        }
    }
}
