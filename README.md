# c64-mtg-card-lookup (`mtg64`)

A native **Commodore 64 Magic: The Gathering card lookup client** with real-time **16-color VIC-II multicolor card artwork**, custom **8×8 colored MTG mana icons**, **6581 SID micro-SFX**, and a fast **Color PETSCII fallback mode**—talking over a single **[Meatloaf](https://meatloaf.cc/) IEC Wi-Fi** peripheral to a lightweight Python companion server.

Tested on real hardware: **1983 Commodore 64 Breadbin (ASSY 250407, NTSC 6567 R8, stock KERNAL)** + **Commodore 1702 CRT (Luma/Chroma)** + **DIY LOLIN D32 Pro Meatloaf**.

Sibling port of [`prow5000/retro-mtg-card-lookup`](https://github.com/prow5000/retro-mtg-card-lookup) (Kaypro II 80×24 monochrome ADM-3A + Raspberry Pi Zero).

![Commodore 64 Breadbin and Commodore 1702 CRT running mtg64](docs/images/hero-setup.jpg)

---

## Live on Real Hardware

| Split-Screen Progressive Load (`SPLIT`) | Full-Screen `160×200` Koala Stream (`V`) |
| :---: | :---: |
| ![Split-screen progressive load of Omnath on C64](docs/images/demo-split-load.gif) | ![Full-screen 160x200 Black Lotus streaming onto Commodore 1702](docs/images/demo-black-lotus-stream.gif) |
| *Card text loads first (~1–2s), then RLE bitmap snaps in above the `$92` raster split* | *Press `V` to stream full-screen `160×200` Colodore art live scanline-by-scanline* |

---

## Gallery

### Split-Screen Card View (Dynamic MTG Color Borders & Custom Mana Icons)

| **Tiamat** — 5-Color Gold Border (`{2}{W}{U}{B}{R}{G}`) | **Ertai, Wizard Adept** — Blue Border (`*RESERVED LIST*`) |
| :---: | :---: |
| ![Tiamat split screen on Commodore 1702](docs/images/split-tiamat.jpg) | ![Ertai Wizard Adept split screen on Commodore 1702](docs/images/split-ertai.jpg) |

| **Omnath, Locus of Mana** — Green Border (`CMDR`) | **Timothar, Baron of Bats** — Purple Black-Mana Border |
| :---: | :---: |
| ![Omnath Locus of Mana split screen on Commodore 1702](docs/images/split-omnath.jpg) | ![Timothar Baron of Bats split screen on Commodore 1702](docs/images/split-timothar.jpg) |

### Full-Screen `160×200` Koala Multicolor Art (`V` Key)

| **Black Lotus** | **Diabolic Tutor** |
| :---: | :---: |
| ![Black Lotus 160x200 Koala art on 1702 CRT](docs/images/art-black-lotus.jpg) | ![Diabolic Tutor 160x200 Koala art on 1702 CRT](docs/images/art-diabolic-tutor.jpg) |

| **Ertai Resurrected** | **Overlord of the Hauntwoods** |
| :---: | :---: |
| ![Ertai Resurrected 160x200 Koala art on 1702 CRT](docs/images/art-ertai-resurrected.jpg) | ![Overlord of the Hauntwoods 160x200 Koala art on 1702 CRT](docs/images/art-overlord-hauntwoods.jpg) |

### Menus, Search Picker & Settings UI

| Welcome Screen | Scryfall Search (`1–9` Picker) | In-App Config (`=`) |
| :---: | :---: | :---: |
| ![Main menu screen](docs/images/ui-main-menu.jpg) | ![Scryfall search picker](docs/images/ui-search-picker.jpg) | ![In-app settings screen](docs/images/ui-settings-config.jpg) |

---

## Features

### Native Commodore 64 Client (`c64/build/mtg64.prg`)
- **Split-Screen Card View (`SPLIT`, Default):** An NTSC-safe 6502 raster split IRQ displays a **16-color Multicolor Bitmap `art_crop`** in rows 0–11 (`160×96`, aspect-framed) above **13 rows of crisp 40-column custom-charset text** (card name, real 8×8 colored mana icons `{W}{U}{B}{R}{G}{C}{T}` and rounded `{0}`–`{9}`/`{X}` pips, type line, colored rarity badge, P/T or Loyalty, paginated oracle/flavor text, EDHREC prestige badges, and price).
- **Full-Screen Art View (`V` key):** Expands any card's `art_crop` to a **full-screen `160×200` Koala Multicolor** render streaming live scanline-by-scanline onto the CRT in true 16 colors.
- **Built-In Fast Fallback (`A` key):** Switches to **40×25 16-color PETSCII emblems + custom mana icons** (~1 KB RLE, ~2s even on stock KERNAL IEC—zero bitmap transfer).
- **Dynamic MTG Color Border (`$D020`):** Automatically frames the screen in the card's color identity (White/Lt Grey, Blue, Purple for Black, Red, Green, Orange/Gold for Multicolor, Grey for Artifact, Brown for Land).
- **Progressive Paint + Instant Skip:** Loads text first (~1–2s) so you can read immediately, then streams RLE-compressed bitmap art with a progress bar—press any key at any time to skip art immediately.
- **6581 SID Micro-SFX:** Subtle toggleable navigation clicks and 2-voice chimes for Mythic Rares, Game Changers, and Reserved List staples.
- **Zero-Peripheral-Clutter Boot:** Runs with **only Meatloaf** connected to the IEC bus (server even hosts `/m.prg` over HTTP), or drop `mtg64.prg` on a **Kung Fu Flash** for `<1s` instant boot. Stock KERNAL works out of the box, and **JiffyDOS** automatically speeds up transfers 6–10× with zero code changes.

### High-Detail Companion Art Pipeline (`server/`)
- **Perceptual OKLab + Colodore NTSC Palette:** Converts Scryfall `art_crop` images with NTSC multicolor pixel-aspect-ratio correction (`~1.667:1`), dark-artwork shadow/contrast lift, unsharp masking, vectorized optimal per-4×8-cell 4-color solving, and subtle 4×4 Bayer ordered dithering.
- **6502-Friendly Byte-Run RLE:** Compresses Screen RAM, Color RAM, and Bitmap streams (sent Screen → Color → Bitmap so live reveals paint cleanly with zero color clash).
- **Live Browser VIC-II Preview (`/preview`):** Inspect bit-accurate Colodore renders of `SPLIT`, `FULL`, and `FAST` modes in any desktop browser.
- **Persistent Disk Cache & Offline Fallback:** Caches Scryfall JSON, rulings, raw art, and pre-converted C64 VIC-II binaries on disk.

---

## Controls on the Commodore 64

| Key | Action |
| --- | --- |
| `G` or `/` | Fuzzy card name lookup |
| `S` | Full Scryfall search syntax (`1`–`9` numbered picker) |
| `V` | Full-screen `160×200` Koala multicolor card art (`art_crop`) |
| `A` | Toggle `SPLIT` (16-color art + text) vs `FAST` (Color PETSCII fallback) |
| `F` | Flip double-faced card |
| `C` / `U` / `L` | Card oracle text / Official rulings / Format legalities & prices |
| `N` / `P` | Next / previous page (`Space` / `B` also work) |
| `R` | Random Magic card |
| `!` | Party Mode attract loop (`Space` to skip, any other key to freeze) |
| `=` or `M` | Settings & Config (Server IP/Hostname, Port, IEC Dev #, Mode, SID Mute, Party Timer) |
| `W` | Welcome screen |
| `Q` | Quit cleanly back to BASIC |

---

## Deployment

### Option 1: Proxmox Debian 12 LXC (Recommended, Turnkey)

Create a lightweight Debian 12 LXC on Proxmox (`1–2 vCPU`, `512 MB RAM`, `4 GB disk`), then run inside the LXC as `root`:

```bash
apt-get update && apt-get install -y git
git clone https://github.com/prow5000/c64-mtg-card-lookup.git /opt/c64-mtg-card-lookup
cd /opt/c64-mtg-card-lookup
bash deploy/setup-lxc.sh
```

*(Override baked-in C64 defaults anytime with `HOST_IP=my-host.lan PORT=8064 IEC_DEV=8 bash deploy/setup-lxc.sh`.)*

The setup script automatically:
1. Installs Python 3, `Pillow`, `NumPy`, and `cc65`.
2. Compiles `c64/build/mtg64.prg` with your server's LAN IP baked in as `DEFAULT_HOST`.
3. Enables and restarts `mtg64.service` on port `8064`.

To pull future updates on the LXC:

```bash
cd /opt/c64-mtg-card-lookup && git pull && bash deploy/setup-lxc.sh
```

### Option 2: Any Linux / Raspberry Pi / macOS Host

```bash
git clone https://github.com/prow5000/c64-mtg-card-lookup.git
cd c64-mtg-card-lookup

python3 -m venv .venv
.venv/bin/pip install -r server/requirements.txt

# Build the C64 binary (requires cc65: sudo apt install cc65 / brew install cc65)
make -B -C c64 HOST=<YOUR-LAN-IP> PORT=8064 IEC_DEV=8

# Start the companion server (open http://<YOUR-LAN-IP>:8064/preview in a browser!)
.venv/bin/python -m server.app --host 0.0.0.0 --port 8064
```

---

## Booting on the Commodore 64 (Meatloaf)

### Direct Load Over Wi-Fi (Zero SD Card Required)

```basic
LOAD"HTTP://<SERVER-IP>:8064/M.PRG",8,1
RUN
```

### Save a 1-Line Auto-Updating Launcher onto Meatloaf Flash

Save this **once** to your Meatloaf's internal flash so you never have to type the URL again (and always boot the latest compiled build):

```basic
NEW
10 LOAD"HTTP://<SERVER-IP>:8064/M.PRG",8,1
SAVE"MTG",8
```

Then anytime you power on the C64, just run:

```basic
LOAD"MTG",8
RUN
```

*(Or download `http://<SERVER-IP>:8064/mtg64.prg` to a **Kung Fu Flash** SD card for `<1s` instant boot!)*

---

## Printable MTG Card–Sized Cheat Sheet & Companion Web Helper

Included in [`docs/`](docs/) (and served live at `http://<SERVER-IP>:8064/cheatsheet` right from the companion server alongside the `/preview` VIC-II art tuner) is a double-sided **2.5" × 3.5" (63mm × 88mm)** quick-reference card sized to fit right inside a standard Magic card sleeve next to your Commodore 64:

- **[docs/cheatsheet.html](docs/cheatsheet.html)** — Interactive browser print helper at **100% scale** with a **C64 Blue / VIC-II Dark / Ink-Saver B&W** theme toggle and live **Server IP / IEC Device #** fields (auto-filled when opened from `/cheatsheet`).
- **[docs/cheatsheet.png](docs/cheatsheet.png)** — Ready-to-print **300 DPI** front + back image.

![C64 MTG Card-Sized Cheat Sheet](docs/cheatsheet.png)

---

## Architecture Notes (VIC-II Bank 3 & Meatloaf IEC)

- **VIC-II Bank 3 (`$C000–$FFFF`) Memory Map:**
  - `$0801–$9FFF` (38 KB): Native `cc65` client, RLE decoder, SID SFX, BSS, and C stack
  - `$C000–$C3FF` (1 KB): Multicolor Bitmap Screen RAM
  - `$C400–$C7FF` (1 KB): Custom Charset Text Screen RAM
  - `$C800–$CFFF` (2 KB): Custom 8×8 MTG Charset (zero VIC Character ROM ghosts in Bank 3!)
  - `$D800–$DBFF` (1 KB): Hardware Color RAM (non-overlapping top 12 / bottom 13 rows in Split Mode)
  - `$E000–$FF3F` (8,000 B): Multicolor Bitmap in RAM underneath KERNAL ROM — CPU writes pass straight through while KERNAL ROM stays mapped for Meatloaf IEC & JiffyDOS!
- **Zero-Jitter Raster Split (`c64/src/raster.s`):** Triggers at raster line `$92` (last scanline of row 11 for `YSCROLL=3`), preloads `A/X/Y`, flips `$D011`/`$D016`/`$D018` cleanly in the invisible right-border/hblank before row 12's badline at `$93`, and chains `$EA31` once per 60 Hz frame while masking CIA1 timer IRQ. Raster IRQs are cleanly paused during every IEC transfer for 100% stock & JiffyDOS reliability.
- **Meatloaf Compatibility (`c64/src/iec.c` + `server/app.py`):** Uses standard KERNAL IEC `SA=0` binary READ streams, HTTP `HEAD` support (with `HEAD`→`GET` parity on `/c64/random`), slash-delimited URLs (avoiding CBM `?` wildcards), and polls KERNAL `$00C6` keyboard buffer count directly so keypress-to-skip never interferes with `CHKIN`.

---

## Development & Tests

```bash
# Regenerate custom 8x8 MTG charset (2048 bytes)
python3 c64/tools/gen_charset.py

# Run Python backend, OKLab art quantizer, RLE codec, and HTTP integration tests
python3 -m unittest discover -s tests -v

# Build C64 binary
make -B -C c64 HOST=192.168.1.100 PORT=8064 IEC_DEV=8
```

---

## Attribution & License

- Card data, artwork, rulings, prices, and EDHREC rankings are provided by the [Scryfall API](https://scryfall.com/docs/api).
- Unofficial Fan Content permitted under the Wizards of the Coast Fan Content Policy. Not approved or endorsed by Wizards of the Coast.
- Licensed under the [MIT License](LICENSE).
