// The power button asks the app to close. See arm7/main.c for the other half.
#pragma once
#include <stdbool.h>

extern volatile bool quit_asked;    // leave soon: after 4 seconds the console restarts
void quit_init(void);
