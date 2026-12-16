"""Market data sources. All sources return a DataFrame indexed by timestamp with
columns: open, high, low, close, volume.

Live NSE data for paper trading comes from Angel One (see angelone.py). For backtests,
fetch_yahoo downloads long daily NSE history without needing an Angel One login."""
from __future__ import annotations

import json
import logging
import time
import urllib.request

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

COLUMNS = ["open", "high", "low", "close", "volume"]
YAHOO_INTERVALS = {"1d", "1wk", "1mo"}


def load_csv(path: str) -> pd.DataFrame:
    """Load OHLCV data from a CSV with a timestamp/date column."""
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    time_col = next((c for c in ("timestamp", "date", "datetime", "time") if c in df.columns), None)
    if time_col is None:
        raise ValueError("CSV needs a timestamp/date/datetime/time column")
    df[time_col] = pd.to_datetime(df[time_col])
    df = df.set_index(time_col).sort_index()
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"CSV is missing columns: {missing}")
    return df[COLUMNS].astype(float)


def synthetic(bars: int = 1000, start_price: float = 100.0, drift: float = 0.0003,
              volatility: float = 0.02, seed: int | None = 42, freq: str = "1h") -> pd.DataFrame:
    """Geometric-Brownian-motion price series, handy for demos and tests."""
    rng = np.random.default_rng(seed)
    returns = rng.normal(drift, volatility, bars)
    close = start_price * np.exp(np.cumsum(returns))
    open_ = np.concatenate([[start_price], close[:-1]])
    spread = np.abs(rng.normal(0, volatility / 2, bars)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.uniform(100, 1000, bars)
    index = pd.date_range("2024-01-01", periods=bars, freq=freq)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": volume}, index=index)


def yahoo_symbol(symbol: str) -> str:
    """NIFTYBEES -> NIFTYBEES.NS. Indices (^NSEI) and symbols that already name an exchange are kept."""
    s = symbol.upper()
    return s if s.startswith("^") or "." in s else f"{s}.NS"


def fetch_yahoo(symbol: str, start: str = "2015-01-01", interval: str = "1d", opener=None) -> pd.DataFrame:
    """Daily (or weekly/monthly) history from Yahoo Finance, adjusted for splits and dividends.

    symbol: an NSE symbol such as NIFTYBEES (".NS" is added), an index such as ^NSEI, or any Yahoo
    ticker. Short glitches where Yahoo quotes a few days at the wrong scale are repaired."""
    if interval not in YAHOO_INTERVALS:
        raise ValueError(f"Yahoo interval must be one of {sorted(YAHOO_INTERVALS)}")
    ticker = yahoo_symbol(symbol)
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(ticker)}"
           f"?period1={int(pd.Timestamp(start).timestamp())}&period2={int(time.time())}"
           f"&interval={interval}&events=div,split")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with (opener or urllib.request.urlopen)(req, timeout=30) as resp:
        result = json.load(resp)["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    df = pd.DataFrame({
        "date": pd.to_datetime(result["timestamp"], unit="s").normalize(),
        "open": quote["open"], "high": quote["high"], "low": quote["low"],
        "close": quote["close"], "volume": quote["volume"],
    })
    adj = result["indicators"].get("adjclose", [{}])[0].get("adjclose")
    if adj:  # scale OHLC so buy & hold includes dividends and splits
        factor = pd.Series(adj, dtype=float) / pd.Series(quote["close"], dtype=float)
        for col in ("open", "high", "low", "close"):
            df[col] = df[col] * factor
    df = df.dropna().drop_duplicates("date", keep="last").set_index("date")[COLUMNS].astype(float)
    return repair_scale_glitches(df, ticker)


def repair_scale_glitches(df: pd.DataFrame, symbol: str = "", max_bars: int = 3) -> pd.DataFrame:
    """Fix short runs of bars quoted at the wrong scale (e.g. 1/10 or 1/100 of the true price).

    Yahoo shows NIFTYBEES, BANKBEES and GOLDBEES on 19-20 Dec 2019 at 1/10 or 1/100 of the real
    price before snapping back. A run is fixed only if prices jump at least 5x and return to the
    earlier level within max_bars bars, so real crashes and real splits (which don't revert) stay."""
    df = df.copy()
    close = df["close"].to_numpy()
    i = 1
    while i < len(df):
        jump = close[i] / close[i - 1]
        if jump > 5 or jump < 0.2:
            for j in range(i + 1, min(i + 1 + max_bars, len(df))):
                if 0.8 < jump * close[j] / close[j - 1] < 1.25:  # back at the earlier level
                    factor = round(1 / jump) if jump < 1 else 1 / round(jump)
                    cols = [df.columns.get_loc(c) for c in ("open", "high", "low", "close")]
                    df.iloc[i:j, cols] *= factor
                    log.warning("%s %s..%s looked %.0fx off and was rescaled (data glitch)", symbol,
                                df.index[i].date(), df.index[j - 1].date(), 1 / jump if jump < 1 else jump)
                    close = df["close"].to_numpy()
                    i = j
                    break
        i += 1
    return df
