"""Command-line interface: `python -m tradingbot {backtest,paper} ...`

Backtest NSE ETFs and stocks, or paper-trade them on live Angel One data. Amounts are in rupees.
The bot never places real orders."""
from __future__ import annotations

import argparse
import logging
import sys

from . import data as datasrc
from .backtest import run_backtest
from .bot import TradingBot
from .broker import PaperBroker
from .risk import RiskManager
from .strategies import STRATEGIES, get_strategy

# About 0.15% a side covers brokerage, STT, exchange charges, stamp duty and GST on NSE delivery
# trades; slippage on a liquid ETF is smaller still.
DEFAULT_FEE = 0.0015
DEFAULT_SLIPPAGE = 0.0005


def parse_params(pairs: list[str]) -> dict:
    out = {}
    for p in pairs or []:
        k, _, v = p.partition("=")
        if not _:
            raise SystemExit(f"--param expects key=value, got '{p}'")
        out[k] = float(v) if "." in v else int(v)
    return out


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tradingbot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--strategy", default="sma_cross", choices=list(STRATEGIES))
    common.add_argument("--param", action="append", metavar="KEY=VALUE", help="strategy parameter, e.g. fast=10")
    common.add_argument("--cash", type=float, default=10_000.0, help="starting cash in rupees")
    common.add_argument("--risk-per-trade", type=float, default=0.02)
    common.add_argument("--max-position", type=float, default=0.95)
    common.add_argument("--stop-loss", type=float, default=0.05, help="fraction, 0 disables")
    common.add_argument("--take-profit", type=float, default=0.10, help="fraction, 0 disables")
    common.add_argument("--max-drawdown", type=float, default=0.25, help="fraction, 0 disables")
    common.add_argument("--fee", type=float, default=DEFAULT_FEE, help="cost per trade as a fraction")
    common.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE)
    common.add_argument("-v", "--verbose", action="store_true")

    source = argparse.ArgumentParser(add_help=False)
    source.add_argument("--source", choices=["yahoo", "angelone", "csv", "synthetic"], default="yahoo",
                        help="yahoo = long NSE daily history, no login (backtests, replays); "
                             "angelone = live NSE data from your Angel One account (paper trading)")
    source.add_argument("--symbol", default="NIFTYBEES", help="NSE symbol, e.g. NIFTYBEES, JUNIORBEES, RELIANCE")
    source.add_argument("--timeframe", default="1d", help="bar size: 1d (default); Angel One also 1h, 15m, 5m, 1m")
    source.add_argument("--start", default="2015-01-01", help="first date for --source yahoo")
    source.add_argument("--csv", help="path to OHLCV CSV (with --source csv)")
    source.add_argument("--bars", type=int, default=1000, help="bars for --source synthetic")
    source.add_argument("--seed", type=int, default=42)

    bt = sub.add_parser("backtest", parents=[common, source], help="test a strategy on historical data")
    bt.add_argument("--trades", action="store_true", help="print the trade list")
    bt.add_argument("--plot", help="save an equity-curve PNG to this path (needs matplotlib)")

    p = sub.add_parser("paper", parents=[common, source],
                       help="simulated trading: live on Angel One data, or a fast replay of history")
    p.add_argument("--interval", type=float, default=3600.0, help="seconds between polls (live data)")
    p.add_argument("--steps", type=int, help="stop after N polls")
    p.add_argument("--state-file", default=".tradingbot_paper_state.json")
    return ap


def make_risk(a) -> RiskManager:
    return RiskManager(a.risk_per_trade, a.max_position, a.stop_loss or None, a.take_profit or None, a.max_drawdown or None)


def load_history(a):
    if a.source == "csv":
        if not a.csv:
            raise SystemExit("--source csv needs --csv PATH")
        return datasrc.load_csv(a.csv)
    if a.source == "yahoo":
        return datasrc.fetch_yahoo(a.symbol, a.start, a.timeframe)
    if a.source == "angelone":
        from .angelone import AngelOneClient
        client = AngelOneClient.from_env()
        _, token = client.find_symbol(a.symbol)
        return client.candles(token, a.timeframe)
    return datasrc.synthetic(a.bars, seed=a.seed)


def cmd_backtest(a) -> int:
    df = load_history(a)
    strategy = get_strategy(a.strategy, **parse_params(a.param))
    res = run_backtest(df, strategy, make_risk(a), a.cash, a.fee, a.slippage)
    first, last = df["close"].iloc[0], df["close"].iloc[-1]
    label = a.symbol if a.source in ("yahoo", "angelone") else f"{a.source} data"
    print(f"{label}: {strategy.name} {vars(strategy)}  |  {len(df)} bars {df.index[0]} -> {df.index[-1]}")
    print(f"Buy & hold return: {last / first - 1:.2%}\n")
    print(res.summary())
    if a.trades:
        print("\nentry_time           exit_time            entry      exit       pnl        reason")
        for t in res.trades:
            print(f"{str(t.entry_time):20} {str(t.exit_time):20} {t.entry_price:<10.2f} {t.exit_price:<10.2f} "
                  f"{t.pnl:<10.2f} {t.reason}")
    if a.plot:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(10, 4))
        res.equity.plot(ax=ax, label="strategy")
        (df["close"] / first * a.cash).plot(ax=ax, label="buy & hold", alpha=0.6)
        ax.legend(); ax.set_ylabel("equity (Rs)"); fig.tight_layout(); fig.savefig(a.plot)
        print(f"\nSaved equity curve to {a.plot}")
    return 0


def make_feed(a, strategy):
    """Returns a callable producing (closed_bars, last_price), or None when a replay ends."""
    lookback = max(strategy.warmup * 3, 200)
    if a.source == "angelone":
        import pandas as pd

        from .angelone import IST, AngelOneClient, closed_bars
        client = AngelOneClient.from_env()
        tradingsymbol, token = client.find_symbol(a.symbol)
        print(f"Angel One: paper trading {tradingsymbol} (NSE token {token}) on {a.timeframe} candles")

        def feed():
            now = pd.Timestamp.now(tz=IST)
            bars = closed_bars(client.candles(token, a.timeframe), a.timeframe, now)
            return bars.iloc[-lookback:], client.ltp(tradingsymbol, token)
        return feed

    # Replay history one bar at a time: a fast dry run of the paper-trading loop.
    history = load_history(a)
    state = {"i": strategy.warmup}

    def feed():
        i = state["i"]
        if i >= len(history):
            return None
        state["i"] += 1
        window = history.iloc[max(0, i - lookback):i]
        return window, float(window["close"].iloc[-1])
    return feed


def cmd_paper(a) -> int:
    strategy = get_strategy(a.strategy, **parse_params(a.param))
    broker = PaperBroker(a.cash, a.fee, a.slippage)  # whole units, as on NSE
    bot = TradingBot(strategy, broker, make_risk(a), a.state_file)
    feed = make_feed(a, strategy)
    # Live data polls on an interval; replayed history runs as fast as possible.
    interval = a.interval if a.source == "angelone" else 0.0
    bot.run(feed, interval=interval, max_steps=a.steps)
    print(f"\nDone. {len(broker.fills)} fills. Cash=Rs {broker.cash:,.2f} position={broker.position:g} {a.symbol}")
    return 0


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")
    if a.cmd == "backtest":
        return cmd_backtest(a)
    return cmd_paper(a)


if __name__ == "__main__":
    sys.exit(main())
