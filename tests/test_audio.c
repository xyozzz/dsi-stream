// Runs the DSi's sound code against a simulated clock and network.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include "../client/source/audio.c"
uint32_t faketick = 0xFFF00000u;   // wraps early on, as the real one does every 2 minutes
void adpcm_encode(int *state, const int16_t *in, AudChan *out);
int main(int argc, char **argv)
{
    double loss = atof(argv[1]), jitter = atof(argv[2]), drift = atof(argv[3]);
    (void)argc; srand(1);
    enum { SECS = 60, NP = SECS * AUD_RATE / AUD_N };
    static AudPkt pk[NP]; static double due[NP]; int st[4] = {0};
    for (int i = 0; i < NP; i++) {
        int16_t pcm[AUD_N * 2];
        for (int j = 0; j < AUD_N; j++) {
            double t = (double)(i * AUD_N + j) / AUD_RATE;
            pcm[j*2] = 12000 * sin(t * 2 * M_PI * 440); pcm[j*2+1] = 12000 * sin(t * 2 * M_PI * 1000);
        }
        pk[i].magic = AUD_MAGIC; pk[i].seq = 65000 + i;    // wraps too
        adpcm_encode(st, pcm, pk[i].cur);
        if (i) memcpy(pk[i].prev, pk[i-1].cur, sizeof pk[i].prev);
        due[i] = (double)i * AUD_N / AUD_RATE * (1 + drift) + jitter * rand() / RAND_MAX;
        if (i && due[i] < due[i-1]) due[i] = due[i-1];
        if (rand() < loss * RAND_MAX) due[i] = -1;
    }
    audio_start();
    uint32_t t0 = faketick; int next = 0, resyncs = 0; uint32_t heard = 0;
    double jumps = 0, quiet = 0, n = 0; int16_t old = 0;
    for (double now = 0; now < SECS - 1; now += 0.002) {
        faketick = t0 + (uint32_t)(uint64_t)(now * AUD_RATE * 1024);
        uint32_t play = (uint32_t)((uint64_t)(now * AUD_RATE * 1024) >> 10);
        for (; heard < play; heard++) {                    // what the speaker gets
            int16_t v = ring[0][heard % RING];
            if (now > 0.5) { n++; if (abs(v - old) > 2500) jumps++; quiet += v == 0 && old == 0; }
            old = v;
        }
        while (next < NP && due[next] <= now) {
            if (due[next] >= 0) { bool s = synced; int f = (int)(written - played); audio_packet(&pk[next]); if (s && f < 64 && next > 5) resyncs++; }
            next++;
        }
        if ((int)(now * 500) % 8 == 0) audio_tick();
    }
    printf("loss %.0f%% jitter %.0f ms drift %+.2f%%: silent %.2f%%, clicks %.1f/min, delay %d ms, resyncs %d\n",
           loss * 100, jitter * 1000, drift * 100, 100 * quiet / n, jumps, fill_avg * 1000 / AUD_RATE, resyncs);
    return 0;
}
