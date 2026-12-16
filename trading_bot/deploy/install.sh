#!/usr/bin/env bash
# shellcheck disable=SC1090  # the details file path is only known at runtime
# One-step setup of the NSE paper-trading bot on an Ubuntu server, made to be easy from a phone.
# It paper-trades on live Angel One data and never places real orders.
#
# Install (asks for your Angel One SmartAPI details, then starts paper trading NIFTYBEES):
#   curl -fsSL https://raw.githubusercontent.com/sandeep1304250/skills-introduction-to-github/main/trading_bot/deploy/install.sh | bash
#
# Then, from the same server:
#   bash ~/bot/trading_bot/deploy/install.sh --status             # is it running, what has it done
#   bash ~/bot/trading_bot/deploy/install.sh --paper-cash 10000   # restart paper trading with Rs 10,000
#   bash ~/bot/trading_bot/deploy/install.sh --symbol JUNIORBEES  # paper-trade another NSE symbol
#   bash ~/bot/trading_bot/deploy/install.sh --credentials        # re-enter your Angel One details
#   bash ~/bot/trading_bot/deploy/install.sh --update             # pull the latest code and restart
#   sudo systemctl stop tradingbot                                # stop the bot
#
# Safe to run again: it updates what is there and keeps your details and paper account.
set -euo pipefail

REPO_URL="${TRADINGBOT_REPO:-https://github.com/sandeep1304250/skills-introduction-to-github.git}"
BRANCH="${TRADINGBOT_BRANCH:-main}"
BOT_DIR="$HOME/bot"
APP_DIR="$BOT_DIR/trading_bot"
STATE_DIR="$HOME/bot-state"
ENV_FILE="$HOME/.angelone.env"
UNIT=/etc/systemd/system/tradingbot.service
PY="$APP_DIR/.venv/bin/python"
SYMBOL_FILE="$STATE_DIR/symbol"           # NSE symbol to paper-trade; default NIFTYBEES
PAPER_CASH_FILE="$STATE_DIR/paper-cash"   # starting cash in rupees; default 10000
PAPER_STATE="$STATE_DIR/paper.json"

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
symbol() { cat "$SYMBOL_FILE" 2>/dev/null || echo NIFTYBEES; }

[ "$(id -u)" -ne 0 ] || die "Run this as your normal user (e.g. ubuntu), not root. It uses sudo where needed."

install_all() {
  say "Installing system packages"
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv git >/dev/null
  sudo timedatectl set-ntp true || true                # Angel One login codes are time-based
  sudo timedatectl set-timezone Asia/Kolkata || true   # log times in IST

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
  "$PY" -m pip install -q -r "$APP_DIR/requirements.txt"
  mkdir -p "$STATE_DIR"

  [ -s "$ENV_FILE" ] || ask_credentials
  check_angelone "$(symbol)"
  write_unit
  sudo systemctl enable -q tradingbot
  sudo systemctl restart tradingbot

  say "Done. Paper trading $(symbol) on Angel One data. No real orders are ever placed."
  cat <<EOF

Next:
  Set the pretend starting cash:  bash $APP_DIR/deploy/install.sh --paper-cash 10000
  Check on it any time:           bash $APP_DIR/deploy/install.sh --status
It acts once per daily candle, after NSE closes at 3:30 pm IST, so expect few trades.
EOF
}

ask_credentials() {
  cat <<'EOF'

Angel One SmartAPI details, from smartapi.angelbroking.com:
  - API key: create an app there
  - Client ID and PIN (MPIN): what you log in to Angel One with
  - TOTP secret: enable TOTP there and copy the text key next to the QR code
They are stored only on this server, in a file only you can read.
Hidden values show nothing while you type; that is normal.

EOF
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
      "$key" "$client" "$pin" "$secret" > "$ENV_FILE" )
  chmod 600 "$ENV_FILE"
}

check_angelone() {  # check_angelone SYMBOL: log in and read prices, read-only
  say "Checking Angel One login and $1 prices (read-only)..."
  (set -a; . "$ENV_FILE"; cd "$APP_DIR"; "$PY" - "$1" <<'PYEOF'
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
  ) || die "Fix the problem above and run the same command again. To re-enter your details: --credentials"
}

write_unit() {
  local sed_args=(-e "s#/home/ubuntu#$HOME#g" -e "s#^User=ubuntu\$#User=$(id -un)#"
                  -e "s#--symbol NIFTYBEES#--symbol $(symbol)#")
  if [ -s "$PAPER_CASH_FILE" ]; then
    sed_args+=(-e "s#-m tradingbot paper \\\\#-m tradingbot paper --cash $(cat "$PAPER_CASH_FILE") \\\\#")
  fi
  sed "${sed_args[@]}" "$APP_DIR/deploy/tradingbot.service" | sudo tee "$UNIT" >/dev/null
  sudo systemctl daemon-reload
}

reset_paper_account() {  # the paper account keeps its balance across restarts; start fresh, keep a backup
  if [ -f "$PAPER_STATE" ]; then
    mv "$PAPER_STATE" "$PAPER_STATE.$(date +%Y%m%d-%H%M%S).bak"
  fi
}

set_paper_cash() {
  local cash="${1:-}"
  if ! [[ "$cash" =~ ^[0-9]+([.][0-9]+)?$ ]] || ! awk "BEGIN{exit !($cash >= 1)}"; then
    die "Give the pretend starting cash in rupees, e.g. --paper-cash 10000"
  fi
  [ -x "$PY" ] || die "Run the installer first."
  echo "$cash" > "$PAPER_CASH_FILE"
  reset_paper_account
  write_unit
  sudo systemctl restart tradingbot
  say "Paper trading restarted with Rs $cash of pretend cash."
}

set_symbol() {
  local sym="${1:-}"
  [[ "$sym" =~ ^[A-Za-z0-9\&-]+$ ]] || die "Give an NSE symbol, e.g. --symbol JUNIORBEES"
  [ -x "$PY" ] || die "Run the installer first."
  sym=$(printf '%s' "$sym" | tr '[:lower:]' '[:upper:]')
  check_angelone "$sym"
  echo "$sym" > "$SYMBOL_FILE"
  reset_paper_account   # holdings of the old symbol mean nothing at the new symbol's price
  write_unit
  sudo systemctl restart tradingbot
  say "Now paper trading $sym, with a fresh paper account."
}

set_credentials() {
  [ -x "$PY" ] || die "Run the installer first."
  ask_credentials
  check_angelone "$(symbol)"
  sudo systemctl restart tradingbot
  say "Details saved and checked. The bot restarted with them."
}

status() {
  if systemctl is-active --quiet tradingbot; then echo "tradingbot: RUNNING"; else echo "tradingbot: STOPPED"; fi
  echo "paper trading: $(symbol) on Angel One (NSE) data"
  if [ -f "$PAPER_STATE" ]; then
    "$PY" - "$PAPER_STATE" "$(cat "$PAPER_CASH_FILE" 2>/dev/null || echo 10000)" "$(symbol)" <<'PYEOF'
import json, sys
b = json.load(open(sys.argv[1])).get("broker") or {}
print("paper account: started with Rs %s, now cash Rs %s and %g %s"
      % (format(float(sys.argv[2]), ",.2f"), format(float(b.get("cash", 0)), ",.2f"),
         float(b.get("position", 0)), sys.argv[3]))
PYEOF
  fi
  echo; journalctl -u tradingbot -n 20 --no-pager
}

case "${1:-install}" in
  install|--update) install_all ;;
  --status)         status ;;
  --paper-cash)     set_paper_cash "${2:-}" ;;
  --symbol)         set_symbol "${2:-}" ;;
  --credentials)    set_credentials ;;
  *)                sed -n '3,17p' "$0"; exit 1 ;;
esac
