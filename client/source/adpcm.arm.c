// IMA ADPCM, one state per channel. Decoder runs on the DSi, encoder on the PC.
#include "proto.h"
#ifdef ARM9
#include <nds.h>
#else
#define ITCM_CODE
#endif

static const int16_t steps[89] = {
    7,8,9,10,11,12,13,14,16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,107,118,130,143,157,173,
    190,209,230,253,279,307,337,371,408,449,494,544,598,658,724,796,876,963,1060,1166,1282,1411,1552,1707,
    1878,2066,2272,2499,2749,3024,3327,3660,4026,4428,4871,5358,5894,6484,7132,7845,8630,9493,10442,11487,
    12635,13899,15289,16818,18500,20350,22385,24623,27086,29794,32767 };
static const int8_t moves[8] = { -1, -1, -1, -1, 2, 4, 6, 8 };

static inline void advance(int *pred, int *index, int code)
{
    int step = steps[*index], d = step >> 3;
    if (code & 4) d += step;
    if (code & 2) d += step >> 1;
    if (code & 1) d += step >> 2;
    int p = *pred + (code & 8 ? -d : d);
    *pred = p > 32767 ? 32767 : p < -32768 ? -32768 : p;
    int i = *index + moves[code & 7];
    *index = i < 0 ? 0 : i > 88 ? 88 : i;
}

ITCM_CODE void adpcm_decode(const AudChan *c, int16_t *out)
{
    int pred = c->pred, index = c->index > 88 ? 88 : c->index;
    for (int i = 0; i < AUD_N / 2; i++) {
        int b = c->data[i];
        advance(&pred, &index, b & 15); *out++ = pred;
        advance(&pred, &index, b >> 4); *out++ = pred;
    }
}

#ifndef ARM9
// in: interleaved stereo. state: pred and index for each channel.
void adpcm_encode(int *state, const int16_t *in, AudChan *out)
{
    for (int ch = 0; ch < 2; ch++) {
        int *pred = &state[ch * 2], *index = &state[ch * 2 + 1];
        out[ch].pred = *pred; out[ch].index = *index; out[ch].pad = 0;
        for (int i = 0; i < AUD_N; i++) {
            int d = in[i * 2 + ch] - *pred, code = 0, step = steps[*index];
            if (d < 0) { code = 8; d = -d; }
            if (d >= step) { code |= 4; d -= step; }
            if (d >= step >> 1) { code |= 2; d -= step >> 1; }
            if (d >= step >> 2) code |= 1;
            advance(pred, index, code);
            if (i & 1) out[ch].data[i >> 1] |= code << 4;
            else out[ch].data[i >> 1] = code;
        }
    }
}
#endif
