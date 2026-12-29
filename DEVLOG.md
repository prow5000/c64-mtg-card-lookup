# PROWHAUS Dev Log — `c64-mtg-card-lookup`

> **Running Development Log** for finalizing the PROWHAUS database entry, Google Drive project hub, and GitHub repository (`github.com/prow5000/c64-mtg-card-lookup`).

## Project Metadata

- **Project Name:** Commodore 64 Magic: The Gathering Card Lookup (`mtg64`)
- **Repository:** [`github.com/prow5000/c64-mtg-card-lookup`](https://github.com/prow5000/c64-mtg-card-lookup)
- **Origin / Sibling Repo:** Port of [`prow5000/retro-mtg-card-lookup`](https://github.com/prow5000/retro-mtg-card-lookup) (Kaypro II 80×24 monochrome ADM-3A + Raspberry Pi Zero)
- **Started:** 2026-12-29
- **Status:** Active Development — Initial Architecture & Phase 1

## Target Bench Hardware (PROWHAUS Inventory)

- **Computer:** Commodore 64 Breadbin (`PH-CMP-202310-A`, ASSY 250407 Rev B, NTSC-U, MOS 6510 @ 1.023 MHz, 6567 R8 VIC-II, 6581 SID, stock KERNAL `901227-02` — JiffyDOS upgrade planned)
- **Display:** Commodore 1702 Color Monitor (`PH-CRT-199200-A`, rear Luma/Chroma Y/C input)
- **Network Peripheral:** Meatloaf C64 IEC Wi-Fi Modem (`PH-PER-202408-A`, DIY LOLIN D32 Pro V2.0.0 on 6-pin DIN IEC serial bus)
- **Optional Fast Boot:** Kung Fu Flash cartridge (optional `<1s` `.prg` boot; not required since Proxmox server also serves `/mtg64.prg` over Meatloaf HTTP!)
- **Companion Server:** Proxmox Debian 12 LXC container (LAN HTTP backend running Python 3 + Pillow + NumPy)

## Architectural Decisions

1. **Minimal-Peripheral Native Architecture (Option B):**
   - Native C64 `.prg` client written in C (`cc65`) + compact 6502 assembly (`ca65`) for the VIC-II raster split IRQ, fast RLE decoder, and optional 6581 SID micro-SFX.
   - Connects over the existing **Meatloaf IEC Wi-Fi** peripheral via standard KERNAL IEC HTTP `OPEN`/`CHRIN` calls (keeping KERNAL ROM `$E000–$FFFF` mapped so stock IEC works immediately and **JiffyDOS** accelerates transfers 6–10× with zero code changes).
   - Companion Python server on a **Proxmox LXC** handles TLS/HTTPS to Scryfall, local disk caching + offline fallback, EDHREC prestige badges, pagination, and high-detail VIC-II image conversion.
2. **High-Detail Art Rendering Pipeline:**
   - Fetches Scryfall `art_crop` (landscape ~1.37:1).
   - Corrects for **NTSC VIC-II multicolor pixel aspect ratio** (~1.5:1 wide pixels on 6567 R8) so artwork is never horizontally stretched on the 1702.
   - Applies MTG dark-art preprocessing (percentile contrast stretch + local shadow lift + saturation boost + unsharp mask) before perceptual **OKLab** quantization against the **Colodore NTSC C64 palette**.
   - Solves global background color + optimal 3 local colors per 4×8 character cell with controlled ordered/Floyd-Steinberg dithering.
   - Compresses VIC-II payloads with byte-run RLE for fast IEC streaming.
3. **Display Modes & Built-In Fallbacks:**
   - **`SPLIT` (Default):** Top 12 rows (`160×96` Multicolor Bitmap) + bottom 13 rows (`40×13` Custom 8×8 Charset with colored MTG mana symbols `{W}{U}{B}{R}{G}{C}{T}`). Progressive paint: text loads first (~1 KB, ~2s stock IEC), then RLE bitmap fills in above it.
   - **`FULL` (`V` key):** Full-screen `160×200` Koala Multicolor `art_crop` filling the 1702 CRT.
   - **`FAST` Fallback (`A` key):** Pure `40×25` 16-color PETSCII + custom MTG color emblems (no bitmap transfer, ~2s on stock KERNAL).
   - **Dynamic Border (`$D020`):** Matches card color identity (W/U/B/R/G/Gold/Artifact/Land).
   - **In-App Config (`=`):** Editable Proxmox Server IP, Port, IEC Device # (default `8`), default mode, and SID sound toggle.
4. **VIC-II Bank 3 Memory Map (`$C000–$FFFF` — Zero Character ROM Ghosts, 38 KB Code RAM!):**
   - `$0801–$9FFF`: Client program, UI, IEC streaming, RLE decoder, SID micro-SFX, BSS, C stack (38 KB contiguous)
   - `$C000–$C3FF`: Bitmap Screen RAM (1 KB)
   - `$C400–$C7FF`: Text Mode Screen RAM (1 KB)
   - `$C800–$CFFF`: Custom 8×8 Charset (2 KB: crisp ASCII/PETSCII + MTG mana/rarity/box glyphs)
   - `$D800–$DBFF`: Hardware Color RAM (non-overlapping top/bottom in Split mode)
   - `$E000–$FF3F`: Multicolor Bitmap (8,000 bytes in RAM under KERNAL ROM — CPU writes pass straight through while KERNAL ROM stays enabled for Meatloaf IEC & JiffyDOS!)

---

## Development Log

### 2026-12-29 — Session 1: Initialization, Phase 1 Backend & Phase 2 C64 Client Scaffold
- **Repository Initialized:** `/home/prow/Desktop/c64-mtg-card-lookup` (`git init -b main`), MIT `LICENSE`, `.gitignore`, `README.md`, and running `DEVLOG.md`.
- **Phase 1 — Companion Python Backend (`server/`):**
  - `server/scryfall.py`: Thread-safe keep-alive + gzip Scryfall client (adapted from `retro-mtg-card-lookup`), 7-day disk cache for card JSON, rulings, raw `art_crop` images, and pre-packed C64 VIC-II binaries, plus offline fallback and EDHREC/Game Changer/Reserved List badge rules.
  - `server/c64_art.py`: High-detail VIC-II multicolor quantizer using NTSC pixel-aspect-ratio correction (`~1.667:1`), dark-art shadow lift + autocontrast + unsharp mask, **OKLab perceptual matching** against the **Colodore NTSC palette**, vectorized optimal 3-of-15 local color selection per 4×8 cell (`C(6,3)` exact search), subtle 4×4 Bayer ordered dithering, and 6502-friendly byte-run RLE codec (`rle_encode`/`rle_decode`).
  - `server/c64_proto.py`: Binary wire protocol (`MTG6` 64-byte text header + RLE Screen/Color RAM; `MTGA` 16-byte art header + Screen → Color → Bitmap RLE streams for tear-free progressive reveal), custom 8×8 MTG mana icon expansion (`{W}{U}{B}{R}{G}{C}{T}`, `{0}`–`{9}`, `{X}`), Color PETSCII `FAST` fallback emblems, Search/Rulings/Legalities screens, and bit-accurate PNG software previewer.
  - `server/app.py`: Threaded HTTP server exposing `/c64/card`, `/c64/art`, `/c64/random`, `/c64/search`, `/c64/rulings`, `/c64/legal`, `/mtg64.prg` (direct Meatloaf network boot!), `/health`, and interactive browser `/preview`.
- **Phase 2 — Native C64 Client (`c64/`):**
  - `c64/tools/gen_charset.py` → generated `c64/assets/charset.bin` (2048 bytes: crisp mixed-case ASCII at `$20–$7E`, reverse-video at `$A0–$FE`, MTG mana icons & rounded generic pips at `$01–$1A`, box/PETSCII blocks at `$09–$1F`).
  - `c64/c64-mtg.cfg` + `c64/Makefile`: `cc65` linker layout reserving VIC-II Bank 1 (`$4000–$7FFF`) while keeping KERNAL ROM (`$E000–$FFFF`) intact for Meatloaf IEC & future JiffyDOS acceleration.
  - `c64/src/raster.s`: VIC Bank 1 init, custom charset copy to `$6800`, NTSC-safe Raster Split IRQ (`$28` bitmap top → `$91` hblank text bottom, chaining `$EA31` once per frame so keyboard & 60 Hz jiffy clock stay live), cleanly disabled during every IEC transfer, plus subtle 6581 SID micro-SFX.
  - `c64/src/iec.c`: Standard KERNAL IEC Meatloaf HTTP streamer with direct-to-RAM RLE decoder, live progress bar during Split art load, scanline-by-scanline live reveal during Full-Screen `V` art, and instant keypress abort.
  - `c64/src/main.c`: Complete C64 interactive TUI (Welcome, Split/Fast/Full Art, Fuzzy Lookup, Scryfall Search 1–9 picker, Rulings, Legalities, DFC Flip, Party Mode, and in-app `=` Config screen for Server IP/Port/IEC Dev #/Mode/SID Mute/Party timer).
- **Phase 3 — Proxmox LXC Automation (`deploy/`):**
  - `deploy/setup-lxc.sh`: Idempotent Debian 12 Proxmox LXC setup script installing Python venv + Pillow/NumPy + `cc65`, compiling `c64/build/mtg64.prg` with the LXC's LAN IP baked in as `DEFAULT_HOST`, and enabling `mtg64.service`.
- **Verification Completed:**
  - `python3 c64/tools/gen_charset.py` → `c64/assets/charset.bin` (2,048 bytes) verified.
  - `bash -n deploy/setup-lxc.sh` → syntax clean.
  - `python3 -m unittest discover -s tests -v` → **9/9 tests passing in 0.84s** (RLE round-trip, charset, mana glyph expansion, Split + Full Koala OKLab quantization, DFC/Search/Rulings/Legalities packets, cache, and full end-to-end HTTP server verification across all 11 endpoints).
  - *Pending compile/hardware check:* `cc65` is not installed on this local workstation yet, so `make -C c64` will run on the Proxmox Debian LXC via `deploy/setup-lxc.sh` (or locally once `cc65` is installed).

---

### 2026-12-29 — Session 2: Proxmox LXC Bring-Up & Real C64 + 1702 + Meatloaf Success!
- Deployed companion server on Proxmox Debian 12 LXC (`ph-mtg-01`, `192.168.13.52:8064`) using a read-only GitHub Deploy Key (documented in Google Drive: `PROWHAUS Runbook — GitHub Repos & SSH Access`, ID `1ccVjilEWidTvGB-sFAGJ-5nKq00Do4g1pVh27GZ5qIU`, linked in `PROWHAUS — Master Index`).
- Resolved `cc65` build & real-hardware bring-up milestones:
  - Renamed `COLOR_RAM` → `VIC_COLOR_RAM` (avoiding `<c64.h>` clash), switched to `cbm_k_basin()` for `CHRIN`, and upgraded VIC-II graphics to **Bank 3 (`$C000–$FFFF`)** for 38 KB contiguous `MAIN` RAM.
  - Added HTTP `HEAD` support (with `HEAD`→`GET` parity for `/c64/random`) + case-insensitive routes + slash-delimited URLs (avoiding CBM `?` wildcards) + Meatloaf `SA=0` binary READ channel.
  - Fixed art-stream false abort by polling KERNAL keyboard buffer count (`$00C6`) instead of calling `GETIN` while `CHKIN` is active on IEC #8.
- **First Full-Color Hardware Success:** Booted `mtg64.prg` directly over Meatloaf (`LOAD"HTTP://192.168.13.52:8064/M.PRG",8,1`) on Breadbin C64 (`PH-CMP-202310-A`) + Commodore 1702 (`PH-CRT-199200-A`) — verified Split Mode (`Black Lotus`, `Diabolic Intent`, `Seaside Citadel`) and Full-Screen 160×200 Koala art (`Sol Ring`, etc.) with dynamic MTG borders and custom colored mana icons!
- **v1 Polish Fix:** Moved `RASTER_SPLIT` from `$91` to `$92` (exact end of row 11 for `YSCROLL=3`) with preloaded `A/X/Y` hblank switch to eliminate the jumping bottom scanline on Split Mode art, and widened the `{1}` mana pip glyph for CRT legibility.

---

## Next Bench Bring-Up Checklist

- [x] Spin up Debian 12 LXC on Proxmox (`ph-mtg-01`) and run `bash deploy/setup-lxc.sh`
- [x] Verify `make -C c64` compiles `c64/build/mtg64.prg` cleanly with `cc65`
- [x] Verify browser `/preview` and real-hardware C64 + 1702 + Meatloaf boot (`LOAD"HTTP://192.168.13.52:8064/M.PRG",8,1`)
- [x] Fix Split Mode bottom scanline raster timing (`$92` hblank switch)
- [ ] Verify clean zero-jitter raster split on real 1702 CRT and tag `v1.0.0`
- [ ] Time stock KERNAL IEC vs JiffyDOS upgrade once JiffyDOS ROM is installed
- [ ] Log `c64-mtg-card-lookup` in `PROWHAUS — Master Index` and update `PH-PER-202408-A` Meatloaf Bench Work Log
