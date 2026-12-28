// SPDX-License-Identifier: Zlib
//
// Copyright (C) 2005 Michael Noland (joat)
// Copyright (C) 2005 Jason Rogers (Dovoto)
// Copyright (C) 2005-2015 Dave Murphy (WinterMute)
// Copyright (C) 2023 Antonio Niño Díaz
//
// The DSi's second processor. This is BlocksDS's default program for it, with
// one change: the original simply quits when the power button is pressed, which
// cuts the app off in the middle of its work and crashes it. This one asks the
// app to close (see quit.c) and carries on helping it until it has.

#include <nds.h>
#ifdef USE_DSWIFI
#include <dswifi7.h>
#endif

#define QUIT_FIFO FIFO_USER_01      // the same as in quit.c
#define PATIENCE  (60 * 4)          // frames

static volatile bool quit_wanted;

static void power_button(void) { quit_wanted = true; }
static void vblank(void) { inputGetAndSend(); }

int main(void)
{
    enableSound();
    readUserSettings();
    ledBlink(0);
    touchInit();
    irqInit();
    fifoInit();
    systemCounterSetup();
#ifdef USE_DSWIFI
    installWifiFIFO();
#endif
    installSoundFIFO();
    installSystemFIFO();
    if (isDSiMode()) installCameraFIFO();
    setPowerButtonCB(power_button);
    initClockIRQSystemTask();
    irqSet(IRQ_VBLANK, vblank);
    irqEnable(IRQ_VBLANK);

    int waited = 0;
    for (;;) {
        const uint16_t combo = KEY_SELECT | KEY_START | KEY_L | KEY_R;
        if (!(REG_KEYINPUT & combo)) quit_wanted = true;
        if (quit_wanted) {
            if (!waited++) fifoSendValue32(QUIT_FIFO, 1);
            // The app is stuck: restart the console rather than leave it hanging
            if (waited > PATIENCE) systemReboot();
        }
        cothread_yield_irq(IRQ_VBLANK);
    }
}
