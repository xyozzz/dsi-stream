BLOCKSDS	?= /opt/wonderful/thirdparty/blocksds/core
NAME		:= dsistream
GAME_TITLE	:= DSi Stream
GAME_SUBTITLE	:= Play your PC on a DSi
GAME_AUTHOR	:= Homebrew
# Patched Wi-Fi library: see wifi/dswifi-0.4.2.patch
ARM7ELF		:= build/arm7/arm7.elf
LIBS		:= -ldswifi9 -lnds9
LIBDIRS		:= wifi $(BLOCKSDS)/libs/libnds
include $(BLOCKSDS)/sys/default_makefiles/rom_arm9/Makefile

# The program for the second processor. See arm7/main.c
ARM7_FLAGS := -mthumb -mcpu=arm7tdmi -specs=$(BLOCKSDS)/sys/crts/ds_arm7.specs
$(ROM): $(ARM7ELF)
$(ARM7ELF): arm7/main.c Makefile wifi/lib/libdswifi7.a
	@echo "  ARM7    $@"
	@$(MKDIR) -p $(@D)
	$(V)$(CC) $(ARM7_FLAGS) -std=gnu17 -Wall -O2 -ffunction-sections -fdata-sections -D__NDS__ -DARM7 -DUSE_DSWIFI \
		-Iwifi/include -I$(BLOCKSDS)/libs/libnds/include -o $@ $< \
		-Lwifi/lib -L$(BLOCKSDS)/libs/libnds/lib -Wl,--start-group -ldswifi7 -lnds7 -lc -Wl,--end-group
