#include <nds.h>
#include "quit.h"

#define QUIT_FIFO FIFO_USER_01      // the same as in arm7/main.c

volatile bool quit_asked;

// Runs inside an interrupt, so it must not close anything itself
static void on_quit(u32 value, void *unused) { quit_asked = true; }

void quit_init(void) { fifoSetValue32Handler(QUIT_FIFO, on_quit, NULL); }
