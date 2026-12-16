"""Robinhood Crypto Trading API: a signed REST client and a Broker that places real orders.

REAL MONEY. Robinhood has no testnet: every order this module sends is a real trade.

Setup (https://robinhood.com/us/en/support/articles/crypto-api/):
  1. Generate an Ed25519 key pair (see `python -m tradingbot.robinhood keygen`).
  2. In Robinhood on the web, create a crypto API credential and paste in the PUBLIC key.
     Give it only the permissions the bot needs (read and trade, never transfers).
  3. Export the API key Robinhood shows you and your PRIVATE key:
        export ROBINHOOD_API_KEY=rh-api-...
        export ROBINHOOD_PRIVATE_KEY=<base64 private key>

Requires PyNaCl: pip install pynacl
"""
from __future__ import annotations

import base64
import json
import logging
import math
import time as _time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Callable

from .broker import Broker, Fill

log = logging.getLogger(__name__)

BASE_URL = "https://trading.robinhood.com"
DONE_STATES = {"filled", "canceled", "failed"}

# transport(method, url, headers, body) -> (status, parsed JSON). Swappable for tests.
Transport = Callable[[str, str, dict, str], tuple[int, object]]


def _urllib_transport(method: str, url: str, headers: dict, body: str) -> tuple[int, object]:
    req = urllib.request.Request(url, data=body.encode() if body else None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode(errors="replace")


class RobinhoodError(RuntimeError):
    pass


class RobinhoodCryptoClient:
    """Minimal client for the endpoints the bot needs. Requests are signed with Ed25519 over
    api_key + timestamp + path (with query string) + method + body."""

    def __init__(self, api_key: str, private_key_b64: str, base_url: str = BASE_URL,
                 transport: Transport | None = None, clock: Callable[[], float] = _time.time):
        from nacl.signing import SigningKey  # optional dependency

        self.api_key = api_key
        self._signer = SigningKey(base64.b64decode(private_key_b64))
        self.base_url = base_url.rstrip("/")
        self.transport = transport or _urllib_transport
        self.clock = clock

    def sign(self, method: str, path: str, body: str, timestamp: int) -> str:
        message = f"{self.api_key}{timestamp}{path}{method}{body}"
        return base64.b64encode(self._signer.sign(message.encode()).signature).decode()

    def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        if params:
            path = f"{path}?{urllib.parse.urlencode(params)}"
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts = int(self.clock())
        headers = {
            "x-api-key": self.api_key,
            "x-timestamp": str(ts),
            "x-signature": self.sign(method, path, body_str, ts),
            "Content-Type": "application/json; charset=utf-8",
        }
        status, data = self.transport(method, self.base_url + path, headers, body_str)
        if status >= 400:
            raise RobinhoodError(f"{method} {path} -> HTTP {status}: {data}")
        return data

    # --- endpoints ---
    def account(self) -> dict:
        return self.request("GET", "/api/v1/crypto/trading/accounts/")

    def holdings(self, asset_code: str) -> list[dict]:
        return self.request("GET", "/api/v1/crypto/trading/holdings/", {"asset_code": asset_code}).get("results", [])

    def trading_pair(self, symbol: str) -> dict:
        results = self.request("GET", "/api/v1/crypto/trading/trading_pairs/", {"symbol": symbol}).get("results", [])
        if not results:
            raise RobinhoodError(f"Robinhood does not list trading pair {symbol}")
        return results[0]

    def best_bid_ask(self, symbol: str) -> dict:
        results = self.request("GET", "/api/v1/crypto/marketdata/best_bid_ask/", {"symbol": symbol}).get("results", [])
        if not results:
            raise RobinhoodError(f"no quote for {symbol}")
        return results[0]

    def place_market_order(self, symbol: str, side: str, asset_quantity: str) -> dict:
        return self.request("POST", "/api/v1/crypto/trading/orders/", body={
            "client_order_id": str(uuid.uuid4()),
            "side": side,
            "type": "market",
            "symbol": symbol,
            "market_order_config": {"asset_quantity": asset_quantity},
        })

    def order(self, order_id: str) -> dict:
        return self.request("GET", f"/api/v1/crypto/trading/orders/{order_id}/")


def _floor_to_increment(qty: float, increment: str) -> str:
    """Round down to the pair's quantity step and format it exactly as Robinhood expects."""
    step = float(increment)
    decimals = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
    units = math.floor(qty / step + 1e-9)
    return f"{units * step:.{decimals}f}"


class RobinhoodCryptoBroker(Broker):
    """Places real market orders on Robinhood Crypto for one pair, e.g. BTC-USD.

    max_order_usd caps the value of any single buy, as a safety net on top of the RiskManager."""

    def __init__(self, client: RobinhoodCryptoClient, symbol: str, max_order_usd: float | None = None,
                 poll_seconds: float = 1.0, poll_attempts: int = 30, sleep: Callable[[float], None] = _time.sleep):
        self.client = client
        self.symbol = symbol.upper().replace("/", "-")
        self.asset = self.symbol.split("-")[0]
        self.max_order_usd = max_order_usd
        self.poll_seconds, self.poll_attempts, self.sleep = poll_seconds, poll_attempts, sleep
        pair = client.trading_pair(self.symbol)
        self.asset_increment = pair["asset_increment"]
        self.min_order_size = float(pair.get("min_order_size") or 0)
        self.fills: list[Fill] = []

    @property
    def cash(self) -> float:
        return float(self.client.account()["buying_power"])

    @property
    def position(self) -> float:
        rows = self.client.holdings(self.asset)
        return sum(float(r.get("quantity_available_for_trading") or 0) for r in rows)

    def last_price(self) -> float:
        return float(self.client.best_bid_ask(self.symbol)["price"])

    def _order(self, side: str, qty: float, time, reason: str) -> Fill | None:
        quantity = _floor_to_increment(qty, self.asset_increment)
        if float(quantity) <= 0 or float(quantity) < self.min_order_size:
            log.warning("Skipping %s of %s %s: below the minimum order size %s",
                        side, qty, self.symbol, self.min_order_size)
            return None
        log.warning("LIVE %s %s %s on Robinhood (%s)", side.upper(), quantity, self.symbol, reason)
        order = self.client.place_market_order(self.symbol, side, quantity)
        for _ in range(self.poll_attempts):
            if order.get("state") in DONE_STATES:
                break
            self.sleep(self.poll_seconds)
            order = self.client.order(order["id"])
        filled = float(order.get("filled_asset_quantity") or 0)
        if filled <= 0:
            log.error("Robinhood order %s ended in state %s with nothing filled", order.get("id"), order.get("state"))
            return None
        price = order.get("average_price")
        if price is None:  # fall back to the executions' volume-weighted price
            ex = order.get("executions") or []
            notional = sum(float(e["effective_price"]) * float(e["quantity"]) for e in ex)
            price = notional / filled if ex else 0.0
        fill = Fill(time, side, filled, float(price), 0.0, reason)  # Robinhood's cost is in the spread
        self.fills.append(fill)
        return fill

    def buy(self, qty, price, time=None, reason=""):
        # Leave 1% of buying power for the spread so a market buy isn't rejected.
        affordable = self.cash * 0.99 / price
        cap = self.max_order_usd / price if self.max_order_usd else math.inf
        return self._order("buy", min(qty, affordable, cap), time, reason)

    def sell(self, qty, price, time=None, reason=""):
        return self._order("sell", min(qty, self.position), time, reason)


def keygen() -> None:
    from nacl.signing import SigningKey

    key = SigningKey.generate()
    print("Private key (keep secret, set as ROBINHOOD_PRIVATE_KEY):", base64.b64encode(bytes(key)).decode())
    print("Public key (paste into Robinhood when creating the API credential):",
          base64.b64encode(bytes(key.verify_key)).decode())


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["keygen"]:
        keygen()
    else:
        print("usage: python -m tradingbot.robinhood keygen")
