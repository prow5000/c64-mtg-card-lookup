"""Binary wire protocol & 40-column C64 screen composer for mtg64.

Builds ready-to-DMA C64 VIC-II payloads so the 6510 never parses JSON or wraps
UTF-8 text:
  - Text / Card / Search / Rulings / Legalities packets (MAGIC = b'MTG6')
  - Multicolor Bitmap Art packets (MAGIC = b'MTGA', Screen -> Color -> Bitmap RLE)
  - Software screen renderer for browser /preview inspection using the exact
    custom 8x8 charset (c64/assets/charset.bin) and Colodore palette.
"""

from __future__ import annotations

import io
import re
import struct
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

from .c64_art import COLODORE_RGB, VicArtResult, decode_vic_multicolor, rle_encode
from .scryfall import (
    LEGALITY_FORMATS,
    RARITY_TAG,
    WUBRG_ORDER,
    build_badge_text,
    card_color_bucket,
    combo_name_for,
    extract_faces,
    format_price_compact,
    format_stats,
    get_art_crop_url,
    is_commander_eligible,
    to_ascii,
)

# Protocol constants
MAGIC_TEXT = b"MTG6"
MAGIC_ART = b"MTGA"
PROTO_VERSION = 1

PKT_CARD_SPLIT = 1  # Bottom 13 rows (rows 12..24) paired with top 12-row art
PKT_CARD_FAST = 2   # Full 25 rows (40x25 Color PETSCII emblem + card text)
PKT_TEXT_FULL = 3   # Full 25 rows (Search picker, Rulings, Legalities, Help)
PKT_ERROR = 4       # Full 25 rows error display

ART_MODE_SPLIT = 1  # 40x12 top half (framed 28x12 aspect-true art crop)
ART_MODE_FULL = 2   # 40x25 full-screen 160x200 Koala art crop

FLAG_HAS_ART = 0x01
FLAG_IS_DFC = 0x02
FLAG_IS_SPECIAL = 0x04
FLAG_IS_SEARCH = 0x08
FLAG_OFFLINE = 0x10

# C64 VIC-II 16-Color indices
C_BLACK = 0
C_WHITE = 1
C_RED = 2
C_CYAN = 3
C_PURPLE = 4
C_GREEN = 5
C_BLUE = 6
C_YELLOW = 7
C_ORANGE = 8
C_BROWN = 9
C_LTRED = 10
C_DKGREY = 11
C_MDGREY = 12
C_LTGREEN = 13
C_LTBLUE = 14
C_LTGREY = 15

# Custom charset glyph codes (matching c64/tools/gen_charset.py)
GLYPH_W = 0x01
GLYPH_U = 0x02
GLYPH_B = 0x03
GLYPH_R = 0x04
GLYPH_G = 0x05
GLYPH_C = 0x06
GLYPH_T = 0x07
GLYPH_STAR = 0x08
GLYPH_HLINE = 0x09
GLYPH_DHLINE = 0x0A
GLYPH_VLINE = 0x0B
GLYPH_TL = 0x0C
GLYPH_TR = 0x0D
GLYPH_BL = 0x0E
GLYPH_BR = 0x0F
GLYPH_PIP_0 = 0x10  # 0x10..0x19 = {0}..{9}
GLYPH_PIP_X = 0x1A
GLYPH_BLOCK = 0x1B
GLYPH_SHADE = 0x1C
GLYPH_HALF_TOP = 0x1D
GLYPH_HALF_BOT = 0x1E
GLYPH_BULLET = 0x1F

# Card color identity -> (border_color, title_color, accent_color)
COLOR_THEMES: Dict[str, Tuple[int, int, int]] = {
    "W": (C_LTGREY, C_WHITE, C_YELLOW),
    "U": (C_BLUE, C_CYAN, C_LTBLUE),
    "B": (C_PURPLE, C_LTGREY, C_PURPLE),
    "R": (C_RED, C_LTRED, C_ORANGE),
    "G": (C_GREEN, C_LTGREEN, C_GREEN),
    "M": (C_ORANGE, C_YELLOW, C_ORANGE),
    "A": (C_MDGREY, C_LTGREY, C_CYAN),
    "L": (C_BROWN, C_ORANGE, C_LTGREEN),
    "C": (C_DKGREY, C_LTGREY, C_WHITE),
}

RARITY_COLORS: Dict[str, int] = {
    "common": C_WHITE,
    "uncommon": C_CYAN,
    "rare": C_YELLOW,
    "mythic": C_ORANGE,
    "special": C_PURPLE,
    "bonus": C_LTGREEN,
}

MANA_TOKEN_RE = re.compile(r"\{([^}]+)\}")


def _encode_mana_symbol(sym: str) -> List[Tuple[int, int]]:
    """Map an MTG mana token inside `{...}` to custom charset (glyph, color) cells."""
    s = sym.upper().strip()
    if s == "W":
        return [(GLYPH_W, C_YELLOW)]
    if s == "U":
        return [(GLYPH_U, C_CYAN)]
    if s == "B":
        return [(GLYPH_B, C_PURPLE)]
    if s == "R":
        return [(GLYPH_R, C_LTRED)]
    if s == "G":
        return [(GLYPH_G, C_LTGREEN)]
    if s == "C":
        return [(GLYPH_C, C_LTGREY)]
    if s == "T":
        return [(GLYPH_T, C_YELLOW)]
    if s == "Q":
        return [(GLYPH_T, C_CYAN)]
    if s == "X":
        return [(GLYPH_PIP_X, C_LTGREY)]
    if len(s) == 1 and s.isdigit():
        return [(GLYPH_PIP_0 + int(s), C_LTGREY)]
    if s.isdigit():
        return [(GLYPH_PIP_0 + int(ch), C_LTGREY) for ch in s]
    if "/" in s:
        # Hybrid or Phyrexian (e.g. W/U or B/P)
        parts = s.split("/")
        if "P" in parts:
            col_sym = parts[0] if parts[0] != "P" else parts[-1]
            base = _encode_mana_symbol(col_sym)
            color = base[0][1] if base else C_LTGREY
            return [(GLYPH_STAR, color)]
        out: List[Tuple[int, int]] = []
        for p in parts[:2]:
            out.extend(_encode_mana_symbol(p))
        return out
    return [(ord(ch), C_LTGREY) for ch in to_ascii(f"{{{s}}}") if 32 <= ord(ch) <= 126]


def text_to_cells(text: str, default_color: int = C_LTGREY,
                  expand_mana: bool = True, reverse: bool = False) -> List[Tuple[int, int]]:
    """Convert ASCII text (with optional `{W}{1}{T}` tokens) into (screen_code, color) cells."""
    clean = to_ascii(text)
    cells: List[Tuple[int, int]] = []
    xor_mask = 0x80 if reverse else 0x00

    if not expand_mana or "{" not in clean:
        for ch in clean:
            code = ord(ch)
            if 32 <= code <= 126:
                cells.append((code | xor_mask, default_color))
        return cells

    pos = 0
    for m in MANA_TOKEN_RE.finditer(clean):
        if m.start() > pos:
            for ch in clean[pos : m.start()]:
                code = ord(ch)
                if 32 <= code <= 126:
                    cells.append((code | xor_mask, default_color))
        cells.extend(_encode_mana_symbol(m.group(1)))
        pos = m.end()
    if pos < len(clean):
        for ch in clean[pos:]:
            code = ord(ch)
            if 32 <= code <= 126:
                cells.append((code | xor_mask, default_color))
    return cells


class ScreenCanvas:
    """40xN C64 character & color buffer builder."""

    def __init__(self, rows: int = 25, cols: int = 40, default_color: int = C_LTGREY):
        self.rows = rows
        self.cols = cols
        self.screen = bytearray([0x20] * (rows * cols))
        self.color = bytearray([default_color & 0x0F] * (rows * cols))

    def put_cell(self, row: int, col: int, code: int, color: int) -> None:
        if 0 <= row < self.rows and 0 <= col < self.cols:
            idx = row * self.cols + col
            self.screen[idx] = code & 0xFF
            self.color[idx] = color & 0x0F

    def put_cells(self, row: int, col: int, cells: List[Tuple[int, int]],
                  max_cols: Optional[int] = None) -> int:
        limit = self.cols if max_cols is None else min(self.cols, col + max_cols)
        c = col
        for code, clr in cells:
            if c >= limit:
                break
            self.put_cell(row, c, code, clr)
            c += 1
        return c

    def put_text(self, row: int, col: int, text: str, color: int = C_LTGREY,
                 expand_mana: bool = False, reverse: bool = False,
                 max_cols: Optional[int] = None) -> int:
        cells = text_to_cells(text, color, expand_mana=expand_mana, reverse=reverse)
        return self.put_cells(row, col, cells, max_cols=max_cols)

    def put_right(self, row: int, text: str, color: int = C_LTGREY,
                  expand_mana: bool = False, reverse: bool = False) -> int:
        cells = text_to_cells(text, color, expand_mana=expand_mana, reverse=reverse)
        start = max(0, self.cols - len(cells))
        self.put_cells(row, start, cells)
        return start

    def put_centered(self, row: int, text: str, color: int = C_LTGREY,
                     expand_mana: bool = False, reverse: bool = False) -> None:
        cells = text_to_cells(text, color, expand_mana=expand_mana, reverse=reverse)
        start = max(0, (self.cols - len(cells)) // 2)
        self.put_cells(row, start, cells)

    def hline(self, row: int, color: int = C_DKGREY, double: bool = False) -> None:
        ch = GLYPH_DHLINE if double else GLYPH_HLINE
        for c in range(self.cols):
            self.put_cell(row, c, ch, color)

    def put_command_bar(self, row: int, items: List[Tuple[str, str]]) -> None:
        """Render a crisp reverse-keycap command bar on the bottom row."""
        col = 0
        for key, label in items:
            if col > 0:
                col += 1
            if col + len(key) + len(label) > self.cols:
                break
            col = self.put_text(row, col, key, C_YELLOW, reverse=True)
            col = self.put_text(row, col, label, C_LTGREY, reverse=False)


def _wrap_oracle_lines(face: Dict[str, Any], width: int = 40) -> List[Tuple[str, int]]:
    """Wrap oracle text + flavor text into (line, color) tuples for 40-col display."""
    lines: List[Tuple[str, int]] = []
    oracle = to_ascii(str(face.get("oracle_text") or "")).strip()
    if oracle:
        for para in oracle.split("\n"):
            p = para.strip()
            if not p:
                lines.append(("", C_WHITE))
                continue
            # Keep short lines clean; expand mana icons count closely to ~1-2 chars
            wrapped = textwrap.wrap(p, width=width, break_long_words=True, break_on_hyphens=False)
            for ln in wrapped or [""]:
                lines.append((ln, C_WHITE))

    flavor = to_ascii(str(face.get("flavor_text") or "")).strip()
    if flavor:
        if lines:
            lines.append(("", C_MDGREY))
        for para in flavor.split("\n"):
            wrapped = textwrap.wrap(f'"{para.strip()}"', width=width)
            for ln in wrapped:
                lines.append((ln, C_MDGREY))

    if not lines:
        lines.append(("(No rules text)", C_MDGREY))
    return lines


def _paginate(items: List[Any], page: int, per_page: int) -> Tuple[List[Any], int, int]:
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    cur = max(1, min(page, total_pages))
    start = (cur - 1) * per_page
    return items[start : start + per_page], cur, total_pages


def _pack_text_packet(
    pkt_type: int,
    canvas: ScreenCanvas,
    border_color: int,
    bg_color: int,
    flags: int,
    page: int,
    total_pages: int,
    face_idx: int,
    start_row: int,
    card_id: str = "",
    num_picks: int = 0,
    use_rle: bool = True,
) -> bytes:
    cid_bytes = to_ascii(card_id).encode("ascii")[:36].ljust(36, b"\x00")
    header = struct.pack(
        "<4sBBBBBBBBBBBB36s12s",
        MAGIC_TEXT,
        PROTO_VERSION,
        pkt_type & 0xFF,
        border_color & 0x0F,
        bg_color & 0x0F,
        flags & 0xFF,
        page & 0xFF,
        total_pages & 0xFF,
        face_idx & 0xFF,
        start_row & 0xFF,
        canvas.rows & 0xFF,
        num_picks & 0xFF,
        1 if use_rle else 0,
        cid_bytes,
        b"\x00" * 12,
    )
    assert len(header) == 64
    scr = bytes(canvas.screen)
    clr = bytes(canvas.color)
    if use_rle:
        return header + rle_encode(scr) + rle_encode(clr)
    return header + scr + clr


# ---------------------------------------------------------------------------
# Color PETSCII Emblems for FAST Fallback Mode (40x25, rows 0..10)
# ---------------------------------------------------------------------------

FAST_EMBLEMS: Dict[str, Tuple[str, int, List[str]]] = {
    "W": (
        "WHITE",
        C_YELLOW,
        [
            "       |       ",
            "  \\    |    /  ",
            "   \\  ###  /   ",
            "--  ##   ##  --",
            "--- ##   ## ---",
            "--  ##   ##  --",
            "   /  ###  \\   ",
            "  /    |    \\  ",
        ],
    ),
    "U": (
        "BLUE",
        C_CYAN,
        [
            "       ^       ",
            "      / \\      ",
            "     /   \\     ",
            "    /  .  \\    ",
            "   /  / \\  \\   ",
            "  |  |   #  |  ",
            "   \\  ###  /   ",
            "    '-----'    ",
        ],
    ),
    "B": (
        "BLACK",
        C_PURPLE,
        [
            "   .-------.   ",
            " .'         '. ",
            "/  ###   ###  \\",
            "|  ###   ###  |",
            "|      ^      |",
            " \\    / \\    / ",
            "  '-._   _.-'  ",
            "    '-'-'-'    ",
        ],
    ),
    "R": (
        "RED",
        C_LTRED,
        [
            "       .       ",
            "      / \\      ",
            "     /   \\  .  ",
            "   ./  /\\ \\/ \\ ",
            "  /   /  \\    \\",
            " |   | /\\ |   |",
            "  \\   '=='   / ",
            "   '-.____.-'  ",
        ],
    ),
    "G": (
        "GREEN",
        C_LTGREEN,
        [
            "   .-------.   ",
            " .' ### ### '. ",
            "/ ########### \\",
            "| ########### |",
            " \\ '#######' / ",
            "  '-. | | .-'  ",
            "      | |      ",
            "   _/_____\\_   ",
        ],
    ),
    "A": (
        "ARTIFACT",
        C_LTGREY,
        [
            "    .--#--.    ",
            "  ##  ___  ##  ",
            " /  .'   '.  \\ ",
            "## |  (#)  | ##",
            "## |  (#)  | ##",
            " \\  '.___.'  / ",
            "  ##       ##  ",
            "    '--#--'    ",
        ],
    ),
    "L": (
        "LAND",
        C_ORANGE,
        [
            "           /\\     ",
            "   /\\     /  \\    ",
            "  /  \\   / /\\ \\   ",
            " / /\\ \\ / /  \\ \\  ",
            "/ /  \\ / /    \\ \\ ",
            "/_____\\/_______\\ \\",
            "~~~~~~~~~~~~~~~~~~",
            "------------------",
        ],
    ),
    "C": (
        "COLORLESS",
        C_WHITE,
        [
            "       ^       ",
            "      / \\      ",
            "     / / \\     ",
            "   < (  *  ) > ",
            "     \\ \\ /     ",
            "      \\ v      ",
            "       v       ",
            "               ",
        ],
    ),
}


def _draw_fast_emblem(canvas: ScreenCanvas, card: Dict[str, Any], face: Dict[str, Any],
                      bucket: str, accent: int) -> None:
    """Draw a vibrant 16-color PETSCII emblem box in rows 0..10 for FAST mode."""
    # Top frame
    canvas.put_cell(0, 0, GLYPH_TL, accent)
    for c in range(1, 39):
        canvas.put_cell(0, c, GLYPH_DHLINE, accent)
    canvas.put_cell(0, 39, GLYPH_TR, accent)

    for r in range(1, 10):
        canvas.put_cell(r, 0, GLYPH_VLINE, accent)
        canvas.put_cell(r, 39, GLYPH_VLINE, accent)

    canvas.put_cell(10, 0, GLYPH_BL, accent)
    for c in range(1, 39):
        canvas.put_cell(10, c, GLYPH_DHLINE, accent)
    canvas.put_cell(10, 39, GLYPH_BR, accent)

    colors = face.get("colors")
    if colors is None:
        colors = card.get("colors") or []
    ordered = [c for c in WUBRG_ORDER if c in set(colors)]

    if bucket == "M" and len(ordered) >= 2:
        # Multicolor WUBRG Pentagram with true colored mana icons!
        cname = combo_name_for(ordered)
        pips = "".join(f"{{{c}}}" for c in ordered)
        active = set(ordered)

        def _node(col_ch: str) -> str:
            return f"{{{col_ch}}}" if col_ch in active else "."

        pent = [
            f"        {_node('W')}        ",
            "      .-' '-.    ",
            f"   {_node('G')}---+---{_node('U')}   ",
            "    \\  /|\\  /    ",
            "     \\ =*= /     ",
            "      \\ | /      ",
            f"     {_node('R')}---{_node('B')}     ",
            "      '---'      ",
        ]
        for i, ln in enumerate(pent):
            canvas.put_centered(1 + i, ln, C_MDGREY, expand_mana=True)
        canvas.put_centered(9, f"[ {cname} {pips} ]", C_YELLOW, expand_mana=True)
        return

    name, clr, art = FAST_EMBLEMS.get(bucket, FAST_EMBLEMS["C"])
    for i, ln in enumerate(art[:8]):
        row_cells: List[Tuple[int, int]] = []
        for ch in ln:
            if ch == "#":
                row_cells.append((GLYPH_BLOCK, clr))
            else:
                row_cells.append((ord(ch), accent if ch in "~-=" else clr))
        start = max(1, (40 - len(row_cells)) // 2)
        canvas.put_cells(1 + i, start, row_cells, max_cols=38)

    cid_list = [c for c in WUBRG_ORDER if c in set(card.get("color_identity") or [])]
    cid_pips = "".join(f"{{{c}}}" for c in cid_list)
    tag = f"[ {name} {cid_pips} ]" if cid_pips else f"[ {name} ]"
    canvas.put_centered(9, tag, clr, expand_mana=True)


def _render_card_bottom_rows(
    canvas: ScreenCanvas,
    row_offset: int,
    card: Dict[str, Any],
    face_idx: int,
    page: int,
    mode: str,
) -> Tuple[int, int, int, int, bool]:
    """Populate the 13 card info rows starting at `row_offset`.

    Returns (cur_page, total_pages, border_color, flags, is_special).
    """
    faces = extract_faces(card)
    face_idx = face_idx % len(faces)
    face = faces[face_idx]

    bucket = card_color_bucket(card, face)
    border_color, title_color, accent_color = COLOR_THEMES.get(bucket, COLOR_THEMES["C"])

    # Row +0: Card Name (left) + Mana Cost icons (right)
    mana_str = to_ascii(str(face.get("mana_cost") or ""))
    mana_cells = text_to_cells(mana_str, C_LTGREY, expand_mana=True) if mana_str else []
    name_max = max(12, 40 - len(mana_cells) - (1 if mana_cells else 0))
    name_str = to_ascii(str(face.get("name") or card.get("name") or "Unknown"))[:name_max]
    canvas.put_text(row_offset + 0, 0, name_str, title_color)
    if mana_cells:
        canvas.put_cells(row_offset + 0, 40 - len(mana_cells), mana_cells)

    # Row +1: Type Line (left) + Rarity + P/T or Loyalty (right)
    rar_raw = str(card.get("rarity", "common")).lower()
    rar_tag = f"[{RARITY_TAG.get(rar_raw, '?')}]"
    rar_clr = RARITY_COLORS.get(rar_raw, C_WHITE)
    stats_str = format_stats(face)

    right_parts_len = len(rar_tag) + (len(stats_str) + 1 if stats_str else 0)
    tline_max = max(10, 40 - right_parts_len - 1)
    tline = to_ascii(str(face.get("type_line") or card.get("type_line") or ""))[:tline_max]
    canvas.put_text(row_offset + 1, 0, tline, accent_color)

    rx = 40 - right_parts_len
    rx = canvas.put_text(row_offset + 1, rx, rar_tag, rar_clr)
    if stats_str:
        canvas.put_text(row_offset + 1, rx + 1, stats_str, C_WHITE)

    # Row +2: Crisp divider
    canvas.hline(row_offset + 2, C_DKGREY, double=False)

    # Rows +3..+9 (7 lines): Paginated Oracle + Flavor text
    oracle_lines = _wrap_oracle_lines(face, width=40)
    page_lines, cur_page, total_pages = _paginate(oracle_lines, page, 7)
    for i, (ln, clr) in enumerate(page_lines):
        if ln:
            canvas.put_text(row_offset + 3 + i, 0, ln, clr, expand_mana=True)

    # Row +10: Prestige Badge (left) + Price (right)
    badge_str, is_special = build_badge_text(card)
    price_str = format_price_compact(card)
    badge_clr = C_YELLOW if is_special else C_CYAN
    canvas.put_text(row_offset + 10, 0, badge_str[: 39 - len(price_str)], badge_clr)
    canvas.put_right(row_offset + 10, price_str, C_LTGREEN)

    # Row +11: Set # + Color ID + Commander tag / Page / Flip hint
    set_code = to_ascii(str(card.get("set", "???"))).upper()
    cnum = to_ascii(str(card.get("collector_number", "")))
    left_meta = f"{set_code}#{cnum}" if cnum else set_code
    if is_commander_eligible(card, face):
        left_meta += " CMDR"
    elif len(faces) > 1:
        left_meta += f" F:{face_idx + 1}/{len(faces)}"

    # Compact EDH legality indicator
    edh_leg = str((card.get("legalities") or {}).get("commander", "")).lower()
    edh_str = "EDH:OK" if edh_leg == "legal" else ("EDH:BAN" if edh_leg == "banned" else "EDH:--")
    edh_clr = C_LTGREEN if edh_leg == "legal" else (C_LTRED if edh_leg == "banned" else C_MDGREY)

    pg_str = f"P{cur_page}/{total_pages}"
    c_pos = canvas.put_text(row_offset + 11, 0, left_meta[:20], C_MDGREY)
    canvas.put_text(row_offset + 11, min(22, c_pos + 2), edh_str, edh_clr)
    canvas.put_right(row_offset + 11, pg_str, C_LTGREY)

    # Row +12: Bottom Command Bar
    mode_lbl = "Fst" if mode == "split" else "Art"
    cmd_items: List[Tuple[str, str]] = [
        ("G", "o"),
        ("S", "rch"),
        ("V", "Pic"),
        ("A", mode_lbl),
        ("R", "nd"),
        ("!", "Prt"),
        ("=", ""),
    ]
    if len(faces) > 1:
        cmd_items.insert(4, ("F", "lp"))
    canvas.put_command_bar(row_offset + 12, cmd_items)

    flags = 0
    if get_art_crop_url(card, face_idx):
        flags |= FLAG_HAS_ART
    if len(faces) > 1:
        flags |= FLAG_IS_DFC
    if is_special or rar_raw == "mythic":
        flags |= FLAG_IS_SPECIAL

    return cur_page, total_pages, border_color, flags, is_special


def build_card_packet(
    card: Dict[str, Any],
    face_idx: int = 0,
    page: int = 1,
    mode: str = "split",
    offline: bool = False,
) -> Tuple[bytes, ScreenCanvas, int, int]:
    """Build either a SPLIT (bottom 13 rows) or FAST (full 40x25 PETSCII) packet."""
    faces = extract_faces(card)
    face_idx = face_idx % len(faces)
    face = faces[face_idx]
    bucket = card_color_bucket(card, face)
    _, _, accent = COLOR_THEMES.get(bucket, COLOR_THEMES["C"])

    if mode == "fast":
        canvas = ScreenCanvas(rows=25, cols=40)
        _draw_fast_emblem(canvas, card, face, bucket, accent)
        canvas.hline(11, C_DKGREY, double=False)
        cur_p, tot_p, border, flags, _ = _render_card_bottom_rows(
            canvas, 12, card, face_idx, page, mode="fast"
        )
        if offline:
            flags |= FLAG_OFFLINE
        pkt = _pack_text_packet(
            PKT_CARD_FAST,
            canvas,
            border_color=border,
            bg_color=C_BLACK,
            flags=flags,
            page=cur_p,
            total_pages=tot_p,
            face_idx=face_idx,
            start_row=0,
            card_id=str(card.get("id", "")),
        )
        return pkt, canvas, border, C_BLACK

    # Default: SPLIT mode (13 rows starting at row 12)
    canvas = ScreenCanvas(rows=13, cols=40)
    cur_p, tot_p, border, flags, _ = _render_card_bottom_rows(
        canvas, 0, card, face_idx, page, mode="split"
    )
    if offline:
        flags |= FLAG_OFFLINE
    pkt = _pack_text_packet(
        PKT_CARD_SPLIT,
        canvas,
        border_color=border,
        bg_color=C_BLACK,
        flags=flags,
        page=cur_p,
        total_pages=tot_p,
        face_idx=face_idx,
        start_row=12,
        card_id=str(card.get("id", "")),
    )
    return pkt, canvas, border, C_BLACK


def build_art_packet(art: VicArtResult, border_color: int, mode: str = "split") -> bytes:
    """Pack VIC-II multicolor art as Screen -> Color -> Bitmap RLE streams.

    Sending Screen RAM and Color RAM *before* Bitmap RAM allows the C64 to paint
    the bitmap directly into $4000 scanline-by-scanline in true 16-color glory!
    """
    art_mode = ART_MODE_FULL if mode == "full" else ART_MODE_SPLIT
    header = struct.pack(
        "<4sBBBBBBB5s",
        MAGIC_ART,
        PROTO_VERSION,
        art_mode,
        border_color & 0x0F,
        art.bg_color & 0x0F,
        art.cols & 0xFF,
        art.rows & 0xFF,
        1,  # RLE enabled
        b"\x00" * 5,
    )
    assert len(header) == 16
    return (
        header
        + rle_encode(art.screen_ram)
        + rle_encode(art.color_ram)
        + rle_encode(art.bitmap)
    )


def build_search_packet(query: str, cards: List[Dict[str, Any]], page: int = 1,
                        total_cards: Optional[int] = None) -> Tuple[bytes, ScreenCanvas]:
    """Build a 40x25 numbered search result picker (1-9 per page)."""
    canvas = ScreenCanvas(rows=25, cols=40)
    tot = total_cards if total_cards is not None else len(cards)
    hdr = f"SEARCH: {to_ascii(query)}"[:30]
    canvas.put_text(0, 0, hdr, C_YELLOW)
    canvas.put_right(0, f"{tot} HIT" + ("S" if tot != 1 else ""), C_CYAN)
    canvas.hline(1, C_BLUE, double=True)

    page_cards, cur_p, tot_p = _paginate(cards, page, 9)
    for idx, c in enumerate(page_cards):
        r = 2 + idx * 2
        faces = extract_faces(c)
        f0 = faces[0]
        mana = to_ascii(str(f0.get("mana_cost") or ""))
        mana_cells = text_to_cells(mana, C_LTGREY, expand_mana=True) if mana else []
        num_tag = f"{idx + 1}"
        canvas.put_text(r, 0, num_tag, C_YELLOW, reverse=True)
        nm_max = max(12, 37 - len(mana_cells))
        nm = to_ascii(str(c.get("name", "")))[:nm_max]
        canvas.put_text(r, 2, nm, C_WHITE)
        if mana_cells:
            canvas.put_cells(r, 40 - len(mana_cells), mana_cells)

        tline = to_ascii(str(f0.get("type_line") or c.get("type_line") or ""))[:26]
        price = format_price_compact(c)
        set_code = to_ascii(str(c.get("set", ""))).upper()
        canvas.put_text(r + 1, 2, f"{tline}", C_MDGREY)
        canvas.put_right(r + 1, f"{set_code} {price}", C_LTGREEN)

    canvas.hline(22, C_DKGREY)
    canvas.put_text(23, 0, f"Press 1-{len(page_cards)} to open card", C_CYAN)
    canvas.put_right(23, f"Page {cur_p}/{tot_p}", C_LTGREY)
    canvas.put_command_bar(24, [("1-9", "Pick"), ("N", "xt"), ("P", "rv"), ("G", "o"), ("S", "rch")])

    pkt = _pack_text_packet(
        PKT_TEXT_FULL,
        canvas,
        border_color=C_BLUE,
        bg_color=C_BLACK,
        flags=FLAG_IS_SEARCH,
        page=cur_p,
        total_pages=tot_p,
        face_idx=0,
        start_row=0,
        num_picks=len(page_cards),
    )
    return pkt, canvas


def build_rulings_packet(card: Dict[str, Any], rulings: List[Dict[str, Any]],
                         page: int = 1) -> Tuple[bytes, ScreenCanvas]:
    """Build a 40x25 paginated official rulings screen."""
    canvas = ScreenCanvas(rows=25, cols=40)
    nm = to_ascii(str(card.get("name", "")))[:31]
    canvas.put_text(0, 0, f"RULINGS: {nm}", C_YELLOW)
    canvas.hline(1, C_CYAN, double=True)

    rows_data: List[Tuple[str, int]] = []
    if not rulings:
        rows_data.append(("No official rulings for this card.", C_MDGREY))
    else:
        for r in rulings:
            date = to_ascii(str(r.get("published_at", "")))
            comment = to_ascii(str(r.get("comment", "")))
            if date:
                rows_data.append((f"[{date}]", C_CYAN))
            for ln in textwrap.wrap(comment, width=40):
                rows_data.append((ln, C_WHITE))
            rows_data.append(("", C_WHITE))

    page_lines, cur_p, tot_p = _paginate(rows_data, page, 19)
    for i, (ln, clr) in enumerate(page_lines):
        if ln:
            canvas.put_text(2 + i, 0, ln, clr, expand_mana=True)

    canvas.hline(22, C_DKGREY)
    canvas.put_text(23, 0, f"{len(rulings)} ruling(s)", C_MDGREY)
    canvas.put_right(23, f"Page {cur_p}/{tot_p}", C_LTGREY)
    canvas.put_command_bar(24, [("C", "ard"), ("N", "xt"), ("P", "rv"), ("L", "eg"), ("G", "o")])

    pkt = _pack_text_packet(
        PKT_TEXT_FULL,
        canvas,
        border_color=C_CYAN,
        bg_color=C_BLACK,
        flags=0,
        page=cur_p,
        total_pages=tot_p,
        face_idx=0,
        start_row=0,
        card_id=str(card.get("id", "")),
    )
    return pkt, canvas


def build_legalities_packet(card: Dict[str, Any]) -> Tuple[bytes, ScreenCanvas]:
    """Build a 40x25 format legalities, prices, and metadata screen."""
    canvas = ScreenCanvas(rows=25, cols=40)
    nm = to_ascii(str(card.get("name", "")))[:38]
    canvas.put_text(0, 0, nm, C_YELLOW)
    canvas.hline(1, C_GREEN, double=True)

    canvas.put_text(2, 0, "FORMAT LEGALITIES", C_CYAN)
    legalities = card.get("legalities") or {}
    st_map = {
        "legal": ("LEGAL", C_LTGREEN),
        "banned": ("BANNED", C_LTRED),
        "restricted": ("RESTR", C_YELLOW),
        "not_legal": ("--", C_MDGREY),
    }
    for i, (key, lbl) in enumerate(LEGALITY_FORMATS):
        col_x = 0 if i < 5 else 20
        row_y = 4 + (i % 5)
        st_txt, st_clr = st_map.get(str(legalities.get(key, "not_legal")), ("--", C_MDGREY))
        canvas.put_text(row_y, col_x, f"{lbl:<5}: ", C_LTGREY)
        canvas.put_text(row_y, col_x + 7, st_txt, st_clr)

    canvas.hline(10, C_DKGREY)
    canvas.put_text(11, 0, "PRICES & INFO", C_CYAN)
    prices = card.get("prices") or {}
    p_usd = f"${prices['usd']}" if prices.get("usd") else "N/A"
    p_foil = f"${prices['usd_foil']}" if prices.get("usd_foil") else "N/A"
    p_eur = f"E{prices['eur']}" if prices.get("eur") else "N/A"
    canvas.put_text(13, 0, f"USD: {p_usd:<10} FOIL: {p_foil}", C_LTGREEN)
    canvas.put_text(14, 0, f"EUR: {p_eur}", C_LTGREEN)

    set_name = to_ascii(str(card.get("set_name", "")))[:34]
    artist = to_ascii(str(card.get("artist", "")))[:34]
    rel = to_ascii(str(card.get("released_at", "")))
    badge, is_spec = build_badge_text(card)
    canvas.put_text(16, 0, f"Set: {set_name}", C_WHITE)
    canvas.put_text(17, 0, f"Art: {artist}", C_LTGREY)
    canvas.put_text(18, 0, f"Rel: {rel}", C_MDGREY)
    canvas.put_text(20, 0, badge[:40], C_YELLOW if is_spec else C_CYAN)

    canvas.hline(22, C_DKGREY)
    canvas.put_command_bar(24, [("C", "ard"), ("U", "Rul"), ("V", "Pic"), ("G", "o"), ("R", "nd")])

    pkt = _pack_text_packet(
        PKT_TEXT_FULL,
        canvas,
        border_color=C_GREEN,
        bg_color=C_BLACK,
        flags=0,
        page=1,
        total_pages=1,
        face_idx=0,
        start_row=0,
        card_id=str(card.get("id", "")),
    )
    return pkt, canvas


def build_error_packet(title: str, message: str) -> Tuple[bytes, ScreenCanvas]:
    """Build a crisp 40x25 error screen for the C64."""
    canvas = ScreenCanvas(rows=25, cols=40)
    canvas.put_centered(3, f"*** {to_ascii(title)[:30]} ***", C_LTRED)
    canvas.hline(5, C_RED, double=True)
    for i, ln in enumerate(textwrap.wrap(to_ascii(message), width=36)[:10]):
        canvas.put_centered(7 + i, ln, C_WHITE)
    canvas.hline(22, C_DKGREY)
    canvas.put_command_bar(24, [("G", "o"), ("S", "rch"), ("R", "nd"), ("=", "Cfg")])
    pkt = _pack_text_packet(
        PKT_ERROR,
        canvas,
        border_color=C_RED,
        bg_color=C_BLACK,
        flags=0,
        page=1,
        total_pages=1,
        face_idx=0,
        start_row=0,
    )
    return pkt, canvas


# ---------------------------------------------------------------------------
# Software Renderer for Browser /preview (Exact Charset + Colodore Colors)
# ---------------------------------------------------------------------------

_CHARSET_CACHE: Optional[bytes] = None


def _load_charset() -> bytes:
    global _CHARSET_CACHE
    if _CHARSET_CACHE is not None:
        return _CHARSET_CACHE
    repo_root = Path(__file__).resolve().parents[1]
    cpath = repo_root / "c64" / "assets" / "charset.bin"
    if cpath.exists():
        _CHARSET_CACHE = cpath.read_bytes()
    else:
        from c64.tools.gen_charset import build_charset_bytes  # type: ignore

        _CHARSET_CACHE = build_charset_bytes()
    return _CHARSET_CACHE


def render_text_canvas_to_image(canvas: ScreenCanvas, bg_color: int = C_BLACK) -> Image.Image:
    """Render a ScreenCanvas using our exact 8x8 custom charset and Colodore palette."""
    charset = _load_charset()
    h = canvas.rows * 8
    w = canvas.cols * 8
    out = np.zeros((h, w, 3), dtype=np.uint8)
    out[:, :] = COLODORE_RGB[bg_color & 0x0F]

    for r in range(canvas.rows):
        for c in range(canvas.cols):
            idx = r * canvas.cols + c
            code = canvas.screen[idx]
            fg = COLODORE_RGB[canvas.color[idx] & 0x0F]
            glyph = charset[code * 8 : (code + 1) * 8]
            y0 = r * 8
            x0 = c * 8
            for gy in range(8):
                b = glyph[gy]
                if b:
                    for gx in range(8):
                        if b & (0x80 >> gx):
                            out[y0 + gy, x0 + gx] = fg
    return Image.fromarray(out, mode="RGB")


def render_split_preview_png(
    art: Optional[VicArtResult],
    text_canvas: ScreenCanvas,
    border_color: int,
    bg_color: int = C_BLACK,
    scale: int = 2,
) -> bytes:
    """Compose the full 320x200 C64 screen (top 12-row art + bottom 13-row text + border)."""
    full = Image.new("RGB", (320, 200), tuple(int(x) for x in COLODORE_RGB[bg_color & 0x0F]))
    if art is not None:
        art_img = decode_vic_multicolor(
            art.bitmap, art.screen_ram, art.color_ram, art.bg_color, art.cols, art.rows
        ).resize((320, art.rows * 8), Image.Resampling.NEAREST)
        full.paste(art_img, (0, 0))
    txt_img = render_text_canvas_to_image(text_canvas, bg_color=bg_color)
    y_off = 0 if text_canvas.rows == 25 else 12 * 8
    full.paste(txt_img, (0, y_off))

    # Add authentic C64 CRT border around the 320x200 active area
    b_rgb = tuple(int(x) for x in COLODORE_RGB[border_color & 0x0F])
    framed = Image.new("RGB", (320 + 32, 200 + 32), b_rgb)
    framed.paste(full, (16, 16))
    if scale != 1:
        framed = framed.resize((framed.width * scale, framed.height * scale), Image.Resampling.NEAREST)
    buf = io.BytesIO()
    framed.save(buf, format="PNG")
    return buf.getvalue()
