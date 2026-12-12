"""FYERS public instrument catalogue. Keep display lots separate from P&L units."""
import asyncio
import csv
import heapq
import io
import json
import logging
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from app.config import get_settings
from app.market.greeks import round_to_tick

CACHE_DIR = Path("data/sym_cache")
SEGMENTS = ("NSE_CM", "NSE_FO", "BSE_CM", "BSE_FO", "MCX_COM", "NSE_COM", "NSE_CD")
IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger(__name__)
settings = get_settings()


@dataclass(frozen=True, slots=True)
class Contract:
    symbol: str
    name: str
    root: str
    segment: str
    option_type: str
    lot_size: int
    tick_size: float
    expiry: str = ""
    strike: float = 0
    multiplier: int = 1

    @property
    def units(self):
        return self.lot_size * self.multiplier

    def public(self):
        return dict(asdict(self), units=self.units, underlying=self.symbol)


def parse_catalogue(segment: str, raw: bytes):
    # The CSV omits the quantity multiplier for currency and commodity contracts.
    if segment.endswith(("_CD", "_COM")):
        for symbol, item in json.loads(raw).items():
            if item.get("tradeStatus") != 1:
                continue
            yield make_contract(segment, symbol, item["symDetails"], item["underSym"],
                                item["minLotSize"], item["tickSize"], item["expiryDate"],
                                item.get("strikePrice"), item.get("optType"), item["qtyMultiplier"])
    else:
        for row in csv.reader(io.StringIO(raw.decode("utf-8-sig"))):
            if len(row) >= 17:
                yield make_contract(segment, row[9], row[1], row[13], row[3], row[4],
                                    row[8], row[15], row[16], 1)


def make_contract(segment, symbol, name, root, lot, tick, expiry, strike, kind, multiplier):
    if not symbol.startswith(segment[:3] + ":") or not root:
        return None
    if segment.endswith("_CM"):
        kind = "IDX" if symbol.endswith("-INDEX") else "EQ"
        if kind == "IDX":
            lot = 1
        expiry = ""
    elif kind in ("CE", "PE") or symbol.endswith("FUT"):
        kind = kind if kind in ("CE", "PE") else "FUT"
        expiry = datetime.fromtimestamp(int(expiry), IST).date().isoformat()
    else:
        return None
    if not (float(lot) >= 1 and float(tick) > 0 and float(multiplier) >= 1):
        return None
    return Contract(symbol, name.strip(), root, segment, kind, int(float(lot)), float(tick),
                    expiry, float(strike) if kind in ("CE", "PE") else 0, int(multiplier))


class SymbolMasterService:
    def __init__(self):
        self.contracts: dict[str, Contract] = {}
        self._chains = {}
        self._load_lock = asyncio.Lock()
        self._loaded = False
        self._refresh_at = float("inf")
        self.status = {}

    async def ensure_loaded(self):
        if self._loaded and time.time() < self._refresh_at:
            return
        async with self._load_lock:
            if self._loaded and time.time() < self._refresh_at:
                return
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
                groups = await asyncio.gather(*(self._load(client, seg) for seg in SEGMENTS))
            self.contracts, self._chains = await asyncio.to_thread(self._index, groups)
            self._loaded = True
            self._refresh_at = time.time() + (36000 if all(s == "ready" for s in self.status.values()) else 600)

    async def _load(self, client, segment):
        filename = segment + ("_sym_master.json" if segment.endswith(("_COM", "_CD")) else ".csv")
        path = CACHE_DIR / filename
        self.status[segment] = "ready"

        def decode(data):
            records = [item for item in parse_catalogue(segment, data) if item]
            if not records:
                raise ValueError("No valid contracts")
            return records

        if not path.exists() or time.time() - path.stat().st_mtime > 36000:
            try:
                result = await client.get("https://public.fyers.in/sym_details/" + filename)
                result.raise_for_status()
                records = await asyncio.to_thread(decode, result.content)
                temp = path.with_suffix(".tmp")
                temp.write_bytes(result.content)
                temp.replace(path)
                return records
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
                self.status[segment] = "cached"
        try:
            return await asyncio.to_thread(decode, path.read_bytes())
        except (OSError, ValueError, TypeError, KeyError):
            self.status[segment] = "unavailable"
            logger.warning("No readable symbol master for %s", segment)
            return []

    @staticmethod
    def _index(groups):
        items = {c.symbol: c for group in groups for c in group}
        # Link option roots to the quoted index, share or nearest future.
        aliases = {"NIFTY": "NIFTY50", "BANKNIFTY": "NIFTYBANK", "MIDCPNIFTY": "MIDCPNIFTY",
                   "FINNIFTY": "FINNIFTY", "NIFTYNXT50": "NIFTYNXT50"}
        chains = {}
        today = datetime.now(IST).date().isoformat()
        for c in items.values():
            if c.option_type != "FUT" or c.expiry < today:
                continue
            exch = c.symbol.split(":")[0]
            candidates = [f"{exch}:{aliases.get(c.root, c.root)}-INDEX", f"{exch}:{c.root}-EQ",
                          f"{exch}:{c.root}-A", f"{exch}:{c.root}-B"]
            query = next((sym for sym in candidates if sym in items), c.symbol)
            key = (c.segment, c.root)
            if key not in chains or c.expiry < chains[key]["expiry"]:
                chains[key] = dict(name=c.root, underlying=query, symbol=query, expiry=c.expiry,
                                   lot_size=c.units, segment=c.segment, option_type="CHAIN")
        return items, chains

    def get_lot_size(self, symbol):
        item = self.contracts.get(symbol)
        return item.units if item else settings.NIFTY_LOT_SIZE

    def get_tick_size(self, symbol):
        item = self.contracts.get(symbol)
        return item.tick_size if item else settings.TICK_SIZE

    def price(self, symbol, value):
        return round_to_tick(value, self.get_tick_size(symbol))

    def group(self, symbol):
        item = self.contracts.get(symbol)
        return (item.segment, item.root) if item else ("replay", "NIFTY")

    def session(self, symbol):
        item = self.contracts.get(symbol)
        if symbol.startswith("MCX:") or (item and item.segment.endswith("_COM")):
            return "commodity"
        return "currency" if item and item.segment == "NSE_CD" else "equity"

    def resolve_optionchain_symbol(self, underlying):
        return underlying

    def search(self, query, segment="ALL", limit=60, kind="ALL"):
        words = query.upper().split()
        today = datetime.now(IST).date().isoformat()
        def match(seg, text):
            return (segment == "ALL" or segment == seg) and all(w in text.upper() for w in words)
        found = []
        if kind in ("ALL", "CHAIN"):
            for item in self._chains.values():
                if match(item["segment"], item["name"] + " " + item["underlying"]):
                    found.append(item)
            found.sort(key=lambda r: (r["name"] != query.upper(), r["name"] not in ("NIFTY", "BANKNIFTY", "SENSEX"), r["name"]))
            if kind == "ALL":
                found = found[:3]
        if kind != "CHAIN":
            def priority(c):
                return (c.symbol != query.upper(), c.root != query.upper(),
                        c.option_type not in ("EQ", "FUT"), c.expiry, c.strike, c.symbol)
            candidates = (c for c in self.contracts.values() if c.option_type != "IDX"
                          and kind in ("ALL", c.option_type) and (not c.expiry or c.expiry >= today)
                          and match(c.segment, c.symbol + " " + c.name))
            found.extend(c.public() for c in heapq.nsmallest(limit, candidates, key=priority))
        return found[:limit]


symbol_master = SymbolMasterService()
