import base64
import json

import pytest

nacl = pytest.importorskip("nacl.signing")

from tradingbot.robinhood import RobinhoodCryptoBroker, RobinhoodCryptoClient, RobinhoodError, _floor_to_increment  # noqa: E402

KEY = nacl.SigningKey(b"\x01" * 32)
PRIVATE_B64 = base64.b64encode(bytes(KEY)).decode()


class FakeRobinhood:
    """Records requests and answers like the Robinhood Crypto API."""

    def __init__(self, buying_power="1000.00", holding="0", fill_state="filled"):
        self.buying_power, self.holding, self.fill_state = buying_power, holding, fill_state
        self.calls, self.orders = [], []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        path = url.removeprefix("https://trading.robinhood.com")
        if path.startswith("/api/v1/crypto/trading/trading_pairs/"):
            return 200, {"results": [{"symbol": "BTC-USD", "asset_increment": "0.00000001",
                                      "min_order_size": "0.000001"}]}
        if path.startswith("/api/v1/crypto/trading/accounts/"):
            return 200, {"account_number": "X", "buying_power": self.buying_power}
        if path.startswith("/api/v1/crypto/trading/holdings/"):
            return 200, {"results": [{"asset_code": "BTC", "quantity_available_for_trading": self.holding}]}
        if path.startswith("/api/v1/crypto/marketdata/best_bid_ask/"):
            return 200, {"results": [{"symbol": "BTC-USD", "price": "50000"}]}
        if method == "POST" and path == "/api/v1/crypto/trading/orders/":
            req = json.loads(body)
            self.orders.append(req)
            return 201, {"id": "o1", "state": "open", **req}
        if path == "/api/v1/crypto/trading/orders/o1/":
            q = self.orders[-1]["market_order_config"]["asset_quantity"]
            filled = q if self.fill_state == "filled" else "0"
            return 200, {"id": "o1", "state": self.fill_state, "filled_asset_quantity": filled,
                         "average_price": "50100" if self.fill_state == "filled" else None}
        return 404, {"detail": "not found"}


def make(fake, **kw):
    client = RobinhoodCryptoClient("rh-api-test", PRIVATE_B64, transport=fake, clock=lambda: 1_700_000_000)
    return RobinhoodCryptoBroker(client, "BTC-USD", sleep=lambda s: None, **kw)


def test_requests_are_signed_over_key_timestamp_path_method_body():
    fake = FakeRobinhood()
    make(fake).buy(0.001, 50_000)
    method, url, headers, body = fake.calls[-2]  # the POST
    assert method == "POST" and headers["x-timestamp"] == "1700000000"
    message = f"rh-api-test1700000000/api/v1/crypto/trading/orders/POST{body}".encode()
    KEY.verify_key.verify(message, base64.b64decode(headers["x-signature"]))  # raises if wrong
    # Query strings are part of the signed path.
    _, url, headers, _ = fake.calls[0]
    assert url.endswith("/trading_pairs/?symbol=BTC-USD")
    KEY.verify_key.verify(b"rh-api-test1700000000/api/v1/crypto/trading/trading_pairs/?symbol=BTC-USDGET",
                          base64.b64decode(headers["x-signature"]))


def test_buy_places_market_order_and_reports_fill():
    fake = FakeRobinhood()
    fill = make(fake).buy(0.0012345678912, 50_000, reason="signal")
    assert fake.orders[-1]["market_order_config"] == {"asset_quantity": "0.00123456"}
    assert fake.orders[-1]["side"] == "buy" and fake.orders[-1]["type"] == "market"
    assert fill.qty == pytest.approx(0.00123456) and fill.price == 50_100


def test_buy_is_capped_by_buying_power_and_max_order_usd():
    fake = FakeRobinhood(buying_power="100.00")
    make(fake).buy(1.0, 50_000)  # wants $50k, has $100
    assert float(fake.orders[-1]["market_order_config"]["asset_quantity"]) <= 100 * 0.99 / 50_000
    fake = FakeRobinhood(buying_power="10000.00")
    make(fake, max_order_usd=25).buy(1.0, 50_000)
    assert float(fake.orders[-1]["market_order_config"]["asset_quantity"]) == pytest.approx(25 / 50_000, rel=1e-6)


def test_sell_never_exceeds_holdings_and_unfilled_order_returns_none():
    fake = FakeRobinhood(holding="0.5", fill_state="canceled")
    assert make(fake).sell(2.0, 50_000) is None
    assert fake.orders[-1]["market_order_config"]["asset_quantity"] == "0.50000000"


def test_tiny_orders_are_skipped_and_http_errors_raise():
    fake = FakeRobinhood(buying_power="0.01")
    assert make(fake).buy(1.0, 50_000) is None and not fake.orders
    client = RobinhoodCryptoClient("k", PRIVATE_B64, transport=lambda *a: (401, {"detail": "bad sig"}))
    with pytest.raises(RobinhoodError, match="401"):
        client.account()


def test_floor_to_increment():
    assert _floor_to_increment(0.123456789, "0.00000001") == "0.12345678"
    assert _floor_to_increment(1.99, "1") == "1"
    assert _floor_to_increment(0.3, "0.1") == "0.3"


def test_cli_refuses_robinhood_without_confirmation(monkeypatch):
    from tradingbot.cli import main

    monkeypatch.setenv("ROBINHOOD_API_KEY", "k")
    monkeypatch.setenv("ROBINHOOD_PRIVATE_KEY", PRIVATE_B64)
    with pytest.raises(SystemExit, match="no testnet"):
        main(["live", "--broker", "robinhood", "--source", "coinbase", "--symbol", "BTC-USD"])
    with pytest.raises(SystemExit, match="coinbase"):
        main(["live", "--broker", "robinhood", "--source", "ccxt", "--yes-i-understand"])
