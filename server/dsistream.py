#!/usr/bin/env python3
"""DSi Stream server: sends this PC's screen to a DSi and turns the DSi into a gamepad."""
import argparse, ctypes, hmac, ipaddress, math, os, secrets, signal, socket, struct, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "dsi-stream")
W, H, PKT, MAXPK = 256, 192, 1400, 80
INP = struct.Struct("<IIHHQHHBBBBHHBBHBBHQ")
AUD_N, AUD_RATE, AUD_MAGIC = 512, 32728, 0x4144
MAGIC, NONCE_MAGIC = 0x324B5344, 0x4844
A, B, SELECT, START, RIGHT, LEFT, UP, DOWN, R, L, X, Y = (1 << i for i in range(12))
MOUSE, ROBLOX = 0x8000, 0x4000  # the DSi's touch modes


def notify(msg):
    """Shows on the PC, and so in the stream."""
    import subprocess
    print("\n" + msg)
    log(msg)
    try:
        subprocess.Popen(["notify-send", "-a", "DSi Stream", "-t", "1500", "-e", msg],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def codec_library():
    """Path of the encoder, compiled on first use and whenever its source changes."""
    import subprocess
    lib = os.path.join(HERE, "libcodec.so")
    client = os.path.join(HERE, "..", "client", "source")
    src = [os.path.join(HERE, "codec.c")] + [os.path.join(client, f) for f in ("decode.arm.c", "adpcm.arm.c", "siphash.c")]
    newest = max(map(os.path.getmtime, src + [os.path.join(client, "proto.h")]))
    if not os.path.exists(lib) or os.path.getmtime(lib) < newest:
        print("Compiling the encoder...")
        tmp = lib + ".new"
        try:
            subprocess.run([os.environ.get("CC", "cc"), "-O3", "-march=native", "-shared", "-fPIC", "-o", tmp, *src, "-lm"], check=True)
        except (OSError, subprocess.CalledProcessError):
            sys.exit("Couldn't compile the encoder. Is a C compiler (gcc or clang) installed?")
        os.replace(tmp, lib)
    return lib


class Guard:
    """Only lets in a DSi that has the key. Every packet is signed over a random
    number from us plus a rising counter, so recorded packets are useless."""
    def __init__(self, codec, key):
        self.hash = codec.siphash
        self.hash.argtypes, self.hash.restype = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_uint64
        self.key, self.nonce, self.addr, self.counter = key, None, None, 0
        self.offered = {}          # address -> (nonce, time)
        self.next_offer = 0.0

    def _signed(self, nonce, packet):
        want = self.hash(self.key, nonce + packet[:-8], len(nonce) + len(packet) - 8)
        return hmac.compare_digest(struct.pack("<Q", want), packet[-8:])

    def check(self, packet, addr, busy, now):
        """Returns (accepted, reply). busy: a verified DSi is playing right now."""
        counter = struct.unpack_from("<I", packet, 4)[0]
        if addr == self.addr and self._signed(self.nonce, packet):
            if counter <= self.counter:
                return False, None
            self.counter = counter
            return True, None
        if busy:
            return False, None
        offer = self.offered.get(addr)
        if offer and self._signed(offer[0], packet):
            self.nonce, self.addr, self.counter = offer[0], addr, counter
            self.offered.clear()
            return True, None
        if now < self.next_offer:
            return False, None
        self.next_offer = now + 0.05
        self.offered = {a: o for a, o in self.offered.items() if now - o[1] < 10}
        if addr not in self.offered:
            if len(self.offered) >= 32:
                return False, None
            self.offered[addr] = (secrets.token_bytes(8), now)
        head = struct.pack("<HH", NONCE_MAGIC, 0) + self.offered[addr][0]
        return False, head + struct.pack("<Q", self.hash(self.key, head, len(head)))


class Encoder:
    def __init__(self):
        c = self.c = ctypes.CDLL(codec_library())
        c.enc_new.restype = ctypes.c_void_p
        c.enc_reset.argtypes = c.enc_refresh.argtypes = [ctypes.c_void_p]
        c.enc_roughness.argtypes, c.enc_roughness.restype = [ctypes.c_void_p], ctypes.c_float
        c.enc_setseq.argtypes = [ctypes.c_void_p, ctypes.c_int]
        c.enc_lost.argtypes = [ctypes.c_void_p, ctypes.c_int]
        c.enc_frame.argtypes = [ctypes.c_void_p, ctypes.c_char_p] + [ctypes.c_int] * 3 + \
            [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int]
        self.e = c.enc_new()
        self.out = ctypes.create_string_buffer(PKT * MAXPK)
        self.lens = (ctypes.c_int * MAXPK)()

    def frame(self, img, budget):
        n = self.c.enc_frame(self.e, img, W * 4, budget, int(time.monotonic() * 1000) & 0xFFFF,
                             self.out, self.lens, MAXPK)
        view = memoryview(self.out)
        return [view[i * PKT:i * PKT + self.lens[i]] for i in range(n)]

    def reset(self): self.c.enc_reset(self.e)
    def roughness(self): return self.c.enc_roughness(self.e)
    def refresh(self): self.c.enc_refresh(self.e)
    def setseq(self, s): self.c.enc_setseq(self.e, s)
    def lost(self, seq): self.c.enc_lost(self.e, seq)


class Link:
    """Loss, delay and bitrate tracking for the connected DSi.

    Sending faster than the Wi-Fi can carry doesn't lose packets at first, it
    queues them, and the delay then ruins everything. So this watches the delay,
    holds frames back while too much is on its way, and remembers the speed
    that caused trouble so it doesn't rush back to it.
    """
    FLOOR = 1.5e6

    def __init__(self, top):
        self.top = top
        self.rate = min(5e6, top)      # bits per second
        self.out = {}                  # seq -> (time sent, size)
        self.inflight = 0              # bytes on their way
        self.good = self.bad = self.bytes = 0
        self.rtts, self.lows = [], []  # recent round trips; lowest of each 2 s
        self.t = self.low_t = self.cut_t = time.monotonic()
        self.ceil, self.ceil_t = None, 0.0
        self.limited = False
        self.loss = self.rtt = 0

    @property
    def base(self):
        """Round trip with nothing queued, in ms."""
        return min(self.lows) if self.lows else 30

    def sent(self, seq, size):
        self.out[seq] = time.monotonic(), size
        self.inflight += size
        self.bytes += size

    def full(self):
        """True while about 90 ms of picture is still queued: wait, don't add to it."""
        return self.inflight * 8 > self.rate * (min(self.base, 100) + 90) / 1000

    def feedback(self, ack, bits):
        """Returns the packets that were lost."""
        lost, now = [], time.monotonic()
        late = max(0.6, (self.rtt + 300) / 1000)
        for seq, (t, size) in list(self.out.items()):
            d = (ack - seq) & 0xFFFF
            if d == 0 or (d <= 64 and bits >> (d - 1) & 1):
                self.good += 1
                if d == 0:
                    self.rtts.append((now - t) * 1000)
            elif d < 0x8000 or now - t > late:
                self.bad += 1
                lost.append(seq)
            else:
                continue
            self.inflight -= size
            del self.out[seq]
        return lost

    def adapt(self):
        """Five times a second: ease off when packets queue up, else creep up."""
        now = time.monotonic()
        dt = now - self.t
        if dt < 0.2:
            return None
        self.t = now
        n = self.good + self.bad
        loss = self.bad / n if n else 0
        if self.rtts:
            self.rtt = sorted(self.rtts)[len(self.rtts) // 2]
            low = min(self.rtts)
            if not self.lows or now - self.low_t > 2:
                self.lows, self.low_t = self.lows[-9:] + [low], now
            else:
                self.lows[-1] = min(self.lows[-1], low)
        queue, speed = self.rtt - self.base if self.rtts else 0, self.bytes * 8 / dt
        # Lone losses are normal on Wi-Fi and get repaired
        jammed = queue > 70 or (n >= 10 and loss > 0.15)
        if self.ceil and now - self.ceil_t > 20:
            self.ceil = None
        if jammed:
            # Wait for one cut to take effect before the next, and leave the
            # rate alone if we were barely sending: that's just a Wi-Fi hiccup
            if now - self.cut_t > 0.6 and speed > self.rate * 0.3:
                self.cut_t = self.ceil_t = now
                self.ceil = min(self.rate, max(speed, self.rate * 0.8))
                self.rate = max(self.FLOOR, self.ceil * 0.85)
        elif self.limited and queue < 40 and loss < 0.05:
            near = self.ceil and self.rate > self.ceil * 0.9
            self.rate = min(self.top, self.rate * (1.005 if near else 1.05))
        self.loss = loss
        self.good = self.bad = self.bytes = 0
        self.rtts.clear()
        self.limited = False
        return loss, int(self.rtt)


# Roblox mode is all keyboard and mouse: a gamepad button would make Roblox
# switch input type and let go of held keys. "sl" and "sr" are SELECT + L or R.
ROBLOX_KEYS = "up=w,left=a,down=s,right=d,b=space,x=e,a=f,y=r,l=q,r=click,sl=leftshift,sr=c,start=esc,select=tab"


def roblox_keys(text):
    """Parses --roblox-keys, on top of the defaults, into {button: key code}."""
    from evdev import ecodes as e
    keys = {}
    for part in f"{ROBLOX_KEYS},{text}".lower().split(","):
        if part:
            name, _, key = part.strip().partition("=")
            code = e.BTN_LEFT if key == "click" else e.ecodes.get("KEY_" + key.upper())
            if code is None or name not in ROBLOX_KEYS.replace("=", ",").split(",")[::2]:
                raise argparse.ArgumentTypeError(f"don't know '{part}'")
            keys[name] = code
    return keys


class RobloxKeys:
    """Extra button rules for Roblox mode.

    L/R do something else while SELECT is held. Three quick STARTs or SELECTs
    switch camera buttons on or off: Y and A then turn the camera. Fewer clicks reach the game once no third one comes.
    """
    CLICK_GAP, PULSE = 0.5, 0.06

    def __init__(self):
        self.cam = False
        self.reset()

    def reset(self):
        self.prev = 0
        self.clicks = {START: 0, SELECT: 0}
        self.at = {START: 0.0, SELECT: 0.0}
        self.holding = False
        self.pulses = []      # (button, from, until)

    def step(self, k, now):
        """Returns (buttons, L/R pressed without SELECT, camera direction)."""
        down = k & ~self.prev
        self.prev = k
        out, trig = k & ~(START | SELECT), 0

        for b in (START, SELECT):
            if down & b:
                self.at[b] = now
                self.clicks[b] += 1
                if self.clicks[b] == 3:
                    self.cam, self.clicks[b] = not self.cam, 0
                    notify(f"Camera buttons {'ON' if self.cam else 'OFF'}")
            elif self.clicks[b] and now - self.at[b] > self.CLICK_GAP:
                if not k & b:
                    for i in range(self.clicks[b]):
                        self.pulses.append((b, now + 2 * i * self.PULSE, now + (2 * i + 1) * self.PULSE))
                elif b == START:
                    self.holding = True
                self.clicks[b] = 0
        self.holding &= bool(k & START)
        if self.holding:
            out |= START

        if k & SELECT:
            if k & (L | R):
                self.clicks[SELECT] = 0      # used as a modifier, not a click
        else:
            trig, out = k & (L | R), out & ~(L | R)

        turn = 0
        if self.cam:
            turn = bool(k & A) - bool(k & Y)      # A is the right button, Y the left
            out &= ~(A | Y)
        self.pulses = [p for p in self.pulses if now < p[2]]
        for b, a, _ in self.pulses:
            if now >= a:
                out |= b
        return out, trig, turn


class Pad:
    """Virtual Xbox 360 pad, plus a mouse when the touch screen drives one."""
    def __init__(self, a):
        from evdev import UInput, AbsInfo, ecodes as e
        self.e, self.a = e, a
        stick, trig, hat = AbsInfo(0, -32768, 32767, 16, 128, 0), AbsInfo(0, 0, 255, 0, 0, 0), AbsInfo(0, -1, 1, 0, 0, 0)
        self.ui = UInput({
            e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_X, e.BTN_Y, e.BTN_TL, e.BTN_TR, e.BTN_SELECT,
                       e.BTN_START, e.BTN_MODE, e.BTN_THUMBL, e.BTN_THUMBR],
            e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_RX, stick), (e.ABS_RY, stick),
                       (e.ABS_Z, trig), (e.ABS_RZ, trig), (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)],
        }, name="Microsoft X-Box 360 pad", vendor=0x45E, product=0x28E, version=0x110, bustype=3)
        self.mouse = UInput({e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT], e.EV_REL: [e.REL_X, e.REL_Y]},
                            name="DSi Stream touch mouse")
        self.corner = UInput({e.EV_KEY: [e.BTN_LEFT], e.EV_ABS: [
            (e.ABS_X, AbsInfo(0, 0, 65535, 0, 0, 0)), (e.ABS_Y, AbsInfo(0, 0, 65535, 0, 0, 0))]},
            name="DSi Stream pointer")
        rk = a.roblox_keys
        self.kb = UInput({e.EV_KEY: sorted({c for c in rk.values() if c != e.BTN_LEFT})}, name="DSi Stream keyboard")
        self.kb_plain = {UP: rk["up"], LEFT: rk["left"], DOWN: rk["down"], RIGHT: rk["right"], A: rk["a"], B: rk["b"],
                         X: rk["x"], Y: rk["y"], L: rk["sl"], R: rk["sr"], START: rk["start"], SELECT: rk["select"]}
        self.kb_lr = {L: rk["l"], R: rk["r"]}
        self.kb_down = set()
        self.spot = None         # middle of the streamed screen, 0..1 of the desktop
        self.held, self.turn = False, 0
        self.lock, self.stopped = threading.Lock(), False
        self.ticked, self.side, self.carry = 0.0, 0, 0.0
        self.was_mode = 0
        self.roblox = RobloxKeys()
        # By position: the DSi's bottom button (B) is the Xbox bottom button (A)
        face = {A: e.BTN_A, B: e.BTN_B, X: e.BTN_X, Y: e.BTN_Y} if a.labels else \
               {A: e.BTN_B, B: e.BTN_A, X: e.BTN_Y, Y: e.BTN_X}
        self.keys = {**face, SELECT: e.BTN_SELECT, START: e.BTN_START}
        self.keys.update({L: e.BTN_TL, R: e.BTN_TR})
        self.origin = self.last = None
        self.down_at = self.moved = 0
        self.glide, self.late = [0.0, 0.0], (0, 0)

    def update(self, k, touching, tx, ty):
        with self.lock:
            self._update(k, touching, tx, ty)

    def _update(self, k, touching, tx, ty):
        mode = k & (MOUSE | ROBLOX)
        if mode != self.was_mode:
            self.was_mode, self.origin, self.last, self.held = mode, None, None, False
            self.roblox.reset()
            self.turn, self.glide = 0, [0.0, 0.0]
        trig = 0
        if mode == ROBLOX:
            k, trig, self.turn = self.roblox.step(k & 0xFFF, time.monotonic())
            if not self.held:
                self._buttons(0, 0, 0, 0, 0)   # let go of the gamepad, then leave it alone
                self._grip()
            down = {c for b, c in self.kb_plain.items() if k & b} | {c for b, c in self.kb_lr.items() if trig & b}
            self._keys(down - {self.e.BTN_LEFT})
            self._mouse(touching, tx, ty, self.e.BTN_LEFT in down, True)
            return
        self._keys(set())
        self._mouse(mode and touching, tx, ty, mode and k & L, mode and k & R)
        if mode:   # L and R click, and the stylus must not turn the camera
            k, touching = k & ~(L | R), 0
        if self.a.triggers:
            trig, k = k & (L | R), k & ~(L | R)
        self._buttons(k, trig, touching, tx, ty)

    def _buttons(self, k, trig, touching, tx, ty):
        e, w = self.e, self.ui.write
        for bit, code in self.keys.items():
            w(e.EV_KEY, code, int(bool(k & bit)))
        w(e.EV_ABS, e.ABS_Z, 255 if trig & L else 0)
        w(e.EV_ABS, e.ABS_RZ, 255 if trig & R else 0)
        dx, dy = bool(k & RIGHT) - bool(k & LEFT), bool(k & DOWN) - bool(k & UP)
        if self.a.dpad in ("hat", "both"):
            w(e.EV_ABS, e.ABS_HAT0X, dx); w(e.EV_ABS, e.ABS_HAT0Y, dy)
        if self.a.dpad in ("stick", "both"):
            w(e.EV_ABS, e.ABS_X, dx * 32767); w(e.EV_ABS, e.ABS_Y, dy * 32767)
        if self.a.touch == "stick":
            # Virtual right stick, centred where the stylus landed
            self.origin = (self.origin or (tx, ty)) if touching else None
            ox, oy = self.origin or (tx, ty)
            dx, dy = tx - ox, ty - oy
            far = math.hypot(dx, dy) if touching else 0
            # Start past the dead zone most games have, so small moves register
            m = min(1, 0.22 + 0.78 * far / self.a.stick_range) * 32767 / far if far >= 2 else 0
            w(e.EV_ABS, e.ABS_RX, int(dx * m)); w(e.EV_ABS, e.ABS_RY, int(dy * m))
        self.ui.syn()

    def _keys(self, down):
        for c in self.kb_down ^ down:
            self.kb.write(self.e.EV_KEY, c, int(c in down))
        if down != self.kb_down:
            self.kb.syn()
        self.kb_down = down

    def run(self):
        """Moves the mouse at a steady rate, however unevenly packets arrive."""
        while not self.stopped:
            self.tick()
            time.sleep(0.008)

    def tick(self):
        with self.lock:
            now = time.monotonic()
            dt, self.ticked = min(0.03, now - self.ticked), now
            if not self.was_mode:
                return
            e, m = self.e, self.mouse
            # Ease each touch movement out over a few ticks, so it doesn't jerk
            ease = 1 - math.exp(-dt / 0.02)
            step = [0, 0]
            for i in (0, 1):
                g = self.glide[i]
                step[i] = int(g * ease) or (int(g) and int(math.copysign(1, g)))
                self.glide[i] -= step[i]
            self.carry = self.carry + self.turn * self.a.cam_speed * dt if self.turn else 0.0
            step[0] += int(self.carry)
            self.carry -= int(self.carry)
            if any(step):
                m.write(e.EV_REL, e.REL_X, step[0]); m.write(e.EV_REL, e.REL_Y, step[1])
                m.syn()
                if self.was_mode == ROBLOX and self.a.pin:
                    self._centre()   # the game has seen the movement; the pointer stays put

    def _grip(self):
        e, m = self.e, self.mouse
        m.write(e.EV_KEY, e.BTN_RIGHT, 0); m.syn()
        time.sleep(0.02)
        self._centre()
        time.sleep(0.03)     # let the game see the move before the button
        m.write(e.EV_KEY, e.BTN_RIGHT, 1); m.syn()
        self.held = True

    def _centre(self):
        if self.spot:
            # The kernel drops repeated positions, so alternate by one unit,
            # which is far less than a pixel
            e, c = self.e, self.corner
            self.side ^= 1
            c.write(e.EV_ABS, e.ABS_X, int(self.spot[0] * 65535) - self.side)
            c.write(e.EV_ABS, e.ABS_Y, int(self.spot[1] * 65535) - self.side)
            c.syn()

    def _mouse(self, touching, x, y, left, right):
        e, m, now = self.e, self.mouse, time.monotonic()
        m.write(e.EV_KEY, e.BTN_LEFT, int(bool(left))); m.write(e.EV_KEY, e.BTN_RIGHT, int(bool(right)))
        if touching:
            if self.last is None:
                self.down_at, self.moved, self.late = now, 0, (0, 0)
            else:
                dx, dy = x - self.last[0], y - self.last[1]
                if abs(dx) + abs(dy) < 60:       # a bigger jump is a bad reading
                    self.moved += abs(dx) + abs(dy)
                    # One reading late: the last one before lifting is often wrong
                    self.glide[0] += self.late[0] * self.a.mouse_speed
                    self.glide[1] += self.late[1] * self.a.mouse_speed
                    self.late = (dx, dy)
            self.last = (x, y)
        elif self.last:
            self.last = None
            if now - self.down_at < 0.25 and self.moved < 6:  # a tap is a click
                m.write(e.EV_KEY, e.BTN_LEFT, 1); m.syn()
                time.sleep(0.02)
                m.write(e.EV_KEY, e.BTN_LEFT, int(bool(left)))
        m.syn()

    def release(self):
        self.update(0, 0, 0, 0)


def middle_spot(area):
    """The middle of the captured screen, as 0..1 of the desktop."""
    import json, subprocess
    try:
        outs = json.loads(subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True, timeout=5).stdout)["outputs"]
        rects = []
        for o in outs:
            if o["enabled"]:
                w, h = o["size"]["width"], o["size"]["height"]
                if o.get("rotation") in (2, 8) and w > h:
                    w, h = h, w
                rects.append((o["pos"]["x"], o["pos"]["y"], w / o["scale"], h / o["scale"]))
        dw, dh = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
        x, y, w, h = area
        if not w or not h:
            return None
        return (x + w / 2) / dw, (y + h / 2) / dh
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None


def portal_stream():
    """Asks the desktop for screen capture. Returns (fd, node, area). KDE shows a picker the first time."""
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    me = bus.get_unique_name()[1:].replace(".", "_")
    V, loop, tokfile = GLib.Variant, GLib.MainLoop(), os.path.join(STATE, "portal-token")

    def call(method, sig, args, opts):
        tok = "t" + secrets.token_hex(4)
        opts["handle_token"] = V("s", tok)
        got = {}
        def done(_c, _s, _p, _i, _n, params):
            got["r"] = params.unpack(); loop.quit()
        sub = bus.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
                                   "Response", f"/org/freedesktop/portal/desktop/request/{me}/{tok}",
                                   None, Gio.DBusSignalFlags.NONE, done)
        bus.call_sync("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                      "org.freedesktop.portal.ScreenCast", method, V(sig, (*args, opts)), None, 0, -1, None)
        loop.run()
        bus.signal_unsubscribe(sub)
        if got["r"][0]:
            sys.exit("Screen capture was cancelled.")
        return got["r"][1]

    sess = call("CreateSession", "(a{sv})", (), {"session_handle_token": V("s", "s" + secrets.token_hex(4))})["session_handle"]
    opts = {"types": V("u", 3), "cursor_mode": V("u", 2), "persist_mode": V("u", 2)}
    if os.path.exists(tokfile):
        opts["restore_token"] = V("s", open(tokfile).read())
    call("SelectSources", "(oa{sv})", (sess,), opts)
    res = call("Start", "(osa{sv})", (sess, ""), {})
    if res.get("restore_token"):
        with open(os.open(tokfile, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
            f.write(res["restore_token"])
    ret, fds = bus.call_with_unix_fd_list_sync(
        "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.ScreenCast",
        "OpenPipeWireRemote", V("(oa{sv})", (sess, {})), None, 0, -1, None, None)
    portal_stream.bus = bus  # closing the connection would end the capture
    node, props = res["streams"][0]
    return fds.get(ret.unpack()[0]), node, (*props.get("position", (0, 0)), *props.get("size", (0, 0)))


class Capture:
    def __init__(self, a):
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init(None)
        self.img, self.lock, self.area = None, threading.Lock(), None
        if a.source == "screen":
            fd, node, self.area = portal_stream()
            src = f"pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time=1000"
        elif a.source == "test":
            src = "videotestsrc is-live=true pattern=ball ! video/x-raw,width=1280,height=720,framerate=60/1"
        else:
            src = f'filesrc location="{os.path.abspath(a.source)}" ! decodebin'
        crop = "aspectratiocrop aspect-ratio=4/3 ! " if a.fit == "crop" else ""
        borders = "true" if a.fit == "letterbox" else "false"
        par = "" if a.fit == "stretch" else ",pixel-aspect-ratio=1/1"
        # Files decode faster than real time, so only live sources may drop frames here
        leaky = "downstream" if a.source in ("screen", "test") else "no"
        self.pipe = Gst.parse_launch(
            f"{src} ! queue max-size-buffers=2 leaky={leaky} ! videorate drop-only=true max-rate=60 ! {crop}"
            f"videoconvertscale n-threads=2 method=bilinear2 add-borders={borders} ! "
            f"video/x-raw,format=BGRx,width={W},height={H}{par} ! "
            f"appsink name=s emit-signals=true max-buffers=1 drop=true sync={'false' if a.source == 'screen' else 'true'}")
        self.pipe.get_by_name("s").connect("new-sample", self._sample)
        self.Gst = Gst
        self.pipe.set_state(Gst.State.PLAYING)

    def _sample(self, sink):
        b = sink.emit("pull-sample").get_buffer()
        data = b.extract_dup(0, b.get_size())
        with self.lock:
            self.img = data
        return self.Gst.FlowReturn.OK

    def error(self):
        m = self.pipe.get_bus().pop_filtered(self.Gst.MessageType.ERROR | self.Gst.MessageType.EOS)
        if m:
            return m.parse_error()[0].message if m.type == self.Gst.MessageType.ERROR else "end of video"

    def stop(self): self.pipe.set_state(self.Gst.State.NULL)


def log(msg):
    """Keeps a short history for working out what went wrong."""
    with open(os.open(os.path.join(STATE, "last.log"), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600), "a") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")


class Audio:
    """Sends what the PC is playing while a DSi wants it."""
    def __init__(self, codec, send):
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        self.Gst, self.codec, self.send = Gst, codec, send
        codec.adpcm_encode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
        self.state, self.seq, self.buf = (ctypes.c_int * 4)(), 0, b""
        self.size = 2 * (4 + AUD_N // 2)
        self.prev = bytes(self.size)
        self.pipe = Gst.parse_launch(
            "pulsesrc device=@DEFAULT_MONITOR@ client-name=\"DSi Stream\" buffer-time=40000 latency-time=10000 ! "
            f"audioconvert ! audioresample ! audio/x-raw,format=S16LE,channels=2,rate={AUD_RATE} ! "
            "appsink name=s emit-signals=true max-buffers=20 drop=true sync=false")
        self.pipe.get_by_name("s").connect("new-sample", self._sample)
        self.pipe.set_state(Gst.State.PLAYING)

    def _sample(self, sink):
        b = sink.emit("pull-sample").get_buffer()
        self.feed(b.extract_dup(0, b.get_size()))
        return self.Gst.FlowReturn.OK

    def feed(self, data):
        self.buf += data
        while len(self.buf) >= AUD_N * 4:
            block, self.buf = self.buf[:AUD_N * 4], self.buf[AUD_N * 4:]
            out = ctypes.create_string_buffer(self.size)
            self.codec.adpcm_encode(self.state, block, out)
            self.send(struct.pack("<HH", AUD_MAGIC, self.seq) + out.raw + self.prev)
            self.prev, self.seq = out.raw, (self.seq + 1) & 0xFFFF

    def stop(self): self.pipe.set_state(self.Gst.State.NULL)


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("192.0.2.1", 9))  # picks the outgoing interface; sends nothing
    return s.getsockname()[0]


def write_config(a):
    """Creates the key once and the matching config file for the SD card."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    kf = os.path.join(STATE, "key")
    os.chmod(STATE, 0o700)
    key = open(kf).read().strip() if os.path.exists(kf) else ""
    if len(key) != 32:
        key = secrets.token_hex(16)
        with open(os.open(kf, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
            f.write(key)
    ip = a.host or lan_ip()
    path = os.path.join(a.sd, "dsistream.cfg")
    os.makedirs(a.sd, exist_ok=True)
    with open(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
        f.write(f"host={ip}\nport={a.port}\nkey={key}\nvideo={a.video}\n")
    return ip, bytes.fromhex(key)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", default="screen", help="screen (default), test, or a video file")
    p.add_argument("--fit", choices=["letterbox", "crop", "stretch"], default="letterbox")
    p.add_argument("--fps", type=int, default=0, help="fixed frame rate, overriding the DSi's menu")
    p.add_argument("--max-mbit", type=float, default=9, help="bitrate ceiling")
    p.add_argument("--dpad", choices=["stick", "hat", "both"], default="stick")
    p.add_argument("--touch", choices=["stick", "none"], default="stick",
                   help="what touch does outside mouse mode (START+SELECT on the DSi switches mode)")
    p.add_argument("--stick-range", type=float, default=26, help="stylus pixels for full right stick; lower is more sensitive")
    p.add_argument("--mouse-speed", type=float, default=8)
    p.add_argument("--cam-speed", type=float, default=900, help="Roblox camera buttons: mouse pixels per second")
    p.add_argument("--triggers", action="store_true", help="L/R as LT/RT instead of LB/RB")
    p.add_argument("--labels", action="store_true", help="match A/B/X/Y by letter instead of position")
    p.add_argument("--no-audio", action="store_true")
    p.add_argument("--no-input", action="store_true")
    p.add_argument("--video", choices=["top", "bottom"], default="top", help="DSi screen for the picture (goes in dsistream.cfg)")
    p.add_argument("--port", type=int, default=5858)
    p.add_argument("--host", help="this PC's address, if the guess is wrong")
    p.add_argument("--roblox-keys", type=roblox_keys, default="", metavar="LIST",
                   help=f"change Roblox mode's keys, for example x=g,l=1. Defaults: {ROBLOX_KEYS}")
    p.add_argument("--no-pin", dest="pin", action="store_false", help="don't hold the pointer still in Roblox mode")
    p.add_argument("--sd", default=os.path.join(HERE, "..", "sdcard"), help="folder to put dsistream.cfg in")
    p.add_argument("--build", action="store_true", help="only compile the encoder")
    p.add_argument("--setup", action="store_true", help="only write sdcard/dsistream.cfg")
    a = p.parse_args()

    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if a.build:
        return print(codec_library())
    ip, key = write_config(a)
    if a.setup:
        return print(f"Wrote sdcard/dsistream.cfg for {ip}:{a.port}")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((ip, a.port))       # only the home network's side
    pad = None if a.no_input else Pad(a)
    cap, enc = Capture(a), Encoder()
    if pad and cap.area:
        pad.spot = middle_spot(cap.area)
    full, why = True, {1: "Wi-Fi ended", 2: "went silent"}   # full: 60 fps, else 30
    guard, gap = Guard(enc.c, key), 0.0
    lock = threading.Lock()       # guards enc, link and peer
    want = (0, 0)                 # frame rate and sound, as chosen on the DSi
    link, peer, session, seen, stats = Link(a.max_mbit * 1e6), None, None, 0.0, (0, 0, 0, 0)

    def receive():
        nonlocal link, peer, session, seen, stats, want, gap
        while True:
            try:
                d, addr = sock.recvfrom(256)
            except OSError:
                return
            if len(d) != INP.size:
                continue
            (mg, _, sess, ack, bits, ts, keys, tx, ty, touching, have, fps, dus, drops, reason,
             overflow, want_fps, sound, rescues, _) = INP.unpack(d)
            if mg != MAGIC or not ipaddress.ip_address(addr[0]).is_private:
                continue
            now = time.monotonic()
            ok, reply = guard.check(d, addr, peer and now - seen < 1, now)
            if reply:
                try:
                    sock.sendto(reply, addr)
                except OSError:
                    pass
            if not ok:
                continue
            with lock:
                now = time.monotonic()
                if peer:
                    gap = max(gap, now - seen)
                if (addr, sess) != (peer, session):
                    print(f"\nDSi connected from {addr[0]}")
                    log(f"connected {addr[0]}, reconnects {drops}, last reason {why.get(reason, 'none')}")
                    peer, session, link = addr, sess, Link(a.max_mbit * 1e6)
                    enc.reset()
                    if have:   # it was streaming before we restarted: carry on from its number
                        enc.setseq(ack)
                seen, stats, want = now, (fps, dus, overflow, rescues), (want_fps, sound)
                if have:
                    for s in link.feedback(ack, bits):
                        enc.lost(s)
            if pad:
                pad.update(keys, touching, tx, ty)

    def send_audio(data):
        to = peer
        if to and want[1]:
            try:
                sock.sendto(data, to)
            except OSError:
                pass

    threading.Thread(target=receive, daemon=True).start()
    audio = None if a.no_audio else Audio(enc.c, send_audio)
    print(f"Listening on {ip}:{a.port}. Start DSi Stream on the DSi. Ctrl+C stops.")
    os.close(os.open(os.path.join(STATE, "last.log"), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600))
    if pad:
        threading.Thread(target=pad.run, daemon=True).start()
    nxt, shown, total, sent_at = time.monotonic(), time.monotonic(), 0, 0.0
    try:
        while True:
            err = cap.error()
            if err:
                sys.exit(f"Capture stopped: {err}")
            with lock:
                live = peer and time.monotonic() - seen < 2
                if peer and not live:
                    print("\nDSi disconnected")
                    log(f"silent for 2 s; last {stats}, {link.rate / 1e6:.1f} Mbit/s")
                    peer = None
                    if pad: pad.release()
                # When motion makes 60 look rough, 30 gives each frame twice the bits
                rough = enc.roughness()
                full = rough < 400 if full else rough < 25
                fps = a.fps or min(60, want[0]) or (60 if full else 30)
                img, to = cap.img, peer
                pk = []
                if live and img and not link.full():
                    budget = int(link.rate / 8 / fps)
                    if time.monotonic() - sent_at > 0.4:
                        enc.refresh()
                    pk = enc.frame(img, budget)
                    if pk:
                        sent_at = time.monotonic()
                    size = sum(map(len, pk))
                    total += size
                    link.limited |= size > budget * 0.7
                adapted = link.adapt() if live else None
            # Spread the packets out: the DSi's receive buffer is small
            t0, space = time.monotonic(), 0.6 / fps / max(1, len(pk))
            for i, q in enumerate(pk):
                wait = t0 + i * space - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                with lock:
                    link.sent(struct.unpack_from("<H", q, 2)[0], len(q))
                try:
                    sock.sendto(q, to)
                except OSError:
                    pass
            now = time.monotonic()
            if adapted and now - shown >= 1:
                print(f"\rDSi {stats[0]:2d} fps, decode {stats[1] / 1000:.1f} ms | sent {total * 8 / (now - shown) / 1e6:.1f} "
                      f"of {link.rate / 1e6:.1f} Mbit/s | loss {adapted[0] * 100:.0f}% | round trip {adapted[1]} ms   ", end="", flush=True)
                log(f"dsi {stats[0]} fps, decode {stats[1]} us, sent {total * 8 / (now - shown) / 1e6:.2f}/{link.rate / 1e6:.1f} Mbit, loss {adapted[0]:.2f}, rtt {adapted[1]}, target {fps}, overflow {stats[2]}, rescues {stats[3]}, input gap {gap * 1000:.0f} ms, rough {rough:.0f}")
                shown, total, gap = now, 0, 0.0
            nxt = max(nxt + 1 / fps, now - 1 / fps)
            time.sleep(max(0, nxt - time.monotonic()))
    except KeyboardInterrupt:
        print()
    finally:
        if pad:
            pad.stopped = True
            pad.release()
        cap.stop()
        if audio: audio.stop()


if __name__ == "__main__":
    main()
