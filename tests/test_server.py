"""Unit tests for the C64 MTG companion server, art quantizer, RLE codec, and protocol."""

from __future__ import annotations

import http.client
import io
import json
import struct
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from c64.tools.gen_charset import build_charset_bytes
from server.app import Mtg64Service, make_handler
from server.c64_art import (
    decode_vic_multicolor,
    quantize_to_vic_multicolor,
    rle_decode,
    rle_encode,
)
from server.c64_proto import (
    ART_MODE_FULL,
    ART_MODE_SPLIT,
    FLAG_HAS_ART,
    FLAG_IS_DFC,
    FLAG_IS_SPECIAL,
    GLYPH_B,
    GLYPH_PIP_0,
    GLYPH_T,
    MAGIC_ART,
    MAGIC_TEXT,
    PKT_CARD_FAST,
    PKT_CARD_SPLIT,
    PKT_TEXT_FULL,
    build_art_packet,
    build_card_packet,
    build_legalities_packet,
    build_rulings_packet,
    build_search_packet,
    render_split_preview_png,
    text_to_cells,
)
from server.scryfall import CardCache

SAMPLE_CARD = {
    "id": "d7bc710a-0e3f-4b5a-9e87-123456789abc",
    "name": "Diabolic Intent",
    "mana_cost": "{1}{B}",
    "cmc": 2.0,
    "type_line": "Sorcery",
    "oracle_text": (
        "As an additional cost to cast this spell, sacrifice a creature.\n"
        "Search your library for a card, put that card into your hand, then shuffle."
    ),
    "flavor_text": "Gix pierced his disciples' minds and savored their experiences.",
    "colors": ["B"],
    "color_identity": ["B"],
    "rarity": "rare",
    "set": "bro",
    "set_name": "The Brothers' War",
    "collector_number": "89",
    "artist": "Dan Murayama Scott",
    "released_at": "2022-11-18",
    "edhrec_rank": 342,
    "prices": {"usd": "16.90", "usd_foil": "17.34", "eur": "14.20"},
    "legalities": {
        "commander": "legal",
        "modern": "legal",
        "legacy": "legal",
        "vintage": "legal",
        "standard": "not_legal",
    },
    "image_uris": {
        "art_crop": "https://cards.scryfall.io/art_crop/front/d/7/sample.jpg",
    },
}

SAMPLE_DFC = {
    "id": "11111111-2222-3333-4444-555555555555",
    "name": "Delver of Secrets // Insectile Aberration",
    "cmc": 1.0,
    "color_identity": ["U"],
    "rarity": "common",
    "set": "isd",
    "collector_number": "51",
    "legalities": {"commander": "legal"},
    "prices": {"usd": "1.25"},
    "card_faces": [
        {
            "name": "Delver of Secrets",
            "mana_cost": "{U}",
            "type_line": "Creature — Human Wizard",
            "oracle_text": "At the beginning of your upkeep, look at the top card of your library.",
            "power": "1",
            "toughness": "1",
            "colors": ["U"],
            "image_uris": {"art_crop": "https://cards.scryfall.io/art_crop/front/delver.jpg"},
        },
        {
            "name": "Insectile Aberration",
            "mana_cost": "",
            "type_line": "Creature — Human Insect",
            "oracle_text": "Flying",
            "power": "3",
            "toughness": "2",
            "colors": ["U"],
            "image_uris": {"art_crop": "https://cards.scryfall.io/art_crop/back/delver.jpg"},
        },
    ],
}


def _make_test_jpeg(w: int = 320, h: int = 234) -> bytes:
    """Create a rich synthetic gradient + shapes test image (1.37:1 MTG art_crop aspect)."""
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            r = int((x / max(1, w - 1)) * 255)
            g = int((y / max(1, h - 1)) * 200)
            b = int(((w - x) / max(1, w - 1)) * 230)
            if (x - w // 2) ** 2 + (y - h // 2) ** 2 < 2400:
                r, g, b = 240, 220, 90
            px[x, y] = (r, g, b)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _split_rle_streams(buf: bytes, count: int) -> list[bytes]:
    """Walk `count` consecutive 0x00-terminated RLE streams and decode each."""
    out = []
    pos = 0
    for _ in range(count):
        start = pos
        while pos < len(buf):
            tok = buf[pos]
            pos += 1
            if tok == 0x00:
                break
            if tok & 0x80:
                pos += 1
            else:
                pos += tok
        out.append(rle_decode(buf[start:pos]))
    return out


class TestRleCodec(unittest.TestCase):
    def test_roundtrip_varied_patterns(self) -> None:
        samples = [
            b"",
            b"\x00",
            b"\x00" * 1000,
            bytes(range(256)),
            b"AB" * 80 + b"\xFF" * 300 + b"XYZ" + b"\x00" * 5,
            bytes((i * 37) % 256 for i in range(4096)),
        ]
        for data in samples:
            enc = rle_encode(data)
            self.assertEqual(enc[-1], 0x00)
            self.assertEqual(rle_decode(enc), data)

    def test_compresses_runs_well(self) -> None:
        raw = b"\x00" * 1000 + b"\xAA" * 500
        enc = rle_encode(raw)
        self.assertLess(len(enc), 40)
        self.assertEqual(rle_decode(enc), raw)


class TestCharsetAndMana(unittest.TestCase):
    def test_charset_exact_size(self) -> None:
        cs = build_charset_bytes()
        self.assertEqual(len(cs), 2048)
        # Reverse video of 'A' (0x41) at 0xC1 should be exact bitwise inverse
        a_glyph = cs[0x41 * 8 : 0x42 * 8]
        rev_a = cs[0xC1 * 8 : 0xC2 * 8]
        self.assertEqual(rev_a, bytes((~b) & 0xFF for b in a_glyph))

    def test_mana_glyph_expansion(self) -> None:
        cells = text_to_cells("{1}{B} {T}", expand_mana=True)
        codes = [c for c, _ in cells]
        self.assertEqual(codes, [GLYPH_PIP_0 + 1, GLYPH_B, ord(" "), GLYPH_T])


class TestVicArtConverter(unittest.TestCase):
    def test_split_and_full_quantize_and_pack(self) -> None:
        jpg = _make_test_jpeg()

        split_art = quantize_to_vic_multicolor(jpg, rows=12, art_cols=28, frame_color=4)
        self.assertEqual(len(split_art.bitmap), 12 * 40 * 8)
        self.assertEqual(len(split_art.screen_ram), 12 * 40)
        self.assertEqual(len(split_art.color_ram), 12 * 40)

        pkt_split = build_art_packet(split_art, border_color=4, mode="split")
        self.assertEqual(pkt_split[:4], MAGIC_ART)
        self.assertEqual(pkt_split[5], ART_MODE_SPLIT)
        self.assertEqual(pkt_split[9], 12)
        sr, cr, bm = _split_rle_streams(pkt_split[16:], 3)
        self.assertEqual(sr, split_art.screen_ram)
        self.assertEqual(cr, split_art.color_ram)
        self.assertEqual(bm, split_art.bitmap)

        full_art = quantize_to_vic_multicolor(jpg, rows=25, art_cols=40)
        self.assertEqual(len(full_art.bitmap), 8000)
        self.assertEqual(len(full_art.to_koala_bytes()), 10003)

        pkt_full = build_art_packet(full_art, border_color=6, mode="full")
        self.assertEqual(pkt_full[5], ART_MODE_FULL)
        sr2, cr2, bm2 = _split_rle_streams(pkt_full[16:], 3)
        self.assertEqual(len(bm2), 8000)
        self.assertEqual(sr2, full_art.screen_ram)
        self.assertEqual(cr2, full_art.color_ram)

        # Decode preview image back cleanly
        decoded = decode_vic_multicolor(
            full_art.bitmap, full_art.screen_ram, full_art.color_ram, full_art.bg_color, 40, 25
        )
        self.assertEqual(decoded.size, (160, 200))


class TestProtocolPackets(unittest.TestCase):
    def test_split_and_fast_card_packets(self) -> None:
        pkt_split, canvas_split, border, bg = build_card_packet(SAMPLE_CARD, mode="split")
        self.assertEqual(pkt_split[:4], MAGIC_TEXT)
        self.assertEqual(pkt_split[5], PKT_CARD_SPLIT)
        self.assertEqual(pkt_split[12], 12)  # start_row
        self.assertEqual(pkt_split[13], 13)  # num_rows
        self.assertTrue(pkt_split[8] & FLAG_HAS_ART)
        self.assertTrue(pkt_split[8] & FLAG_IS_SPECIAL)
        cid = pkt_split[16:52].decode("ascii").rstrip("\x00")
        self.assertEqual(cid, SAMPLE_CARD["id"])

        scr, clr = _split_rle_streams(pkt_split[64:], 2)
        self.assertEqual(len(scr), 13 * 40)
        self.assertEqual(len(clr), 13 * 40)

        pkt_fast, canvas_fast, _, _ = build_card_packet(SAMPLE_CARD, mode="fast")
        self.assertEqual(pkt_fast[5], PKT_CARD_FAST)
        self.assertEqual(pkt_fast[12], 0)
        self.assertEqual(pkt_fast[13], 25)
        scr_f, clr_f = _split_rle_streams(pkt_fast[64:], 2)
        self.assertEqual(len(scr_f), 1000)
        self.assertEqual(len(clr_f), 1000)

        # Render preview PNGs for both split and fast
        art = quantize_to_vic_multicolor(_make_test_jpeg(), rows=12, art_cols=28)
        png_split = render_split_preview_png(art, canvas_split, border, bg, scale=1)
        self.assertTrue(png_split.startswith(b"\x89PNG"))
        png_fast = render_split_preview_png(None, canvas_fast, border, bg, scale=1)
        self.assertTrue(png_fast.startswith(b"\x89PNG"))

    def test_dfc_search_rulings_legalities(self) -> None:
        pkt_dfc, _, _, _ = build_card_packet(SAMPLE_DFC, face_idx=1, mode="split")
        self.assertTrue(pkt_dfc[8] & FLAG_IS_DFC)
        self.assertEqual(pkt_dfc[11], 1)

        pkt_s, _ = build_search_packet("diabolic", [SAMPLE_CARD, SAMPLE_DFC], page=1, total_cards=2)
        self.assertEqual(pkt_s[5], PKT_TEXT_FULL)
        self.assertEqual(pkt_s[14], 2)

        pkt_r, _ = build_rulings_packet(
            SAMPLE_CARD,
            [{"published_at": "2022-10-14", "comment": "You must sacrifice exactly one creature."}],
        )
        self.assertEqual(pkt_r[5], PKT_TEXT_FULL)

        pkt_l, _ = build_legalities_packet(SAMPLE_CARD)
        self.assertEqual(pkt_l[5], PKT_TEXT_FULL)

    def test_cache_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = CardCache(root=Path(td))
            cache.put_card(SAMPLE_CARD, query="diabolic intent")
            got = cache.get_card_by_query("diabolic intent")
            self.assertIsNotNone(got)
            self.assertEqual(got["name"], "Diabolic Intent")
            cache.put_c64_art("k1", b"MTGAtest")
            self.assertEqual(cache.get_c64_art("k1"), b"MTGAtest")


class TestHttpEndpoints(unittest.TestCase):
    def test_end_to_end_offline_http_server(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            service = Mtg64Service(cache_dir=root, offline=True)
            service.cache.put_card(SAMPLE_CARD, query="diabolic intent")
            service.cache.put_card(SAMPLE_DFC, query="delver of secrets")
            service.cache.put_rulings(
                SAMPLE_CARD["id"],
                [{"published_at": "2022-10-14", "comment": "Sacrifice is an additional cost."}],
            )
            art_url = SAMPLE_CARD["image_uris"]["art_crop"]
            service.cache.put_raw_art(art_url, _make_test_jpeg())

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                def _req(method: str, path: str) -> tuple[int, int, bytes]:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request(method, path)
                        resp = conn.getresponse()
                        body = resp.read()
                        clen = int(resp.getheader("Content-Length", "0"))
                        return resp.status, clen, body
                    finally:
                        conn.close()

                def _get(path: str) -> bytes:
                    status, _, body = _req("GET", path)
                    self.assertEqual(status, 200, f"GET {path} -> {status}: {body!r}")
                    return body

                health = json.loads(_get("/health").decode("utf-8"))
                self.assertEqual(health["service"], "c64-mtg-card-lookup")
                self.assertEqual(health["cache"]["cards"], 2)

                # Meatloaf always sends HEAD before GET; verify exact Content-Length parity
                h_status, h_len, h_body = _req("HEAD", "/c64/card?q=diabolic+intent&mode=split")
                self.assertEqual(h_status, 200)
                self.assertEqual(h_body, b"")
                pkt = _get("/c64/card?q=diabolic+intent&mode=split")
                self.assertEqual(h_len, len(pkt))
                self.assertEqual(pkt[:4], MAGIC_TEXT)
                self.assertEqual(pkt[5], PKT_CARD_SPLIT)

                # Verify HEAD + GET /c64/random returns identical length & payload
                rh_status, rh_len, _ = _req("HEAD", "/c64/random?mode=split")
                self.assertEqual(rh_status, 200)
                rpkt_rand = _get("/c64/random?mode=split")
                self.assertEqual(rh_len, len(rpkt_rand))

                # Slash-delimited Meatloaf routes (zero '?' wildcards)
                pkt_sl = _get("/c64/card/q/split/diabolic+intent")
                self.assertEqual(pkt_sl[:4], MAGIC_TEXT)
                self.assertEqual(pkt_sl[5], PKT_CARD_SPLIT)

                pkt_sl_rand_h, pkt_sl_rand_len, _ = _req("HEAD", "/c64/random/split")
                self.assertEqual(pkt_sl_rand_h, 200)
                pkt_sl_rand = _get("/c64/random/split")
                self.assertEqual(pkt_sl_rand_len, len(pkt_sl_rand))

                apkt_sl = _get(f"/c64/art/split/0/{SAMPLE_CARD['id']}")
                self.assertEqual(apkt_sl[:4], MAGIC_ART)
                self.assertEqual(apkt_sl[5], ART_MODE_SPLIT)

                spkt_sl = _get("/c64/search/1/delver")
                self.assertEqual(spkt_sl[:4], MAGIC_TEXT)
                self.assertEqual(spkt_sl[14], 1)

                ppkt_sl = _get("/c64/pick/fast/1/1/delver")
                self.assertEqual(ppkt_sl[:4], MAGIC_TEXT)
                self.assertEqual(ppkt_sl[5], PKT_CARD_FAST)

                rpkt_sl = _get(f"/c64/rulings/1/{SAMPLE_CARD['id']}")
                self.assertEqual(rpkt_sl[:4], MAGIC_TEXT)

                lpkt_sl = _get(f"/c64/legal/{SAMPLE_CARD['id']}")
                self.assertEqual(lpkt_sl[:4], MAGIC_TEXT)

                # Uppercase PETSCII-style paths & query keys must also work
                pkt_up = _get("/C64/CARD?Q=DIABOLIC+INTENT&MODE=SPLIT")
                self.assertEqual(pkt_up[:4], MAGIC_TEXT)
                self.assertEqual(pkt_up[5], PKT_CARD_SPLIT)

                pkt_f = _get("/c64/card?q=diabolic+intent&mode=fast")
                self.assertEqual(pkt_f[:4], MAGIC_TEXT)
                self.assertEqual(pkt_f[5], PKT_CARD_FAST)

                apkt = _get(f"/c64/art?id={SAMPLE_CARD['id']}&mode=split")
                self.assertEqual(apkt[:4], MAGIC_ART)
                self.assertEqual(apkt[5], ART_MODE_SPLIT)

                afull = _get(f"/c64/art?id={SAMPLE_CARD['id']}&mode=full")
                self.assertEqual(afull[:4], MAGIC_ART)
                self.assertEqual(afull[5], ART_MODE_FULL)

                spkt = _get("/c64/search?q=delver")
                self.assertEqual(spkt[:4], MAGIC_TEXT)
                self.assertEqual(spkt[14], 1)

                rpkt = _get(f"/c64/rulings?id={SAMPLE_CARD['id']}")
                self.assertEqual(rpkt[:4], MAGIC_TEXT)

                lpkt = _get(f"/c64/legal?id={SAMPLE_CARD['id']}")
                self.assertEqual(lpkt[:4], MAGIC_TEXT)

                for preview_ep in ("/preview/split.png", "/preview/full.png", "/preview/fast.png"):
                    png = _get(f"{preview_ep}?q=diabolic+intent")
                    self.assertTrue(png.startswith(b"\x89PNG"))

                cs_html = _get("/cheatsheet")
                self.assertIn(b"C64 MTG Lookup", cs_html)
                cs_png = _get("/cheatsheet.png")
                self.assertTrue(cs_png.startswith(b"\x89PNG"))
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
