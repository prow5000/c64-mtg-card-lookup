# c64-mtg-card-lookup (`mtg64`)

A native **Commodore 64 Magic: The Gathering card lookup client** with high-detail **16-color VIC-II multicolor card artwork**, custom **8×8 MTG mana icons**, **6581 SID micro-SFX**, and a fast **Color PETSCII fallback mode**—powered by a lightweight **Proxmox LXC companion server** talking over **Meatloaf IEC Wi-Fi**.

Sibling port of [`prow5000/retro-mtg-card-lookup`](https://github.com/prow5000/retro-mtg-card-lookup) (Kaypro II 80×24 monochrome ADM-3A + Raspberry Pi Zero).

---

## Features

### Native C64 VIC-II Display (`$4000–$7FFF` Bank 1)
- **Split-Screen Card View (`SPLIT`, Default):** An NTSC-safe 6502 raster split IRQ displays a **16-color Multicolor Bitmap `art_crop`** in the top 12 rows (`160×96`) above **13 rows of crisp 40-column custom-charset text** (card name, real 8×8 colored mana icons `{W}{U}{B}{R}{G}{C}{T}` and `{0}`–`{9}` pips, type, rarity, P/T or Loyalty, paginated oracle/flavor text, EDHREC prestige badges, and price).
- **Full-Screen Art View (`V` key):** Expands any card's `art_crop` to a full-screen **`160×200` Koala Multicolor** image streaming live scanline-by-scanline onto your CRT!
- **Built-In Fast Fallback (`A` key):** Switches to **40×25 16-color PETSCII emblems + custom mana icons** (~1 KB RLE, ~2s even on stock KERNAL IEC—zero bitmap transfer).
- **Dynamic MTG Color Border (`$D020`):** Automatically frames the screen in the card's MTG color identity.
- **Progressive Paint + Keypress Skip:** Loads text first (~1s) so you can read immediately, then streams RLE-compressed bitmap art with a live progress bar—press any key to skip art immediately.
- **Optional 6581 SID Micro-SFX:** Subtle toggleable navigation clicks and celebratory 2-voice chimes for Mythics, Game Changers, and Reserved List staples.

### High-Detail Companion Art Pipeline (Proxmox LXC)
- **Perceptual OKLab + Colodore NTSC Palette:** Converts Scryfall `art_crop` artwork with NTSC pixel-aspect-ratio correction, dark-art contrast/shadow lift, unsharp masking, optimal per-4×8-cell 4-color solving, and subtle 4×4 Bayer dithering.
- **Byte-Run RLE Compression:** Compresses screen RAM, color RAM, and bitmap data for fast IEC streaming.
- **Live Browser Preview (`/preview`):** Inspect exact bit-accurate C64 Split, Full-Screen Koala, and Fast Fallback renders in any browser.
- **Offline Disk Cache & Fallback:** Caches Scryfall JSON, rulings, raw art, and pre-converted C64 VIC-II binaries on disk.
- **Direct Meatloaf Network Boot:** Hosts `/mtg64.prg` over HTTP so you only need **one peripheral (Meatloaf)** on your C64—or drop `mtg64.prg` onto a **Kung Fu Flash** for `<1s` cold boot.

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
| `=` or `M` | Settings & Config (Server IP, Port, IEC Dev #, Mode, SID Mute, Party Timer) |
| `W` | Welcome screen |
| `Q` | Quit cleanly back to BASIC |

---

## Quick Setup (Proxmox Debian 12 LXC)

Create a lightweight Debian 12 LXC on Proxmox (`1–2 vCPU`, `512 MB RAM`, `4 GB disk`), clone this repo, and run:

```bash
bash deploy/setup-lxc.sh
```

The installer automatically:
1. Installs Python 3, `Pillow`, `NumPy`, and `cc65`.
2. Compiles `c64/build/mtg64.prg` with your LXC's LAN IP baked in as `DEFAULT_HOST`.
3. Enables and starts the `mtg64.service` systemd unit on port `8064`.
4. Prints your browser preview URL (`http://<lxc-ip>:8064/preview`) and exact C64 Meatloaf boot command:

```basic
LOAD"HTTP://<LXC-IP>:8064/MTG64.PRG",8,1
RUN
```

*(Stock KERNAL ROM works out of the box; upgrading your C64 to **JiffyDOS** automatically speeds up Meatloaf transfers 6–10× with zero code changes.)*

---

## Local Development & Testing

```bash
# 1. Regenerate the custom 8x8 MTG charset (2048 bytes)
python3 c64/tools/gen_charset.py

# 2. Run the Python backend, RLE codec, and VIC-II art unit tests
python3 -m unittest discover -s tests -v

# 3. Start the server locally and open http://localhost:8064/preview
python3 -m server.app --host 127.0.0.1 --port 8064

# 4. Build the native C64 binary (requires cc65: sudo apt install cc65)
make -C c64 HOST=192.168.1.100 PORT=8064 IEC_DEV=8
```

---

## Attribution & License

- Card data, artwork, rulings, prices, and EDHREC rankings are provided by the [Scryfall API](https://scryfall.com/docs/api).
- Unofficial Fan Content permitted under the Wizards of the Coast Fan Content Policy. Not approved or endorsed by Wizards of the Coast.
- Licensed under the [MIT License](LICENSE).
