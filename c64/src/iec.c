/*
 * iec.c — Meatloaf HTTP-over-IEC streaming client & direct-to-RAM RLE decoder.
 *
 * Uses standard Commodore KERNAL IEC calls (SETLFS / SETNAM / OPEN / CHKIN /
 * CHRIN / READST / CLRCHN / CLOSE) so it runs natively on stock C64 KERNAL ROM
 * and automatically jumps 6-10x faster once JiffyDOS is installed.
 */

#include <cbm.h>
#include <stdint.h>
#include <string.h>

#include "mtg64.h"

#define IEC_LFN 2
#define IEC_SA  0  /* SA=0: Standard CBM/Meatloaf binary READ stream (same as LOAD) */

/* KERNAL keyboard buffer count ($00C6) — safe to poll while CHKIN is on IEC! */
#define KEYBUF_COUNT (*(volatile uint8_t*)0x00C6u)

/* Reusable PETSCII URL buffer (placed in BSS) */
static char url_buf[224];
static uint8_t last_iec_st = 0;

uint8_t iec_get_last_st(void) {
    return last_iec_st;
}

const char* iec_get_last_url(void) {
    return url_buf;
}

/* Convert PETSCII byte (cc65 literal or GETIN key) to our ASCII custom charset code */
uint8_t petscii_to_screen_char(uint8_t c) {
    if (c >= 0x41 && c <= 0x5A) {
        return (uint8_t)(c + 0x20); /* PETSCII 'a'..'z' -> ASCII 0x61..0x7A */
    }
    if (c >= 0xC1 && c <= 0xDA) {
        return (uint8_t)(c - 0x80); /* PETSCII 'A'..'Z' -> ASCII 0x41..0x5A */
    }
    return c;
}

/* Hex digit in PETSCII ('0'..'9', 'a'..'f' -> $30..$39, $41..$46) */
static char hex_petscii(uint8_t nibble) {
    nibble &= 0x0F;
    if (nibble < 10) {
        return (char)(0x30 + nibble);
    }
    return (char)(0x41 + (nibble - 10));
}

/* Append a PETSCII string URL-encoded (still in PETSCII) onto `dst` */
void url_encode_petscii_append(char* dst, uint16_t max_len, const char* petscii_src) {
    uint16_t len = (uint16_t)strlen(dst);
    uint8_t pc;
    uint8_t asc;
    while (*petscii_src && len + 4 < max_len) {
        pc = (uint8_t)(*petscii_src++);
        if ((pc >= 0x30 && pc <= 0x39) ||  /* 0-9 */
            (pc >= 0x41 && pc <= 0x5A) ||  /* PETSCII a-z */
            pc == 0x2D || pc == 0x5F || pc == 0x2E) { /* - _ . */
            dst[len++] = (char)pc;
        } else if (pc >= 0xC1 && pc <= 0xDA) {
            /* Lowercase shifted PETSCII A-Z -> PETSCII a-z for clean URLs */
            dst[len++] = (char)(pc - 0x80);
        } else if (pc == 0x20) {
            dst[len++] = 0x2B; /* '+' */
        } else {
            asc = petscii_to_screen_char(pc);
            dst[len++] = 0x25; /* '%' */
            dst[len++] = hex_petscii(asc >> 4);
            dst[len++] = hex_petscii(asc);
        }
    }
    dst[len] = '\0';
}

/* Append a server-supplied ASCII UUID (0-9, a-f, '-') as PETSCII onto `dst` */
void url_append_ascii_id(char* dst, uint16_t max_len, const char* ascii_id) {
    uint16_t len = (uint16_t)strlen(dst);
    uint8_t ch;
    while (*ascii_id && len + 1 < max_len) {
        ch = (uint8_t)(*ascii_id++);
        if (ch >= 0x61 && ch <= 0x7A) {
            dst[len++] = (char)(ch - 0x20); /* ASCII a-z -> PETSCII $41..$5A */
        } else {
            dst[len++] = (char)ch;          /* 0-9, '-' identical */
        }
    }
    dst[len] = '\0';
}

/* Build full Meatloaf URL: "http://<host>:<port><path_and_query>" in PETSCII */
static void build_meatloaf_url(const AppConfig* cfg, const char* path_and_query) {
    uint16_t pos = 0;
    const char* p;

    /* "http://" in PETSCII ($48 $54 $54 $50 $3A $2F $2F) */
    url_buf[pos++] = 0x48;
    url_buf[pos++] = 0x54;
    url_buf[pos++] = 0x54;
    url_buf[pos++] = 0x50;
    url_buf[pos++] = 0x3A;
    url_buf[pos++] = 0x2F;
    url_buf[pos++] = 0x2F;

    p = cfg->host;
    while (*p && pos < sizeof(url_buf) - 16) {
        url_buf[pos++] = *p++;
    }

    if (cfg->port[0] != '\0') {
        url_buf[pos++] = 0x3A; /* ':' */
        p = cfg->port;
        while (*p && pos < sizeof(url_buf) - 10) {
            url_buf[pos++] = *p++;
        }
    }

    p = path_and_query;
    while (*p && pos < sizeof(url_buf) - 1) {
        url_buf[pos++] = *p++;
    }
    url_buf[pos] = '\0';
}

static int iec_open_url(const AppConfig* cfg, const char* path_and_query) {
    uint8_t err;

    /* Pause raster split IRQ during IEC I/O for 100% stock & JiffyDOS reliability */
    build_meatloaf_url(cfg, path_and_query);

    cbm_k_setlfs(IEC_LFN, cfg->iec_device, IEC_SA);
    cbm_k_setnam(url_buf);
    err = cbm_k_open();
    if (err != 0) {
        cbm_k_close(IEC_LFN);
        return IEC_ERR_OPEN;
    }
    if (cbm_k_chkin(IEC_LFN) != 0) {
        cbm_k_clrch();
        cbm_k_close(IEC_LFN);
        return IEC_ERR_OPEN;
    }
    return IEC_OK;
}

static void iec_close_stream(void) {
    cbm_k_clrch();
    cbm_k_close(IEC_LFN);
}

/* Read exact `count` raw bytes from open IEC channel */
static int iec_read_exact(uint8_t* dst, uint16_t count) {
    uint16_t i;
    uint8_t st;
    for (i = 0; i < count; ++i) {
        dst[i] = cbm_k_basin();
        st = cbm_k_readst();
        last_iec_st = st;
        /* Any status error other than EOF on the very last byte is an I/O error */
        if ((st & 0xBF) != 0) {
            return IEC_ERR_IO;
        }
        if ((st & 0x40) != 0 && (i + 1) < count) {
            return IEC_ERR_IO;
        }
    }
    return IEC_OK;
}

/*
 * Decode one 0x00-terminated RLE stream directly from IEC into `dst` (up to `max_out`).
 * Token format (exact match to server/c64_art.py):
 *   0x00        -> end of stream
 *   0x01..0x7F  -> N literal bytes
 *   0x80..0xFF  -> repeat next byte ((tok & 0x7F) + 2) times
 *
 * If `progress_row_ptr` is non-NULL, updates a live progress bar while streaming.
 * If `abort_key` is non-NULL, polls GETIN between tokens so any keypress cancels immediately.
 */
static int iec_rle_decode_stream(
    uint8_t* dst,
    uint16_t max_out,
    uint8_t* progress_row_ptr,
    uint8_t* abort_key
) {
    uint16_t written = 0;
    uint8_t tok;
    uint8_t cnt;
    uint8_t val;
    uint8_t st;

    while (1) {
        if (abort_key != 0 && KEYBUF_COUNT != 0) {
            return IEC_ABORTED;
        }

        tok = cbm_k_basin();
        st = cbm_k_readst();
        last_iec_st = st;
        if (tok == 0x00) {
            return IEC_OK;
        }
        if ((st & 0xBF) != 0) {
            return IEC_ERR_IO;
        }

        if (tok & 0x80) {
            cnt = (uint8_t)((tok & 0x7F) + 2);
            val = cbm_k_basin();
            while (cnt--) {
                if (written < max_out) {
                    dst[written] = val;
                }
                ++written;
            }
        } else {
            cnt = tok;
            while (cnt--) {
                val = cbm_k_basin();
                if (written < max_out) {
                    dst[written] = val;
                }
                ++written;
            }
        }

        if (progress_row_ptr != 0 && max_out >= 320) {
            /* Map written / max_out across 24 progress cells (cols 8..31) */
            uint8_t pct = (uint8_t)((((uint32_t)written) * 24u) / max_out);
            if (pct > 24) pct = 24;
            if (pct > 0) {
                progress_row_ptr[8 + pct - 1] = GLYPH_BLOCK;
            }
        }

        if ((st & 0x40) != 0) {
            return IEC_OK;
        }
    }
}

/*
 * Fetch a 'MTG6' Text/Card/Search/Rulings/Legalities packet directly into
 * VIC-II Bank 1 Text Screen RAM ($6400) and Hardware Color RAM ($D800).
 */
int iec_fetch_text_packet(const AppConfig* cfg, const char* path_and_query,
                          TextHeader* out_hdr) {
    int rc;
    uint16_t offset;
    uint16_t bytes_expected;

    /* Ensure raster split IRQ is paused before IEC I/O */
    video_set_mode(DISP_TEXT_ONLY);

    rc = iec_open_url(cfg, path_and_query);
    if (rc != IEC_OK) {
        return rc;
    }

    rc = iec_read_exact((uint8_t*)out_hdr, sizeof(TextHeader));
    if (rc != IEC_OK) {
        iec_close_stream();
        return rc;
    }

    /* Check raw ASCII magic "MTG6" ($4D $54 $47 $36) */
    if (out_hdr->magic[0] != 0x4D || out_hdr->magic[1] != 0x54 ||
        out_hdr->magic[2] != 0x47 || out_hdr->magic[3] != 0x36) {
        iec_close_stream();
        return IEC_ERR_MAGIC;
    }

    offset = (uint16_t)out_hdr->start_row * 40u;
    bytes_expected = (uint16_t)out_hdr->num_rows * 40u;

    if (out_hdr->rle_flag) {
        rc = iec_rle_decode_stream(VIC_TXT_SCR + offset, bytes_expected, 0, 0);
        if (rc == IEC_OK) {
            rc = iec_rle_decode_stream(VIC_COLOR_RAM + offset, bytes_expected, 0, 0);
        }
    } else {
        rc = iec_read_exact(VIC_TXT_SCR + offset, bytes_expected);
        if (rc == IEC_OK) {
            rc = iec_read_exact(VIC_COLOR_RAM + offset, bytes_expected);
        }
    }

    iec_close_stream();

    /* Now that CLRCHN restored DFLTN to keyboard, safely pop the abort key */
    if (rc == IEC_ABORTED && abort_key != 0) {
        *abort_key = cbm_k_getin();
    }
    return rc;
}

/*
 * Fetch a 'MTGA' VIC-II Multicolor Bitmap packet directly into Bank 1:
 *   Stream 1 -> Bitmap Screen RAM ($6000)
 *   Stream 2 -> Color RAM         ($D800)
 *   Stream 3 -> Multicolor Bitmap ($4000)
 *
 * When `live_reveal == 1` (Full-Screen Art mode), switches VIC-II directly to
 * pure Multicolor Bitmap mode (no raster IRQ!) so the user watches the art
 * sweep onto the 1702 CRT scanline-by-scanline in true 16 colors!
 */
int iec_fetch_art_packet(const AppConfig* cfg, const char* path_and_query,
                         ArtHeader* out_hdr, uint8_t live_reveal,
                         uint8_t* abort_key) {
    int rc;
    uint16_t cell_bytes;
    uint16_t bm_bytes;
    uint8_t* prog_row = 0;

    if (abort_key != 0) {
        *abort_key = 0;
        /* Drain any stale buffered keystrokes BEFORE opening IEC channel */
        while (cbm_k_getin() != 0) {
        }
    }

    /* Always keep raster IRQ OFF during IEC transfers */
    if (!live_reveal) {
        video_set_mode(DISP_TEXT_ONLY);
    }

    rc = iec_open_url(cfg, path_and_query);
    if (rc != IEC_OK) {
        return rc;
    }

    rc = iec_read_exact((uint8_t*)out_hdr, sizeof(ArtHeader));
    if (rc != IEC_OK) {
        iec_close_stream();
        return rc;
    }

    /* Check raw ASCII magic "MTGA" ($4D $54 $47 $41) */
    if (out_hdr->magic[0] != 0x4D || out_hdr->magic[1] != 0x54 ||
        out_hdr->magic[2] != 0x47 || out_hdr->magic[3] != 0x41) {
        iec_close_stream();
        return IEC_ERR_MAGIC;
    }

    cell_bytes = (uint16_t)out_hdr->rows * 40u;
    bm_bytes = cell_bytes * 8u;

    /* Clear target bitmap RAM so live reveal starts clean black */
    memset(VIC_BITMAP, 0x00, bm_bytes);

    if (live_reveal) {
        video_set_art_bg(out_hdr->bg_color);
        VIC_BORDER = out_hdr->border_color;
        video_set_mode(DISP_FULL_ART);
    } else {
        /* Draw progress bar in row 6 of top text area while streaming split art */
        prog_row = VIC_TXT_SCR + (6u * 40u);
    }

    /* Stream 1: Bitmap Screen RAM ($6000) */
    rc = iec_rle_decode_stream(VIC_BM_SCR, cell_bytes, 0, abort_key);
    /* Stream 2: Color RAM ($D800) */
    if (rc == IEC_OK) {
        rc = iec_rle_decode_stream(VIC_COLOR_RAM, cell_bytes, 0, abort_key);
    }
    /* Stream 3: Multicolor Bitmap ($4000) */
    if (rc == IEC_OK) {
        rc = iec_rle_decode_stream(VIC_BITMAP, bm_bytes, prog_row, abort_key);
    }

    iec_close_stream();

    /* Now that CLRCHN restored DFLTN to keyboard, safely pop the abort key */
    if (rc == IEC_ABORTED && abort_key != 0) {
        *abort_key = cbm_k_getin();
    }
    return rc;
}
