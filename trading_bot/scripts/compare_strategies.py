"""Compare every bundled strategy against buy & hold on real daily prices.

Downloads daily history from Yahoo Finance (cached as CSV), then backtests each strategy under
two risk settings, over the full period and each half separately, and prints how often a strategy
beat buy & hold.

    python scripts/compare_strategies.py
    python scripts/compare_strategies.py --symbols SPY BTC-USD SOL-USD --start 2018-01-01
    python scripts/compare_strategies.py --csv-dir my_data   # use your own CSVs named <SYMBOL>.csv

Prices are adjusted for splits and dividends, so buy & hold includes reinvested dividends.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tradingbot.backtest import compute_metrics, run_backtest  # noqa: E402
from tradingbot.data import load_csv  # noqa: E402
from tradingbot.risk import RiskManager  # noqa: E402
from tradingbot.strategies import STRATEGIES, get_strategy  # noqa: E402

CONFIGS = {
    # The CLI's defaults: small positions with stops, take-profits and a drawdown halt.
    "default risk": lambda: RiskManager(0.02, 0.95, 0.05, 0.10, 0.25),
    # Follow the signals with nearly all the money and no protective exits.
    "signals only": lambda: RiskManager(1.0, 0.95, None, None, None),
}


def fetch_yahoo(symbol: str, start: str, path: Path) -> None:
    p1 = int(pd.Timestamp(start).timestamp())
    p2 = int(time.time())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?period1={p1}&period2={p2}&interval=1d&events=div,split")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.load(resp)["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    df = pd.DataFrame({
        "date": pd.to_datetime(result["timestamp"], unit="s").normalize(),
        "open": quote["open"], "high": quote["high"], "low": quote["low"],
        "close": quote["close"], "volume": quote["volume"],
    })
    adj = result["indicators"].get("adjclose", [{}])[0].get("adjclose")
    if adj:
        factor = pd.Series(adj, dtype=float) / pd.Series(quote["close"], dtype=float)
        for col in ("open", "high", "low", "close"):
            df[col] = df[col] * factor
    df.dropna().drop_duplicates("date", keep="last").to_csv(path, index=False)


def repair_scale_glitches(df: pd.DataFrame, symbol: str, max_bars: int = 3) -> pd.DataFrame:
    """Fix short runs of bars quoted at the wrong scale (e.g. 1/10 or 1/100 of the true price).

    Yahoo sometimes shows a few days at the wrong scale around a split, then snaps back. A run is
    fixed only if prices jump by at least 5x and return to the original level within max_bars bars,
    so real crashes and real splits (which don't revert) are left alone."""
    df = df.copy()
    close = df["close"].to_numpy()
    i = 1
    while i < len(df):
        jump = close[i] / close[i - 1]
        if jump > 5 or jump < 0.2:
            for j in range(i + 1, min(i + 1 + max_bars, len(df))):
                back = close[j] / close[j - 1]
                if 0.8 < jump * back < 1.25:  # price returned to the earlier level
                    factor = round(1 / jump) if jump < 1 else 1 / round(jump)
                    cols = ["open", "high", "low", "close"]
                    df.iloc[i:j, [df.columns.get_loc(c) for c in cols]] *= factor
                    print(f"note: {symbol} {df.index[i]:%Y-%m-%d}..{df.index[j - 1]:%Y-%m-%d} looked "
                          f"{1 / jump if jump < 1 else jump:.0f}x off and was rescaled (data glitch)", file=sys.stderr)
                    close = df["close"].to_numpy()
                    i = j
                    break
        i += 1
    return df


def buy_and_hold(df: pd.DataFrame, cash: float, fee: float, slippage: float) -> dict:
    price = df["open"].iloc[0] * (1 + slippage)
    qty = cash / (price * (1 + fee))
    return compute_metrics(qty * df["close"], [], cash)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", nargs="+", default=["SPY", "QQQ", "AAPL", "BTC-USD", "ETH-USD"],
                    help="Yahoo Finance tickers (crypto as BTC-USD)")
    ap.add_argument("--start", default="2015-01-01")
    ap.add_argument("--csv-dir", default="price_data", help="where CSVs are cached or read from")
    ap.add_argument("--refresh", action="store_true", help="download again even if a CSV exists")
    ap.add_argument("--cash", type=float, default=10_000.0)
    ap.add_argument("--fee", type=float, default=0.001)
    ap.add_argument("--slippage", type=float, default=0.0005)
    ap.add_argument("--out", help="also save every result row to this CSV")
    a = ap.parse_args(argv)

    data_dir = Path(a.csv_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for sym in a.symbols:
        path = data_dir / f"{sym}.csv"
        if a.refresh or not path.exists():
            print(f"Downloading {sym} ...", file=sys.stderr)
            fetch_yahoo(sym, a.start, path)
        full = repair_scale_glitches(load_csv(str(path)).loc[a.start:], sym)
        mid = full.index[0] + (full.index[-1] - full.index[0]) / 2
        periods = {
            "full": full,
            f"{full.index[0]:%Y}-{mid:%Y}": full.loc[:mid],
            f"{mid:%Y}-{full.index[-1]:%Y}": full.loc[mid:],
        }
        for label, (pname, df) in zip(("full", "1st half", "2nd half"), periods.items()):
            def add(strategy, config, m):
                rows.append({"symbol": sym, "period": label, "years": pname, "strategy": strategy,
                             "config": config, "CAGR": m["CAGR %"], "MaxDD": m["Max drawdown %"],
                             "Sharpe": m["Sharpe"], "Trades": m["Trades"], "Final": m["Final equity"]})
            add("BUY & HOLD", "-", buy_and_hold(df, a.cash, a.fee, a.slippage))
            for name in STRATEGIES:
                for cname, make_risk in CONFIGS.items():
                    res = run_backtest(df, get_strategy(name), make_risk(), a.cash, a.fee, a.slippage)
                    add(name, cname, res.metrics)

    out = pd.DataFrame(rows)
    if a.out:
        out.to_csv(a.out, index=False)

    show = out[out.period == "full"].copy()
    show["CAGR"] = show["CAGR"].map("{:+.1%}".format)
    show["MaxDD"] = show["MaxDD"].map("{:+.1%}".format)
    show["Sharpe"] = show["Sharpe"].map("{:.2f}".format)
    show["Final"] = show["Final"].map("{:,.0f}".format)
    print("Full period (CAGR = yearly return, MaxDD = worst peak-to-trough fall)\n")
    print(show.drop(columns=["period"]).to_string(index=False))

    bh = out[out.strategy == "BUY & HOLD"].set_index(["symbol", "period"])
    s = out[out.strategy != "BUY & HOLD"].copy()
    s["beats return"] = [r.CAGR > bh.loc[(r.symbol, r.period), "CAGR"] for r in s.itertuples()]
    s["beats Sharpe"] = [r.Sharpe > bh.loc[(r.symbol, r.period), "Sharpe"] for r in s.itertuples()]
    n = len(a.symbols) * 3
    print(f"\nTimes each strategy beat buy & hold ({len(a.symbols)} symbols x 3 periods = {n} tests):\n")
    print(s.groupby(["strategy", "config"])[["beats return", "beats Sharpe"]].sum().to_string())

    print("\nBest strategy vs buy & hold, per symbol and period:\n")
    for (sym, period), g in s.groupby(["symbol", "period"], sort=False):
        best = g.loc[g.CAGR.idxmax()]
        print(f"{sym:9} {best.years:10} buy & hold {bh.loc[(sym, period), 'CAGR']:+7.1%}   "
              f"best {best.strategy} / {best.config} {best.CAGR:+7.1%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
