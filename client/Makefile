BLOCKSDS	?= /opt/wonderful/thirdparty/blocksds/core
NAME		:= dsistream
GAME_TITLE	:= DSi Stream
GAME_SUBTITLE	:= Play your PC on a DSi
GAME_AUTHOR	:= Homebrew
# Patched Wi-Fi library: see wifi/dswifi-0.4.2.patch
ARM7ELF		:= wifi/arm7_dswifi.elf
LIBS		:= -ldswifi9 -lnds9
LIBDIRS		:= wifi $(BLOCKSDS)/libs/libnds
include $(BLOCKSDS)/sys/default_makefiles/rom_arm9/Makefile
