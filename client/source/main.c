// DSi Stream: shows a PC's screen and sends the buttons and touch screen back.
#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <fat.h>
#include <nds.h>
#include <dswifi9.h>
#include "proto.h"
#include "audio.h"
#include "quit.h"

#define EXIT_COMBO (KEY_L | KEY_R | KEY_START | KEY_SELECT)

static uint16_t fb[SCR_W * SCR_H] __attribute__((aligned(32)));
static uint8_t pkt[PKT_MAX + 32] __attribute__((aligned(32)));

static volatile uint32_t vblanks;
static volatile int shown;            // VRAM bank on screen: 0 = A, 1 = B
static volatile bool flip_pending;

static char cfg_host[32];
static int cfg_port = 5858;
static uint8_t cfg_key[16];
static bool have_key;
static bool cfg_bottom;
static const uint8_t fps_steps[] = { 0, 20, 25, 30, 35, 40, 45, 50, 55, 60 };  // 0 = auto
#define NFPS (int)(sizeof fps_steps)
static int opt_fps = 0, opt_sound = 1;

static void on_vblank(void)
{
    vblanks++;
    if (flip_pending) {
        shown ^= 1;
        videoSetMode(shown ? MODE_FB1 : MODE_FB0);
        flip_pending = false;
    }
}

static bool wifi_on;

// Back to TWiLight Menu++, with everything switched off first
static void leave(void)
{
    static bool leaving;
    if (leaving) return;
    leaving = true;
    audio_silence();
    if (wifi_on) {
        Wifi_DisconnectAP();
        Wifi_DisableWifi();
        for (int i = 0; i < 30; i++) cothread_yield_irq(IRQ_VBLANK);   // it takes a moment to let go
    }
    exit(0);
}

static void wait_frames(int n)
{
    while (n--) {
        cothread_yield_irq(IRQ_VBLANK);
        if (quit_asked) leave();
    }
}

static void fail(const char *msg)
{
    printf("\n%s\n\nPress START to exit.\n", msg);
    do { wait_frames(1); scanKeys(); } while (!(keysHeld() & KEY_START));
    leave();
}

static bool load_config(void)
{
    static const char *paths[] = { "dsistream.cfg", "sd:/dsistream.cfg", "fat:/dsistream.cfg" };
    FILE *f = NULL;
    for (int i = 0; i < 3 && !f; i++) f = fopen(paths[i], "r");
    if (!f) return false;
    char line[96];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (!strncmp(line, "host=", 5)) snprintf(cfg_host, sizeof cfg_host, "%s", line + 5);
        else if (!strncmp(line, "port=", 5)) cfg_port = atoi(line + 5);
        else if (!strncmp(line, "key=", 4) && strlen(line + 4) == 32) {
            for (int i = 0; i < 16; i++) {
                char hex[3] = { line[4 + i * 2], line[5 + i * 2], 0 };
                cfg_key[i] = strtoul(hex, NULL, 16);
            }
            have_key = true;
        }
        else if (!strncmp(line, "video=", 6)) cfg_bottom = !strcmp(line + 6, "bottom");
    }
    fclose(f);
    return cfg_host[0] != 0;
}

// Shown at launch. Starts by itself after 6 seconds without a button press.
static void start_menu(void)
{
    static const char *file = "dsistream.opt";
    int f = 0, snd = 1, row = 0, left = 6 * 60;
    FILE *in = fopen(file, "r");
    if (in) {
        if (fscanf(in, "%d %d", &f, &snd) == 2 && f >= 0 && f < NFPS) { opt_fps = f; opt_sound = snd != 0; }
        fclose(in);
    }
    f = opt_fps; snd = opt_sound;
    for (;;) {
        char v[24];
        if (fps_steps[opt_fps]) snprintf(v, sizeof v, "%d fps", fps_steps[opt_fps]);
        else snprintf(v, sizeof v, "automatic");
        consoleClear();
        printf("DSi Stream\n\n\n%c Frame rate  < %s >\n\n%c Sound       < %s >\n\n\n", row ? ' ' : '>', v, row ? '>' : ' ', opt_sound ? "on" : "off");
        printf("Up/Down: choose\nLeft/Right: change\nA or START: begin\n\n");
        printf("Automatic aims for 60 and drops\nto a sharper 30 if it has to.\n");
        if (left >= 0) printf("\nStarting in %d...\n", left / 60 + 1);
        uint32_t k = 0;
        while (!k) {
            wait_frames(1);
            scanKeys();
            k = keysDown();
            if (left >= 0) {
                if (--left < 0) k = KEY_A;
                else if (left % 60 == 59) break;
            }
        }
        if (k & (KEY_A | KEY_START)) break;
        if (k) left = -1;
        if (k & (KEY_UP | KEY_DOWN)) row ^= 1;
        int d = !!(k & KEY_RIGHT) - !!(k & KEY_LEFT);
        if (d && row) opt_sound ^= 1;
        else if (d) opt_fps = opt_fps + d < 0 ? 0 : opt_fps + d >= NFPS ? NFPS - 1 : opt_fps + d;
    }
    if (f != opt_fps || snd != opt_sound) {
        FILE *out = fopen(file, "w");
        if (out) { fprintf(out, "%d %d\n", opt_fps, opt_sound); fclose(out); }
    }
    consoleClear();
    // Don't let the button that started it reach the game
    do { wait_frames(1); scanKeys(); } while (keysHeld() & (KEY_A | KEY_START));
}

static void connect_wifi(void)
{
    for (;;) {
        printf("Connecting to Wi-Fi...\n");
        Wifi_AutoConnect();
        int last = -1;
        for (int t = 0; t < 60 * 30; t++) {
            wait_frames(1);
            scanKeys();
            if (keysHeld() & KEY_START) leave();
            int s = Wifi_AssocStatus();
            if (s != last) { printf("  %s\n", ASSOCSTATUS_STRINGS[s]); last = s; }
            if (s == ASSOCSTATUS_ASSOCIATED) return;
            if (s == ASSOCSTATUS_CANNOTCONNECT) break;
        }
        printf("No connection. Trying again.\n(START exits)\n");
        Wifi_DisconnectAP();
        wait_frames(60);
    }
}

enum { MODE_TOUCH, MODE_MOUSE, MODE_ROBLOX, MODES };
static int mode;

static void show_mode(void)
{
    static const char *names[MODES] = {
        "TOUCHSCREEN MODE  (right stick)", "MOUSE MODE        (L/R click) ", "ROBLOX MODE       (drag: look)",
    };
    printf("\x1b[17;0H--------------------------------\n%s\n\n START+SELECT: change mode\n L+R+START+SELECT: exit", names[mode]);
}

// START+SELECT together switches mode. Each button is held back for a moment
// so that pressing both doesn't also pause the game; quick taps still count.
static uint32_t filter_mode_combo(uint32_t k)
{
    enum { DELAY = 6 };
    static int timer, tap;
    static uint32_t pend;
    static bool combo;
    const uint32_t both = KEY_START | KEY_SELECT;
    uint32_t raw = k & both;
    k &= ~both;
    if (raw == both && !combo && !(k & (KEY_L | KEY_R))) {
        combo = true;
        mode = (mode + 1) % MODES;
        show_mode();
    }
    if (combo) {
        timer = tap = 0;
        if (!raw) combo = false;
        return k;
    }
    if (raw) {
        pend = raw;
        if (timer < DELAY) timer++;
        else return k | raw;
    } else {
        if (timer && timer < DELAY) tap = 5;
        timer = 0;
        if (tap) { tap--; return k | pend; }
    }
    return k;
}

static int open_socket(void)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) fail("socket() failed.");
    struct sockaddr_in to = { 0 };
    to.sin_family = AF_INET;
    to.sin_port = htons(cfg_port);
    if (!inet_aton(cfg_host, &to.sin_addr)) fail("Bad host= in dsistream.cfg.");
    if (connect(s, (struct sockaddr *)&to, sizeof to)) fail("connect() failed.");
    int one = 1;
    ioctl(s, FIONBIO, (char *)&one);
    return s;
}

static uint8_t nonce[8];

static void send_input(int s, InpPkt *in)
{
    uint8_t buf[8 + sizeof *in];
    in->counter++;
    memcpy(buf, nonce, 8);
    memcpy(buf + 8, in, sizeof *in);
    in->tag = siphash(cfg_key, buf, 8 + offsetof(InpPkt, tag));
    send(s, in, sizeof *in, 0);
}

int main(int argc, char **argv)
{
    defaultExceptionHandler();
    if (isDSiMode()) setCpuClock(true);

    videoSetMode(MODE_FB0);
    vramSetBankA(VRAM_A_LCD);
    vramSetBankB(VRAM_B_LCD);
    dmaFillWords(0, VRAM_A, SCR_W * SCR_H * 2);
    dmaFillWords(0, VRAM_B, SCR_W * SCR_H * 2);
    videoSetModeSub(MODE_0_2D);
    vramSetBankC(VRAM_C_SUB_BG);
    static PrintConsole con;
    consoleInit(&con, 0, BgType_Text4bpp, BgSize_T_256x256, 31, 0, false, true);
    irqSet(IRQ_VBLANK, on_vblank);
    irqEnable(IRQ_VBLANK);
    quit_init();

    printf("DSi Stream\n\n");
    if (!isDSiMode())
        printf("WARNING: running in DS mode.\nWi-Fi will be too slow and WPA2\nwon't work. Start this from\nTWiLight Menu++ in DSi mode.\n\n");
    if (!fatInitDefault()) fail("Can't read the SD card.");
    if (!load_config()) fail("dsistream.cfg is missing from\nthe SD card.");
    if (!have_key) fail("dsistream.cfg is out of date.\nCopy the new one from the PC.");
    start_menu();
    if (!Wifi_InitDefault(INIT_ONLY | WIFI_ATTEMPT_DSI_MODE)) fail("Wi-Fi failed to start.");
    wifi_on = true;
    connect_wifi();

    if (cfg_bottom) lcdMainOnBottom(); else lcdMainOnTop();

    int s = open_socket();
    int drops = 0;

    InpPkt in = { .magic = INP_MAGIC, .want_fps = fps_steps[opt_fps], .sound = opt_sound };
    // Differs between launches, so the server knows to resend everything
    cpuStartTiming(0);
    if (opt_sound) audio_start();
    in.session = (uint16_t)(vblanks * 40503u) ^ (uint16_t)time(NULL);

    uint64_t acked = 0;
    uint32_t last_send = 0, last_stat = vblanks, last_rx = 0;
    uint32_t frames = 0, bytes = 0, npk = 0, lost = 0, dec_ticks = 0;
    uint16_t cur_frame = 0;
    bool want_present = false, dirty = false;

    for (;;) {
        if (quit_asked) break;
        int n = recv(s, pkt, sizeof pkt, 0);
        if (n == (int)sizeof(AudPkt) && *(const uint16_t *)pkt == AUD_MAGIC) {
            audio_packet((const AudPkt *)pkt);
            bytes += n;
        } else if (n == (int)sizeof(NoncePkt) && *(const uint16_t *)pkt == NONCE_MAGIC) {
            const NoncePkt *h = (const NoncePkt *)pkt;
            // Not while the picture is arriving: the current one clearly works
            if ((!last_rx || vblanks - last_rx > 45) && h->tag == siphash(cfg_key, h, offsetof(NoncePkt, tag)))
                memcpy(nonce, h->nonce, 8);
        } else if (n >= (int)sizeof(VidHdr)) {
            const VidHdr *h = (const VidHdr *)pkt;
            if (h->magic == VID_MAGIC && h->start < NBLK) {
                bool ok = true;
                if (!in.have) {
                    in.have = 1; in.ack = h->seq; acked = 0; cur_frame = h->frame;
                } else {
                    int16_t d = h->seq - in.ack;
                    if (d > 0) {
                        acked = d < 64 ? (acked << d) | (1ull << (d - 1)) : (d == 64 ? 1ull << 63 : 0);
                        lost += d - 1;
                        in.ack = h->seq;
                    } else {
                        // Late: the server may already have replaced these
                        // blocks, so drop it and let it count as lost.
                        ok = false;
                    }
                }
                if (ok) {
                    // The end of the last frame got lost: show what arrived
                    if (h->frame != cur_frame && dirty) want_present = true;
                    cur_frame = h->frame;
                    in.ts = h->ts;
                    uint32_t t0 = cpuGetTiming();
                    decode_blocks((const uint16_t *)(h + 1), (const uint16_t *)(pkt + (n & ~1)), h->start, fb);
                    dec_ticks += cpuGetTiming() - t0;
                    dirty = true;
                    if (h->flags & VF_LAST) want_present = true;
                    bytes += n; npk++;
                    last_rx = vblanks;
                }
            }
        }

        if (want_present && !flip_pending) {
            DC_FlushRange(fb, sizeof fb);
            dmaCopyWords(3, fb, shown ? VRAM_A : VRAM_B, sizeof fb);
            flip_pending = true;
            want_present = dirty = false;
            frames++;
        }

        uint32_t now = vblanks;
        if (now != last_send) {
            last_send = now;
            audio_tick();
            scanKeys();
            uint32_t k = keysHeld();
            if ((k & EXIT_COMBO) == EXIT_COMBO) break;
            in.keys = filter_mode_combo(k & 0xFFF) | (mode == MODE_MOUSE ? KEYS_MOUSE : mode == MODE_ROBLOX ? KEYS_ROBLOX : 0);
            in.touching = 0;
            if (k & KEY_TOUCH) {
                touchPosition t;
                touchRead(&t);
                in.touching = 1; in.tx = t.px; in.ty = t.py;
            }
            in.ackbits[0] = (uint32_t)acked;
            in.ackbits[1] = (uint32_t)(acked >> 32);
            send_input(s, &in);

            // Silent for 2 s: start over, accepting any packet number
            if (in.have && now - last_rx > 120) { in.have = 0; in.session++; }
            // Wi-Fi gone, or nothing for 3 s after streaming: reconnect
            bool gone = Wifi_AssocStatus() != ASSOCSTATUS_ASSOCIATED;
            if (gone || (last_rx && now - last_rx > 180)) {
                consoleClear();
                printf("Lost the connection.\n");
                audio_silence();
                in.drops = ++drops;
                in.reason = gone ? 1 : 2;
                close(s);
                Wifi_DisconnectAP();
                wait_frames(30);
                connect_wifi();
                s = open_socket();
                in.have = 0; in.session++;
                last_rx = 0; last_stat = vblanks;
                continue;
            }

            if (now - last_stat >= 60) {
                uint32_t dv = now - last_stat;
                last_stat = now;
                in.fps = frames * 60 / dv;
                in.overflow = Wifi_GetStats(WSTAT_RXQUEUEDLOST);
                in.rescues = Wifi_GetStats(WSTAT_HW_1B0);
                in.decode_us = frames ? timerTicks2usec(dec_ticks) / frames : 0;
                consoleClear();
                printf("DSi Stream       %s\n\n", isDSiMode() ? "DSi mode" : "DS MODE!");
                if (!in.have || now - last_rx > 120)
                    printf("Waiting for %s:%d\n\nIs the server running, and its\nfirewall port open?\n", cfg_host, cfg_port);
                else
                    printf("%d fps   %lu kbit/s\nlost %lu of %lu packets\ndecode %d us per frame\n",
                           in.fps, (unsigned long)(bytes * 8 / 1000 * 60 / dv),
                           (unsigned long)lost, (unsigned long)(npk + lost), in.decode_us);
                printf("\nrunning %lu:%02lu  reconnects %d\n", (unsigned long)(now / 3600), (unsigned long)(now / 60 % 60), drops);
                show_mode();
                frames = bytes = npk = lost = dec_ticks = 0;
            }
        }
        cothread_yield();  // lets the Wi-Fi threads run after every packet
    }
    close(s);
    leave();
}
