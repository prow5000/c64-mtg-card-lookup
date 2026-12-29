"""High-detail Commodore 64 VIC-II Multicolor Bitmap art converter & RLE codec.

Converts Scryfall MTG `art_crop` images into native C64 VIC-II multicolor data
using:
  - NTSC VIC-II multicolor pixel aspect ratio correction (~1.667:1 wide px)
  - MTG dark-artwork contrast/shadow lift & unsharp mask preprocessing
  - Colodore NTSC 16-color palette in OKLab perceptual color space
  - Optimal per-4x8-cell 4-color solver + subtle 4x4 Bayer ordered dithering
  - Compact byte-run RLE compression matching our 6502 decoder
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from itertools import combinations
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

# Colodore NTSC 16-color C64 palette (Pepto / Colodore reference)
COLODORE_RGB = np.array(
    [
        [0x00, 0x00, 0x00],  # 0  Black
        [0xFF, 0xFF, 0xFF],  # 1  White
        [0x81, 0x33, 0x38],  # 2  Red
        [0x75, 0xCE, 0xC8],  # 3  Cyan
        [0x8E, 0x3C, 0x97],  # 4  Purple
        [0x56, 0xAC, 0x4D],  # 5  Green
        [0x2E, 0x2C, 0x9B],  # 6  Blue
        [0xED, 0xF1, 0x71],  # 7  Yellow
        [0x8E, 0x50, 0x29],  # 8  Orange
        [0x55, 0x38, 0x00],  # 9  Brown
        [0xC4, 0x6C, 0x71],  # 10 Light Red
        [0x4A, 0x4A, 0x4A],  # 11 Dark Grey
        [0x7B, 0x7B, 0x7B],  # 12 Medium Grey
        [0xA9, 0xFF, 0x9F],  # 13 Light Green
        [0x70, 0x6D, 0xEB],  # 14 Light Blue
        [0xB2, 0xB2, 0xB2],  # 15 Light Grey
    ],
    dtype=np.uint8,
)

# 4x4 Bayer ordered dither matrix centered around 0 in [-0.5, +0.5]
_BAYER_4X4 = (
    np.array(
        [
            [0, 8, 2, 10],
            [12, 4, 14, 6],
            [3, 11, 1, 9],
            [15, 7, 13, 5],
        ],
        dtype=np.float32,
    )
    / 16.0
    - 0.46875
)

# Precompute all C(K, 3) combination tables for fast vectorized cell solving
_COMBO_CACHE: Dict[int, np.ndarray] = {}


def _get_combos(k: int) -> np.ndarray:
    arr = _COMBO_CACHE.get(k)
    if arr is None:
        arr = np.array(list(combinations(range(k), 3)), dtype=np.int32)
        _COMBO_CACHE[k] = arr
    return arr


def srgb_to_oklab(rgb_u8: np.ndarray) -> np.ndarray:
    """Convert uint8 sRGB array (..., 3) to float32 OKLab (..., 3)."""
    x = rgb_u8.astype(np.float32) / 255.0
    lin = np.where(x <= 0.04045, x / 12.92, np.power((x + 0.055) / 1.055, 2.4))
    r = lin[..., 0]
    g = lin[..., 1]
    b = lin[..., 2]

    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b

    l_ = np.cbrt(np.maximum(l, 0.0))
    m_ = np.cbrt(np.maximum(m, 0.0))
    s_ = np.cbrt(np.maximum(s, 0.0))

    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    A = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    B = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return np.stack([L, A, B], axis=-1)


COLODORE_OKLAB = srgb_to_oklab(COLODORE_RGB)  # (16, 3)

# Perceptual channel weights (favor luminance fidelity for CRT detail)
OKLAB_WEIGHTS = np.array([1.25, 1.0, 1.0], dtype=np.float32)


@dataclass
class VicArtResult:
    """Native C64 VIC-II multicolor bitmap + screen RAM + color RAM."""

    cols: int          # Character columns (always 40)
    rows: int          # Character rows (12 for split, 25 for full Koala)
    bg_color: int      # Global background color ($D021), 0..15
    bitmap: bytes      # cols * rows * 8 bytes
    screen_ram: bytes  # cols * rows bytes (high nibble=01, low nibble=10)
    color_ram: bytes   # cols * rows bytes (low nibble=11)

    def to_koala_bytes(self, border_color: int = 0) -> bytes:
        """Pack a 40x25 result as a standard 10,003-byte Koala (.koa) file."""
        if self.cols != 40 or self.rows != 25:
            raise ValueError("Koala format requires 40x25 full-screen art")
        return (
            b"\x00\x60"
            + self.bitmap
            + self.screen_ram
            + self.color_ram
            + bytes([self.bg_color & 0x0F])
        )

    def to_preview_png(self, scale: int = 2) -> bytes:
        """Render the exact VIC-II data back to an NTSC-proportioned PNG."""
        img = decode_vic_multicolor(
            self.bitmap, self.screen_ram, self.color_ram, self.bg_color, self.cols, self.rows
        )
        if scale != 1:
            # Each multicolor pixel is 2 hi-res pixels wide; render at 320*scale x (rows*8)*scale
            w = self.cols * 8 * scale
            h = self.rows * 8 * scale
            img = img.resize((w, h), Image.Resampling.NEAREST)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


def preprocess_mtg_art(
    img: Image.Image,
    target_mc_w: int,
    target_h: int,
    pixel_aspect: float = 1.667,
    contrast_boost: float = 1.12,
    sat_boost: float = 1.22,
    shadow_lift: float = 0.06,
) -> Image.Image:
    """Aspect-correct smart crop & MTG dark-art CRT tuning before quantization.

    `pixel_aspect` is the physical width/height ratio of one VIC-II multicolor pixel
    on an NTSC 4:3 CRT (~1.667:1 for 160x200 on 4:3).
    """
    rgb = img.convert("RGB")
    src_w, src_h = rgb.size
    if src_w <= 0 or src_h <= 0:
        return Image.new("RGB", (target_mc_w, target_h), (0, 0, 0))

    # Desired physical aspect ratio of the target multicolor box on an NTSC 4:3 CRT
    target_phys_aspect = (target_mc_w * pixel_aspect) / float(target_h)
    src_aspect = src_w / float(src_h)

    if src_aspect > target_phys_aspect:
        # Source is wider: crop left & right symmetrically
        crop_w = max(1, int(round(src_h * target_phys_aspect)))
        x0 = (src_w - crop_w) // 2
        rgb = rgb.crop((x0, 0, x0 + crop_w, src_h))
    elif src_aspect < target_phys_aspect:
        # Source is taller: bias crop slightly upward (~38% from top) to preserve heads/faces
        crop_h = max(1, int(round(src_w / target_phys_aspect)))
        y0 = int(round((src_h - crop_h) * 0.35))
        y0 = max(0, min(src_h - crop_h, y0))
        rgb = rgb.crop((0, y0, src_w, y0 + crop_h))

    # Mild percentile autocontrast so moody dark MTG paintings use full CRT dynamic range
    rgb = ImageOps.autocontrast(rgb, cutoff=(1, 1))

    # Gentle shadow lift (gamma-like curve on darks only) so black cards stay legible
    if shadow_lift > 0:
        arr = np.asarray(rgb, dtype=np.float32) / 255.0
        arr = np.clip(arr + shadow_lift * np.power(1.0 - arr, 2.2) * np.sqrt(arr + 1e-4), 0.0, 1.0)
        rgb = Image.fromarray((arr * 255.0 + 0.5).astype(np.uint8), mode="RGB")

    rgb = ImageEnhance.Contrast(rgb).enhance(contrast_boost)
    rgb = ImageEnhance.Color(rgb).enhance(sat_boost)

    # High-quality downscale to exact VIC-II multicolor pixel grid + subtle sharpening
    resized = rgb.resize((target_mc_w, target_h), Image.Resampling.LANCZOS)
    resized = resized.filter(ImageFilter.UnsharpMask(radius=0.8, percent=110, threshold=2))
    return resized


def _choose_global_bg(
    oklab_img: np.ndarray,
    forced_bg: Optional[int] = None,
) -> int:
    """Pick the best global VIC-II background color ($D021) for the image."""
    if forced_bg is not None:
        return int(forced_bg) & 0x0F

    # Fast nearest-color histogram in OKLab
    flat = oklab_img.reshape(-1, 3)
    diff = flat[:, None, :] - COLODORE_OKLAB[None, :, :]
    dist = np.sum((diff * diff) * OKLAB_WEIGHTS[None, None, :], axis=-1)
    nearest = np.argmin(dist, axis=-1)
    counts = np.bincount(nearest, minlength=16)

    # Bias slightly toward Black (0) and Dark Grey (11) which blend best across cells
    candidates = list(np.argsort(-counts)[:4])
    if 0 not in candidates:
        candidates.append(0)

    # Pick candidate with highest pixel count weighted by dark-cell utility
    best_bg = int(candidates[0])
    best_score = -1.0
    for c in candidates:
        weight = 1.18 if c == 0 else (1.06 if c == 11 else 1.0)
        score = float(counts[c]) * weight
        if score > best_score:
            best_score = score
            best_bg = int(c)
    return best_bg


def quantize_to_vic_multicolor(
    img_bytes: bytes,
    rows: int = 25,
    art_cols: int = 40,
    frame_color: int = 11,
    dither_strength: float = 0.048,
    forced_bg: Optional[int] = None,
) -> VicArtResult:
    """Convert raw image bytes (JPEG/PNG) into high-detail VIC-II multicolor data.

    - `rows=25, art_cols=40`: Full-screen 160x200 Koala art.
    - `rows=12, art_cols=28`: Centered aspect-preserving Split-Screen top pane
      with a crisp 1-cell border and clean matte margins (compresses great with RLE!).
    """
    cols = 40
    mc_w = cols * 4
    mc_h = rows * 8

    src = Image.open(io.BytesIO(img_bytes))

    # Build full canvas (either full-bleed 40 cols or aspect-true centered frame)
    framed = art_cols < cols
    if framed:
        art_mc_w = art_cols * 4
        art_mc_h = mc_h
        prepped = preprocess_mtg_art(src, art_mc_w, art_mc_h)
        canvas = Image.new("RGB", (mc_w, mc_h), (0, 0, 0))
        x_off_cols = (cols - art_cols) // 2
        x_off_px = x_off_cols * 4
        canvas.paste(prepped, (x_off_px, 0))
        bg_override = 0 if forced_bg is None else forced_bg
    else:
        x_off_cols = 0
        canvas = preprocess_mtg_art(src, mc_w, mc_h)
        bg_override = forced_bg

    rgb_arr = np.asarray(canvas, dtype=np.uint8)
    oklab_base = srgb_to_oklab(rgb_arr)  # (mc_h, mc_w, 3)

    # Choose optimal global background color ($D021)
    if framed:
        bg_color = bg_override & 0x0F
    else:
        bg_color = _choose_global_bg(oklab_base, forced_bg=bg_override)

    # Build subtle tiled Bayer 4x4 perceptual dither field for smooth CRT gradients
    bayer_tiled = np.tile(_BAYER_4X4, (mc_h // 4 + 1, mc_w // 4 + 1))[:mc_h, :mc_w]
    dither_oklab = oklab_base.copy()
    dither_oklab[..., 0] = np.clip(dither_oklab[..., 0] + bayer_tiled * dither_strength, 0.0, 1.0)
    dither_oklab[..., 1] = dither_oklab[..., 1] + bayer_tiled * (dither_strength * 0.45)
    dither_oklab[..., 2] = dither_oklab[..., 2] + bayer_tiled * (dither_strength * 0.45)

    # Precompute full-image distances to all 16 Colodore colors (vectorized)
    # Use undithered image to choose each cell's optimal 3 colors, dithered image to pick pixel indices
    base_cells = oklab_base.reshape(rows, 8, cols, 4, 3).transpose(0, 2, 1, 3, 4).reshape(rows * cols, 32, 3)
    dith_cells = dither_oklab.reshape(rows, 8, cols, 4, 3).transpose(0, 2, 1, 3, 4).reshape(rows * cols, 32, 3)

    # Distance matrices: (N_cells, 32, 16)
    diff_base = base_cells[:, :, None, :] - COLODORE_OKLAB[None, None, :, :]
    dist_base = np.sum((diff_base * diff_base) * OKLAB_WEIGHTS[None, None, None, :], axis=-1)

    diff_dith = dith_cells[:, :, None, :] - COLODORE_OKLAB[None, None, :, :]
    dist_dith = np.sum((diff_dith * diff_dith) * OKLAB_WEIGHTS[None, None, None, :], axis=-1)

    other_colors = [c for c in range(16) if c != bg_color]
    combos_6 = _get_combos(6)  # 20 combinations of 3 local colors

    bitmap = bytearray(rows * cols * 8)
    screen_ram = bytearray(rows * cols)
    color_ram = bytearray(rows * cols)

    for cell_idx in range(rows * cols):
        r = cell_idx // cols
        c = cell_idx % cols

        # Skip solid black matte cells outside the framed artwork (saves CPU & yields zero bytes for RLE!)
        if framed and (c < x_off_cols or c >= x_off_cols + art_cols):
            # Optional crisp 1-pixel vertical accent border right beside the art
            if c == x_off_cols - 1:
                # Rightmost multicolor pixel (px3 -> bitpair 11 -> Color RAM) draws thin frame line
                color_ram[cell_idx] = frame_color & 0x0F
                for y in range(8):
                    bitmap[cell_idx * 8 + y] = 0x03
            elif c == x_off_cols + art_cols:
                # Leftmost multicolor pixel (px0 -> bitpair 11 -> Color RAM) draws thin frame line
                color_ram[cell_idx] = frame_color & 0x0F
                for y in range(8):
                    bitmap[cell_idx * 8 + y] = 0xC0
            continue

        d_cell = dist_base[cell_idx]  # (32, 16)
        d_dith = dist_dith[cell_idx]  # (32, 16)

        # Rank non-bg candidate colors by how well they improve over bg_color
        d_bg = d_cell[:, bg_color : bg_color + 1]  # (32, 1)
        gains = np.sum(np.maximum(0.0, d_bg - d_cell[:, other_colors]), axis=0)
        top_local_idx = np.argsort(-gains)[:6]
        cand = [other_colors[int(i)] for i in top_local_idx]

        # Vectorized exact search over all C(6, 3) = 20 triples
        # Build error tensor (20, 32)
        d_cand = d_cell[:, cand]  # (32, 6)
        best_err = float("inf")
        best_triple = (cand[0], cand[1], cand[2])

        # Fast vectorized min across the 20 triples
        triples_d = d_cand[:, combos_6]  # (32, 20, 3)
        min_triple = np.min(triples_d, axis=2)  # (32, 20)
        min_with_bg = np.minimum(min_triple, d_bg)  # (32, 20)
        total_errs = np.sum(min_with_bg, axis=0)  # (20,)
        best_idx = int(np.argmin(total_errs))
        i0, i1, i2 = combos_6[best_idx]
        c1, c2, c3 = cand[int(i0)], cand[int(i1)], cand[int(i2)]

        # Assign each of the 32 pixels (using dithered distances) to {bg, c1, c2, c3}
        pal4 = [bg_color, c1, c2, c3]
        px_idx = np.argmin(d_dith[:, pal4], axis=1)  # (32,) in 0..3

        screen_ram[cell_idx] = ((c1 & 0x0F) << 4) | (c2 & 0x0F)
        color_ram[cell_idx] = c3 & 0x0F

        base_off = cell_idx * 8
        for y in range(8):
            row_off = y * 4
            bitmap[base_off + y] = (
                (int(px_idx[row_off]) << 6)
                | (int(px_idx[row_off + 1]) << 4)
                | (int(px_idx[row_off + 2]) << 2)
                | int(px_idx[row_off + 3])
            )

    return VicArtResult(
        cols=cols,
        rows=rows,
        bg_color=bg_color,
        bitmap=bytes(bitmap),
        screen_ram=bytes(screen_ram),
        color_ram=bytes(color_ram),
    )


def decode_vic_multicolor(
    bitmap: bytes,
    screen_ram: bytes,
    color_ram: bytes,
    bg_color: int,
    cols: int = 40,
    rows: int = 25,
) -> Image.Image:
    """Bit-accurate software VIC-II multicolor decoder for browser preview & tests."""
    w = cols * 4
    h = rows * 8
    out = np.zeros((h, w, 3), dtype=np.uint8)
    bg_rgb = COLODORE_RGB[bg_color & 0x0F]

    for cell_idx in range(rows * cols):
        r = cell_idx // cols
        c = cell_idx % cols
        sr = screen_ram[cell_idx]
        cr = color_ram[cell_idx]
        pal = (
            bg_rgb,
            COLODORE_RGB[(sr >> 4) & 0x0F],
            COLODORE_RGB[sr & 0x0F],
            COLODORE_RGB[cr & 0x0F],
        )
        base_off = cell_idx * 8
        y0 = r * 8
        x0 = c * 4
        for y in range(8):
            b = bitmap[base_off + y]
            out[y0 + y, x0 + 0] = pal[(b >> 6) & 0x03]
            out[y0 + y, x0 + 1] = pal[(b >> 4) & 0x03]
            out[y0 + y, x0 + 2] = pal[(b >> 2) & 0x03]
            out[y0 + y, x0 + 3] = pal[b & 0x03]

    return Image.fromarray(out, mode="RGB")


# ---------------------------------------------------------------------------
# Byte-Run RLE Codec (Exact Match to C64 6502 RLE Decoder)
# ---------------------------------------------------------------------------
# Token format:
#   0x00          -> End of stream
#   0x01 .. 0x7F  -> Literal run of N bytes (1..127), followed by N raw bytes
#   0x80 .. 0xFF  -> Repeat run of (token - 0x7E) bytes (2..129), followed by 1 byte

def rle_encode(data: bytes) -> bytes:
    """Encode bytes using a compact, 6502-friendly RLE stream terminated by 0x00."""
    n = len(data)
    out = bytearray()
    i = 0
    while i < n:
        # Check for a repeat run of length >= 3 (or == 2 if it saves space at boundary)
        run_val = data[i]
        run_len = 1
        while i + run_len < n and data[i + run_len] == run_val and run_len < 129:
            run_len += 1

        if run_len >= 3:
            out.append(0x80 | (run_len - 2))
            out.append(run_val)
            i += run_len
            continue

        # Collect literal bytes until next repeat run of >= 3 or max 127 bytes
        lit_start = i
        i += 1
        while i < n and (i - lit_start) < 127:
            if i + 2 < n and data[i] == data[i + 1] == data[i + 2]:
                break
            i += 1
        lit_len = i - lit_start
        out.append(lit_len)
        out.extend(data[lit_start:i])

    out.append(0x00)
    return bytes(out)


def rle_decode(encoded: bytes) -> bytes:
    """Reference decoder matching our 6502 RLE routine byte-for-byte."""
    out = bytearray()
    i = 0
    n = len(encoded)
    while i < n:
        tok = encoded[i]
        i += 1
        if tok == 0x00:
            break
        if tok & 0x80:
            count = (tok & 0x7F) + 2
            if i >= n:
                raise ValueError("Truncated RLE repeat token")
            val = encoded[i]
            i += 1
            out.extend([val] * count)
        else:
            count = tok
            if i + count > n:
                raise ValueError("Truncated RLE literal run")
            out.extend(encoded[i : i + count])
            i += count
    return bytes(out)
