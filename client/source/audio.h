#pragma once
#include "proto.h"
void audio_start(void);     // needs cpuStartTiming(0) first
void audio_tick(void);      // call every frame
void audio_silence(void);
void audio_packet(const AudPkt *p);
