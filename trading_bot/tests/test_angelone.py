import json

import pandas as pd
import pytest

from tradingbot.angelone import AngelOneClient, AngelOneError, closed_bars, totp
from tradingbot.broker import PaperBroker

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32 of the RFC 6238 test key "12345678901234567890"
NOW = pd.Timestamp("2026-12-16 11:00", tz="Asia/Kolkata").timestamp()  # Wednesday, market open


class FakeAngel:
    def __init__(self, expire_once=False):
        self.calls, self.logins, self.expire_once = [], 0, expire_once

    def __call__(self, method, url, headers, body):
        req = json.loads(body)
        route = url.split("/rest/")[1]
        self.calls.append((route, headers, req))
        if route.endswith("loginByPassword"):
            if req["password"] != "1234":
                return 200, {"status": False, "message": "Invalid PIN", "errorcode": "AB1050", "data": None}
            self.logins += 1
            return 200, {"status": True, "data": {"jwtToken": f"jwt{self.logins}", "refreshToken": "r", "feedToken": "f"}}
        if self.expire_once and headers.get("Authorization") == "Bearer jwt1":
            self.expire_once = False
            return 200, {"status": False, "message": "Invalid Token", "errorcode": "AG8001", "data": None}
        if route.endswith("searchScrip"):
            return 200, {"status": True, "data": [
                {"exchange": "NSE", "tradingsymbol": "NIFTYBEES-BL", "symboltoken": "1"},
                {"exchange": "NSE", "tradingsymbol": "NIFTYBEES-EQ", "symboltoken": "10576"}]}
        if route.endswith("getCandleData"):
            return 200, {"status": True, "data": [
                ["2026-12-14T00:00:00+05:30", 280, 284, 279, 283, 1e6],
                ["2026-12-15T00:00:00+05:30", 283, 286, 281, 285, 1e6],
                ["2026-12-16T00:00:00+05:30", 285, 287, 284, 286, 4e5]]}  # today: still trading
        if route.endswith("getLtpData"):
            return 200, {"status": True, "data": {"ltp": 286.4}}
        return 404, {"status": False, "message": "no route"}


def client(fake, pin="1234"):
    return AngelOneClient("apikey", "A123", pin, SECRET, transport=fake, clock=lambda: NOW, public_ip="1.2.3.4")


def test_totp_matches_rfc6238_vector():
    assert totp(SECRET, at=59, digits=8) == "94287082"
    assert totp(SECRET, at=1111111109, digits=8) == "07081804"
    assert len(totp(SECRET)) == 6


def test_login_then_secure_calls_with_smartapi_headers():
    fake = FakeAngel()
    c = client(fake)
    assert c.find_symbol("niftybees") == ("NIFTYBEES-EQ", "10576")
    (login_route, login_headers, login_body), (_, headers, body) = fake.calls[:2]
    assert login_route.endswith("loginByPassword") and "Authorization" not in login_headers
    assert login_body == {"clientcode": "A123", "password": "1234", "totp": totp(SECRET, NOW)}
    assert headers["Authorization"] == "Bearer jwt1" and headers["X-PrivateKey"] == "apikey"
    assert headers["X-UserType"] == "USER" and headers["X-SourceID"] == "WEB"
    assert body == {"exchange": "NSE", "searchscrip": "NIFTYBEES"}


def test_candles_are_ist_indexed_and_forming_bar_is_dropped():
    c = client(FakeAngel())
    df = c.candles("10576", "1d")
    assert list(df.columns) == ["open", "high", "low", "close", "volume"] and len(df) == 3
    _, _, req = c.transport.calls[-1]
    assert req["interval"] == "ONE_DAY" and req["todate"] == "2026-12-16 11:00"
    done = closed_bars(df, "1d", pd.Timestamp(NOW, unit="s", tz="UTC").tz_convert("Asia/Kolkata"))
    assert [str(d.date()) for d in done.index] == ["2026-12-14", "2026-12-15"]
    after_close = pd.Timestamp("2026-12-16 15:31", tz="Asia/Kolkata")
    assert len(closed_bars(df, "1d", after_close)) == 3
    assert c.ltp("NIFTYBEES-EQ", "10576") == 286.4


def test_expired_session_logs_in_again_once():
    fake = FakeAngel(expire_once=True)
    c = client(fake)
    assert c.ltp("NIFTYBEES-EQ", "10576") == 286.4
    assert fake.logins == 2


def test_bad_pin_and_unknown_symbol_raise_clear_errors():
    with pytest.raises(AngelOneError, match="login failed.*Invalid PIN"):
        client(FakeAngel(), pin="0000").ltp("X", "1")
    with pytest.raises(AngelOneError, match="No NSE symbol FOO. Search found: NIFTYBEES-BL"):
        client(FakeAngel()).find_symbol("FOO")


def test_paper_broker_buys_whole_units_for_stocks():
    b = PaperBroker(1_000, fee_rate=0.0015, slippage=0, unit_size=1)
    fill = b.buy(10.0, 286.4)  # wants 10, can afford 3.48 -> 3 whole units
    assert fill.qty == 3 and b.position == 3
    assert PaperBroker(100, unit_size=1).buy(1, 286.4) is None  # can't afford one unit


def test_there_is_no_live_trading_command():
    from tradingbot.cli import main
    with pytest.raises(SystemExit) as e:
        main(["live", "--source", "angelone", "--symbol", "NIFTYBEES"])
    assert e.value.code == 2  # argparse: unknown command


def test_paper_loop_on_angelone_data_waits_between_polls(monkeypatch, tmp_path, capsys):
    import tradingbot.angelone as ao
    import tradingbot.bot as botmod
    from tradingbot.cli import main

    fake = FakeAngel()
    monkeypatch.setattr(ao.AngelOneClient, "from_env", classmethod(lambda cls: client(fake)))
    sleeps = []
    monkeypatch.setattr(botmod._time, "sleep", sleeps.append)
    main(["paper", "--source", "angelone", "--cash", "5000",
          "--steps", "2", "--interval", "3600", "--state-file", str(tmp_path / "s.json")])
    out = capsys.readouterr().out
    assert "paper trading NIFTYBEES-EQ" in out and "Cash=Rs 5,000.00" in out
    assert sleeps == [3600, 3600]
    assert sum(r.endswith("getCandleData") for r, _, _ in fake.calls) == 2
