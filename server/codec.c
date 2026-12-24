// Encoder. Sends only blocks that changed, picks the cheapest good mode for
// each, and tracks what the DSi is showing so lost packets can be repaired.
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include "../client/source/proto.h"

typedef struct { uint8_t bytes; uint16_t w[4]; float err; } Cand;

typedef struct {
    uint8_t  sent[NBLK][48];   // source pixels when each block was last sent
    uint8_t  valid[NBLK];      // 0 = the DSi doesn't have this block
    uint8_t  mode[NBLK];       // bytes used last time
    uint16_t seqof[NBLK];      // packet that carried it
    uint16_t wait[NBLK];       // frames it has been waiting
    uint16_t seq, frame;
    float rough;               // smoothed lambda: how squeezed the picture is
    float lambda;              // error traded per byte; rises when bits are short
} Enc;

Enc *enc_new(void) { Enc *e = calloc(1, sizeof *e); e->lambda = 30; return e; }
void enc_free(Enc *e) { free(e); }
void enc_reset(Enc *e) { memset(e->valid, 0, sizeof e->valid); }
float enc_roughness(Enc *e) { return e->rough; }
void enc_setseq(Enc *e, int s) { e->seq = s; }

// Resend one row of blocks, so a still picture keeps the link visibly alive.
void enc_refresh(Enc *e) {
    static int row;
    row = (row + 1) % BLK_H;
    memset(e->valid + row * BLK_W, 0, BLK_W);
}

// Packet `seq` never arrived: resend its blocks unless a newer one has them.
void enc_lost(Enc *e, int seq) {
    for (int b = 0; b < NBLK; b++)
        if (e->valid[b] && e->seqof[b] == (uint16_t)seq) e->valid[b] = 0;
}

static inline int q5(float v) { int i = (int)(v * 31.f / 255.f + .5f); return i < 0 ? 0 : i > 31 ? 31 : i; }
static inline uint16_t pack(const float *c) { return q5(c[0]) | q5(c[1]) << 5 | q5(c[2]) << 10; }
static inline void unpack(uint32_t c, float *o) {
    for (int i = 0; i < 3; i++) o[i] = ((c >> (5 * i)) & 31) * (255.f / 31.f);
}
static inline float dist(const float *a, const float *b) {
    float r = a[0] - b[0], g = a[1] - b[1], l = a[2] - b[2];
    return r * r * 0.9f + g * g * 1.4f + l * l * 0.7f;
}
static float assign(float px[16][3], const uint16_t *pal, int n, uint8_t *idx) {
    float p[4][3], e = 0;
    for (int i = 0; i < n; i++) unpack(pal[i], p[i]);
    for (int i = 0; i < 16; i++) {
        float best = 1e30f;
        for (int k = 0; k < n; k++) {
            float d = dist(px[i], p[k]);
            if (d < best) { best = d; idx[i] = k; }
        }
        e += best;
    }
    return e;
}

static void candidates(const uint8_t *s, Cand c[3]) {
    float px[16][3], m[3] = { 0 };
    for (int i = 0; i < 16; i++) for (int k = 0; k < 3; k++) m[k] += px[i][k] = s[i * 3 + k];
    for (int k = 0; k < 3; k++) m[k] /= 16;
    uint8_t idx[16];
    uint16_t pal[4];

    // solid
    pal[0] = pack(m);
    c[0].bytes = 4; c[0].w[0] = pal[0]; c[0].err = assign(px, pal, 1, idx);
    c[1] = c[2] = c[0];
    if (c[0].err < 200) return;

    // main colour axis
    float cv[6] = { 0 }, ax[3] = { 1, 1, 1 };
    for (int i = 0; i < 16; i++) {
        float r = px[i][0] - m[0], g = px[i][1] - m[1], b = px[i][2] - m[2];
        cv[0] += r * r; cv[1] += r * g; cv[2] += r * b; cv[3] += g * g; cv[4] += g * b; cv[5] += b * b;
    }
    // start from the strongest channel so the iteration can't start orthogonal
    if (cv[0] >= cv[3] && cv[0] >= cv[5]) { ax[0] = cv[0]; ax[1] = cv[1]; ax[2] = cv[2]; }
    else if (cv[3] >= cv[5]) { ax[0] = cv[1]; ax[1] = cv[3]; ax[2] = cv[4]; }
    else { ax[0] = cv[2]; ax[1] = cv[4]; ax[2] = cv[5]; }
    for (int it = 0; it < 4; it++) {
        float x = cv[0] * ax[0] + cv[1] * ax[1] + cv[2] * ax[2];
        float y = cv[1] * ax[0] + cv[3] * ax[1] + cv[4] * ax[2];
        float z = cv[2] * ax[0] + cv[4] * ax[1] + cv[5] * ax[2];
        float l = sqrtf(x * x + y * y + z * z) + 1e-9f;
        ax[0] = x / l; ax[1] = y / l; ax[2] = z / l;
    }
    float lo = 1e9f, hi = -1e9f, t[16], a[2][3] = { { 0 } };
    int n[2] = { 0 };
    for (int i = 0; i < 16; i++) {
        t[i] = 0;
        for (int k = 0; k < 3; k++) t[i] += (px[i][k] - m[k]) * ax[k];
        if (t[i] < lo) lo = t[i];
        if (t[i] > hi) hi = t[i];
        int g = t[i] > 0; n[g]++;
        for (int k = 0; k < 3; k++) a[g][k] += px[i][k];
    }

    // 2 colours: mean of each side
    if (n[0] && n[1]) {
        for (int g = 0; g < 2; g++) { for (int k = 0; k < 3; k++) a[g][k] /= n[g]; pal[g] = pack(a[g]); }
        c[1].bytes = 6; c[1].err = assign(px, pal, 2, idx);
        uint16_t mask = 0;
        for (int i = 0; i < 16; i++) mask |= idx[i] << i;
        c[1].w[0] = pal[0]; c[1].w[1] = pal[1]; c[1].w[2] = mask;
    }

    // 4 colours: ends of the axis, then one least-squares refinement
    float ends[2][3];
    for (int k = 0; k < 3; k++) { ends[0][k] = m[k] + ax[k] * lo; ends[1][k] = m[k] + ax[k] * hi; }
    c[2].bytes = 8; c[2].err = 1e30f;
    for (int pass = 0; pass < 2; pass++) {
        pal[0] = pack(ends[0]); pal[1] = pack(ends[1]);
        pal[2] = mix53(pal[0], pal[1]); pal[3] = mix53(pal[1], pal[0]);
        float err = assign(px, pal, 4, idx);
        if (err < c[2].err) {
            uint32_t bits = 0;
            for (int i = 0; i < 16; i++) bits |= (uint32_t)idx[i] << (2 * i);
            c[2].err = err;
            c[2].w[0] = pal[0]; c[2].w[1] = pal[1] | 0x8000; c[2].w[2] = bits; c[2].w[3] = bits >> 16;
        }
        static const float wt[4] = { 0, 1, .375f, .625f };
        float aa = 0, ab = 0, bb = 0, xa[3] = { 0 }, xb[3] = { 0 };
        for (int i = 0; i < 16; i++) {
            float v = wt[idx[i]], u = 1 - v;
            aa += u * u; ab += u * v; bb += v * v;
            for (int k = 0; k < 3; k++) { xa[k] += u * px[i][k]; xb[k] += v * px[i][k]; }
        }
        float det = aa * bb - ab * ab;
        if (det < 1e-3f) break;
        for (int k = 0; k < 3; k++) {
            ends[0][k] = (xa[k] * bb - xb[k] * ab) / det;
            ends[1][k] = (xb[k] * aa - xa[k] * ab) / det;
        }
    }
}

static int cmpf(const void *a, const void *b) {
    float x = *(const float *)a, y = *(const float *)b;
    return (x < y) - (x > y);
}

// img: 256x192 BGRx. Writes packets at out + i*PKT_MAX and their sizes to
// lens. Returns the packet count, 0 if nothing changed.
int enc_frame(Enc *e, const uint8_t *img, int stride, int budget, int ts,
              uint8_t *out, int *lens, int maxpk)
{
    static __thread uint8_t src[NBLK][48];
    static __thread Cand cand[NBLK][3];
    static __thread float prio[NBLK], sorted[NBLK];
    static __thread uint8_t pick[NBLK];
    int nch = 0;

    for (int b = 0; b < NBLK; b++) {
        const uint8_t *s = img + (b / BLK_W) * 4 * stride + (b % BLK_W) * 16;
        uint8_t *d = src[b];
        int diff = 0;
        for (int y = 0; y < 4; y++, s += stride)
            for (int x = 0; x < 4; x++, d += 3) { d[0] = s[x*4+2]; d[1] = s[x*4+1]; d[2] = s[x*4]; }
        for (int i = 0; i < 48; i++) { int v = src[b][i] - e->sent[b][i]; diff += v * v; }
        prio[b] = 0;
        if (!e->valid[b]) prio[b] = 1e7f;
        else if (diff > 300) prio[b] = diff;
        if (prio[b] > 0) { prio[b] *= 1 + e->wait[b]; candidates(src[b], cand[b]); nch++; }
    }

    // Raise lambda until the frame fits; relax it slowly when there is room
    int total;
    e->lambda *= 0.8f;
    if (e->lambda < 15) e->lambda = 15;
    for (;;) {
        total = 0;
        for (int b = 0; b < NBLK; b++) {
            if (prio[b] <= 0) continue;
            int k = 0;
            float best = cand[b][0].err + 4 * e->lambda;
            for (int j = 1; j < 3; j++) {
                float c = cand[b][j].err + cand[b][j].bytes * e->lambda;
                if (c < best) { best = c; k = j; }
            }
            pick[b] = k;
            total += cand[b][k].bytes;
        }
        if (total <= budget || e->lambda > 40000) break;
        e->lambda *= 1.4f;
    }

    e->rough += (e->lambda - e->rough) * 0.06f;

    // Still too big: the most visible blocks go now, the rest wait their turn
    float cut = 0;
    if (total > budget && nch) {
        int n = 0;
        for (int b = 0; b < NBLK; b++) if (prio[b] > 0) sorted[n++] = prio[b];
        qsort(sorted, n, sizeof *sorted, cmpf);
        int keep = (int)((long)n * budget / total);
        cut = sorted[keep < n ? keep : n - 1];
    }
    // Room to spare: sharpen blocks that were sent in a cheap mode
    int spare = budget - total;
    for (int b = 0; b < NBLK && spare > budget / 2; b++)
        if (prio[b] <= 0 && e->mode[b] < 8) {
            candidates(src[b], cand[b]);
            int k = cand[b][2].err + 15 * 8 < cand[b][1].err + 15 * 6 ? 2 : 1;
            if (cand[b][k].bytes > e->mode[b]) { prio[b] = 1; pick[b] = k; spare -= 8; }
            else e->mode[b] = 8;  // already as good as it gets
        }

    int npk = 0, len = 0, skip = 0, spent = 0;
    uint16_t *w = NULL, *run = NULL;
    uint32_t runcol = 0;
    e->frame++;
    for (int b = 0; b < NBLK; b++) {
        int send = prio[b] > 0 && spent < budget + PKT_MAX;
        if (send && cut > 0 && prio[b] < cut) send = 0;
        if (!send) {
            if (prio[b] > 0 && e->wait[b] < 1000) e->wait[b]++;
            skip++; run = NULL;
            continue;
        }
        Cand *c = &cand[b][pick[b]];
        if (!w || len + c->bytes + 2 > PKT_MAX) {
            if (w) lens[npk++] = len;
            if (npk == maxpk) { w = NULL; break; }
            VidHdr *h = (VidHdr *)(out + npk * PKT_MAX);
            *h = (VidHdr){ VID_MAGIC, ++e->seq, e->frame, b, ts, 0 };
            w = (uint16_t *)(h + 1); len = sizeof *h; skip = 0; run = NULL;
        }
        if (skip) { *w++ = 0x8000 | skip; len += 2; skip = 0; }
        if (c->bytes == 4) {
            if (run && runcol == c->w[0]) ++*run;
            else { run = w; runcol = c->w[0]; *w++ = 0xC001; *w++ = c->w[0]; len += 4; spent += 4; }
        } else {
            memcpy(w, c->w, c->bytes); w += c->bytes / 2; len += c->bytes; spent += c->bytes; run = NULL;
        }
        memcpy(e->sent[b], src[b], 48);
        e->valid[b] = 1; e->mode[b] = c->bytes; e->seqof[b] = e->seq; e->wait[b] = 0;
    }
    if (w) lens[npk++] = len;
    if (npk) ((VidHdr *)(out + (npk - 1) * PKT_MAX))->flags = VF_LAST;
    return npk;
}
