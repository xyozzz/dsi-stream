#!/usr/bin/env python3
"""Stands in for the DSi: same protocol and decoder, with simulated loss and a
capped link (packets beyond an 8-deep queue drop). Saves the final picture."""
import argparse, collections, ctypes, os, random, socket, struct, time
HERE = os.path.dirname(os.path.abspath(__file__))
p = argparse.ArgumentParser()
p.add_argument("--loss", type=float, default=0); p.add_argument("--mbit", type=float, default=100)
p.add_argument("--stale", action="store_true", help="act as if already streaming from an earlier server run")
p.add_argument("--fps", type=int, default=0); p.add_argument("--sound", type=int, default=0)
p.add_argument("--host", default="127.0.0.1"); p.add_argument("--sd", default=os.path.join(HERE, "../sdcard"))
p.add_argument("--queue", type=float, default=0, help="let up to this many ms queue up, as real Wi-Fi does")
p.add_argument("--wobble", type=float, default=0, help="slow the link by this fraction every other 4 s")
p.add_argument("--badkey", action="store_true"); p.add_argument("--replay", action="store_true", help="after 2 s, keep resending one old packet")
p.add_argument("--secs", type=float, default=8); p.add_argument("--save"); p.add_argument("--port", type=int, default=5858)
a = p.parse_args()
lib = ctypes.CDLL(os.path.join(HERE, "../server/libcodec.so"))
cfg = dict(l.strip().split("=") for l in open(os.path.join(a.sd, "dsistream.cfg")))
fb = (ctypes.c_uint16 * (256 * 192))()
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect((a.host, a.port)); s.settimeout(0.002)
key = bytes(16) if a.badkey else bytes.fromhex(cfg["key"])
lib.siphash.argtypes, lib.siphash.restype = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_uint64
line = collections.deque()
nonce, count, old = bytes(8), 0, None
def signed(data):
    return data + struct.pack("<Q", lib.siphash(key, nonce + data, 8 + len(data)))
sess, ack, bits, have, ts = random.randrange(65536), 9000 * a.stale, 0, int(a.stale), 0
frames = lost = got = nbytes = 0; free_at = time.monotonic(); t0 = last = mark = time.monotonic(); fps = 0
while (now := time.monotonic()) - t0 < a.secs:
    if now - last >= 1 / 60:
        last = now
        count += 1
        out = signed(struct.pack("<IIHHQHHBBBBHHBBHBBH", 0x324B5344, count, sess, ack, bits, ts, 0, 0, 0, 0, have, fps, 0, 0, 0, 0, a.fps, a.sound, 0))
        if a.replay and now - t0 > 2: out = old = old or out
        s.send(out)
    if now - mark >= 1:
        fps = frames; print(f"{fps} fps, {nbytes * 8 / 1e6:.2f} Mbit/s, lost {lost}/{lost + got}")
        frames = lost = got = nbytes = 0; mark = now
    if not (line and line[0][0] <= now):
        try: d = s.recv(2000)
        except (TimeoutError, ConnectionRefusedError): continue
        now = time.monotonic()
        mbit = a.mbit * (1 - a.wobble * (int((now - t0) / 4) & 1))
        free_at = max(free_at, now)
        if random.random() < a.loss or free_at - now > (a.queue / 1000 or 8 * 1400 * 8 / mbit / 1e6): continue
        free_at += len(d) * 8 / mbit / 1e6
        line.append((free_at if a.queue else now, d))
        continue
    d = line.popleft()[1]
    if len(d) == 20 and d[:2] == b"DH":
        if struct.unpack("<Q", d[12:])[0] == lib.siphash(key, d[:12], 12): nonce = d[4:12]
        continue
    if d[:2] == b"DA":
        aud = globals().get("aud", 0) + 1; nbytes += len(d); continue
    mg, seq, fr, start, t, fl = struct.unpack_from("<6H", d)
    if not have: have, ack, bits = 1, seq, 0
    else:
        dd = (seq - ack) & 0xFFFF
        if dd == 0 or dd >= 0x8000: continue
        bits = ((bits << dd) | (1 << (dd - 1))) & (2**64 - 1); ack = seq; lost += dd - 1
    ts = t; got += 1; nbytes += len(d)
    body = ctypes.create_string_buffer(d[12:], len(d) - 12)
    base = ctypes.addressof(body)
    lib.decode_blocks(ctypes.c_void_p(base), ctypes.c_void_p(base + len(d) - 12), start, fb)
    frames += fl & 1
if a.sound: print(f"{globals().get('aud', 0) / a.secs:.1f} sound packets/s")
if a.save:
    rgb = bytearray()
    for c in fb: rgb += bytes(((c >> k) & 31) * 255 // 31 for k in (0, 5, 10))
    open(a.save, "wb").write(b"P6 256 192 255\n" + rgb)
