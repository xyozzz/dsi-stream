"""Checks SipHash against the reference vectors, and who the server lets in."""
import ctypes, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../server"))
import dsistream as d
lib = ctypes.CDLL(d.codec_library())
key = bytes(range(16))
g = d.Guard(lib, key); h = lib.siphash
assert h(key, b"", 0) == 0x726FDB47DD0E0E31 and h(key, bytes(range(15)), 15) == 0xA129CA6149BE45E5
def pkt(nonce, n, k=key):
    b = struct.pack("<II", d.MAGIC, n) + bytes(d.INP.size - 16)
    return b + struct.pack("<Q", h(k, nonce + b, 8 + len(b)))
A, B, zero = ("192.168.0.2", 1), ("192.168.0.3", 1), bytes(8)
ok, r = g.check(pkt(zero, 1), A, False, 1.0); assert not ok and len(r) == 20 < d.INP.size   # can't amplify
n = r[4:12]
assert g.check(pkt(zero, 1), B, False, 1.01) == (False, None)                               # replies are rate limited
assert not g.check(pkt(n, 2, bytes(16)), A, False, 1.1)[0]                                  # wrong key
good = pkt(n, 5); assert g.check(good, A, False, 1.2)[0]
assert not g.check(good, A, True, 1.3)[0] and not g.check(pkt(n, 4), A, True, 1.3)[0]       # replayed, old
bad = bytearray(pkt(n, 6)); bad[20] ^= 1; assert not g.check(bytes(bad), A, True, 1.4)[0]   # altered
assert g.check(pkt(n, 6), A, True, 1.5)[0]
assert not g.check(pkt(n, 7), B, False, 1.6)[0] and g.check(pkt(n, 8), B, True, 1.7) == (False, None)
assert not g.check(good, A, False, 9.0)[0]                                                  # recording, after it left
for i in range(500): g.check(pkt(zero, 1), ("10.0.0.1", i), False, 20 + i * 0.06)
assert len(g.offered) <= 32
print("guard OK")
