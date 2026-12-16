"""Command-line interface: `python -m tradingbot {backtest,paper,live} ...`"""
from __future__ import annotations

import argparse
import logging
import os
import sys

from . import data as datasrc
from .backtest import run_backtest
from .bot import TradingBot
from .broker import CCXTBroker, PaperBroker
from .risk import RiskManager
from .strategies import STRATEGIES, get_strategy


def parse_params(pairs: list[str]) -> dict:
    out = {}
    for p in pairs or []:
        k, _, v = p.partition("=")
        if not _:
            raise SystemExit(f"--param expects key=value, got '{p}'")
        out[k] = float(v) if "." in v else int(v)
    return out


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tradingbot", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--strategy", default="sma_cross", choices=list(STRATEGIES))
    common.add_argument("--param", action="append", metavar="KEY=VALUE", help="strategy parameter, e.g. fast=10")
    common.add_argument("--cash", type=float, default=10_000.0)
    common.add_argument("--risk-per-trade", type=float, default=0.02)
    common.add_argument("--max-position", type=float, default=0.95)
    common.add_argument("--stop-loss", type=float, default=0.05, help="fraction, 0 disables")
    common.add_argument("--take-profit", type=float, default=0.10, help="fraction, 0 disables")
    common.add_argument("--max-drawdown", type=float, default=0.25, help="fraction, 0 disables")
    common.add_argument("--fee", type=float, default=0.001)
    common.add_argument("--slippage", type=float, default=0.0005)
    common.add_argument("-v", "--verbose", action="store_true")

    source = argparse.ArgumentParser(add_help=False)
    source.add_argument("--source", choices=["synthetic", "csv", "ccxt", "coinbase", "angelone"], default="synthetic",
                        help="coinbase = free public candles, symbol like BTC-USD; "
                             "angelone = Angel One NSE data, symbol like NIFTYBEES (paper trading only)")
    source.add_argument("--csv", help="path to OHLCV CSV (with --source csv)")
    source.add_argument("--exchange", default="binance", help="ccxt exchange id")
    source.add_argument("--symbol", default="BTC/USDT")
    source.add_argument("--timeframe", default="1h")
    source.add_argument("--bars", type=int, default=1000)
    source.add_argument("--seed", type=int, default=42)

    bt = sub.add_parser("backtest", parents=[common, source], help="test a strategy on historical data")
    bt.add_argument("--trades", action="store_true", help="print the trade list")
    bt.add_argument("--plot", help="save an equity-curve PNG to this path (needs matplotlib)")

    for name, help_ in (("paper", "simulated trading on live or replayed data"),
                        ("live", "REAL orders on an exchange via ccxt")):
        p = sub.add_parser(name, parents=[common, source], help=help_)
        p.add_argument("--interval", type=float, default=60.0, help="seconds between polls")
        p.add_argument("--steps", type=int, help="stop after N polls")
        p.add_argument("--state-file", default=f".tradingbot_{name}_state.json")
        if name == "live":
            p.add_argument("--no-sandbox", action="store_true", help="trade on the real exchange, not its testnet")
            p.add_argument("--yes-i-understand", action="store_true", help="confirm you accept the risk of real losses")
            p.add_argument("--broker", choices=["ccxt", "robinhood"], default="ccxt",
                           help="robinhood = Robinhood Crypto API (real money, no testnet)")
            p.add_argument("--max-order-usd", type=float,
                           help="hard cap on the dollar value of any single buy (Robinhood)")
    return ap


def make_risk(a) -> RiskManager:
    return RiskManager(a.risk_per_trade, a.max_position, a.stop_loss or None, a.take_profit or None, a.max_drawdown or None)


def load_history(a):
    if a.source == "csv":
        if not a.csv:
            raise SystemExit("--source csv needs --csv PATH")
        return datasrc.load_csv(a.csv)
    if a.source == "ccxt":
        return datasrc.fetch_ccxt(a.exchange, a.symbol, a.timeframe, a.bars)
    if a.source == "coinbase":
        return datasrc.fetch_coinbase(a.symbol, a.timeframe, min(a.bars, 300))
    if a.source == "angelone":
        from .angelone import AngelOneClient
        client = AngelOneClient.from_env()
        _, token = client.find_symbol(a.symbol)
        return client.candles(token, a.timeframe).iloc[-a.bars:]
    return datasrc.synthetic(a.bars, seed=a.seed)


def cmd_backtest(a) -> int:
    df = load_history(a)
    strategy = get_strategy(a.strategy, **parse_params(a.param))
    res = run_backtest(df, strategy, make_risk(a), a.cash, a.fee, a.slippage)
    first, last = df["close"].iloc[0], df["close"].iloc[-1]
    print(f"Strategy: {strategy.name} {vars(strategy)}  |  {len(df)} bars {df.index[0]} -> {df.index[-1]}")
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
        ax.legend(); ax.set_ylabel("equity"); fig.tight_layout(); fig.savefig(a.plot)
        print(f"\nSaved equity curve to {a.plot}")
    return 0


def make_feed(a, strategy, price_fn=None):
    """Returns a callable producing (closed_bars, last_price).

    price_fn, if given, supplies the latest price (e.g. the broker's own quote)."""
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
    if a.source == "coinbase":
        if strategy.warmup + 2 > 300:
            raise SystemExit("Coinbase returns at most 300 candles; use a strategy with a shorter warm-up.")

        def feed():
            df = datasrc.fetch_coinbase(a.symbol, a.timeframe, 300)
            closed = df.iloc[:-1]  # drop the still-forming candle
            price = price_fn() if price_fn else float(df["close"].iloc[-1])
            return closed, price
        return feed
    if a.source == "ccxt":
        import ccxt
        ex = getattr(ccxt, a.exchange)({"enableRateLimit": True})

        def feed():
            df = datasrc.fetch_ccxt(a.exchange, a.symbol, a.timeframe, lookback + 1, exchange=ex)
            price = float(ex.fetch_ticker(a.symbol)["last"])
            return df.iloc[:-1], price  # drop the still-forming candle
        return feed

    # Replay historical/synthetic bars one at a time — useful for dry runs.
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


def make_robinhood_broker(a):
    from .robinhood import RobinhoodCryptoBroker, RobinhoodCryptoClient

    if a.source != "coinbase":
        raise SystemExit("Robinhood has no price history: use --source coinbase for candles.")
    key, private = os.environ.get("ROBINHOOD_API_KEY"), os.environ.get("ROBINHOOD_PRIVATE_KEY")
    if not key or not private:
        raise SystemExit("Set ROBINHOOD_API_KEY and ROBINHOOD_PRIVATE_KEY (see tradingbot/robinhood.py).")
    if not a.yes_i_understand:
        raise SystemExit("Robinhood has no testnet: every order is real. Re-run with --yes-i-understand "
                         "after testing the same command with `paper`.")
    client = RobinhoodCryptoClient(key, private)
    broker = RobinhoodCryptoBroker(client, a.symbol, max_order_usd=a.max_order_usd)
    print(f"Robinhood {broker.symbol}: buying power ${broker.cash:,.2f}, holding {broker.position} {broker.asset}"
          + (f", max ${a.max_order_usd:,.0f} per buy" if a.max_order_usd else ""))
    return broker


def cmd_trade(a, live: bool) -> int:
    strategy = get_strategy(a.strategy, **parse_params(a.param))
    price_fn = None
    if live and a.broker == "robinhood":
        broker = make_robinhood_broker(a)
        price_fn = broker.last_price
    elif live and a.source == "angelone":
        raise SystemExit("Angel One is connected for paper trading only: use `paper --source angelone`.")
    elif live:
        if a.source != "ccxt":
            raise SystemExit("live trading requires --source ccxt")
        key, secret = os.environ.get("EXCHANGE_API_KEY"), os.environ.get("EXCHANGE_API_SECRET")
        if not key or not secret:
            raise SystemExit("Set EXCHANGE_API_KEY and EXCHANGE_API_SECRET environment variables.")
        if a.no_sandbox and not a.yes_i_understand:
            raise SystemExit("Refusing to trade real funds without --yes-i-understand.")
        broker = CCXTBroker(a.exchange, a.symbol, key, secret, sandbox=not a.no_sandbox)
    else:
        # NSE shares and ETFs trade in whole units only.
        broker = PaperBroker(a.cash, a.fee, a.slippage, unit_size=1 if a.source == "angelone" else None)
    bot = TradingBot(strategy, broker, make_risk(a), a.state_file)
    feed = make_feed(a, strategy, price_fn)
    # Live feeds poll on an interval; replayed history runs as fast as possible.
    interval = a.interval if a.source in ("ccxt", "coinbase", "angelone") else 0.0
    bot.run(feed, interval=interval, max_steps=a.steps)
    fills = broker.fills
    print(f"\nDone. {len(fills)} fills. Cash={broker.cash:.2f} position={broker.position:.6f}")
    return 0


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")
    if a.cmd == "backtest":
        return cmd_backtest(a)
    return cmd_trade(a, live=a.cmd == "live")


if __name__ == "__main__":
    sys.exit(main())
