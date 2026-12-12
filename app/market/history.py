"""Single-instrument, completed one-minute bar playback. No synthetic fallback."""
import math
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.market.symbol_master import IST


class Candle(BaseModel):
    time: int = Field(gt=0)
    open: float
    high: float
    low: float
    close: float
    volume: float = 0


class HistoryRequest(BaseModel):
    symbol: str
    day: date
    candles: list[Candle] | None = Field(default=None, min_length=2, max_length=1440)


def fetch_day(model, symbol: str, day: date):
    start = datetime.combine(day, time.min, IST)
    result = model.history(data={
        "symbol": symbol, "resolution": "1", "date_format": "0",
        "range_from": str(int(start.timestamp())),
        "range_to": str(int((start + timedelta(days=1)).timestamp()) - 1),
        "cont_flag": "0",
    })
    if result.get("s") != "ok":
        raise HTTPException(400, "FYERS history unavailable for this symbol or session. Try another date or import CSV.")
    return [Candle(time=row[0], open=row[1], high=row[2], low=row[3], close=row[4],
                   volume=row[5] if len(row) > 5 else 0) for row in result.get("candles", [])]


class Playback:
    def __init__(self, contract, day, candles, source):
        self.contract = contract
        self.day = day
        self.source = source
        self.speed = 1
        self.paused = True
        self.index = 0
        self.bars = []
        for bar in candles:
            prices = (bar.open, bar.high, bar.low, bar.close)
            if (not all(math.isfinite(v) and v > 0 for v in prices)
                    or not math.isfinite(bar.volume) or bar.volume < 0
                    or min(prices) != bar.low or max(prices) != bar.high
                    or bar.time % 60 or bar.time > datetime.now(IST).timestamp() - 60
                    or datetime.fromtimestamp(bar.time, IST).date() != day
                    or (self.bars and bar.time <= self.bars[-1]["time"])):
                raise HTTPException(400, "Check OHLC values, session date and increasing minute timestamps (IST).")
            self.bars.append(bar.model_dump())
        if len(self.bars) < 2:
            raise HTTPException(400, "No complete session found. Choose a trading day with at least two bars.")

    def advance(self):
        if self.index + 1 >= len(self.bars):
            self.paused = True
            return False
        self.index += 1
        if self.index + 1 == len(self.bars):
            self.paused = True
        return True

    def state(self):
        return dict(day=self.day.isoformat(), source=self.source, paused=self.paused,
                    speed=self.speed, number=self.index + 1, total=len(self.bars),
                    bar=self.bars[self.index])

    def candles(self, symbol, resolution):
        if symbol != self.contract.symbol or resolution not in ("1", "3", "5", "15"):
            return []
        seconds = int(resolution) * 60
        result = []
        for bar in self.bars[:self.index + 1]:
            bucket = bar["time"] // seconds * seconds
            if result and result[-1]["time"] == bucket:
                prev = result[-1]
                prev.update(high=max(prev["high"], bar["high"]), low=min(prev["low"], bar["low"]),
                            close=bar["close"], volume=prev["volume"] + bar["volume"])
            else:
                result.append(dict(bar, time=bucket))
        return result
