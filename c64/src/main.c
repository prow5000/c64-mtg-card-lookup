/*
 * main.c — Native Commodore 64 Magic: The Gathering Card Lookup (mtg64)
 *
 * Designed for Commodore 64 (NTSC 6567 R8) + Commodore 1702 (Y/C) + Meatloaf IEC
 * paired with a Proxmox LXC Python companion server.
 *
 * Views & Controls:
 *   G / /  : Fuzzy card lookup
 *   S      : Scryfall search syntax (numbered 1-9 picker)
 *   V      : Full-screen 160x200 Koala multicolor art_crop view
 *   A      : Toggle SPLIT (art + text) vs FAST (Color PETSCII fallback)
 *   F      : Flip double-faced card
 *   C/U/L  : Card / Official Rulings / Format Legalities & Prices
 *   N / P  : Next / Previous page (Space / B also work)
 *   R      : Random card
 *   !      : Party Mode attract loop (press Space to skip, any key to stop)
 *   = / M  : Config & Menu (Proxmox IP, Port, IEC Dev #, Mode, SID Mute)
 *   Q      : Quit cleanly back to BASIC
 */

#include <cbm.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "mtg64.h"

/* Default Proxmox LXC server settings (editable in-app via '=' Config!) */
#ifndef DEFAULT_HOST
#define DEFAULT_HOST "192.168.1.100"
#endif
#ifndef DEFAULT_PORT
#define DEFAULT_PORT "8064"
#endif
#ifndef DEFAULT_IEC_DEV
#define DEFAULT_IEC_DEV 8
#endif

/* Active UI states */
#define VIEW_WELCOME   0
#define VIEW_CARD      1
#define VIEW_FULL_ART  2
#define VIEW_SEARCH    3
#define VIEW_RULINGS   4
#define VIEW_LEGAL     5

/* Jiffy clock low/mid bytes ($A1:$A2 increment at 60 Hz on NTSC) */
#define JIFFY_MID  (*(volatile uint8_t*)0x00A1u)
#define JIFFY_LO   (*(volatile uint8_t*)0x00A2u)

static AppConfig cfg;
static TextHeader cur_hdr;
static ArtHeader  cur_art;

static uint8_t cur_view = VIEW_WELCOME;
static uint8_t art_loaded_for_split = 0;
static uint8_t pending_key = 0;

static char cur_card_id[37];
static char cur_search_query[64];
static uint8_t cur_search_page = 1;
static char party_filter[64];
static char req_path[180];
static char input_buf[64];

/* --------------------------------------------------------------------------
 * Direct Bank-1 Custom Charset UI Drawing Helpers ($6400 + $D800)
 * -------------------------------------------------------------------------- */

static void ui_clear_rows(uint8_t start_row, uint8_t num_rows, uint8_t color) {
    uint16_t off = (uint16_t)start_row * 40u;
    uint16_t len = (uint16_t)num_rows * 40u;
    memset(VIC_TXT_SCR + off, 0x20, len);
    memset(VIC_COLOR_RAM + off, color & 0x0F, len);
}

static void ui_clear_all(uint8_t border, uint8_t bg) {
    video_set_mode(DISP_TEXT_ONLY);
    video_set_txt_bg(bg);
    VIC_BORDER = border & 0x0F;
    ui_clear_rows(0, 25, C_LTGREY);
}

/* Put any cc65 PETSCII string onto our ASCII-indexed custom charset ($6400) */
static void ui_put_str(uint8_t row, uint8_t col, const char* petscii_s,
                       uint8_t color, uint8_t rev) {
    uint16_t off = (uint16_t)row * 40u + col;
    uint8_t mask = rev ? 0x80 : 0x00;
    uint8_t ch;
    while (*petscii_s && col < 40) {
        ch = petscii_to_screen_char((uint8_t)(*petscii_s++));
        VIC_TXT_SCR[off] = (uint8_t)(ch | mask);
        VIC_COLOR_RAM[off] = color & 0x0F;
        ++off;
        ++col;
    }
}

static void ui_hline(uint8_t row, uint8_t color, uint8_t dbl) {
    uint16_t off = (uint16_t)row * 40u;
    uint8_t g = dbl ? GLYPH_DHLINE : GLYPH_HLINE;
    memset(VIC_TXT_SCR + off, g, 40);
    memset(VIC_COLOR_RAM + off, color & 0x0F, 40);
}

static void ui_draw_art_loading_box(uint8_t border_col) {
    uint8_t c;
    ui_clear_rows(0, 12, C_DKGREY);
    /* Crisp loading card box in rows 2..9 */
    VIC_TXT_SCR[3 * 40 + 6] = GLYPH_TL;
    VIC_TXT_SCR[3 * 40 + 33] = GLYPH_TR;
    VIC_TXT_SCR[8 * 40 + 6] = GLYPH_BL;
    VIC_TXT_SCR[8 * 40 + 33] = GLYPH_BR;
    VIC_COLOR_RAM[3 * 40 + 6] = border_col;
    VIC_COLOR_RAM[3 * 40 + 33] = border_col;
    VIC_COLOR_RAM[8 * 40 + 6] = border_col;
    VIC_COLOR_RAM[8 * 40 + 33] = border_col;
    for (c = 7; c <= 32; ++c) {
        VIC_TXT_SCR[3 * 40 + c] = GLYPH_HLINE;
        VIC_TXT_SCR[8 * 40 + c] = GLYPH_HLINE;
        VIC_COLOR_RAM[3 * 40 + c] = border_col;
        VIC_COLOR_RAM[8 * 40 + c] = border_col;
    }
    ui_put_str(4, 9, "Streaming 16-Color Art", C_CYAN, 0);
    /* Progress track at row 6 cols 8..31 (24 cells, filled by iec.c) */
    for (c = 8; c <= 31; ++c) {
        VIC_TXT_SCR[6 * 40 + c] = 0x2E; /* '.' */
        VIC_COLOR_RAM[6 * 40 + c] = C_YELLOW;
    }
    ui_put_str(7, 9, "Press any key to skip", C_MDGREY, 0);
}

static void ui_status_banner(const char* msg) {
    video_set_mode(DISP_TEXT_ONLY);
    ui_clear_rows(24, 1, C_BLACK);
    ui_put_str(24, 0, msg, C_YELLOW, 1);
}

static void play_click(void) {
    if (cfg.sid_enabled) sid_beep_click();
}

static void play_chime(void) {
    if (cfg.sid_enabled) sid_beep_chime();
}

static void play_error(void) {
    if (cfg.sid_enabled) sid_beep_error();
}

static uint8_t wait_key(void) {
    uint8_t k;
    if (pending_key != 0) {
        k = pending_key;
        pending_key = 0;
        return k;
    }
    while ((k = cbm_k_getin()) == 0) {
        /* Idle cleanly while raster split IRQ runs */
    }
    return k;
}

/* Line editor on row 24 (stores native PETSCII; returns 1 on RETURN, 0 on RUN/STOP) */
static uint8_t ui_prompt_line(const char* prompt, char* out_petscii, uint8_t max_len,
                              const char* initial_petscii) {
    uint8_t plen = (uint8_t)strlen(prompt);
    uint8_t len = 0;
    uint8_t k, sc;
    uint8_t field_w;
    uint8_t view_start;

    video_set_mode(DISP_TEXT_ONLY);
    if (initial_petscii != 0) {
        strncpy(out_petscii, initial_petscii, max_len);
        out_petscii[max_len] = '\0';
        len = (uint8_t)strlen(out_petscii);
    } else {
        out_petscii[0] = '\0';
    }

    field_w = (plen < 36) ? (uint8_t)(38 - plen) : 8;

    while (1) {
        ui_clear_rows(24, 1, C_WHITE);
        ui_put_str(24, 0, prompt, C_YELLOW, 1);
        view_start = (len > field_w) ? (uint8_t)(len - field_w) : 0;
        ui_put_str(24, plen + 1, out_petscii + view_start, C_WHITE, 0);
        /* Solid cursor block */
        VIC_TXT_SCR[24 * 40 + plen + 1 + (len - view_start)] = GLYPH_BLOCK;
        VIC_COLOR_RAM[24 * 40 + plen + 1 + (len - view_start)] = C_CYAN;

        while ((k = cbm_k_getin()) == 0) {
        }

        if (k == 0x0D) { /* RETURN */
            play_click();
            return 1;
        }
        if (k == 0x03) { /* RUN/STOP */
            return 0;
        }
        if (k == 0x14) { /* DEL / Backspace */
            if (len > 0) {
                out_petscii[--len] = '\0';
            }
            continue;
        }

        sc = petscii_to_screen_char(k);
        if (sc >= 0x20 && sc <= 0x7E && len < max_len) {
            out_petscii[len++] = (char)k;
            out_petscii[len] = '\0';
        }
    }
}

/* --------------------------------------------------------------------------
 * Welcome Screen & In-App Configuration Screen
 * -------------------------------------------------------------------------- */

static void show_welcome(void) {
    char srv_line[48];
    cur_view = VIEW_WELCOME;
    art_loaded_for_split = 0;

    ui_clear_all(C_BLUE, C_BLACK);
    ui_hline(1, C_CYAN, 1);
    ui_put_str(3, 5, "COMMODORE 64 MTG CARD LOOKUP", C_YELLOW, 0);
    ui_put_str(4, 8, "PROWHAUS VIC-II EDITION", C_CYAN, 0);
    ui_hline(6, C_BLUE, 1);

    /* Colorful 5-mana icon banner on row 8 */
    VIC_TXT_SCR[8 * 40 + 13] = GLYPH_W; VIC_COLOR_RAM[8 * 40 + 13] = C_YELLOW;
    VIC_TXT_SCR[8 * 40 + 16] = GLYPH_U; VIC_COLOR_RAM[8 * 40 + 16] = C_CYAN;
    VIC_TXT_SCR[8 * 40 + 19] = GLYPH_B; VIC_COLOR_RAM[8 * 40 + 19] = C_PURPLE;
    VIC_TXT_SCR[8 * 40 + 22] = GLYPH_R; VIC_COLOR_RAM[8 * 40 + 22] = C_LTRED;
    VIC_TXT_SCR[8 * 40 + 25] = GLYPH_G; VIC_COLOR_RAM[8 * 40 + 25] = C_LTGREEN;

    ui_put_str(10, 4, "[G] Lookup Card by Name", C_WHITE, 0);
    ui_put_str(11, 4, "[S] Scryfall Search (1-9 Picker)", C_WHITE, 0);
    ui_put_str(12, 4, "[R] Random Magic Card", C_WHITE, 0);
    ui_put_str(13, 4, "[!] Party Mode Attract Loop", C_WHITE, 0);
    ui_put_str(14, 4, "[V] Full-Screen 160x200 Art", C_LTGREEN, 0);
    ui_put_str(15, 4, "[A] Toggle Split Art / Fast Mode", C_LTGREEN, 0);
    ui_put_str(16, 4, "[=] Configure Server / Meatloaf", C_YELLOW, 0);
    ui_put_str(17, 4, "[Q] Quit to BASIC", C_MDGREY, 0);

    ui_hline(19, C_DKGREY, 0);
    sprintf(srv_line, "Server: %s:%s", cfg.host, cfg.port);
    ui_put_str(20, 2, srv_line, C_LTGREY, 0);
    sprintf(srv_line, "Meatloaf IEC #%u   Mode: %s",
            (unsigned)cfg.iec_device,
            cfg.fast_mode ? "FAST" : "SPLIT");
    ui_put_str(21, 2, srv_line, C_CYAN, 0);

    ui_hline(23, C_DKGREY, 0);
    ui_put_str(24, 1, "Press G, S, R, !, or = to begin", C_YELLOW, 0);
}

static void show_network_error(int rc) {
    char info[44];
    play_error();
    ui_clear_all(C_RED, C_BLACK);
    ui_put_str(3, 6, "*** MEATLOAF / SERVER ERROR ***", C_LTRED, 0);
    ui_hline(5, C_RED, 1);

    if (rc == IEC_ERR_OPEN) {
        ui_put_str(7, 3, "Could not open Meatloaf IEC URL.", C_WHITE, 0);
        ui_put_str(9, 3, "Check:", C_YELLOW, 0);
        ui_put_str(10, 5, "- Meatloaf powered & on Wi-Fi", C_LTGREY, 0);
        ui_put_str(11, 5, "- IEC Device # matches Meatloaf", C_LTGREY, 0);
        ui_put_str(12, 5, "- Proxmox mtg64 server running", C_LTGREY, 0);
    } else if (rc == IEC_ERR_MAGIC) {
        ui_put_str(7, 3, "Unexpected response from server.", C_WHITE, 0);
        ui_put_str(9, 3, "Verify Host IP & Port in [=] Cfg.", C_LTGREY, 0);
    } else {
        ui_put_str(7, 3, "IEC stream read interrupted.", C_WHITE, 0);
    }

    sprintf(info, "Host: %s:%s  IEC #%u", cfg.host, cfg.port, (unsigned)cfg.iec_device);
    ui_put_str(15, 3, info, C_CYAN, 0);

    ui_hline(22, C_DKGREY, 0);
    ui_put_str(24, 2, "[=] Config   [G] Retry   [W] Home", C_YELLOW, 0);
}

static void show_config_menu(void) {
    char line[44];
    uint8_t k;

    while (1) {
        ui_clear_all(C_PURPLE, C_BLACK);
        ui_put_str(1, 7, "MTG64 SETTINGS & CONFIG", C_YELLOW, 0);
        ui_hline(2, C_PURPLE, 1);

        sprintf(line, "[1] Server IP : %s", cfg.host);
        ui_put_str(5, 2, line, C_WHITE, 0);

        sprintf(line, "[2] HTTP Port : %s", cfg.port);
        ui_put_str(7, 2, line, C_WHITE, 0);

        sprintf(line, "[3] IEC Dev # : %u", (unsigned)cfg.iec_device);
        ui_put_str(9, 2, line, C_WHITE, 0);

        sprintf(line, "[4] Display   : %s",
                cfg.fast_mode ? "FAST (Color PETSCII)" : "SPLIT (16-Color Art)");
        ui_put_str(11, 2, line, C_LTGREEN, 0);

        sprintf(line, "[5] SID Audio : %s", cfg.sid_enabled ? "ON (6581)" : "MUTED");
        ui_put_str(13, 2, line, C_CYAN, 0);

        sprintf(line, "[6] Party Sec : %u sec/card", (unsigned)cfg.party_secs);
        ui_put_str(15, 2, line, C_LTGREY, 0);

        ui_hline(18, C_DKGREY, 0);
        ui_put_str(19, 2, "Tip: Upgrading to JiffyDOS speeds", C_MDGREY, 0);
        ui_put_str(20, 2, "Meatloaf art loads 6-10x automatic!", C_MDGREY, 0);

        ui_hline(22, C_DKGREY, 0);
        ui_put_str(24, 1, "1-6 Edit   [W] Welcome   [C] Back", C_YELLOW, 0);

        k = wait_key();
        if (k == '1') {
            if (ui_prompt_line("Host:", input_buf, 38, cfg.host) && input_buf[0]) {
                strncpy(cfg.host, input_buf, sizeof(cfg.host) - 1);
                cfg.host[sizeof(cfg.host) - 1] = '\0';
            }
        } else if (k == '2') {
            if (ui_prompt_line("Port:", input_buf, 6, cfg.port) && input_buf[0]) {
                strncpy(cfg.port, input_buf, sizeof(cfg.port) - 1);
                cfg.port[sizeof(cfg.port) - 1] = '\0';
            }
        } else if (k == '3') {
            cfg.iec_device++;
            if (cfg.iec_device > 11) cfg.iec_device = 8;
            play_click();
        } else if (k == '4') {
            cfg.fast_mode = !cfg.fast_mode;
            play_click();
        } else if (k == '5') {
            cfg.sid_enabled = !cfg.sid_enabled;
            if (!cfg.sid_enabled) sid_silence();
            else play_click();
        } else if (k == '6') {
            if (cfg.party_secs == 6) cfg.party_secs = 10;
            else if (cfg.party_secs == 10) cfg.party_secs = 15;
            else if (cfg.party_secs == 15) cfg.party_secs = 25;
            else cfg.party_secs = 6;
            play_click();
        } else if (k == 'w' || k == 'W') {
            show_welcome();
            return;
        } else if (k == 'c' || k == 'C' || k == 0x0D || k == 0x03 || k == '=') {
            return;
        }
    }
}

/* --------------------------------------------------------------------------
 * Card, Art, Search, Rulings & Legalities Fetchers
 * -------------------------------------------------------------------------- */

static void copy_card_id_from_hdr(void) {
    uint8_t i;
    for (i = 0; i < 36; ++i) {
        cur_card_id[i] = cur_hdr.card_id[i];
        if (cur_card_id[i] == '\0') break;
    }
    cur_card_id[36] = '\0';
}

/* Build "/c64/art?id=<uuid>&face=<f>&mode=<split|full>" in PETSCII */
static void build_art_path(uint8_t full_screen) {
    char tmp[24];
    strcpy(req_path, "/c64/art?id=");
    url_append_ascii_id(req_path, sizeof(req_path), cur_card_id);
    sprintf(tmp, "&face=%u&mode=", (unsigned)cur_hdr.face_idx);
    strcat(req_path, tmp);
    strcat(req_path, full_screen ? "full" : "split");
}

static void load_split_art_if_needed(void) {
    int rc;
    uint8_t aborted_k = 0;

    if (cfg.fast_mode || !(cur_hdr.flags & FLAG_HAS_ART) || cur_card_id[0] == '\0') {
        art_loaded_for_split = 0;
        return;
    }

    ui_draw_art_loading_box(cur_hdr.border_color);
    build_art_path(0);
    rc = iec_fetch_art_packet(&cfg, req_path, &cur_art, 0, &aborted_k);

    if (rc == IEC_OK) {
        art_loaded_for_split = 1;
        video_set_art_bg(cur_art.bg_color);
        video_set_txt_bg(cur_hdr.bg_color);
        VIC_BORDER = cur_hdr.border_color;
        video_set_mode(DISP_SPLIT);
        if (cur_hdr.flags & FLAG_IS_SPECIAL) {
            play_chime();
        }
    } else if (rc == IEC_ABORTED) {
        art_loaded_for_split = 0;
        pending_key = aborted_k;
        ui_clear_rows(0, 12, C_DKGREY);
        ui_put_str(5, 8, "(Art skipped - press V)", C_MDGREY, 0);
        video_set_mode(DISP_TEXT_ONLY);
    } else {
        art_loaded_for_split = 0;
        ui_clear_rows(0, 12, C_DKGREY);
        ui_put_str(5, 9, "(Artwork unavailable)", C_MDGREY, 0);
        video_set_mode(DISP_TEXT_ONLY);
    }
}

static void fetch_and_show_card_path(const char* path_petscii, uint8_t keep_existing_art) {
    int rc;

    if (!keep_existing_art) {
        ui_status_banner(" Fetching card from Scryfall... ");
    }

    rc = iec_fetch_text_packet(&cfg, path_petscii, &cur_hdr);
    if (rc != IEC_OK) {
        show_network_error(rc);
        return;
    }

    VIC_BORDER = cur_hdr.border_color;
    video_set_txt_bg(cur_hdr.bg_color);
    copy_card_id_from_hdr();

    if (cur_hdr.pkt_type == PKT_ERROR) {
        cur_view = VIEW_CARD;
        art_loaded_for_split = 0;
        video_set_mode(DISP_TEXT_ONLY);
        play_error();
        return;
    }

    cur_view = VIEW_CARD;

    if (cur_hdr.pkt_type == PKT_CARD_FAST) {
        art_loaded_for_split = 0;
        video_set_mode(DISP_TEXT_ONLY);
        if (cur_hdr.flags & FLAG_IS_SPECIAL) play_chime();
        else play_click();
        return;
    }

    /* SPLIT mode */
    if (keep_existing_art && art_loaded_for_split) {
        video_set_mode(DISP_SPLIT);
        play_click();
    } else {
        load_split_art_if_needed();
    }
}

static void open_card_by_query(const char* query_petscii) {
    strcpy(req_path, "/c64/card?q=");
    url_encode_petscii_append(req_path, sizeof(req_path), query_petscii);
    strcat(req_path, cfg.fast_mode ? "&mode=fast" : "&mode=split");
    fetch_and_show_card_path(req_path, 0);
}

static void open_card_by_id(uint8_t face, uint8_t page, uint8_t keep_art) {
    char tail[40];
    if (cur_card_id[0] == '\0') return;
    strcpy(req_path, "/c64/card?id=");
    url_append_ascii_id(req_path, sizeof(req_path), cur_card_id);
    sprintf(tail, "&face=%u&page=%u&mode=%s",
            (unsigned)face, (unsigned)page, cfg.fast_mode ? "fast" : "split");
    strcat(req_path, tail);
    fetch_and_show_card_path(req_path, keep_art);
}

static void open_random_card(const char* filter_petscii) {
    strcpy(req_path, "/c64/random?");
    if (filter_petscii != 0 && filter_petscii[0] != '\0') {
        strcat(req_path, "q=");
        url_encode_petscii_append(req_path, sizeof(req_path), filter_petscii);
        strcat(req_path, "&");
    }
    strcat(req_path, cfg.fast_mode ? "mode=fast" : "mode=split");
    fetch_and_show_card_path(req_path, 0);
}

static void open_full_screen_art(void) {
    int rc;
    uint8_t aborted_k = 0;

    if (cur_card_id[0] == '\0' || !(cur_hdr.flags & FLAG_HAS_ART)) {
        return;
    }

    cur_view = VIEW_FULL_ART;
    build_art_path(1);
    rc = iec_fetch_art_packet(&cfg, req_path, &cur_art, 1, &aborted_k);

    if (rc == IEC_ABORTED) {
        pending_key = aborted_k;
    } else if (rc != IEC_OK) {
        show_network_error(rc);
        return;
    } else {
        /* Wait for any key while admiring 160x200 Koala art on the 1702! */
        wait_key();
    }

    /* Restore Split or Fast Card View cleanly */
    art_loaded_for_split = 0;
    open_card_by_id(cur_hdr.face_idx, cur_hdr.page, 0);
}

static void open_search(const char* query_petscii, uint8_t page) {
    char tail[20];
    int rc;
    strncpy(cur_search_query, query_petscii, sizeof(cur_search_query) - 1);
    cur_search_query[sizeof(cur_search_query) - 1] = '\0';
    cur_search_page = page;

    ui_status_banner(" Searching Scryfall... ");
    strcpy(req_path, "/c64/search?q=");
    url_encode_petscii_append(req_path, sizeof(req_path), cur_search_query);
    sprintf(tail, "&page=%u", (unsigned)page);
    strcat(req_path, tail);

    rc = iec_fetch_text_packet(&cfg, req_path, &cur_hdr);
    if (rc != IEC_OK) {
        show_network_error(rc);
        return;
    }
    VIC_BORDER = cur_hdr.border_color;
    video_set_txt_bg(cur_hdr.bg_color);
    video_set_mode(DISP_TEXT_ONLY);
    cur_view = VIEW_SEARCH;
    play_click();
}

static void open_search_pick(uint8_t pick) {
    char tail[40];
    strcpy(req_path, "/c64/card?s=");
    url_encode_petscii_append(req_path, sizeof(req_path), cur_search_query);
    sprintf(tail, "&sp=%u&pick=%u&mode=%s",
            (unsigned)cur_search_page, (unsigned)pick,
            cfg.fast_mode ? "fast" : "split");
    strcat(req_path, tail);
    fetch_and_show_card_path(req_path, 0);
}

static void open_rulings(uint8_t page) {
    char tail[20];
    int rc;
    if (cur_card_id[0] == '\0') return;

    ui_status_banner(" Loading official rulings... ");
    strcpy(req_path, "/c64/rulings?id=");
    url_append_ascii_id(req_path, sizeof(req_path), cur_card_id);
    sprintf(tail, "&page=%u", (unsigned)page);
    strcat(req_path, tail);

    rc = iec_fetch_text_packet(&cfg, req_path, &cur_hdr);
    if (rc != IEC_OK) {
        show_network_error(rc);
        return;
    }
    VIC_BORDER = cur_hdr.border_color;
    video_set_txt_bg(cur_hdr.bg_color);
    video_set_mode(DISP_TEXT_ONLY);
    cur_view = VIEW_RULINGS;
    play_click();
}

static void open_legalities(void) {
    int rc;
    if (cur_card_id[0] == '\0') return;

    ui_status_banner(" Loading format legalities... ");
    strcpy(req_path, "/c64/legal?id=");
    url_append_ascii_id(req_path, sizeof(req_path), cur_card_id);

    rc = iec_fetch_text_packet(&cfg, req_path, &cur_hdr);
    if (rc != IEC_OK) {
        show_network_error(rc);
        return;
    }
    VIC_BORDER = cur_hdr.border_color;
    video_set_txt_bg(cur_hdr.bg_color);
    video_set_mode(DISP_TEXT_ONLY);
    cur_view = VIEW_LEGAL;
    play_click();
}

/* Party Mode attract loop using the 60 Hz NTSC jiffy clock ($A1:$A2) */
static void run_party_mode(void) {
    uint16_t start_j;
    uint16_t now_j;
    uint16_t target_j = (uint16_t)cfg.party_secs * 60u;
    uint8_t k;

    if (!ui_prompt_line("Party filter (opt):", party_filter, 48, party_filter)) {
        return;
    }

    while (1) {
        open_random_card(party_filter);
        if (pending_key != 0) {
            /* User aborted art download -> exit Party Mode cleanly */
            k = pending_key;
            pending_key = 0;
            if (k != ' ') return;
        }

        start_j = ((uint16_t)JIFFY_MID << 8) | JIFFY_LO;
        while (1) {
            k = cbm_k_getin();
            if (k != 0) {
                if (k == 0x20) {
                    /* Space skips immediately to next random card */
                    break;
                }
                /* Any other key freezes current card and exits Party Mode */
                play_click();
                return;
            }
            now_j = ((uint16_t)JIFFY_MID << 8) | JIFFY_LO;
            if ((uint16_t)(now_j - start_j) >= target_j) {
                break;
            }
        }
    }
}

/* --------------------------------------------------------------------------
 * Main Loop
 * -------------------------------------------------------------------------- */

int main(void) {
    uint8_t k;

    /* Initialize default configuration */
    strcpy(cfg.host, DEFAULT_HOST);
    strcpy(cfg.port, DEFAULT_PORT);
    cfg.iec_device = DEFAULT_IEC_DEV;
    cfg.fast_mode = 0;
    cfg.sid_enabled = 1;
    cfg.party_secs = 10;

    cur_card_id[0] = '\0';
    cur_search_query[0] = '\0';
    party_filter[0] = '\0';

    sid_init();
    video_init_bank1();
    show_welcome();
    play_chime();

    while (1) {
        k = wait_key();

        /* Search picker digits 1..9 */
        if (cur_view == VIEW_SEARCH && k >= '1' && k <= '9') {
            uint8_t pick = (uint8_t)(k - '0');
            if (pick <= cur_hdr.num_picks) {
                open_search_pick(pick);
            }
            continue;
        }

        switch (k) {
            case 'q':
            case 'Q':
                video_restore_kernal();
                return 0;

            case 'w':
            case 'W':
                play_click();
                show_welcome();
                break;

            case '=':
            case 'm':
            case 'M':
                play_click();
                show_config_menu();
                if (cur_view == VIEW_CARD && cur_card_id[0] != '\0') {
                    open_card_by_id(cur_hdr.face_idx, cur_hdr.page, 0);
                } else {
                    show_welcome();
                }
                break;

            case 'g':
            case 'G':
            case '/':
                if (ui_prompt_line("Card:", input_buf, 54, "") && input_buf[0]) {
                    open_card_by_query(input_buf);
                } else if (cur_view == VIEW_CARD && art_loaded_for_split) {
                    video_set_mode(DISP_SPLIT);
                }
                break;

            case 's':
            case 'S':
                if (ui_prompt_line("Search:", input_buf, 54, cur_search_query) && input_buf[0]) {
                    open_search(input_buf, 1);
                } else if (cur_view == VIEW_CARD && art_loaded_for_split) {
                    video_set_mode(DISP_SPLIT);
                }
                break;

            case 'r':
            case 'R':
                open_random_card("");
                break;

            case '!':
                run_party_mode();
                break;

            case 'v':
            case 'V':
                if (cur_card_id[0] != '\0') {
                    open_full_screen_art();
                }
                break;

            case 'a':
            case 'A':
                cfg.fast_mode = !cfg.fast_mode;
                play_click();
                if (cur_view == VIEW_CARD && cur_card_id[0] != '\0') {
                    open_card_by_id(cur_hdr.face_idx, cur_hdr.page, 0);
                } else if (cur_view == VIEW_WELCOME) {
                    show_welcome();
                }
                break;

            case 'f':
            case 'F':
                if (cur_view == VIEW_CARD && (cur_hdr.flags & FLAG_IS_DFC)) {
                    open_card_by_id((uint8_t)(cur_hdr.face_idx ^ 1u), 1, 0);
                }
                break;

            case 'c':
            case 'C':
                if (cur_card_id[0] != '\0') {
                    open_card_by_id(cur_hdr.face_idx, 1, 0);
                }
                break;

            case 'u':
            case 'U':
                if (cur_card_id[0] != '\0') {
                    open_rulings(1);
                }
                break;

            case 'l':
            case 'L':
                if (cur_card_id[0] != '\0') {
                    open_legalities();
                }
                break;

            case 'n':
            case 'N':
            case ' ':
                if (cur_hdr.page < cur_hdr.total_pages) {
                    uint8_t nxt = (uint8_t)(cur_hdr.page + 1);
                    if (cur_view == VIEW_CARD) {
                        open_card_by_id(cur_hdr.face_idx, nxt, 1);
                    } else if (cur_view == VIEW_SEARCH) {
                        open_search(cur_search_query, nxt);
                    } else if (cur_view == VIEW_RULINGS) {
                        open_rulings(nxt);
                    }
                }
                break;

            case 'p':
            case 'P':
            case 'b':
            case 'B':
                if (cur_hdr.page > 1) {
                    uint8_t prv = (uint8_t)(cur_hdr.page - 1);
                    if (cur_view == VIEW_CARD) {
                        open_card_by_id(cur_hdr.face_idx, prv, 1);
                    } else if (cur_view == VIEW_SEARCH) {
                        open_search(cur_search_query, prv);
                    } else if (cur_view == VIEW_RULINGS) {
                        open_rulings(prv);
                    }
                }
                break;

            default:
                break;
        }
    }
    return 0;
}
