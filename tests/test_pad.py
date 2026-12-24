"""Checks button, stick and mouse mapping against a stand-in for uinput, so nothing really clicks."""
import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../server"))
import evdev, dsistream as d
E = evdev.ecodes
class Fake:
    def __init__(self, *a, name="", **k): self.name, self.s, self.rel, self.clicks = name, {}, [0, 0], 0
    def write(self, t, c, v):
        if t == E.EV_REL: self.rel[c] += v; return
        if c == E.BTN_LEFT and v and not self.s.get((t, c)): self.clicks += 1
        self.s[t, c] = v
    def syn(self): pass
evdev.UInput = Fake
clock = [100.0]; d.time = types.SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda s: None); said = []; d.notify = said.append
p = d.Pad(types.SimpleNamespace(labels=False, triggers=False, touch="stick", dpad="stick", mouse_speed=8, cam_speed=900, stick_range=26, pin=True))
pad, m = p.ui, p.mouse
raw = p.update
def update(k, touching, tx, ty):
    """One packet, then the mouse thread's two ticks before the next."""
    raw(k, touching, tx, ty)
    for _ in range(2): clock[0] += 1 / 120; p.tick()
p.update = update
ab, key = lambda c: pad.s[E.EV_ABS, c], lambda c: pad.s[E.EV_KEY, c]
p.update(d.B | d.L, 1, 100, 90); assert key(E.BTN_A) and key(E.BTN_TL) and ab(E.ABS_RX) == 0
p.update(0, 1, 104, 90); assert 9000 < ab(E.ABS_RX) < 13000
p.update(0, 1, 130, 90); assert ab(E.ABS_RX) == 32767 and ab(E.ABS_RY) == 0
assert m.rel == [0, 0] and m.clicks == 0
M = d.MOUSE
p.update(M, 1, 130, 90); assert ab(E.ABS_RX) == 0 and m.rel == [0, 0]   # no jump on switching
p.update(M, 1, 140, 85)
for _ in range(12): p.update(M, 1, 140, 85)
assert m.rel == [80, -40] and ab(E.ABS_RX) == 0
p.update(M, 0, 0, 0); assert m.clicks == 0                              # a drag is not a click
p.update(M, 1, 50, 50); p.update(M, 0, 0, 0); assert m.clicks == 1      # a tap is
p.update(M | d.L, 0, 0, 0); assert m.clicks == 2 and not key(E.BTN_TL)
p.update(M | d.R | d.A, 0, 0, 0); assert m.s[E.EV_KEY, E.BTN_RIGHT] and key(E.BTN_B)
p.release(); assert not m.s[E.EV_KEY, E.BTN_RIGHT] and not key(E.BTN_B)
Z = d.ROBLOX
p.spot = (0.5, 0.9); right = lambda: m.s[E.EV_KEY, E.BTN_RIGHT]
m.rel[:] = [0, 0]
p.update(Z, 0, 0, 0); assert right() and p.corner.s[E.EV_ABS, E.ABS_X] in (32766, 32767)   # held without touching
p.update(Z, 1, 100, 100)
for _ in range(12): p.update(Z, 1, 110, 100)
assert right() and m.rel == [80, 0] and ab(E.ABS_RX) == 0
p.update(Z | d.RIGHT, 0, 0, 0); assert right() and ab(E.ABS_X) == 0 and p.kb.s[E.EV_KEY, E.KEY_D]
p.update(0, 0, 0, 0); assert not right()
p.update(Z, 0, 0, 0); p.release(); assert not right()

# Roblox buttons
seen = {}
def run(k, n, **kw):
    seen.clear()
    for _ in range(n):
        p.update(Z | k, 0, 0, 0)
        for c in (E.BTN_SELECT, E.BTN_START, E.BTN_TL, E.BTN_TR):
            if key(c) and not run.was.get(c): seen[c] = seen.get(c, 0) + 1
            run.was[c] = key(c)
run.was = {}
def join(*steps):
    tot = {}
    for k, n in steps:
        run(k, n)
        for c, v in seen.items(): tot[c] = tot.get(c, 0) + v
    return tot
run(0, 5)
run(d.L, 3); assert ab(E.ABS_Z) == 255 and ab(E.ABS_RZ) == 0 and not key(E.BTN_TL)
run(d.R, 3); assert ab(E.ABS_RZ) == 255 and ab(E.ABS_Z) == 0
t = join((d.SELECT, 8), (d.SELECT | d.L, 3)); assert t == {E.BTN_TL: 1} and ab(E.ABS_Z) == 0
t = join((d.SELECT | d.R, 3), (0, 40)); assert t == {E.BTN_TR: 1}                       # no Back afterwards
assert join((d.SELECT, 5), (0, 40)) == {E.BTN_SELECT: 1}
assert join((d.START, 5), (0, 60)) == {E.BTN_START: 1}
assert join((d.START, 5), (0, 5), (d.START, 5), (0, 60)) == {E.BTN_START: 2}
run(d.START, 40); assert key(E.BTN_START); run(0, 30); assert not key(E.BTN_START)      # holding works
run(d.Y, 3); assert key(E.BTN_X)                                                        # off by default
triple = [(d.START, 5), (0, 5)] * 3 + [(0, 60)]
assert join(*triple) == {} and p.roblox.cam
m.rel[:] = [0, 0]; run(d.A, 60); assert 880 <= m.rel[0] <= 901 and not key(E.BTN_B) and right()
m.rel[:] = [0, 0]; run(d.Y, 60); assert -901 <= m.rel[0] <= -880 and not key(E.BTN_X)
run(d.X, 3); assert key(E.BTN_X) and not key(E.BTN_Y)
run(d.B, 3); assert p.kb.s[E.EV_KEY, E.KEY_SPACE] and not key(E.BTN_A)
assert join(*[(d.SELECT, 7), (0, 18)] * 3, (0, 60)) == {} and not p.roblox.cam         # slow triple, on SELECT
assert said == ["Camera buttons ON", "Camera buttons OFF"]
# walking survives a button press: the stick covers the moment the keys restart
W = lambda: p.kb.s[E.EV_KEY, E.KEY_W]
run(d.UP, 20); assert W() and ab(E.ABS_Y) == 0
raw(Z | d.UP | d.R, 0, 0, 0); assert W() and ab(E.ABS_RZ) == 255 and ab(E.ABS_Y) < -32000
taps = []; kw = p.kb.write; p.kb.write = lambda *x: (taps.append(x[2]), kw(*x))
run(d.UP | d.R, 20); assert W() and ab(E.ABS_Y) == 0 and taps == [0, 1]                 # restarted exactly once
p.kb.write = kw
run(d.UP, 1); run(0, 10); assert not W() and ab(E.ABS_Y) == 0                           # never keeps walking
run(d.UP, 20); p.update(d.UP, 0, 0, 0); assert not W() and ab(E.ABS_Y) == -32767        # back to the stick outside Roblox mode
p.update(0, 0, 0, 0)
# the pointer returns to the middle after every movement, and right click never lets go
order, mw, cw = [], m.write, p.corner.write
def mouse(*x):
    if x[:2] == (E.EV_REL, E.REL_X): order.append("move")
    if x[1:] == (E.BTN_RIGHT, 0) and x[0] == E.EV_KEY: order.append("up")
    mw(*x)
def pointer(*x):
    if x[1] == E.ABS_X: order.append(x[2])
    cw(*x)
p.update(Z, 0, 0, 0); m.write, p.corner.write = mouse, pointer
for x in range(100): p.update(Z, 1, 100 + x, 90)
for _ in range(20): p.update(Z, 0, 0, 0)
moves, spots = order[::2], order[1::2]
assert len(moves) > 100 and set(moves) == {"move"} and set(spots) == {32766, 32767}
assert all(a != b for a, b in zip(spots, spots[1:]))                                    # the kernel drops repeats
m.write, p.corner.write = mw, cw
p.update(0, 0, 0, 0)
run(d.L, 2); p.update(0, 0, 0, 0); assert ab(E.ABS_Z) == 0 and not right()
p.update(d.L, 0, 0, 0); assert key(E.BTN_TL) and ab(E.ABS_Z) == 0; p.release()
print("pad and mouse OK")
