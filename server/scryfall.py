"""Scryfall API client, disk cache, and MTG card metadata helpers.

Adapted from prow5000/retro-mtg-card-lookup with added binary art caching
for Commodore 64 VIC-II payloads.
"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import threading
import time
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import VERSION

USER_AGENT = f"C64MTG/{VERSION}"
SCRYFALL_API_HOST = "api.scryfall.com"
CACHE_TTL_SECONDS = 7 * 24 * 3600  # 7 days for card JSON & rulings
MIN_API_INTERVAL = 0.1  # Polite 100ms spacing per Scryfall API guidelines

UNICODE_MAP = {
    "\u2014": "-",
    "\u2013": "-",
    "\u2212": "-",
    "\u2022": "*",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
    "\u00a0": " ",
    "\u00bd": "1/2",
    "\u221e": "INF",
    "\u00d7": "x",
    "\u00ae": "(R)",
    "\u2122": "(TM)",
    "\u00a9": "(C)",
    "\u00c6": "AE",
    "\u00e6": "ae",
    "\u0152": "OE",
    "\u0153": "oe",
    "\u00df": "ss",
}

WUBRG_ORDER = ("W", "U", "B", "R", "G")

RARITY_TAG = {
    "common": "C",
    "uncommon": "U",
    "rare": "R",
    "mythic": "M",
    "special": "S",
    "bonus": "B",
}

LEGALITY_FORMATS = [
    ("commander", "EDH"),
    ("standard", "STD"),
    ("pioneer", "PIO"),
    ("modern", "MOD"),
    ("legacy", "LEG"),
    ("vintage", "VIN"),
    ("pauper", "PAU"),
    ("historic", "HIS"),
    ("brawl", "BRW"),
    ("oathbreaker", "OTH"),
]

COLOR_COMBO_NAMES: Dict[str, str] = {
    "WU": "AZORIUS",
    "UB": "DIMIR",
    "BR": "RAKDOS",
    "RG": "GRUUL",
    "GW": "SELESNYA",
    "WB": "ORZHOV",
    "UR": "IZZET",
    "BG": "GOLGARI",
    "RW": "BOROS",
    "GU": "SIMIC",
    "WUB": "ESPER",
    "UBR": "GRIXIS",
    "BRG": "JUND",
    "RGW": "NAYA",
    "GWU": "BANT",
    "WBG": "ABZAN",
    "URW": "JESKAI",
    "BGU": "SULTAI",
    "RWB": "MARDU",
    "GUR": "TEMUR",
    "WUBRG": "5-COLOR WUBRG",
}


def to_ascii(text: str) -> str:
    """Convert Unicode text to strict printable 7-bit ASCII (preserving \\n)."""
    if not text:
        return ""
    if text.isascii():
        return "".join(ch for ch in text if ch == "\n" or 32 <= ord(ch) <= 126)

    out: List[str] = []
    for ch in text:
        if ch == "\n":
            out.append(ch)
        elif ch in UNICODE_MAP:
            out.append(UNICODE_MAP[ch])
        elif 32 <= ord(ch) <= 126:
            out.append(ch)
        else:
            norm = unicodedata.normalize("NFKD", ch)
            for nch in norm:
                if 32 <= ord(nch) <= 126:
                    out.append(nch)
    return "".join(out)


def normalize_key(text: str) -> str:
    """Normalize a card name or query for cache keys and offline matching."""
    ascii_text = to_ascii(text).lower()
    return re.sub(r"[^a-z0-9]+", " ", ascii_text).strip()


class ScryfallError(Exception):
    """Error raised for Scryfall API or network failures."""

    def __init__(self, message: str, status: int = 0, code: str = "",
                 error_type: str = "", network: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.error_type = error_type
        self.network = network


class ScryfallClient:
    """Thread-safe stdlib HTTPS client with keep-alive, gzip, and rate limiting."""

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout
        self._lock = threading.Lock()
        self._conns: Dict[Tuple[str, str, int], Any] = {}
        self._ssl_ctx = ssl.create_default_context()
        self._last_api_req: float = 0.0

    def _get_conn(self, scheme: str, host: str, port: int) -> Any:
        key = (scheme, host, port)
        conn = self._conns.get(key)
        if conn is not None:
            return conn
        if scheme == "https":
            conn = http.client.HTTPSConnection(
                host, port, timeout=self.timeout, context=self._ssl_ctx
            )
        else:
            conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
        self._conns[key] = conn
        return conn

    def _drop_conn(self, scheme: str, host: str, port: int) -> None:
        key = (scheme, host, port)
        conn = self._conns.pop(key, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            for conn in list(self._conns.values()):
                try:
                    conn.close()
                except Exception:
                    pass
            self._conns.clear()

    def _throttle_if_api(self, host: str) -> None:
        if host == SCRYFALL_API_HOST:
            now = time.monotonic()
            wait = MIN_API_INTERVAL - (now - self._last_api_req)
            if wait > 0:
                time.sleep(wait)
            self._last_api_req = time.monotonic()

    def fetch_bytes(self, url: str, accept: str = "*/*",
                    allow_gzip: bool = False, _redirects: int = 4) -> Tuple[int, bytes, Dict[str, str]]:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme or "https"
        host = parsed.hostname or SCRYFALL_API_HOST
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Connection": "keep-alive",
        }
        if allow_gzip:
            headers["Accept-Encoding"] = "gzip"

        with self._lock:
            last_err: Optional[Exception] = None
            for attempt in range(2):
                self._throttle_if_api(host)
                conn = self._get_conn(scheme, host, port)
                try:
                    conn.request("GET", path, headers=headers)
                    resp = conn.getresponse()
                    body = resp.read()
                    resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                    status = resp.status
                    if resp_headers.get("connection", "").lower() == "close":
                        self._drop_conn(scheme, host, port)
                    break
                except (http.client.HTTPException, OSError) as exc:
                    self._drop_conn(scheme, host, port)
                    last_err = exc
                    if attempt == 0:
                        continue
                    raise ScryfallError(f"Network error: {exc}", network=True) from exc
            else:
                raise ScryfallError(f"Network error: {last_err}", network=True)

        if status in (301, 302, 303, 307, 308) and "location" in resp_headers and _redirects > 0:
            next_url = urllib.parse.urljoin(url, resp_headers["location"])
            return self.fetch_bytes(
                next_url, accept=accept, allow_gzip=allow_gzip, _redirects=_redirects - 1
            )

        if resp_headers.get("content-encoding", "").lower() == "gzip" and body:
            body = gzip.decompress(body)

        return status, body, resp_headers

    def fetch_json(self, path_or_url: str) -> Dict[str, Any]:
        url = (
            path_or_url
            if path_or_url.startswith(("http://", "https://"))
            else f"https://{SCRYFALL_API_HOST}{path_or_url}"
        )
        status, body, _ = self.fetch_bytes(
            url, accept="application/json", allow_gzip=True
        )
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception as exc:
            raise ScryfallError(f"Invalid JSON response (HTTP {status})", status=status) from exc

        if status >= 400 or data.get("object") == "error":
            details = data.get("details") or f"HTTP {status}"
            raise ScryfallError(
                to_ascii(str(details)),
                status=status,
                code=str(data.get("code", "")),
                error_type=str(data.get("type", "")),
            )
        return data

    def named_fuzzy(self, query: str) -> Dict[str, Any]:
        q = urllib.parse.quote(query, safe="")
        return self.fetch_json(f"/cards/named?fuzzy={q}")

    def card_by_id(self, card_id: str) -> Dict[str, Any]:
        cid = urllib.parse.quote(card_id, safe="")
        return self.fetch_json(f"/cards/{cid}")

    def random_card(self, query: Optional[str] = None) -> Dict[str, Any]:
        if query:
            q = urllib.parse.quote(query, safe="")
            return self.fetch_json(f"/cards/random?q={q}")
        return self.fetch_json("/cards/random")

    def search_cards(self, query: str, page: int = 1) -> Dict[str, Any]:
        q = urllib.parse.quote(query, safe="")
        return self.fetch_json(f"/cards/search?q={q}&page={page}")

    def fetch_rulings(self, card: Dict[str, Any]) -> List[Dict[str, Any]]:
        rulings_uri = card.get("rulings_uri")
        if not rulings_uri:
            return []
        data = self.fetch_json(rulings_uri)
        return list(data.get("data", []))


class CardCache:
    """Disk cache for Scryfall JSON, rulings, raw art images, and C64 VIC-II binaries."""

    def __init__(self, root: Optional[Path] = None, ttl: int = CACHE_TTL_SECONDS):
        if root is None:
            env_dir = os.environ.get("C64_MTG_CACHE")
            if env_dir:
                root = Path(env_dir)
            else:
                xdg = os.environ.get("XDG_CACHE_HOME")
                base = Path(xdg) if xdg else (Path.home() / ".cache")
                root = base / "c64-mtg"
        self.root = root
        self.ttl = ttl
        self.cards_dir = self.root / "cards"
        self.queries_dir = self.root / "queries"
        self.rulings_dir = self.root / "rulings"
        self.raw_art_dir = self.root / "raw_art"
        self.c64_art_dir = self.root / "c64_art"
        self.index_path = self.root / "index.json"
        self._lock = threading.Lock()

    def _ensure_dirs(self) -> None:
        for d in (
            self.cards_dir,
            self.queries_dir,
            self.rulings_dir,
            self.raw_art_dir,
            self.c64_art_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    def _read_json(self, path: Path) -> Optional[Dict[str, Any]]:
        try:
            with path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def _write_json(self, path: Path, payload: Any) -> None:
        try:
            self._ensure_dirs()
            tmp = path.with_suffix(path.suffix + ".tmp")
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(payload, f, separators=(",", ":"))
            tmp.replace(path)
        except Exception:
            pass

    def _is_fresh(self, path: Path) -> bool:
        try:
            return (time.time() - path.stat().st_mtime) <= self.ttl
        except OSError:
            return False

    def get_card_by_id(self, card_id: str, allow_stale: bool = False) -> Optional[Dict[str, Any]]:
        path = self.cards_dir / f"{card_id}.json"
        if not path.exists():
            return None
        if not allow_stale and not self._is_fresh(path):
            return None
        return self._read_json(path)

    def get_card_by_query(self, query: str, allow_stale: bool = False) -> Optional[Dict[str, Any]]:
        qkey = normalize_key(query)
        if not qkey:
            return None
        qpath = self.queries_dir / f"{self._hash(qkey)}.json"
        if qpath.exists() and (allow_stale or self._is_fresh(qpath)):
            meta = self._read_json(qpath)
            if meta and meta.get("id"):
                card = self.get_card_by_id(meta["id"], allow_stale=allow_stale)
                if card is not None:
                    return card

        if allow_stale:
            matches = self.search_offline(query)
            if len(matches) == 1:
                return matches[0]
            for card in matches:
                if normalize_key(card.get("name", "")) == qkey:
                    return card
        return None

    def put_card(self, card: Dict[str, Any], query: Optional[str] = None) -> None:
        card_id = card.get("id")
        if not card_id:
            return
        with self._lock:
            self._write_json(self.cards_dir / f"{card_id}.json", card)
            card_name = card.get("name", "")
            names = [card_name]
            for face in card.get("card_faces") or []:
                if face.get("name"):
                    names.append(face["name"])

            if query:
                qkey = normalize_key(query)
                if qkey:
                    self._write_json(
                        self.queries_dir / f"{self._hash(qkey)}.json",
                        {"id": card_id, "name": card_name},
                    )
            for nm in names:
                nkey = normalize_key(nm)
                if nkey:
                    self._write_json(
                        self.queries_dir / f"{self._hash(nkey)}.json",
                        {"id": card_id, "name": card_name},
                    )

            index = self._read_json(self.index_path) or {}
            changed = False
            for nm in names:
                nkey = normalize_key(nm)
                if nkey and index.get(nkey) != card_id:
                    index[nkey] = card_id
                    changed = True
            if changed:
                self._write_json(self.index_path, index)

    def search_offline(self, query: str) -> List[Dict[str, Any]]:
        qkey = normalize_key(query)
        if not qkey:
            return []
        index = self._read_json(self.index_path) or {}
        tokens = qkey.split()
        seen: set = set()
        exact: List[Dict[str, Any]] = []
        partial: List[Dict[str, Any]] = []
        for name_key, card_id in index.items():
            if card_id in seen:
                continue
            if name_key == qkey:
                card = self.get_card_by_id(card_id, allow_stale=True)
                if card:
                    seen.add(card_id)
                    exact.append(card)
            elif all(tok in name_key for tok in tokens):
                card = self.get_card_by_id(card_id, allow_stale=True)
                if card:
                    seen.add(card_id)
                    partial.append(card)
        partial.sort(key=lambda c: c.get("name", ""))
        return exact + partial

    def list_all_cached(self) -> List[Dict[str, Any]]:
        cards: List[Dict[str, Any]] = []
        if not self.cards_dir.exists():
            return cards
        for p in sorted(self.cards_dir.glob("*.json")):
            c = self._read_json(p)
            if c:
                cards.append(c)
        cards.sort(key=lambda c: c.get("name", ""))
        return cards

    def get_rulings(self, card_id: str, allow_stale: bool = False) -> Optional[List[Dict[str, Any]]]:
        path = self.rulings_dir / f"{card_id}.json"
        if not path.exists():
            return None
        if not allow_stale and not self._is_fresh(path):
            return None
        data = self._read_json(path)
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return data["data"]
        return None

    def put_rulings(self, card_id: str, rulings: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._write_json(self.rulings_dir / f"{card_id}.json", {"data": rulings})

    def get_raw_art(self, img_url: str) -> Optional[bytes]:
        path = self.raw_art_dir / f"{self._hash(img_url)}.bin"
        if not path.exists():
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def put_raw_art(self, img_url: str, data: bytes) -> None:
        try:
            self._ensure_dirs()
            path = self.raw_art_dir / f"{self._hash(img_url)}.bin"
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError:
            pass

    def get_c64_art(self, key: str) -> Optional[bytes]:
        path = self.c64_art_dir / f"{self._hash(key)}.c64art"
        if not path.exists():
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def put_c64_art(self, key: str, data: bytes) -> None:
        try:
            self._ensure_dirs()
            path = self.c64_art_dir / f"{self._hash(key)}.c64art"
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError:
            pass

    def stats(self) -> Dict[str, Any]:
        cards = len(list(self.cards_dir.glob("*.json"))) if self.cards_dir.exists() else 0
        raw_art = len(list(self.raw_art_dir.glob("*.bin"))) if self.raw_art_dir.exists() else 0
        c64_art = len(list(self.c64_art_dir.glob("*.c64art"))) if self.c64_art_dir.exists() else 0
        rulings = len(list(self.rulings_dir.glob("*.json"))) if self.rulings_dir.exists() else 0
        total_bytes = 0
        if self.root.exists():
            for p in self.root.rglob("*"):
                if p.is_file():
                    try:
                        total_bytes += p.stat().st_size
                    except OSError:
                        pass
        return {
            "path": str(self.root),
            "cards": cards,
            "raw_art": raw_art,
            "c64_art": c64_art,
            "rulings": rulings,
            "bytes": total_bytes,
        }

    def clear(self) -> None:
        if self.root.exists():
            shutil.rmtree(self.root, ignore_errors=True)


# ---------------------------------------------------------------------------
# Card Normalization & Metadata Helpers
# ---------------------------------------------------------------------------

def extract_faces(card: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Normalize single-faced, split/adventure, and double-faced cards."""
    raw_faces = card.get("card_faces")
    if not raw_faces:
        return [card]

    has_separate_art = any("image_uris" in f for f in raw_faces) and "image_uris" not in card
    if has_separate_art:
        return list(raw_faces)

    primary = raw_faces[0]
    combined_oracle_parts: List[str] = []
    if primary.get("oracle_text"):
        combined_oracle_parts.append(primary["oracle_text"])
    for extra in raw_faces[1:]:
        hdr = f"{extra.get('name', '')} {extra.get('mana_cost', '')}".strip()
        extra_type = extra.get("type_line", "")
        block = [f"// {hdr}"]
        if extra_type:
            block.append(extra_type)
        if extra.get("oracle_text"):
            block.append(extra["oracle_text"])
        if "power" in extra and "toughness" in extra:
            block.append(f"P/T: {extra['power']}/{extra['toughness']}")
        combined_oracle_parts.append("\n".join(block))

    merged = dict(primary)
    merged["image_uris"] = card.get("image_uris") or primary.get("image_uris") or {}
    merged["oracle_text"] = "\n\n".join(combined_oracle_parts)
    if not merged.get("flavor_text"):
        merged["flavor_text"] = card.get("flavor_text", "")
    if len(raw_faces) > 1 and not primary.get("mana_cost") and card.get("mana_cost"):
        merged["mana_cost"] = card["mana_cost"]
    return [merged]


def get_art_crop_url(card: Dict[str, Any], face_idx: int = 0) -> str:
    """Return the best landscape art URL (`art_crop` preferred) for a card face."""
    faces = extract_faces(card)
    face = faces[face_idx % len(faces)]
    uris = face.get("image_uris") or card.get("image_uris") or {}
    return str(uris.get("art_crop") or uris.get("normal") or uris.get("small") or "")


def format_stats(face: Dict[str, Any]) -> str:
    parts: List[str] = []
    if "power" in face and "toughness" in face:
        parts.append(f"{face['power']}/{face['toughness']}")
    if "loyalty" in face:
        parts.append(f"LOY:{face['loyalty']}")
    if "defense" in face:
        parts.append(f"DEF:{face['defense']}")
    return to_ascii(" ".join(parts))


def format_price_compact(card: Dict[str, Any]) -> str:
    prices = card.get("prices") or {}
    usd = prices.get("usd")
    usd_foil = prices.get("usd_foil")
    if usd:
        return f"${usd}"
    if usd_foil:
        return f"${usd_foil}F"
    eur = prices.get("eur")
    if eur:
        return f"E{eur}"
    return "N/A"


def is_commander_eligible(card: Dict[str, Any], face: Dict[str, Any]) -> bool:
    tline = str(face.get("type_line") or card.get("type_line") or "").lower()
    oracle = str(face.get("oracle_text") or card.get("oracle_text") or "").lower()
    if "legendary" in tline and "creature" in tline:
        return True
    return "can be your commander" in oracle


def combo_name_for(colors: List[str]) -> str:
    cset = {str(c).upper() for c in colors if str(c).upper() in WUBRG_ORDER}
    for key, name in COLOR_COMBO_NAMES.items():
        if set(key) == cset:
            return name
    if len(cset) == 4:
        return "4-COLOR"
    return "MULTICOLOR"


def card_color_bucket(card: Dict[str, Any], face: Dict[str, Any]) -> str:
    """Classify a card face into a visual color theme: W, U, B, R, G, M (Gold), A (Artifact), L (Land), C."""
    tline = str(face.get("type_line") or card.get("type_line") or "")
    colors = face.get("colors")
    if colors is None:
        colors = card.get("colors") or []
    ordered = [c for c in WUBRG_ORDER if c in set(colors)]
    if "Land" in tline and not ordered:
        return "L"
    if len(ordered) >= 2:
        return "M"
    if len(ordered) == 1:
        return ordered[0]
    if "Artifact" in tline:
        return "A"
    return "C"


def build_badge_text(card: Dict[str, Any]) -> Tuple[str, bool]:
    """Return (badge_string, is_special_highlight) for the C64 telemetry strip."""
    rank = card.get("edhrec_rank")
    rank_int = int(rank) if isinstance(rank, (int, float)) else None
    rank_str = f"EDH#{rank_int:,}" if rank_int is not None else ""
    reserved = bool(card.get("reserved"))
    game_changer = bool(card.get("game_changer"))
    cmd_leg = str((card.get("legalities") or {}).get("commander", "")).lower()

    if game_changer:
        return (f"!GAME CHANGER! {rank_str}".strip(), True)
    if cmd_leg == "banned":
        return ("!! BANNED IN EDH !!", True)
    if reserved and rank_int is not None and rank_int <= 500:
        return (f"*RL STAPLE* {rank_str}", True)
    if reserved:
        return (f"*RESERVED LIST* {rank_str}".strip(), True)
    if rank_int is not None and rank_int <= 100:
        return (f"*EDH TOP 100* {rank_str}", True)
    if rank_int is not None and rank_int <= 500:
        return (f"*EDH STAPLE* {rank_str}", True)
    if rank_int is not None and rank_int <= 1500:
        return (f"EDH POPULAR {rank_str}", False)
    if rank_int is not None:
        return (f"EDHREC #{rank_int:,}", False)
    rar = to_ascii(str(card.get("rarity", "unknown"))).upper()
    return (f"RARITY: {rar}", False)
