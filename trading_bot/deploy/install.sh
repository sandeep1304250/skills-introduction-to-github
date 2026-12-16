#!/usr/bin/env bash
# shellcheck disable=SC1090  # the key file path is only known at runtime
# One-step setup for running the trading bot on an Ubuntu server, made to be easy from a phone.
#
# Install (paper trading, no real orders):
#   curl -fsSL https://raw.githubusercontent.com/sandeep1304250/skills-introduction-to-github/main/trading_bot/deploy/install.sh | bash
#
# Then, from the same server:
#   bash ~/bot/trading_bot/deploy/install.sh --api-key rh-api-XXXX   # save the key Robinhood gives you
#   bash ~/bot/trading_bot/deploy/install.sh --live 100              # REAL trading, max $100 per buy
#   bash ~/bot/trading_bot/deploy/install.sh --paper                 # back to paper trading
#   bash ~/bot/trading_bot/deploy/install.sh --paper-cash 500        # restart paper trading with $500 pretend cash
#   bash ~/bot/trading_bot/deploy/install.sh --status                # is it running, what did it do
#   bash ~/bot/trading_bot/deploy/install.sh --angelone NIFTYBEES    # India: paper-trade an NSE symbol on Angel One data
#   bash ~/bot/trading_bot/deploy/install.sh --angelone off          # back to BTC (Coinbase data, Robinhood for live)
#   bash ~/bot/trading_bot/deploy/install.sh --update                # pull the latest code and restart
#   sudo systemctl stop tradingbot                                   # kill switch
#
# Safe to run again: it updates what is there and never overwrites your keys.
set -euo pipefail

REPO_URL="${TRADINGBOT_REPO:-https://github.com/sandeep1304250/skills-introduction-to-github.git}"
BRANCH="${TRADINGBOT_BRANCH:-main}"
BOT_DIR="$HOME/bot"
APP_DIR="$BOT_DIR/trading_bot"
STATE_DIR="$HOME/bot-state"
ENV_FILE="$HOME/.robinhood.env"
UNIT=/etc/systemd/system/tradingbot.service
PY="$APP_DIR/.venv/bin/python"
PAPER_CASH_FILE="$STATE_DIR/paper-cash"   # starting cash for paper mode; default 10000
MARKET_FILE="$STATE_DIR/angelone-symbol"  # present = paper-trade this NSE symbol on Angel One data
ANGEL_ENV="$HOME/.angelone.env"

angel_symbol() { cat "$MARKET_FILE" 2>/dev/null || true; }
paper_state() { if [ -n "$(angel_symbol)" ]; then echo "$STATE_DIR/paper-angelone.json"; else echo "$STATE_DIR/paper.json"; fi; }
currency() { if [ -n "$(angel_symbol)" ]; then echo "Rs "; else echo '$'; fi; }

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "Run this as your normal user (e.g. ubuntu), not root. It uses sudo where needed."

install_all() {
  say "Installing system packages"
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv git >/dev/null
  sudo timedatectl set-ntp true || true   # signed Robinhood requests expire after ~30 s

  say "Getting the bot code ($BRANCH)"
  if [ -d "$BOT_DIR/.git" ]; then
    git -C "$BOT_DIR" fetch -q origin "$BRANCH"
    git -C "$BOT_DIR" checkout -q "$BRANCH"
    git -C "$BOT_DIR" merge -q --ff-only "origin/$BRANCH"
  else
    git clone -q -b "$BRANCH" "$REPO_URL" "$BOT_DIR"
  fi

  say "Setting up Python"
  [ -x "$PY" ] || python3 -m venv "$APP_DIR/.venv"
  "$PY" -m pip install -q --upgrade pip
  "$PY" -m pip install -q -r "$APP_DIR/requirements.txt" pynacl
  mkdir -p "$STATE_DIR"

  if [ ! -f "$ENV_FILE" ]; then
    say "Creating your Robinhood key pair"
    ( umask 077; "$PY" - "$ENV_FILE" <<'PYEOF'
import base64, sys
from nacl.signing import SigningKey
key = SigningKey.generate()
with open(sys.argv[1], "w") as f:
    f.write("ROBINHOOD_API_KEY=\n")
    f.write(f"ROBINHOOD_PRIVATE_KEY={base64.b64encode(bytes(key)).decode()}\n")
PYEOF
    )
  fi
  chmod 600 "$ENV_FILE"

  local live_max
  live_max=$(sed -n 's#.* live --broker robinhood --max-order-usd \([0-9.]*\) .*#\1#p' "$UNIT" 2>/dev/null || true)
  if [ -n "$live_max" ]; then
    write_unit live "$live_max"   # an update keeps a live bot live
    sudo systemctl restart tradingbot
    say "Updated. Still LIVE, max \$$live_max per buy."
    return
  fi
  write_unit paper
  sudo systemctl enable -q tradingbot
  sudo systemctl restart tradingbot

  say "Done. The bot is running in PAPER mode (no real orders)."
  show_public_key
  cat <<EOF

In India? Robinhood is for US residents only. Paper-trade NSE ETFs and stocks on
Angel One data instead:  bash $APP_DIR/deploy/install.sh --angelone NIFTYBEES

US, with Robinhood - next steps:
  1. On robinhood.com (phone browser: turn on "Request desktop site"), create a crypto
     API credential. Paste in the public key above. Allow trading only, never transfers.
  2. Save the API key Robinhood shows you:
       bash $APP_DIR/deploy/install.sh --api-key rh-api-XXXX
  3. Let it paper-trade for a few weeks, checking with:
       bash $APP_DIR/deploy/install.sh --status
  4. When you are ready for real money:
       bash $APP_DIR/deploy/install.sh --live 100
EOF
}

show_public_key() {
  [ -f "$ENV_FILE" ] || die "No key file yet. Run the installer first."
  local pub
  pub=$(set -a; . "$ENV_FILE"; "$PY" -c '
import base64, os
from nacl.signing import SigningKey
k = SigningKey(base64.b64decode(os.environ["ROBINHOOD_PRIVATE_KEY"]))
print(base64.b64encode(bytes(k.verify_key)).decode())')
  printf '\nYour PUBLIC key (safe to share with Robinhood):\n\n    %s\n' "$pub"
}

write_unit() {  # write_unit paper | write_unit live MAX_USD
  local mode="$1" sed_args=(-e "s#/home/ubuntu#$HOME#g" -e "s#^User=ubuntu\$#User=$(id -un)#")
  if [ "$mode" = paper ] && [ -s "$PAPER_CASH_FILE" ]; then
    sed_args+=(-e "s#-m tradingbot paper \\\\#-m tradingbot paper --cash $(cat "$PAPER_CASH_FILE") \\\\#")
  fi
  local sym; sym=$(angel_symbol)
  if [ "$mode" = paper ] && [ -n "$sym" ]; then
    sed_args+=(-e "s#^EnvironmentFile=.*#EnvironmentFile=$ANGEL_ENV#"
               -e "s#--source coinbase --symbol BTC-USD#--source angelone --symbol $sym --fee 0.0015#"
               -e "s#bot-state/paper.json#bot-state/paper-angelone.json#")
  fi
  if [ "$mode" = live ]; then
    sed_args+=(-e "s#-m tradingbot paper \\\\#-m tradingbot live --broker robinhood --max-order-usd $2 --yes-i-understand \\\\#"
               -e "s#bot-state/paper.json#bot-state/live.json#")
  fi
  sed "${sed_args[@]}" "$APP_DIR/deploy/tradingbot.service" | sudo tee "$UNIT" >/dev/null
  sudo systemctl daemon-reload
}

is_live() { grep -q ' live --broker robinhood' "$UNIT" 2>/dev/null; }

set_paper_cash() {
  local cash="${1:-}"
  [[ "$cash" =~ ^[0-9]+([.][0-9]+)?$ ]] && awk "BEGIN{exit !($cash >= 1)}" \
    || die "Give the pretend starting cash, e.g. --paper-cash 500"
  [ -x "$PY" ] || die "Run the installer first."
  mkdir -p "$STATE_DIR"
  echo "$cash" > "$PAPER_CASH_FILE"
  # The paper account keeps its balance between restarts, so start a fresh one (the old one is kept as a backup).
  local state; state=$(paper_state)
  if [ -f "$state" ]; then
    mv "$state" "$state.$(date +%Y%m%d-%H%M%S).bak"
  fi
  if is_live; then
    say "Saved: paper trading will start with $(currency)$cash next time you switch to it (--paper). The bot is still LIVE."
  else
    write_unit paper
    sudo systemctl restart tradingbot
    say "Paper trading restarted with $(currency)$cash of pretend cash."
  fi
}

set_api_key() {
  [[ "$1" =~ ^[A-Za-z0-9_-]+$ ]] || die "That doesn't look like a Robinhood API key (expected something like rh-api-...)."
  [ -f "$ENV_FILE" ] || die "Run the installer first."
  sed -i "s#^ROBINHOOD_API_KEY=.*#ROBINHOOD_API_KEY=$1#" "$ENV_FILE"
  say "API key saved. Checking it with Robinhood (read-only, no orders)..."
  check_keys
}

check_keys() {
  (set -a; . "$ENV_FILE"; cd "$APP_DIR"; "$PY" - <<'PYEOF'
import os
from tradingbot.robinhood import RobinhoodCryptoClient
try:
    acct = RobinhoodCryptoClient(os.environ["ROBINHOOD_API_KEY"], os.environ["ROBINHOOD_PRIVATE_KEY"]).account()
except Exception as e:  # show why: wrong key (HTTP 401/403) or no connection
    raise SystemExit(f"Robinhood check failed: {e}")
print("OK: Robinhood account %s, status %s, buying power $%s"
      % (acct.get("account_number"), acct.get("status"), format(float(acct["buying_power"]), ",.2f")))
PYEOF
  ) \
    || die "Keys not working. HTTP 401/403 means check the API key and that the public key you pasted matches (--public-key shows it)."
}

go_live() {
  local max="${1:-}"
  [ -z "$(angel_symbol)" ] || die "Angel One is set up for paper trading only. Use --angelone off to go back to BTC/Robinhood."
  [[ "$max" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "Give a maximum dollar amount per buy, e.g. --live 100"
  grep -q '^ROBINHOOD_API_KEY=.\+' "$ENV_FILE" || die "Save your API key first: --api-key rh-api-XXXX"
  check_keys
  printf '\nThis switches the bot to REAL trading on Robinhood, up to $%s per buy.\n' "$max"
  printf 'Type yes to continue: '
  local answer; read -r answer </dev/tty
  [ "$answer" = yes ] || die "Cancelled. Still paper trading."
  write_unit live "$max"
  sudo systemctl restart tradingbot
  say "LIVE. Stop it any time with: sudo systemctl stop tradingbot"
}

set_angelone() {
  local sym="${1:-}"
  [ -x "$PY" ] || die "Run the installer first."
  if [ "$sym" = off ]; then
    rm -f "$MARKET_FILE"
    write_unit paper; sudo systemctl restart tradingbot
    say "Back to BTC paper trading (Coinbase data). Your Angel One paper account is kept."
    return
  fi
  [[ "$sym" =~ ^[A-Za-z0-9\&-]+$ ]] || die "Give an NSE symbol, e.g. --angelone NIFTYBEES (or --angelone off)"
  sym=$(printf '%s' "$sym" | tr '[:lower:]' '[:upper:]')
  if [ ! -s "$ANGEL_ENV" ]; then
    printf '\nAngel One SmartAPI details (from smartapi.angelbroking.com). They are stored only on\n'
    printf 'this server, in a file only you can read. Hidden values show nothing as you type.\n\n'
    local key client pin secret
    read -r -p "  SmartAPI API key: " key </dev/tty
    read -r -p "  Angel One client ID: " client </dev/tty
    read -r -s -p "  Login PIN (MPIN, hidden): " pin </dev/tty; echo
    read -r -s -p "  TOTP secret key (hidden): " secret </dev/tty; echo
    secret="${secret// /}"
    for v in "$key" "$client" "$pin" "$secret"; do
      [[ "$v" =~ ^[A-Za-z0-9=_-]+$ ]] || die "A value was empty or had unexpected characters. Nothing saved."
    done
    ( umask 077; printf 'ANGEL_API_KEY=%s\nANGEL_CLIENT_CODE=%s\nANGEL_PIN=%s\nANGEL_TOTP_SECRET=%s\n' \
        "$key" "$client" "$pin" "$secret" > "$ANGEL_ENV" )
  fi
  chmod 600 "$ANGEL_ENV"
  say "Checking Angel One login and $sym prices (read-only)..."
  (set -a; . "$ANGEL_ENV"; cd "$APP_DIR"; "$PY" - "$sym" <<'PYEOF'
import sys
from tradingbot.angelone import AngelOneClient
try:
    c = AngelOneClient.from_env()
    ts, token = c.find_symbol(sys.argv[1])
    bars = c.candles(token, "1d")
    print(f"OK: {ts} (token {token}), {len(bars)} daily candles, last traded price Rs {c.ltp(ts, token):,.2f}")
except SystemExit:
    raise
except Exception as e:
    raise SystemExit(f"Angel One check failed: {e}")
PYEOF
  ) || die "Fix the problem above, then run --angelone $sym again. To re-enter your details: rm $ANGEL_ENV"
  mkdir -p "$STATE_DIR"; echo "$sym" > "$MARKET_FILE"
  write_unit paper
  sudo systemctl restart tradingbot
  say "Paper trading $sym on Angel One data. No real orders are ever placed in this mode."
  echo "Set the pretend starting cash in rupees with: bash $APP_DIR/deploy/install.sh --paper-cash 10000"
}

status() {
  systemctl is-active --quiet tradingbot && echo "tradingbot: RUNNING" || echo "tradingbot: STOPPED"
  local sym; sym=$(angel_symbol)
  if is_live; then echo "mode: LIVE (real money)"
  elif [ -n "$sym" ]; then echo "mode: paper, $sym on Angel One (NSE) data"
  else echo "mode: paper, BTC-USD"; fi
  if [ -f "$(paper_state)" ]; then
    "$PY" - "$(paper_state)" "$(cat "$PAPER_CASH_FILE" 2>/dev/null || echo 10000)" "$(currency)" "${sym:-BTC}" <<'PYEOF'
import json, sys
b = json.load(open(sys.argv[1])).get("broker") or {}
cur, asset = sys.argv[3], sys.argv[4]
print("paper account: started with %s%s, now cash %s%s and %g %s (equity is in the log lines)"
      % (cur, format(float(sys.argv[2]), ",.2f"), cur, format(float(b.get("cash", 0)), ",.2f"),
         float(b.get("position", 0)), asset))
PYEOF
  fi
  echo; journalctl -u tradingbot -n 20 --no-pager
}

case "${1:-install}" in
  install)      install_all ;;
  --api-key)    set_api_key "${2:?usage: --api-key rh-api-XXXX}" ;;
  --public-key) show_public_key ;;
  --live)       go_live "${2:-}" ;;
  --paper-cash) set_paper_cash "${2:-}" ;;
  --angelone)   set_angelone "${2:-}" ;;
  --paper)      write_unit paper; sudo systemctl restart tradingbot; say "Back to PAPER mode." ;;
  --status)     status ;;
  --update)     install_all ;;
  *)            sed -n '3,19p' "$0"; exit 1 ;;
esac
