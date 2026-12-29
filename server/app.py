#!/usr/bin/env python3
"""Companion HTTP Server for Commodore 64 MTG Card Lookup (mtg64).

Runs on a Proxmox Debian LXC (or any Linux host / Pi) and serves:
  - /c64/card      : Split or Fast-Fallback binary card packet (MAGIC 'MTG6')
  - /c64/art       : RLE VIC-II multicolor bitmap packet (MAGIC 'MTGA')
  - /c64/random    : Random card (optional Scryfall filter `q=`)
  - /c64/search    : Numbered Scryfall search picker (1-9 per page)
  - /c64/rulings   : Official card rulings (paginated)
  - /c64/legal     : Format legalities, prices, set & artist info
  - /mtg64.prg     : Serves the compiled C64 .prg right over Meatloaf HTTP!
  - /preview       : Live browser preview showing exact C64 Split, Full Art & Fast renders
  - /health        : JSON status & cache statistics
"""

from __future__ import annotations

import argparse
import html
import json
import os
import random
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import VERSION
from .c64_art import VicArtResult, quantize_to_vic_multicolor
from .c64_proto import (
    COLOR_THEMES,
    build_art_packet,
    build_card_packet,
    build_error_packet,
    build_legalities_packet,
    build_rulings_packet,
    build_search_packet,
    render_split_preview_png,
)
from .scryfall import (
    CardCache,
    ScryfallClient,
    ScryfallError,
    card_color_bucket,
    extract_faces,
    get_art_crop_url,
    to_ascii,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PRG_PATH = REPO_ROOT / "c64" / "build" / "mtg64.prg"


class Mtg64Service:
    """Stateful service wrapper coordinating Scryfall, disk cache, and C64 art rendering."""

    def __init__(self, cache_dir: Optional[Path] = None, prg_path: Optional[Path] = None,
                 offline: bool = False):
        self.client = ScryfallClient()
        self.cache = CardCache(root=cache_dir)
        self.prg_path = prg_path or DEFAULT_PRG_PATH
        self.offline = offline
        # Short-lived in-memory search result cache so /c64/card?s=...&pick=N is instant
        self._search_cache: Dict[str, List[Dict[str, Any]]] = {}
        # Stash HEAD /c64/random responses briefly so Meatloaf's immediate GET gets identical bytes/length
        self._pending_random: Dict[Tuple[str, str, str], Tuple[float, bytes]] = {}

    def resolve_card(
        self,
        query: Optional[str] = None,
        card_id: Optional[str] = None,
        search_query: Optional[str] = None,
        search_page: int = 1,
        pick: Optional[int] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        """Resolve a card by UUID, search pick, or fuzzy name. Returns (card, is_offline)."""
        if search_query and pick is not None:
            cards, _ = self.run_search(search_query, page=search_page)
            page_cards = cards[(search_page - 1) * 9 : search_page * 9]
            if 1 <= pick <= len(page_cards):
                card = page_cards[pick - 1]
                self.cache.put_card(card)
                return card, False
            raise ScryfallError(f"Search pick #{pick} out of range.", status=404)

        if card_id:
            cached = self.cache.get_card_by_id(card_id, allow_stale=self.offline)
            if cached is not None:
                return cached, self.offline
            if self.offline:
                raise ScryfallError("Card not in offline cache.", status=404)
            try:
                card = self.client.card_by_id(card_id)
                self.cache.put_card(card)
                return card, False
            except ScryfallError as exc:
                stale = self.cache.get_card_by_id(card_id, allow_stale=True)
                if stale is not None and exc.network:
                    return stale, True
                raise

        q = (query or "").strip()
        if not q:
            return self.get_random_card()

        cached = self.cache.get_card_by_query(q, allow_stale=self.offline)
        if cached is not None:
            return cached, self.offline
        if self.offline:
            raise ScryfallError(f"'{q}' not found in offline cache.", status=404)

        try:
            card = self.client.named_fuzzy(q)
            self.cache.put_card(card, query=q)
            return card, False
        except ScryfallError as exc:
            if exc.network:
                stale = self.cache.get_card_by_query(q, allow_stale=True)
                if stale is not None:
                    return stale, True
            raise

    def get_random_card(self, query: Optional[str] = None) -> Tuple[Dict[str, Any], bool]:
        if not self.offline:
            try:
                card = self.client.random_card(query=query or None)
                self.cache.put_card(card)
                return card, False
            except ScryfallError as exc:
                if not exc.network:
                    raise
        # Offline / network-down fallback: pick from cached cards
        cached = self.cache.list_all_cached()
        if not cached:
            raise ScryfallError("Offline and no cards cached yet.", status=503, network=True)
        return random.choice(cached), True

    def run_search(self, query: str, page: int = 1) -> Tuple[List[Dict[str, Any]], int]:
        q = query.strip()
        if not q:
            raise ScryfallError("Empty search query.", status=400)
        if q in self._search_cache:
            cards = self._search_cache[q]
            return cards, len(cards)
        if self.offline:
            hits = self.cache.search_offline(q)
            if not hits:
                raise ScryfallError(f"No offline matches for '{q}'.", status=404)
            self._search_cache[q] = hits
            return hits, len(hits)

        try:
            data = self.client.search_cards(q, page=1)
            cards = list(data.get("data", []))
            total = int(data.get("total_cards", len(cards)))
            if len(self._search_cache) > 32:
                self._search_cache.clear()
            self._search_cache[q] = cards
            return cards, total
        except ScryfallError as exc:
            if exc.network:
                hits = self.cache.search_offline(q)
                if hits:
                    return hits, len(hits)
            raise

    def get_rulings(self, card: Dict[str, Any]) -> List[Dict[str, Any]]:
        cid = str(card.get("id", ""))
        cached = self.cache.get_rulings(cid, allow_stale=self.offline)
        if cached is not None:
            return cached
        if self.offline:
            return []
        try:
            rulings = self.client.fetch_rulings(card)
            self.cache.put_rulings(cid, rulings)
            return rulings
        except ScryfallError:
            return self.cache.get_rulings(cid, allow_stale=True) or []

    def get_vic_art(self, card: Dict[str, Any], face_idx: int = 0,
                    mode: str = "split") -> Tuple[VicArtResult, int]:
        """Fetch & quantize card `art_crop` into VIC-II multicolor data (with disk cache)."""
        faces = extract_faces(card)
        face_idx = face_idx % len(faces)
        face = faces[face_idx]
        bucket = card_color_bucket(card, face)
        border_color, _, accent_color = COLOR_THEMES.get(bucket, COLOR_THEMES["C"])

        art_url = get_art_crop_url(card, face_idx)
        if not art_url:
            raise ScryfallError("Card has no artwork image URL.", status=404)

        raw = self.cache.get_raw_art(art_url)
        if raw is None:
            if self.offline:
                raise ScryfallError("Artwork not cached offline.", status=404)
            status, body, _ = self.client.fetch_bytes(art_url, accept="image/*")
            if status >= 400 or not body:
                raise ScryfallError(f"Art download failed (HTTP {status}).", status=status)
            raw = body
            self.cache.put_raw_art(art_url, raw)

        rows = 25 if mode == "full" else 12
        art_cols = 40 if mode == "full" else 28
        vic = quantize_to_vic_multicolor(
            raw,
            rows=rows,
            art_cols=art_cols,
            frame_color=accent_color,
        )
        return vic, border_color

    def get_art_packet_bytes(self, card: Dict[str, Any], face_idx: int = 0,
                             mode: str = "split") -> bytes:
        art_url = get_art_crop_url(card, face_idx)
        cache_key = f"v1|{mode}|{art_url}"
        cached = self.cache.get_c64_art(cache_key)
        if cached is not None:
            return cached
        vic, border_color = self.get_vic_art(card, face_idx=face_idx, mode=mode)
        pkt = build_art_packet(vic, border_color=border_color, mode=mode)
        self.cache.put_c64_art(cache_key, pkt)
        return pkt


def _int_param(params: Dict[str, List[str]], key: str, default: int) -> int:
    try:
        return int(params.get(key, [str(default)])[0])
    except (TypeError, ValueError):
        return default


def _str_param(params: Dict[str, List[str]], key: str, default: str = "") -> str:
    vals = params.get(key)
    return vals[0] if vals else default


def _parse_c64_route(raw_path: str, params: Dict[str, List[str]]) -> Tuple[str, Dict[str, List[str]]]:
    """Normalize both query-string and slash-delimited Meatloaf C64 routes.

    Slash-delimited paths avoid '?' / '&' / '=' characters that Commodore DOS
    and older Meatloaf firmware can treat as wildcards during OPEN.
    """
    low = (raw_path.rstrip("/") or "/").lower()
    if not low.startswith("/c64/"):
        return low, params

    parts = [p for p in raw_path.strip("/").split("/") if p != ""]
    if len(parts) < 2:
        return low, params

    ep = parts[1].lower()
    merged = dict(params)

    if ep == "random" and len(parts) >= 3:
        merged["mode"] = [parts[2].lower()]
        if len(parts) >= 4:
            merged["q"] = [urllib.parse.unquote_plus("/".join(parts[3:]))]
        return "/c64/random", merged

    if ep == "card" and len(parts) >= 5 and parts[2].lower() == "q":
        merged["mode"] = [parts[3].lower()]
        merged["q"] = [urllib.parse.unquote_plus("/".join(parts[4:]))]
        return "/c64/card", merged

    if ep == "card" and len(parts) >= 7 and parts[2].lower() == "id":
        merged["mode"] = [parts[3].lower()]
        merged["face"] = [parts[4]]
        merged["page"] = [parts[5]]
        merged["id"] = [urllib.parse.unquote_plus(parts[6])]
        return "/c64/card", merged

    if ep == "art" and len(parts) >= 5:
        merged["mode"] = [parts[2].lower()]
        merged["face"] = [parts[3]]
        merged["id"] = [urllib.parse.unquote_plus(parts[4])]
        return "/c64/art", merged

    if ep == "search" and len(parts) >= 4:
        merged["page"] = [parts[2]]
        merged["q"] = [urllib.parse.unquote_plus("/".join(parts[3:]))]
        return "/c64/search", merged

    if ep == "pick" and len(parts) >= 6:
        merged["mode"] = [parts[2].lower()]
        merged["sp"] = [parts[3]]
        merged["pick"] = [parts[4]]
        merged["s"] = [urllib.parse.unquote_plus("/".join(parts[5:]))]
        return "/c64/card", merged

    if ep == "rulings" and len(parts) >= 4:
        merged["page"] = [parts[2]]
        merged["id"] = [urllib.parse.unquote_plus(parts[3])]
        return "/c64/rulings", merged

    if ep == "legal" and len(parts) >= 3:
        merged["id"] = [urllib.parse.unquote_plus(parts[2])]
        return "/c64/legal", merged

    return low, merged


def make_handler(service: Mtg64Service):
    class Mtg64Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[mtg64] {self.address_string()} - {fmt % args}", flush=True)

        def _send_bytes(self, status: int, content_type: str, data: bytes,
                        send_body: bool = True) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            if send_body:
                self.wfile.write(data)

        def _send_c64_error(self, title: str, msg: str, status: int = 200,
                            send_body: bool = True) -> None:
            # Always return 200 to Meatloaf IEC clients so C64 displays the nice error screen
            pkt, _ = build_error_packet(title, msg)
            self._send_bytes(status, "application/octet-stream", pkt, send_body=send_body)

        def do_HEAD(self) -> None:
            self._handle_request(send_body=False)

        def do_GET(self) -> None:
            self._handle_request(send_body=True)

        def _handle_request(self, send_body: bool = True) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            raw_params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            params = {k.lower(): v for k, v in raw_params.items()}
            path, params = _parse_c64_route(parsed.path, params)

            try:
                if path == "/health":
                    payload = {
                        "service": "c64-mtg-card-lookup",
                        "version": VERSION,
                        "offline": service.offline,
                        "prg_ready": service.prg_path.exists(),
                        "cache": service.cache.stats(),
                    }
                    self._send_bytes(
                        200,
                        "application/json",
                        json.dumps(payload, indent=2).encode("utf-8"),
                        send_body=send_body,
                    )
                    return

                if path in ("/mtg64.prg", "/m.prg"):
                    if not service.prg_path.exists():
                        self._send_bytes(
                            404,
                            "text/plain",
                            b"mtg64.prg not built yet. Run `make` inside c64/ first.\n",
                            send_body=send_body,
                        )
                        return
                    self._send_bytes(
                        200,
                        "application/octet-stream",
                        service.prg_path.read_bytes(),
                        send_body=send_body,
                    )
                    return

                if path == "/c64/card":
                    q = _str_param(params, "q")
                    cid = _str_param(params, "id")
                    sq = _str_param(params, "s")
                    sp = _int_param(params, "sp", 1)
                    pick_raw = _str_param(params, "pick")
                    pick = int(pick_raw) if pick_raw.isdigit() else None
                    face = _int_param(params, "face", 0)
                    page = _int_param(params, "page", 1)
                    mode = _str_param(params, "mode", "split").lower()
                    if mode not in ("split", "fast"):
                        mode = "split"

                    card, is_off = service.resolve_card(
                        query=q or None,
                        card_id=cid or None,
                        search_query=sq or None,
                        search_page=sp,
                        pick=pick,
                    )
                    pkt, _, _, _ = build_card_packet(
                        card, face_idx=face, page=page, mode=mode, offline=is_off
                    )
                    self._send_bytes(200, "application/octet-stream", pkt, send_body=send_body)
                    return

                if path == "/c64/random":
                    q = _str_param(params, "q")
                    mode = _str_param(params, "mode", "split").lower()
                    if mode not in ("split", "fast"):
                        mode = "split"
                    rkey = (self.client_address[0], q, mode)
                    now = time.monotonic()
                    if send_body and rkey in service._pending_random:
                        ts, stashed_pkt = service._pending_random.pop(rkey)
                        if (now - ts) <= 15.0:
                            self._send_bytes(200, "application/octet-stream", stashed_pkt, send_body=True)
                            return
                    card, is_off = service.get_random_card(query=q or None)
                    pkt, _, _, _ = build_card_packet(
                        card, face_idx=0, page=1, mode=mode, offline=is_off
                    )
                    if not send_body:
                        service._pending_random[rkey] = (now, pkt)
                    self._send_bytes(200, "application/octet-stream", pkt, send_body=send_body)
                    return

                if path == "/c64/art":
                    cid = _str_param(params, "id")
                    q = _str_param(params, "q")
                    face = _int_param(params, "face", 0)
                    mode = _str_param(params, "mode", "split").lower()
                    if mode not in ("split", "full"):
                        mode = "split"
                    card, _ = service.resolve_card(query=q or None, card_id=cid or None)
                    pkt = service.get_art_packet_bytes(card, face_idx=face, mode=mode)
                    self._send_bytes(200, "application/octet-stream", pkt, send_body=send_body)
                    return

                if path == "/c64/search":
                    q = _str_param(params, "q")
                    page = _int_param(params, "page", 1)
                    cards, total = service.run_search(q, page=page)
                    pkt, _ = build_search_packet(q, cards, page=page, total_cards=total)
                    self._send_bytes(200, "application/octet-stream", pkt, send_body=send_body)
                    return

                if path == "/c64/rulings":
                    cid = _str_param(params, "id")
                    q = _str_param(params, "q")
                    page = _int_param(params, "page", 1)
                    card, _ = service.resolve_card(query=q or None, card_id=cid or None)
                    rulings = service.get_rulings(card)
                    pkt, _ = build_rulings_packet(card, rulings, page=page)
                    self._send_bytes(200, "application/octet-stream", pkt, send_body=send_body)
                    return

                if path == "/c64/legal":
                    cid = _str_param(params, "id")
                    q = _str_param(params, "q")
                    card, _ = service.resolve_card(query=q or None, card_id=cid or None)
                    pkt, _ = build_legalities_packet(card)
                    self._send_bytes(200, "application/octet-stream", pkt, send_body=send_body)
                    return

                if path == "/cheatsheet":
                    cpath = REPO_ROOT / "docs" / "cheatsheet.html"
                    if not cpath.exists():
                        self._send_bytes(404, "text/plain", b"cheatsheet.html not found\n", send_body=send_body)
                        return
                    self._send_bytes(200, "text/html; charset=utf-8", cpath.read_bytes(), send_body=send_body)
                    return

                if path == "/cheatsheet.png":
                    ppath = REPO_ROOT / "docs" / "cheatsheet.png"
                    if not ppath.exists():
                        self._send_bytes(404, "text/plain", b"cheatsheet.png not found\n", send_body=send_body)
                        return
                    self._send_bytes(200, "image/png", ppath.read_bytes(), send_body=send_body)
                    return

                if path in ("/", "/preview"):
                    q = _str_param(params, "q", "Diabolic Intent")
                    face = _int_param(params, "face", 0)
                    page = _int_param(params, "page", 1)
                    self._serve_preview_html(q, face, page, send_body=send_body)
                    return

                if path == "/preview/split.png":
                    q = _str_param(params, "q", "Diabolic Intent")
                    face = _int_param(params, "face", 0)
                    page = _int_param(params, "page", 1)
                    card, is_off = service.resolve_card(query=q)
                    _, canvas, border, bg = build_card_packet(
                        card, face_idx=face, page=page, mode="split", offline=is_off
                    )
                    vic, _ = service.get_vic_art(card, face_idx=face, mode="split")
                    png = render_split_preview_png(vic, canvas, border_color=border, bg_color=bg, scale=2)
                    self._send_bytes(200, "image/png", png, send_body=send_body)
                    return

                if path == "/preview/fast.png":
                    q = _str_param(params, "q", "Diabolic Intent")
                    face = _int_param(params, "face", 0)
                    page = _int_param(params, "page", 1)
                    card, is_off = service.resolve_card(query=q)
                    _, canvas, border, bg = build_card_packet(
                        card, face_idx=face, page=page, mode="fast", offline=is_off
                    )
                    png = render_split_preview_png(None, canvas, border_color=border, bg_color=bg, scale=2)
                    self._send_bytes(200, "image/png", png, send_body=send_body)
                    return

                if path == "/preview/full.png":
                    q = _str_param(params, "q", "Diabolic Intent")
                    face = _int_param(params, "face", 0)
                    card, _ = service.resolve_card(query=q)
                    vic, border = service.get_vic_art(card, face_idx=face, mode="full")
                    png = vic.to_preview_png(scale=2)
                    self._send_bytes(200, "image/png", png, send_body=send_body)
                    return

                self._send_bytes(404, "text/plain", b"Not Found\n", send_body=send_body)

            except ScryfallError as exc:
                if path.startswith("/c64/"):
                    self._send_c64_error("SCRYFALL ERROR", str(exc), send_body=send_body)
                else:
                    self._send_bytes(
                        exc.status or 502,
                        "text/plain",
                        f"Scryfall error: {exc}\n".encode("utf-8"),
                        send_body=send_body,
                    )
            except Exception as exc:
                if path.startswith("/c64/"):
                    self._send_c64_error("SERVER ERROR", str(exc), send_body=send_body)
                else:
                    self._send_bytes(
                        500, "text/plain", f"Internal error: {exc}\n".encode("utf-8"),
                        send_body=send_body,
                    )

        def _serve_preview_html(self, query: str, face: int, page: int,
                                send_body: bool = True) -> None:
            q_esc = html.escape(query)
            q_url = urllib.parse.quote(query, safe="")
            body = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>MTG64 — Commodore 64 VIC-II Preview</title>
<style>
  body {{ background: #14141c; color: #dcdce8; font-family: ui-monospace, monospace; margin: 24px; }}
  h1 {{ color: #edf171; margin: 0 0 12px; }}
  form {{ margin-bottom: 20px; display: flex; gap: 8px; flex-wrap: wrap; }}
  input[type=text] {{ background: #1f1f2b; color: #fff; border: 1px solid #4a4a66; padding: 8px 12px; width: 320px; font-family: inherit; font-size: 14px; }}
  button {{ background: #56ac4d; color: #000; border: 0; padding: 8px 16px; font-weight: bold; cursor: pointer; font-family: inherit; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 20px; }}
  .card {{ background: #1c1c28; border: 1px solid #35354a; padding: 14px; border-radius: 6px; }}
  .card h2 {{ margin: 0 0 10px; font-size: 15px; color: #75cec8; }}
  img {{ width: 100%; height: auto; image-rendering: pixelated; border: 2px solid #000; background: #000; }}
  .meta {{ font-size: 12px; color: #9a9ab0; margin-top: 8px; }}
  .nav {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; }}
  .nav-links {{ display: flex; gap: 10px; }}
  .nav-links a {{ color: #75cec8; text-decoration: none; border: 1px solid #4a4a66; padding: 6px 12px; border-radius: 4px; font-size: 13px; background: #1f1f2b; }}
  .nav-links a:hover {{ background: #706deb; color: #000; font-weight: bold; }}
</style>
</head>
<body>
  <div class="nav">
    <h1>MTG64 — Commodore 64 VIC-II Preview</h1>
    <div class="nav-links">
      <a href="/cheatsheet" target="_blank">Printable MTG Sleeve Cheat Sheet</a>
      <a href="/mtg64.prg">Download mtg64.prg</a>
      <a href="/health" target="_blank">Server Health JSON</a>
    </div>
  </div>
  <form method="get" action="/preview">
    <input type="text" name="q" value="{q_esc}" placeholder="Card name (e.g. Black Lotus, Sol Ring)">
    <button type="submit">Render on VIC-II</button>
  </form>
  <div class="grid">
    <div class="card">
      <h2>SPLIT Mode (Default — Top 160x96 Bitmap + Bottom Custom Charset)</h2>
      <img src="/preview/split.png?q={q_url}&face={face}&page={page}" alt="C64 Split View">
      <div class="meta">Colodore NTSC 16-color OKLab quantizer + custom 8x8 MTG mana icons</div>
    </div>
    <div class="card">
      <h2>FULL Art Mode (V Key — 160x200 Koala Multicolor)</h2>
      <img src="/preview/full.png?q={q_url}&face={face}" alt="C64 Full Art View">
      <div class="meta">Full-screen aspect-accurate 160x200 art_crop</div>
    </div>
    <div class="card">
      <h2>FAST Fallback Mode (A Key — 40x25 Color PETSCII)</h2>
      <img src="/preview/fast.png?q={q_url}&face={face}&page={page}" alt="C64 Fast Fallback View">
      <div class="meta">Zero-bitmap fallback (~1 KB RLE, ~2s on stock KERNAL IEC)</div>
    </div>
  </div>
</body>
</html>"""
            self._send_bytes(200, "text/html; charset=utf-8", body.encode("utf-8"), send_body=send_body)

    return Mtg64Handler


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Commodore 64 MTG Companion Server")
    parser.add_argument("--host", default=os.environ.get("C64_MTG_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("C64_MTG_PORT", "8064")))
    parser.add_argument("--cache-dir", default=os.environ.get("C64_MTG_CACHE"))
    parser.add_argument("--prg", default=os.environ.get("C64_MTG_PRG"))
    parser.add_argument("--offline", action="store_true", help="Serve from local disk cache only")
    args = parser.parse_args(argv)

    service = Mtg64Service(
        cache_dir=Path(args.cache_dir) if args.cache_dir else None,
        prg_path=Path(args.prg) if args.prg else None,
        offline=args.offline,
    )
    server = ThreadingHTTPServer((args.host, args.port), make_handler(service))
    print(
        f"MTG64 companion server v{VERSION} listening on http://{args.host}:{args.port} "
        f"(cache: {service.cache.root})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
