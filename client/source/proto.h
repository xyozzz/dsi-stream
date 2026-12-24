// Wire format shared by the DSi client and the PC server. Little endian.
#pragma once
#include <stdint.h>

#define SCR_W 256
#define SCR_H 192
#define BLK_W 64
#define BLK_H 48
#define NBLK  (BLK_W * BLK_H)

#define VID_MAGIC 0x5644      // "DV"
#define INP_MAGIC 0x324B5344  // "DSK2"
#define KEYS_MOUSE  0x8000  // the touch screen is driving the mouse
#define KEYS_ROBLOX 0x4000  // same, with right click held to turn the camera
#define VF_LAST   1           // last packet of a frame
#define PKT_MAX   1400        // keeps every packet under the Wi-Fi MTU

// PC -> DSi. Each packet decodes on its own, starting at block `start`.
typedef struct __attribute__((packed, aligned(4))) {
    uint16_t magic, seq, frame, start;
    uint16_t ts;      // server ms clock, echoed back to measure RTT
    uint16_t flags;
} VidHdr;             // 12 bytes, then 16-bit codec words

// DSi -> PC, 60 times a second.
typedef struct __attribute__((packed, aligned(4))) {
    uint32_t magic;
    uint32_t counter;  // goes up with every packet, so old ones can't be replayed
    uint16_t session;  // random per launch: a change means "send everything"
    uint16_t ack;      // newest seq received
    uint32_t ackbits[2]; // bit n set = seq (ack-1-n) received
    uint16_t ts;       // echoed VidHdr.ts
    uint16_t keys;     // libnds KEY_* bits, plus KEYS_MOUSE
    uint8_t  tx, ty, touching, have; // have = at least one packet received
    uint16_t fps, decode_us;         // measured on the DSi
    uint8_t  drops, reason;          // reconnects, and why: 1 Wi-Fi ended, 2 went silent
    uint16_t overflow;               // packets the Wi-Fi driver had no room for
    uint8_t  want_fps, sound;        // 0 = automatic frame rate; 1 = send sound
    uint16_t rescues;                // missed Wi-Fi interrupts caught by polling
    uint64_t tag;      // siphash(key, nonce + everything above)
} InpPkt;              // 48 bytes

// PC -> DSi, answering a packet it can't verify: use this nonce from now on.
#define NONCE_MAGIC 0x4844    // "DH"
typedef struct __attribute__((packed, aligned(4))) {
    uint16_t magic, pad;
    uint8_t  nonce[8];
    uint64_t tag;      // siphash(key, everything above)
} NoncePkt;            // 20 bytes

uint64_t siphash(const uint8_t key[16], const void *data, uint32_t len);

// Sound, PC -> DSi: a block and a copy of the one before, in case that got lost
#define AUD_MAGIC 0x4144      // "DA"
#define AUD_N     512         // samples per block and channel
#define AUD_RATE  32728       // the DSi's sound clock (33513982 / 1024)

typedef struct __attribute__((packed, aligned(4))) {
    int16_t pred;
    uint8_t index, pad;
    uint8_t data[AUD_N / 2];
} AudChan;

typedef struct __attribute__((packed, aligned(4))) {
    uint16_t magic, seq;
    AudChan cur[2], prev[2];
} AudPkt;

void adpcm_decode(const AudChan *c, int16_t *out);

// Codec words, for consecutive 4x4 blocks in raster order:
//   10nnnnnn nnnnnnnn             skip n blocks
//   11nnnnnn nnnnnnnn, colour     n solid blocks
//   0 c0, 0 c1, mask16            2 colours, 1 bit per pixel
//   0 c0, 1 c1, idx16, idx16      4 colours, 2 bits per pixel
void decode_blocks(const uint16_t *p, const uint16_t *end, int block, uint16_t *fb);

// Colour 5/8 a + 3/8 b, on all RGB555 channels at once
static inline uint32_t mix53(uint32_t a, uint32_t b) {
    return (((5 * (a & 0x7C1F) + 3 * (b & 0x7C1F)) >> 3) & 0x7C1F)
         | (((5 * (a & 0x03E0) + 3 * (b & 0x03E0)) >> 3) & 0x03E0);
}
