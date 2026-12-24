// SipHash-2-4, used to authenticate packets with the shared key.
#include <string.h>
#include "proto.h"

#define ROT(x, b) ((x) << (b) | (x) >> (64 - (b)))
#define ROUND do { \
    v0 += v1; v1 = ROT(v1, 13); v1 ^= v0; v0 = ROT(v0, 32); \
    v2 += v3; v3 = ROT(v3, 16); v3 ^= v2; \
    v0 += v3; v3 = ROT(v3, 21); v3 ^= v0; \
    v2 += v1; v1 = ROT(v1, 17); v1 ^= v2; v2 = ROT(v2, 32); } while (0)

uint64_t siphash(const uint8_t key[16], const void *data, uint32_t len)
{
    const uint8_t *p = data;
    uint64_t k0, k1, m, b = (uint64_t)len << 56;
    memcpy(&k0, key, 8); memcpy(&k1, key + 8, 8);
    uint64_t v0 = k0 ^ 0x736f6d6570736575ull, v1 = k1 ^ 0x646f72616e646f6dull;
    uint64_t v2 = k0 ^ 0x6c7967656e657261ull, v3 = k1 ^ 0x7465646279746573ull;
    for (; len >= 8; len -= 8, p += 8) {
        memcpy(&m, p, 8);
        v3 ^= m; ROUND; ROUND; v0 ^= m;
    }
    for (uint32_t i = 0; i < len; i++) b |= (uint64_t)p[i] << (8 * i);
    v3 ^= b; ROUND; ROUND; v0 ^= b;
    v2 ^= 0xff; ROUND; ROUND; ROUND; ROUND;
    return v0 ^ v1 ^ v2 ^ v3;
}
