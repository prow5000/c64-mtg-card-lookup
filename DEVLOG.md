# Development Log — `c64-mtg-card-lookup` (`mtg64`)

## Project Overview

- **Project Name:** Commodore 64 Magic: The Gathering Card Lookup (`mtg64`)
- **Repository:** [`github.com/prow5000/c64-mtg-card-lookup`](https://github.com/prow5000/c64-mtg-card-lookup)
- **Origin / Sibling Repo:** Port of [`prow5000/retro-mtg-card-lookup`](https://github.com/prow5000/retro-mtg-card-lookup) (Kaypro II 80×24 monochrome ADM-3A + Raspberry Pi Zero)
- **Version:** `1.0.0` (Hardware-Verified)

## Verified Test Hardware

- **Computer:** Commodore 64 Breadbin (ASSY 250407 Rev B, NTSC-U, MOS 6510 @ 1.023 MHz, 6567 R8 VIC-II, 6581 SID, stock KERNAL `901227-02`)
- **Display:** Commodore 1702 Color CRT Monitor (rear Luma/Chroma Y/C input)
- **Network Peripheral:** DIY Meatloaf C64 IEC Wi-Fi Modem (LOLIN D32 Pro V2.0.0 on 6-pin DIN IEC serial bus)
- **Companion Server:** Proxmox Debian 12 LXC container (Python 3 + Pillow + NumPy + `cc65`)

## Key Engineering Milestones

### 2026-12-29 — v1.0.0 Build, Proxmox Deployment & Real-Hardware Bring-Up
- **Architecture:** Chose a native `cc65` C + 6502 assembly client talking over **Meatloaf IEC** to a lightweight Proxmox LXC Python companion server (keeping peripherals to a single Meatloaf on the IEC port).
- **High-Detail Art Pipeline (`server/c64_art.py`):**
  - NTSC multicolor pixel aspect ratio correction (`~1.667:1`), MTG dark-art shadow/contrast lift, perceptual **OKLab** quantization against the **Colodore NTSC palette**, vectorized exact 3-of-15 local color selection per 4×8 cell (`C(6,3)`), subtle 4×4 Bayer dithering, and 6502-friendly byte-run RLE compression.
- **VIC-II Bank 3 Memory Map (`$C000–$FFFF`):**
  - Moved VIC-II graphics to Bank 3 (zero Character ROM ghosts, 38 KB contiguous `MAIN` RAM at `$0801–$9FFF`, 8,000-byte Multicolor Bitmap in underlying RAM at `$E000–$FF3F` while keeping KERNAL ROM mapped for Meatloaf IEC & JiffyDOS).
- **Real-Hardware Bring-Up Fixes:**
  - Resolved `cc65` `<c64.h>` `COLOR_RAM` macro collision (`VIC_COLOR_RAM`) and switched to `cbm_k_basin()` for KERNAL `CHRIN`.
  - Added full HTTP `HEAD` support (with `HEAD`→`GET` parity on `/c64/random`) required by Meatloaf before `GET`.
  - Switched Meatloaf channel from `SA=2` (interactive HTTP command mode) to `SA=0` (direct binary READ stream) and migrated C64 client routes to pure slash-delimited paths to avoid Commodore DOS `?` wildcard conflicts.
  - Replaced `cbm_k_getin()` abort polling during active `CHKIN` with direct KERNAL keyboard buffer count polling (`$00C6`) so keypress-to-skip never consumes IEC stream bytes.
  - Tuned NTSC 6567 R8 raster split from `$91` to **`$92`** (exact end of row 11 for `YSCROLL=3`) with preloaded `A/X/Y` writes inside right-border/hblank, completely eliminating the jumping bottom scanline on real CRT hardware.
  - Widened lowercase `m`, `w`, and `{1}` mana pip glyphs in `c64/tools/gen_charset.py` for crisp NTSC CRT legibility.
- **Verification:**
  - All 9 Python unit & end-to-end HTTP integration tests passing (`tests/test_server.py`).
  - Verified live on Commodore 64 + 1702 CRT + Meatloaf (`LOAD"HTTP://<server-ip>:8064/M.PRG",8,1` and 1-line flash launcher `SAVE"MTG",8`) across Split Mode (`Black Lotus`, `Diabolic Intent`, `Seaside Citadel`), Full-Screen `160×200` Koala Art (`Sol Ring`), custom colored mana icons, dynamic borders, and zero-jitter raster split.
  - Added GitHub Actions CI (`.github/workflows/ci.yml`) validating both Python tests and `cc65` `.prg` builds on every push.

## Roadmap / Future Ideas

- [ ] Benchmark stock KERNAL IEC vs JiffyDOS ROM upgrade once installed
- [ ] Optional NTSC FLI (`136×200`, 8× vertical color resolution) ultra-detail full-screen mode
- [ ] Optional persistent Meatloaf config file save/load for custom server settings
- [x] Add post-fix Commodore 1702 CRT showcase photos & streaming GIFs to `docs/images/` and `README.md`
