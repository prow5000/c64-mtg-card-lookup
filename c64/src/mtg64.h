#ifndef MTG64_H
#define MTG64_H

#include <stdint.h>

/* VIC-II Bank 3 ($C000-$FFFF) fixed addresses (zero Character ROM ghosts!) */
#define VIC_BM_SCR_ADDR   0xC000u  /* 1000 bytes: Bitmap screen RAM */
#define VIC_TXT_SCR_ADDR  0xC400u  /* 1000 bytes: Text mode screen RAM */
#define VIC_CHARSET_ADDR  0xC800u  /* 2048 bytes: Custom 8x8 MTG charset */
#define COLOR_RAM_ADDR    0xD800u  /* 1000 bytes: Hardware color RAM */
#define VIC_BITMAP_ADDR   0xE000u  /* 8000 bytes: Multicolor bitmap (RAM under KERNAL) */

#define VIC_BITMAP   ((uint8_t*)VIC_BITMAP_ADDR)
#define VIC_BM_SCR   ((uint8_t*)VIC_BM_SCR_ADDR)
#define VIC_TXT_SCR  ((uint8_t*)VIC_TXT_SCR_ADDR)
#define VIC_CHARSET  ((uint8_t*)VIC_CHARSET_ADDR)
#define VIC_COLOR_RAM ((uint8_t*)COLOR_RAM_ADDR)

/* VIC-II color registers */
#define VIC_BORDER   (*(volatile uint8_t*)0xD020u)
#define VIC_BG0      (*(volatile uint8_t*)0xD021u)

/* C64 16 colors */
#define C_BLACK   0
#define C_WHITE   1
#define C_RED     2
#define C_CYAN    3
#define C_PURPLE  4
#define C_GREEN   5
#define C_BLUE    6
#define C_YELLOW  7
#define C_ORANGE  8
#define C_BROWN   9
#define C_LTRED   10
#define C_DKGREY  11
#define C_MDGREY  12
#define C_LTGREEN 13
#define C_LTBLUE  14
#define C_LTGREY  15

/* Custom charset glyphs (matching c64/tools/gen_charset.py) */
#define GLYPH_W       0x01
#define GLYPH_U       0x02
#define GLYPH_B       0x03
#define GLYPH_R       0x04
#define GLYPH_G       0x05
#define GLYPH_C       0x06
#define GLYPH_T       0x07
#define GLYPH_STAR    0x08
#define GLYPH_HLINE   0x09
#define GLYPH_DHLINE  0x0A
#define GLYPH_VLINE   0x0B
#define GLYPH_TL      0x0C
#define GLYPH_TR      0x0D
#define GLYPH_BL      0x0E
#define GLYPH_BR      0x0F
#define GLYPH_BLOCK   0x1B

/* Protocol packet types (MAGIC 'MTG6' / 'MTGA') */
#define PKT_CARD_SPLIT  1
#define PKT_CARD_FAST   2
#define PKT_TEXT_FULL   3
#define PKT_ERROR       4

#define ART_MODE_SPLIT  1
#define ART_MODE_FULL   2

#define FLAG_HAS_ART    0x01
#define FLAG_IS_DFC     0x02
#define FLAG_IS_SPECIAL 0x04
#define FLAG_IS_SEARCH  0x08
#define FLAG_OFFLINE    0x10

/* Display modes controlled by raster.s */
#define DISP_TEXT_ONLY  0
#define DISP_SPLIT      1
#define DISP_FULL_ART   2

/* Decoded 64-byte text packet header */
typedef struct {
    uint8_t magic[4];      /* "MTG6" */
    uint8_t version;       /* 1 */
    uint8_t pkt_type;      /* PKT_* */
    uint8_t border_color;  /* 0..15 */
    uint8_t bg_color;      /* 0..15 */
    uint8_t flags;         /* FLAG_* */
    uint8_t page;          /* 1..255 */
    uint8_t total_pages;   /* 1..255 */
    uint8_t face_idx;      /* 0..1 */
    uint8_t start_row;     /* 0 or 12 */
    uint8_t num_rows;      /* 25 or 13 */
    uint8_t num_picks;     /* 0..9 */
    uint8_t rle_flag;      /* 1 = RLE */
    char    card_id[36];   /* Scryfall UUID (not guaranteed NUL if 36 chars) */
    uint8_t reserved[12];
} TextHeader;

/* Decoded 16-byte art packet header */
typedef struct {
    uint8_t magic[4];      /* "MTGA" */
    uint8_t version;       /* 1 */
    uint8_t art_mode;      /* ART_MODE_SPLIT or ART_MODE_FULL */
    uint8_t border_color;  /* 0..15 */
    uint8_t bg_color;      /* 0..15 */
    uint8_t cols;          /* 40 */
    uint8_t rows;          /* 12 or 25 */
    uint8_t rle_flag;      /* 1 = RLE */
    uint8_t reserved[5];
} ArtHeader;

/* Runtime user configuration (editable via '=' Config screen) */
typedef struct {
    char    host[40];      /* Proxmox LXC IP or hostname (ASCII) */
    char    port[8];       /* HTTP port, e.g. "8064" */
    uint8_t iec_device;    /* Meatloaf IEC device number (default 8) */
    uint8_t fast_mode;     /* 0 = SPLIT (art + text), 1 = FAST (PETSCII) */
    uint8_t sid_enabled;   /* 1 = subtle 6581 SID chimes ON, 0 = mute */
    uint8_t party_secs;    /* Seconds per card in Party Mode (default 10) */
} AppConfig;

/* Return codes for IEC fetches */
#define IEC_OK         0
#define IEC_ERR_OPEN  -1
#define IEC_ERR_MAGIC -2
#define IEC_ERR_IO    -3
#define IEC_ABORTED    1

/* Assembly routines in src/raster.s */
void __fastcall__ video_init_bank1(void);
void __fastcall__ video_set_mode(uint8_t mode);
void __fastcall__ video_set_art_bg(uint8_t color);
void __fastcall__ video_set_txt_bg(uint8_t color);
void __fastcall__ video_restore_kernal(void);
void __fastcall__ sid_init(void);
void __fastcall__ sid_beep_click(void);
void __fastcall__ sid_beep_chime(void);
void __fastcall__ sid_beep_error(void);
void __fastcall__ sid_silence(void);

/* Meatloaf IEC HTTP routines in src/iec.c */
int iec_fetch_text_packet(const AppConfig* cfg, const char* path_and_query,
                          TextHeader* out_hdr);
int iec_fetch_art_packet(const AppConfig* cfg, const char* path_and_query,
                         ArtHeader* out_hdr, uint8_t live_reveal,
                         uint8_t* abort_key);
void url_encode_petscii_append(char* dst, uint16_t max_len, const char* petscii_src);
void url_append_ascii_id(char* dst, uint16_t max_len, const char* ascii_id);
uint8_t petscii_to_screen_char(uint8_t c);
uint8_t iec_get_last_st(void);
const char* iec_get_last_url(void);

#endif /* MTG64_H */
