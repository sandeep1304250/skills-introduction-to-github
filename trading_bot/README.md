# Trading Bot (India, NSE)

A small, modular trading bot in Python for Indian markets. It backtests strategies on NSE price history and **paper-trades** NSE ETFs and stocks on live prices from your **Angel One** account. It never places a real order.

> ⚠️ **Disclaimer.** This is educational software, not financial advice. The bundled strategies are simple
> textbook examples with **no proven edge**: in the backtests below, buying and holding beat all of them.
> Never trade money you can't afford to lose.

## Features

- **Strategies**: SMA crossover (`sma_cross`), RSI mean reversion (`rsi`) and Donchian breakout (`breakout`). Add your own by subclassing `Strategy`.
- **Risk management**: sizes each position so that a stop-out loses a fixed share of equity, caps position size, sets stop-loss and take-profit levels, and stops opening new positions after a set drawdown.
- **Backtester**: signals fire on a bar's close and fill at the next bar's open, so there is no look-ahead. It models costs and slippage, fills at the open when price gaps through a stop, and reports total return, CAGR, Sharpe, max drawdown, win rate and profit factor.
- **Indian market defaults**: NSE symbols, prices and cash in rupees, whole units only (NSE has no fractional shares), about 0.15% cost per trade, and candle times in IST.
- **Paper trading**: live NSE candles and last traded price from Angel One SmartAPI, with every fill simulated. Or replay history from Yahoo Finance with no login.
- **Restart-safe**: cash, holdings, entry price and drawdown peak are saved to a JSON state file.

## Quick start

```bash
pip install -r requirements.txt

# Backtest on NSE daily history (Yahoo Finance, dividend-adjusted, no login)
python -m tradingbot backtest --symbol NIFTYBEES --strategy sma_cross
python -m tradingbot backtest --symbol RELIANCE --strategy breakout --param entry=55 --param exit=20 --start 2018-01-01 --trades

# "Signals only": nearly fully invested, no stops, the setting that did best in the comparison below
python -m tradingbot backtest --symbol JUNIORBEES --risk-per-trade 1 --stop-loss 0 --take-profit 0 --max-drawdown 0

# Your own data (CSV columns: date/timestamp, open, high, low, close, volume), or synthetic data
python -m tradingbot backtest --source csv --csv mydata.csv
python -m tradingbot backtest --source synthetic --bars 1000

# Paper-trade by replaying history quickly (no login)
python -m tradingbot paper --symbol GOLDBEES --start 2024-01-01
```

Symbols are NSE symbols; the bot adds `.NS` for Yahoo. Yahoo tickers such as `^NSEI` (the Nifty 50 index) work too. Starting cash defaults to Rs 10,000 (`--cash`).

### Comparing every strategy with buy & hold

```bash
python scripts/compare_strategies.py                    # ^NSEI, NIFTYBEES, JUNIORBEES, BANKBEES, GOLDBEES since 2015
python scripts/compare_strategies.py --symbols RELIANCE HDFCBANK TCS --start 2018-01-01 --out results.csv
```

This downloads daily, dividend-adjusted prices into `price_data/` and backtests each strategy with the default risk settings and with "signals only", over the full period and each half. It then counts how often each strategy beat buy & hold. Use `--csv-dir` to point it at your own CSVs named `<SYMBOL>.csv`.

Yahoo's NSE history has a few one- or two-day prices that are 10× or 100× off (NIFTYBEES, BANKBEES and GOLDBEES around 19–20 Dec 2019). The bot repairs these on download and prints a note for each, so they don't show up as fake 90% crashes.

In a run from 2015 to late 2026 with 0.15% costs, **buy & hold beat the best strategy over the full period on every asset tested**:

| Asset | Buy & hold CAGR | Best strategy CAGR |
|---|---|---|
| Nifty 50 (^NSEI, no dividends) | 9.9% | 7.9% |
| NIFTYBEES | 11.0% | 8.0% |
| JUNIORBEES | 12.8% | 9.8% |
| BANKBEES | 10.9% | 7.2% |
| GOLDBEES | 12.6% | 8.8% |
| RELIANCE | 17.0% | 8.5% |
| HDFCBANK | 12.5% | 8.2% |
| TCS | 8.4% | 5.2% |

The strategies mostly had smaller drawdowns, and every sale is a taxable event, which widens the gap further. For long-term savings, a monthly SIP in a Nifty 50 index fund or ETF is the simpler choice. Treat the bot as a way to learn and test ideas.

## Paper trading on Angel One data

Angel One's SmartAPI gives the bot live NSE daily candles and the last traded price. The bot simulates every order: **it has no code that places a real order.**

You need four things, all from [smartapi.angelbroking.com](https://smartapi.angelbroking.com):

1. **API key:** sign in with your Angel One client ID and create an app.
2. **Client ID** and **PIN (MPIN):** the ones you log in to Angel One with.
3. **TOTP secret:** enable TOTP for SmartAPI and copy the text key shown next to the QR code (not the 6-digit code). The bot uses it to make the login code itself.

Never commit these or paste them into a chat: this repository is public.

```bash
export ANGEL_API_KEY=... ANGEL_CLIENT_CODE=... ANGEL_PIN=... ANGEL_TOTP_SECRET=...
python -m tradingbot paper --source angelone --symbol NIFTYBEES --cash 10000 \
    --strategy sma_cross --risk-per-trade 1 --stop-loss 0 --take-profit 0 --max-drawdown 0 -v
```

- It checks every hour (`--interval`, in seconds) and acts once per **closed** candle. A daily candle closes after NSE shuts at 3:30 pm IST, so expect a trade every few weeks, not every day.
- `--timeframe 1h`, `15m`, `5m` or `1m` give more frequent signals (for learning; costs eat short-term trading).
- Press Ctrl+C to stop. The paper account is saved to `.tradingbot_paper_state.json`, and running the same command again picks up where you left off. Delete that file to start over.

## Run it on a server (works from a phone)

The bot needs a machine that stays on, not a powerful one. The smallest Ubuntu 24.04 plan is enough, for example **AWS Lightsail** (about $5 a month, often free for the first months) in the **Mumbai (ap-south-1)** region. Sign up with your real Indian address, phone number and an international-enabled debit or credit card. Open no ports except SSH: the bot only makes outgoing connections.

Lightsail ("Connect using SSH"), DigitalOcean (Droplet Console) and Google Cloud (SSH) all open a terminal on the server in your browser, so you don't need a computer. On a phone, turn the screen sideways, or use an SSH app such as Termius.

Paste this one line into the server's terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/sandeep1304250/skills-introduction-to-github/main/trading_bot/deploy/install.sh | bash
```

It installs everything, asks for your four Angel One values (the PIN and TOTP secret are hidden as you type), checks them with a read-only price lookup, and starts paper trading NIFTYBEES with Rs 10,000 of pretend cash. Your details are saved only on the server, in `~/.angelone.env`, readable only by you. Then:

| To | Run |
|---|---|
| See what it is doing | `bash ~/bot/trading_bot/deploy/install.sh --status` |
| Restart paper trading with Rs 25,000 | `bash ~/bot/trading_bot/deploy/install.sh --paper-cash 25000` |
| Paper-trade another symbol | `bash ~/bot/trading_bot/deploy/install.sh --symbol JUNIORBEES` |
| Re-enter your Angel One details | `bash ~/bot/trading_bot/deploy/install.sh --credentials` |
| Get the latest code | `bash ~/bot/trading_bot/deploy/install.sh --update` |
| Follow the log | `journalctl -u tradingbot -f` (Ctrl+C stops following, not the bot) |
| Stop the bot | `sudo systemctl stop tradingbot` |

`--paper-cash` and `--symbol` start a fresh paper account and keep the old one as a backup in `~/bot-state/`. The installer is safe to run again. It is a systemd service, [`deploy/tradingbot.service`](deploy/tradingbot.service), so it starts on boot and restarts after a crash. Keep the server patched (`sudo apt upgrade`). If you think the server or your details were exposed, change your MPIN and regenerate the TOTP and API key on SmartAPI.

## Costs and tax (India)

- The default `--fee 0.0015` (0.15% per side) is a rough total of brokerage, STT, exchange charges, stamp duty and GST for delivery trades. `--slippage 0.0005` adds 0.05%. Check Angel One's charges for your plan.
- Gains on listed equity and equity ETFs held up to 12 months are short-term (STCG, 20% at the time of writing). Over 12 months they are long-term (LTCG, 12.5% above Rs 1.25 lakh a year). Gold ETFs are taxed differently. Rules change, so confirm with a chartered accountant. Backtest returns here are **before tax**.

## Risk options

| Flag | Default | Meaning |
|---|---|---|
| `--risk-per-trade` | 0.02 | Share of equity lost if the stop is hit |
| `--max-position` | 0.95 | Largest position, as a share of equity |
| `--stop-loss` | 0.05 | Stop distance below entry (0 turns it off) |
| `--take-profit` | 0.10 | Target distance above entry (0 turns it off) |
| `--max-drawdown` | 0.25 | Stop opening positions after this drop from peak equity (0 turns it off) |
| `--fee` / `--slippage` | 0.0015 / 0.0005 | Simulated costs per trade |

## Strategies

| Name | Buys when | Sells when | Parameters (defaults) |
|---|---|---|---|
| `sma_cross` | fast SMA crosses above slow SMA | fast crosses below slow | `fast=20 slow=50` |
| `rsi` | RSI rises back above `oversold` | RSI falls back below `overbought` | `period=14 oversold=30 overbought=70` |
| `breakout` | close beats the highest high of the last `entry` bars | close falls under the lowest low of the last `exit` bars | `entry=20 exit=10` |

## Writing a strategy

```python
from tradingbot.strategies import Signal, Strategy, STRATEGIES

class Momentum(Strategy):
    name = "momentum"
    def __init__(self, lookback=10): self.lookback = lookback
    @property
    def warmup(self): return self.lookback + 1
    def generate_signals(self, data):
        change = data["close"].pct_change(self.lookback)
        s = (change > 0.05).astype(int) * Signal.BUY
        s[change < -0.05] = Signal.SELL
        return s

STRATEGIES["momentum"] = Momentum
```

Rule: a bar's signal may use only data up to and including that bar. `tests/test_tradingbot.py` checks this for the bundled strategies.

## Layout

```
tradingbot/
  data.py        NSE history from Yahoo Finance, CSV and synthetic data
  angelone.py    Angel One SmartAPI market data (login, candles, last traded price)
  strategies/    Strategy base + SMA crossover, RSI, breakout
  risk.py        position sizing, stops, drawdown halt
  broker.py      PaperBroker (simulated fills, whole units)
  backtest.py    event-driven backtester + metrics
  bot.py         polling paper-trading loop
  cli.py         command-line interface (backtest, paper)
deploy/          install.sh (one-line server setup) + systemd service
scripts/         compare_strategies.py
tests/           pytest suite (`python -m pytest tests`)
```
