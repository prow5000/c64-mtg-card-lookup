# Makefile for mtg64 — Commodore 64 Native MTG Card Lookup Client
# Requires cc65 toolchain (sudo apt install cc65)

CL65      ?= cl65
PYTHON    ?= python3
TARGET    := build/mtg64.prg
CHARSET   := assets/charset.bin

HOST      ?= 192.168.1.100
PORT      ?= 8064
IEC_DEV   ?= 8

CFLAGS    := -t c64 -O -Or -C c64-mtg.cfg \
             -DDEFAULT_HOST=\"$(HOST)\" \
             -DDEFAULT_PORT=\"$(PORT)\" \
             -DDEFAULT_IEC_DEV=$(IEC_DEV)
ASFLAGS   := -t c64

SRCS      := src/main.c src/iec.c src/raster.s

.PHONY: all clean charset

all: charset $(TARGET)

charset: $(CHARSET)

$(CHARSET): tools/gen_charset.py
	$(PYTHON) tools/gen_charset.py

$(TARGET): $(SRCS) $(CHARSET) c64-mtg.cfg src/mtg64.h
	@mkdir -p build
	$(CL65) $(CFLAGS) -o $(TARGET) $(SRCS)
	@ls -lh $(TARGET)

clean:
	rm -rf build src/*.o
