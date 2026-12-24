// Sound: two looping channels read a ring buffer that packets keep filled.
#include <string.h>
#include <nds.h>
#include "proto.h"
#include "audio.h"

#define RING 16384                 // samples per channel, half a second
#define TARGET (AUD_RATE * 70 / 1000)  // delay that rides out Wi-Fi jitter

static int16_t ring[2][RING] __attribute__((aligned(32)));
static int16_t tmp[AUD_N] __attribute__((aligned(32)));
static bool started, synced;
static uint32_t last_tick, rest;
static uint32_t played, written, cleared;  // running sample counts; wrap is fine
static uint16_t next_seq;
static int fill_avg;

// The two timers can't be read at once, so check that the top half held still
static uint32_t ticks(void)
{
    uint32_t hi, lo, hi2 = TIMER_DATA(1);
    do { hi = hi2; lo = TIMER_DATA(0); hi2 = TIMER_DATA(1); } while (hi != hi2);
    return hi << 16 | lo;
}

// The sound hardware runs off the same clock: one sample every 1024 ticks
static void update_played(void)
{
    uint32_t t = ticks();
    rest += t - last_tick;
    last_tick = t;
    played += rest >> 10;
    rest &= 1023;
}

static void put(int ch, uint32_t at, const int16_t *src, int n)
{
    while (n > 0) {
        uint32_t o = at % RING;
        int c = n < (int)(RING - o) ? n : (int)(RING - o);
        if (src) { memcpy(&ring[ch][o], src, c * 2); src += c; }
        else memset(&ring[ch][o], 0, c * 2);
        DC_FlushRange(&ring[ch][o], c * 2);
        at += c; n -= c;
    }
}

void audio_start(void)
{
    memset(ring, 0, sizeof ring);
    DC_FlushRange(ring, sizeof ring);
    soundEnable();
    // Asking for AUD_RATE gives a timer period of exactly 512; 32768 would give 511
    soundPlaySample(ring[0], SoundFormat_16Bit, sizeof ring[0], AUD_RATE, 127, 0, true, 0);
    soundPlaySample(ring[1], SoundFormat_16Bit, sizeof ring[1], AUD_RATE, 127, 127, true, 0);
    last_tick = ticks();
    started = true;
}

void audio_silence(void)
{
    if (!started) return;
    synced = false;
    memset(ring, 0, sizeof ring);
    DC_FlushRange(ring, sizeof ring);
}

// Wipe what has played, so a gap is silent instead of an echo
void audio_tick(void)
{
    if (!started) return;
    update_played();
    if (!synced) return;
    int n = (int)(played - 64 - cleared);
    if (n <= 0) return;
    if (n > RING / 2) { audio_silence(); return; }
    put(0, cleared, NULL, n);
    put(1, cleared, NULL, n);
    cleared += n;
}

static void add_block(const AudChan *c)
{
    // Clocks differ slightly between the PC and here: play one sample more
    // or less per block to stay near the target delay
    int n = AUD_N;
    fill_avg += ((int)(written - played) - fill_avg) >> 4;
    if (fill_avg > TARGET + 500) n--;
    for (int ch = 0; ch < 2; ch++) {
        adpcm_decode(&c[ch], tmp);
        put(ch, written, tmp, n);
        if (fill_avg < TARGET - 500) put(ch, written + AUD_N, &tmp[AUD_N - 1], 1);
    }
    written += fill_avg < TARGET - 500 ? n + 1 : n;
}

void audio_packet(const AudPkt *p)
{
    if (!started) return;
    update_played();
    int16_t gap = p->seq - next_seq;
    int fill = (int)(written - played);
    if (synced && gap < 0 && gap > -50) return;          // late or repeated
    if (!synced || gap < 0 || gap > 6 || fill < 64 || fill > RING - 8 * AUD_N) {
        audio_silence();
        cleared = played;
        written = played + TARGET;
        fill_avg = TARGET;
        synced = true;
        gap = 0;
    }
    for (; gap > 1; gap--) {
        put(0, written, NULL, AUD_N);
        put(1, written, NULL, AUD_N);
        written += AUD_N;
    }
    if (gap == 1) add_block(p->prev);                     // the lost one rides along
    add_block(p->cur);
    next_seq = p->seq + 1;
}
