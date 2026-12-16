# Trading Bot

A small, modular trading bot in Python. You can backtest it, paper-trade it, and, if you choose to, connect it to a crypto exchange through [ccxt](https://github.com/ccxt/ccxt).

> ⚠️ **Disclaimer.** This is educational software, not financial advice. The bundled strategies are simple
> textbook examples with **no proven edge**. Backtests on synthetic data mean nothing about real markets.
> Never trade money you can't afford to lose.

## Features

- **Strategies**: SMA crossover (`sma_cross`), RSI mean reversion (`rsi`) and Donchian breakout (`breakout`). Add your own by subclassing `Strategy`.
- **Risk management**: sizes each position so that a stop-out loses a fixed share of equity, caps position size, sets stop-loss and take-profit levels, and stops opening new positions after a set drawdown.
- **Backtester**: signals fire on a bar's close and fill at the next bar's open, so there is no look-ahead. It models fees and slippage, fills at the open when price gaps through a stop, and reports total return, CAGR, Sharpe, max drawdown, win rate and profit factor.
- **Paper trading**: replays CSV or synthetic data, or reads live exchange prices while simulating the fills.
- **Live trading** (opt-in): market orders through ccxt, or on Robinhood Crypto through its official API. ccxt uses the exchange testnet by default; Robinhood has no testnet. Both need explicit flags before they touch real funds.
- **Restart-safe**: entry price and drawdown peak are saved to a JSON state file.

## Quick start

```bash
cd trading_bot
pip install -r requirements.txt

# Backtest on synthetic data
python -m tradingbot backtest
python -m tradingbot backtest --strategy rsi --param period=14 --param oversold=25 --trades
python -m tradingbot backtest --strategy breakout --param entry=20 --param exit=10

# Backtest on your own data (CSV columns: date/timestamp, open, high, low, close, volume)
python -m tradingbot backtest --source csv --csv prices.csv --plot equity.png

# Backtest on real exchange candles (pip install ccxt)
python -m tradingbot backtest --source ccxt --exchange binance --symbol BTC/USDT --timeframe 1h --bars 1000

# Paper trade: replay synthetic bars quickly, or follow live prices every 60 s
python -m tradingbot paper -v
python -m tradingbot paper --source ccxt --symbol ETH/USDT --timeframe 15m --interval 60 -v
```

### Comparing every strategy with buy & hold on real prices

```bash
python scripts/compare_strategies.py                                   # SPY, QQQ, AAPL, BTC-USD, ETH-USD since 2015
python scripts/compare_strategies.py --symbols VTI SOL-USD --start 2018-01-01 --out results.csv
```

This downloads daily, dividend-adjusted prices from Yahoo Finance into `price_data/`, backtests each strategy with the default risk settings and with "signals only" (nearly fully invested, no stops), and does so over the full period and each half. It then counts how often each strategy beat buy & hold. Use `--csv-dir` to point it at your own CSVs named `<SYMBOL>.csv`.

In a run from 2015 to late 2026, buy & hold beat every strategy on SPY, QQQ and AAPL in every period. On BTC and ETH, the trend-following strategies (`sma_cross`, `breakout`) with "signals only" roughly matched or beat buy & hold, with much smaller drawdowns. That's a small sample of two coins that survived, so treat it as a lead to investigate, not a proven edge.

### Practising with paper trading on live prices

Paper mode reads real prices from a public exchange feed but simulates every order, so it needs no account and no API keys.

```bash
pip install ccxt
python -m tradingbot paper --source ccxt --exchange kraken --symbol BTC/USD --timeframe 5m --interval 60 -v
```

- Short timeframes (`1m`, `5m`) produce trades sooner, because the bot acts once per closed candle.
- Press Ctrl+C to stop. Cash, position and entry price are saved to `.tradingbot_paper_state.json`, and running the same command again picks up where you left off. Delete that file to start over with fresh cash.
- Binance blocks some countries, including the US. If you get a network error, try `--exchange kraken` or `--exchange coinbase` with a `/USD` pair.

### Live trading

```bash
export EXCHANGE_API_KEY=...  EXCHANGE_API_SECRET=...
python -m tradingbot live --source ccxt --exchange binance --symbol BTC/USDT -v          # testnet
python -m tradingbot live --source ccxt ... --no-sandbox --yes-i-understand              # REAL money
```

The bot is **long-only** and trades one symbol at a time. Use API keys with trading permission only, never withdrawal permission.

### Live crypto trading on Robinhood

Robinhood's official [Crypto Trading API](https://robinhood.com/us/en/support/articles/crypto-api/) places the orders. It has no price history, so candles come from Coinbase's free public feed (`--source coinbase`); prices on the two venues track each other closely, and the bot uses Robinhood's own quote when it sizes orders. **Robinhood has no testnet: every order is real.**

1. `pip install pynacl`, then `python -m tradingbot.robinhood keygen` to make a key pair.
2. In Robinhood on the web, create a crypto API credential, paste in the **public** key, and allow trading only (no transfers).
3. Export the API key Robinhood shows you and your **private** key:
   ```bash
   export ROBINHOOD_API_KEY=rh-api-...  ROBINHOOD_PRIVATE_KEY=...
   ```
4. Paper-trade the exact strategy first, on the same live candles:
   ```bash
   python -m tradingbot paper --source coinbase --symbol BTC-USD --timeframe 1d --strategy sma_cross \
       --risk-per-trade 1 --stop-loss 0 --take-profit 0 --max-drawdown 0 --interval 3600 -v
   ```
5. Go live with a hard per-order cap:
   ```bash
   python -m tradingbot live --broker robinhood --source coinbase --symbol BTC-USD --timeframe 1d \
       --strategy sma_cross --risk-per-trade 1 --stop-loss 0 --take-profit 0 --max-drawdown 0 \
       --max-order-usd 100 --interval 3600 --yes-i-understand -v
   ```

The settings in steps 4 and 5 are the "signals only" trend-following setup that held up best on BTC and ETH in `scripts/compare_strategies.py` (`--strategy breakout` is the other one). The bot checks every hour and acts once per closed daily candle, so it trades rarely. It buys only on a fresh crossover or breakout, so it may wait days or weeks before its first trade. `--max-order-usd` caps each buy whatever the position sizing says. Keep it running (e.g. under `tmux`, `systemd` or a small cloud VM); restarting is safe because state is saved to `--state-file`.

### Paper trading in India on Angel One data

Robinhood serves US residents only. In India, the bot can paper-trade NSE ETFs and stocks on real prices from **Angel One's SmartAPI**: daily candles and the last traded price. **Only paper trading is supported**: this mode never places an order. Simulated fills use whole units (NSE has no fractional shares) and about 0.15% cost per trade.

You need four things, all from [smartapi.angelbroking.com](https://smartapi.angelbroking.com):

1. **API key:** sign in with your Angel One client ID and create an app.
2. **Client ID** and **PIN (MPIN):** the ones you log in to Angel One with.
3. **TOTP secret:** enable TOTP for SmartAPI. Copy the text key shown next to the QR code (not the 6-digit code); the bot uses it to make the login code itself.

On the server (choose the **Mumbai** region for Indian markets), after the quick install:

```bash
bash ~/bot/trading_bot/deploy/install.sh --angelone NIFTYBEES     # asks for the four values, checks them read-only
bash ~/bot/trading_bot/deploy/install.sh --paper-cash 10000       # pretend starting cash, in rupees
bash ~/bot/trading_bot/deploy/install.sh --status
```

The details are saved to `~/.angelone.env` (readable only by you). To switch back to BTC, run `--angelone off`. Or run it directly:

```bash
export ANGEL_API_KEY=... ANGEL_CLIENT_CODE=... ANGEL_PIN=... ANGEL_TOTP_SECRET=...
python -m tradingbot paper --source angelone --symbol NIFTYBEES --timeframe 1d --cash 10000 --fee 0.0015 \
    --strategy sma_cross --risk-per-trade 1 --stop-loss 0 --take-profit 0 --max-drawdown 0 --interval 3600 -v
```

`scripts/compare_strategies.py --symbols NIFTYBEES.NS JUNIORBEES.NS GOLDBEES.NS --fee 0.0015` backtests the same assets. From 2015 to 2026, buy & hold beat every strategy on every Indian asset tested over the full period, before tax. A monthly SIP in a Nifty 50 index fund or ETF is the simpler choice; treat this mode as a way to learn.

## Deploy to a server

The bot checks prices once an hour, so it needs a machine that stays on, not a powerful one. The smallest Ubuntu 24.04 plan from any cloud provider is enough. Pick a **US region** (Robinhood's crypto API is for US customers), log in with an SSH key, and open no ports except SSH: the bot only makes outgoing connections.

### Quick install (works from a phone)

Most providers let you open a terminal on the server in your browser, so you don't need a computer: **AWS Lightsail** ("Connect using SSH"), **DigitalOcean** (Access → Droplet Console) or **Google Cloud** (SSH). On a phone, turn the screen sideways, or use an SSH app such as Termius.

Paste this one line into the server's terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/sandeep1304250/skills-introduction-to-github/main/trading_bot/deploy/install.sh | bash
```

It installs everything, creates your Robinhood key pair on the server (the private key never leaves it), and starts the bot in **paper** mode with $10,000 of pretend cash. To paper-trade with the amount you actually plan to invest, run `bash ~/bot/trading_bot/deploy/install.sh --paper-cash 500`. This starts a fresh paper account with $500 and keeps the old one as a backup. Then:

1. Copy the **public key** it prints. On robinhood.com, create a crypto API credential with it, allowing trading only and never transfers. In a phone browser, turn on "Request desktop site".
2. Save the API key Robinhood gives you. This also checks it, read-only:
   `bash ~/bot/trading_bot/deploy/install.sh --api-key rh-api-XXXX`
3. Check on it any time: `bash ~/bot/trading_bot/deploy/install.sh --status`
4. After a few weeks of paper trading, go live with a cap per buy (it asks you to type `yes`):
   `bash ~/bot/trading_bot/deploy/install.sh --live 100`

Other options: `--paper` (back to simulated trading), `--paper-cash AMOUNT` (restart paper trading with that much pretend cash; if you are live, it is saved for the next `--paper`), `--update` (pull the latest code and restart; a live bot stays live), `--public-key` (show the key again). The kill switch is `sudo systemctl stop tradingbot`.

### Manual install

These are the same steps the installer runs.

```bash
sudo apt update && sudo apt install -y python3-venv git
sudo timedatectl set-ntp true      # signed Robinhood requests expire after ~30 s, so keep the clock in sync

git clone https://github.com/sandeep1304250/skills-introduction-to-github.git ~/bot
cd ~/bot/trading_bot
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pynacl
mkdir -p ~/bot-state
```

Put your keys in a file only you can read. **Never commit them**: this repository is public.

```bash
cat > ~/.robinhood.env <<'KEYS'
ROBINHOOD_API_KEY=rh-api-...
ROBINHOOD_PRIVATE_KEY=...
KEYS
chmod 600 ~/.robinhood.env
```

Install the service, which starts the bot on boot and restarts it if it crashes:

```bash
sudo cp deploy/tradingbot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now tradingbot
journalctl -u tradingbot -f        # follow the log; Ctrl+C stops following, not the bot
```

[`deploy/tradingbot.service`](deploy/tradingbot.service) assumes user `ubuntu` and the paths above, and it **paper-trades** as shipped. Leave it that way for a few weeks. To check your keys before going live, run the bot once by hand. It connects, prints your buying power and holdings, and then stops (it trades only if a signal happens to fire right then):

```bash
set -a && . ~/.robinhood.env && set +a
.venv/bin/python -m tradingbot live --broker robinhood --source coinbase --symbol BTC-USD \
    --steps 1 --interval 0 --max-order-usd 5 --state-file ~/bot-state/check.json --yes-i-understand -v
```

To go live, edit `ExecStart` in `/etc/systemd/system/tradingbot.service` as its header comment describes (`live --broker robinhood`, `--max-order-usd`, `--yes-i-understand`, a separate state file), then `sudo systemctl daemon-reload && sudo systemctl restart tradingbot`.

| To | Run |
|---|---|
| See recent activity | `journalctl -u tradingbot -n 50` |
| Stop trading now (kill switch) | `sudo systemctl stop tradingbot` |
| Check it is running | `systemctl status tradingbot` |
| Update the code | `cd ~/bot && git pull && sudo systemctl restart tradingbot` |

Turn on order notifications in the Robinhood app so you see every trade the bot makes. Keep the server patched (`sudo apt upgrade`). If you suspect the server is compromised, delete the API credential in Robinhood first.

## Risk options

| Flag | Default | Meaning |
|---|---|---|
| `--risk-per-trade` | 0.02 | Share of equity lost if the stop is hit |
| `--max-position` | 0.95 | Largest position, as a share of equity |
| `--stop-loss` | 0.05 | Stop distance below entry (0 turns it off) |
| `--take-profit` | 0.10 | Target distance above entry (0 turns it off) |
| `--max-drawdown` | 0.25 | Stop opening positions after this drop from peak equity (0 turns it off) |
| `--fee` / `--slippage` | 0.001 / 0.0005 | Simulated costs |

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
  data.py        CSV / synthetic / ccxt / Coinbase data
  strategies/    Strategy base + SMA crossover, RSI, breakout
  risk.py        position sizing, stops, drawdown halt
  broker.py      PaperBroker (simulated), CCXTBroker (real orders)
  backtest.py    event-driven backtester + metrics
  bot.py         polling trading loop
  cli.py         command-line interface
  robinhood.py   Robinhood Crypto API client and broker
  angelone.py    Angel One SmartAPI market data (India, paper trading)
deploy/          install.sh (one-line server setup) + systemd service
scripts/         compare_strategies.py
tests/           pytest suite (`python -m pytest tests`)
```
