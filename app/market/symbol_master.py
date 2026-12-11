import csv
import io
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

from app.config import get_settings

settings = get_settings()

CACHE_DIR = Path("data/sym_cache")
NSE_FO_URL = "https://public.fyers.in/sym_details/NSE_FO.csv"
MCX_COM_URL = "https://public.fyers.in/sym_details/MCX_COM.csv"

POPULAR_INSTRUMENTS = [
    {"underlying": "NSE:NIFTY50-INDEX", "name": "NIFTY 50", "segment": "NSE_INDEX", "lot_size": 75, "tick_size": 0.05},
    {"underlying": "NSE:NIFTYBANK-INDEX", "name": "BANKNIFTY", "segment": "NSE_INDEX", "lot_size": 30, "tick_size": 0.05},
    {"underlying": "NSE:FINNIFTY-INDEX", "name": "FINNIFTY", "segment": "NSE_INDEX", "lot_size": 65, "tick_size": 0.05},
    {"underlying": "NSE:MIDCPNIFTY-INDEX", "name": "MIDCPNIFTY", "segment": "NSE_INDEX", "lot_size": 120, "tick_size": 0.05},
    {"underlying": "NSE:RELIANCE-EQ", "name": "RELIANCE", "segment": "NSE_STOCK", "lot_size": 250, "tick_size": 0.05},
    {"underlying": "NSE:HDFCBANK-EQ", "name": "HDFCBANK", "segment": "NSE_STOCK", "lot_size": 550, "tick_size": 0.05},
    {"underlying": "NSE:ICICIBANK-EQ", "name": "ICICIBANK", "segment": "NSE_STOCK", "lot_size": 700, "tick_size": 0.05},
    {"underlying": "NSE:SBIN-EQ", "name": "SBIN", "segment": "NSE_STOCK", "lot_size": 750, "tick_size": 0.05},
    {"underlying": "NSE:TCS-EQ", "name": "TCS", "segment": "NSE_STOCK", "lot_size": 175, "tick_size": 0.05},
    {"underlying": "NSE:INFY-EQ", "name": "INFY", "segment": "NSE_STOCK", "lot_size": 400, "tick_size": 0.05},
    {"underlying": "NSE:TATAMOTORS-EQ", "name": "TATAMOTORS", "segment": "NSE_STOCK", "lot_size": 550, "tick_size": 0.05},
    {"underlying": "NSE:BAJFINANCE-EQ", "name": "BAJFINANCE", "segment": "NSE_STOCK", "lot_size": 125, "tick_size": 0.05},
    {"underlying": "MCX:CRUDEOIL", "name": "CRUDEOIL (MCX)", "segment": "MCX", "lot_size": 100, "tick_size": 1.0},
    {"underlying": "MCX:NATURALGAS", "name": "NATURALGAS (MCX)", "segment": "MCX", "lot_size": 1250, "tick_size": 0.1},
    {"underlying": "MCX:GOLD", "name": "GOLD (MCX)", "segment": "MCX", "lot_size": 100, "tick_size": 1.0},
    {"underlying": "MCX:GOLDM", "name": "GOLDM (MCX)", "segment": "MCX", "lot_size": 10, "tick_size": 1.0},
    {"underlying": "MCX:SILVER", "name": "SILVER (MCX)", "segment": "MCX", "lot_size": 30, "tick_size": 1.0},
    {"underlying": "MCX:COPPER", "name": "COPPER (MCX)", "segment": "MCX", "lot_size": 2500, "tick_size": 0.05},
]


@dataclass
class InstrumentMeta:
    symbol: str
    underlying: str
    name: str
    segment: str
    lot_size: int
    tick_size: float
    expiry_ts: str = ""


class SymbolMasterService:
    """Loads Fyers NSE_FO and MCX_COM symbol masters so lot sizes, tick sizes,
    and all NSE Index/Stock F&O + MCX Commodity F&O contracts are resolved dynamically.
    """

    def __init__(self) -> None:
        self._symbol_lot: dict[str, int] = {}
        self._symbol_tick: dict[str, float] = {}
        self._underlyings: dict[str, dict] = {
            item["underlying"]: dict(item) for item in POPULAR_INSTRUMENTS
        }
        self._mcx_futures: dict[str, str] = {}  # e.g. "MCX:CRUDEOIL" -> nearest FUT symbol
        self._loaded: bool = False

    def _cache_fresh(self, path: Path) -> bool:
        if not path.exists():
            return False
        return (time.time() - path.stat().st_mtime) < 12 * 3600

    async def ensure_loaded(self) -> None:
        if self._loaded:
            return
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        await self._load_csv(NSE_FO_URL, CACHE_DIR / "NSE_FO.csv", segment_default="NSE_STOCK")
        await self._load_csv(MCX_COM_URL, CACHE_DIR / "MCX_COM.csv", segment_default="MCX")
        self._loaded = True

    async def _load_csv(self, url: str, cache_path: Path, segment_default: str) -> None:
        text = ""
        if self._cache_fresh(cache_path):
            text = cache_path.read_text(encoding="utf-8", errors="ignore")
        else:
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.get(url)
                    if resp.status_code == 200 and resp.text:
                        text = resp.text
                        cache_path.write_text(text, encoding="utf-8")
            except Exception:
                if cache_path.exists():
                    text = cache_path.read_text(encoding="utf-8", errors="ignore")

        if not text:
            return

        reader = csv.reader(io.StringIO(text))
        for row in reader:
            if len(row) < 14:
                continue
            try:
                # Fyers CSV columns: [3]=lot_size, [4]=tick_size, [9]=fy_symbol, [13]=underlying_name
                lot_size = int(float(row[3] or settings.NIFTY_LOT_SIZE))
                tick_size = float(row[4] or settings.TICK_SIZE)
                fy_sym = row[9].strip()
                u_name = row[13].strip()
                if not fy_sym or not u_name:
                    continue

                self._symbol_lot[fy_sym] = lot_size
                self._symbol_tick[fy_sym] = tick_size

                if segment_default == "MCX":
                    u_key = f"MCX:{u_name}"
                    if u_key not in self._underlyings:
                        self._underlyings[u_key] = {
                            "underlying": u_key,
                            "name": f"{u_name} (MCX)",
                            "segment": "MCX",
                            "lot_size": lot_size,
                            "tick_size": tick_size,
                        }
                    if fy_sym.endswith("FUT") and u_key not in self._mcx_futures:
                        self._mcx_futures[u_key] = fy_sym
                else:
                    if u_name in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"):
                        idx_map = {
                            "NIFTY": "NSE:NIFTY50-INDEX",
                            "BANKNIFTY": "NSE:NIFTYBANK-INDEX",
                            "FINNIFTY": "NSE:FINNIFTY-INDEX",
                            "MIDCPNIFTY": "NSE:MIDCPNIFTY-INDEX",
                        }
                        u_key = idx_map[u_name]
                        seg = "NSE_INDEX"
                    else:
                        u_key = f"NSE:{u_name}-EQ"
                        seg = "NSE_STOCK"

                    if u_key not in self._underlyings:
                        self._underlyings[u_key] = {
                            "underlying": u_key,
                            "name": u_name,
                            "segment": seg,
                            "lot_size": lot_size,
                            "tick_size": tick_size,
                        }
                    else:
                        self._underlyings[u_key]["lot_size"] = lot_size
                        self._underlyings[u_key]["tick_size"] = tick_size
            except Exception:
                continue

    def get_lot_size(self, symbol_or_underlying: str) -> int:
        if symbol_or_underlying in self._symbol_lot:
            return self._symbol_lot[symbol_or_underlying]
        if symbol_or_underlying in self._underlyings:
            return int(self._underlyings[symbol_or_underlying]["lot_size"])
        return settings.NIFTY_LOT_SIZE

    def get_tick_size(self, symbol_or_underlying: str) -> float:
        if symbol_or_underlying in self._symbol_tick:
            return self._symbol_tick[symbol_or_underlying]
        if symbol_or_underlying in self._underlyings:
            return float(self._underlyings[symbol_or_underlying]["tick_size"])
        return settings.TICK_SIZE

    def resolve_optionchain_symbol(self, underlying: str) -> str:
        # Fyers optionchain() accepts INDEX, EQ, or nearest MCX FUT symbol
        if underlying.startswith("MCX:") and not underlying.endswith("FUT"):
            return self._mcx_futures.get(underlying, underlying)
        return underlying

    def search(self, query: str = "", segment: str = "ALL", limit: int = 50) -> list[dict]:
        q = query.strip().upper()
        items = list(self._underlyings.values())
        if segment and segment != "ALL":
            items = [i for i in items if i["segment"] == segment]
        if q:
            items = [
                i for i in items
                if q in i["name"].upper() or q in i["underlying"].upper()
            ]
        return items[:limit]


symbol_master = SymbolMasterService()
