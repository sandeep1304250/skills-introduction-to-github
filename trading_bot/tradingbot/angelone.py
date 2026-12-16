"""Angel One SmartAPI market data (India): login, symbol lookup, candles and last traded price.

DATA ONLY. This module never places orders: with `--source angelone` the bot paper-trades,
simulating fills on Angel One's real NSE prices.

The routes and headers match Angel One's official `smartapi-python` SDK. It is written on the
standard library instead of using that SDK, because the SDK has an undeclared dependency and logs
request headers, including the API key, when a call fails.

Credentials (from https://smartapi.angelbroking.com):
    ANGEL_API_KEY       API key of the SmartAPI app you create
    ANGEL_CLIENT_CODE   your Angel One client ID
    ANGEL_PIN           your Angel One login PIN (MPIN)
    ANGEL_TOTP_SECRET   the secret shown when you enable TOTP for SmartAPI (base32 text)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import socket
import struct
import time as _time
import urllib.error
import urllib.request
import uuid
from typing import Callable

import pandas as pd

log = logging.getLogger(__name__)

BASE_URL = "https://apiconnect.angelone.in"
ROUTES = {
    "login": "/rest/auth/angelbroking/user/v1/loginByPassword",
    "search": "/rest/secure/angelbroking/order/v1/searchScrip",
    "candles": "/rest/secure/angelbroking/historical/v1/getCandleData",
    "ltp": "/rest/secure/angelbroking/order/v1/getLtpData",
}
IST = "Asia/Kolkata"
# timeframe -> (Angel One interval, calendar days to request, bar length)
INTERVALS = {
    "1m": ("ONE_MINUTE", 7, pd.Timedelta(minutes=1)),
    "5m": ("FIVE_MINUTE", 30, pd.Timedelta(minutes=5)),
    "15m": ("FIFTEEN_MINUTE", 60, pd.Timedelta(minutes=15)),
    "1h": ("ONE_HOUR", 120, pd.Timedelta(hours=1)),
    # A daily candle is stamped 00:00 IST and is final once NSE closes at 15:30 IST.
    "1d": ("ONE_DAY", 450, pd.Timedelta(hours=15, minutes=30)),
}
SESSION_ERRORS = {"AG8001", "AG8002", "AG8003"}  # invalid / expired / missing token
SESSION_MAX_AGE = 6 * 3600

Transport = Callable[[str, str, dict, str], tuple[int, object]]


class AngelOneError(RuntimeError):
    pass


def totp(secret_b32: str, at: float | None = None, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 time-based one-time password, the 6-digit code an authenticator app shows."""
    secret = secret_b32.strip().replace(" ", "").upper()
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int((at if at is not None else _time.time()) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** digits
    return str(code).zfill(digits)


def _urllib_transport(method: str, url: str, headers: dict, body: str) -> tuple[int, object]:
    req = urllib.request.Request(url, data=body.encode(), headers=headers, method=method)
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


def _local_ip() -> str:
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


class AngelOneClient:
    def __init__(self, api_key: str, client_code: str, pin: str, totp_secret: str,
                 transport: Transport | None = None, clock: Callable[[], float] = _time.time,
                 public_ip: str | None = None):
        self.api_key, self.client_code, self.pin, self.totp_secret = api_key, client_code, pin, totp_secret
        self.transport = transport or _urllib_transport
        self.clock = clock
        local_ip = _local_ip()
        self.headers = {
            "Content-type": "application/json",
            "Accept": "application/json",
            "X-ClientLocalIP": local_ip,
            "X-ClientPublicIP": public_ip or os.environ.get("ANGEL_PUBLIC_IP") or local_ip,
            "X-MACAddress": ":".join(f"{(uuid.getnode() >> s) & 0xFF:02x}" for s in range(40, -1, -8)),
            "X-PrivateKey": api_key,
            "X-UserType": "USER",
            "X-SourceID": "WEB",
        }
        self._jwt: str | None = None
        self._logged_in_at = 0.0

    @classmethod
    def from_env(cls) -> "AngelOneClient":
        names = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_PIN", "ANGEL_TOTP_SECRET")
        missing = [n for n in names if not os.environ.get(n)]
        if missing:
            raise SystemExit(f"Set {', '.join(missing)} (see tradingbot/angelone.py).")
        return cls(*(os.environ[n] for n in names))

    def _send(self, route: str, payload: dict, auth: bool) -> tuple[int, object]:
        headers = dict(self.headers)
        if auth:
            headers["Authorization"] = f"Bearer {self._jwt}"
        return self.transport("POST", BASE_URL + ROUTES[route], headers, json.dumps(payload))

    def login(self) -> None:
        status, data = self._send("login", {"clientcode": self.client_code, "password": self.pin,
                                            "totp": totp(self.totp_secret, self.clock())}, auth=False)
        if status >= 400 or not isinstance(data, dict) or not data.get("status"):
            msg = data.get("message") if isinstance(data, dict) else data
            code = data.get("errorcode") if isinstance(data, dict) else ""
            raise AngelOneError(f"Angel One login failed (HTTP {status} {code}): {msg}")
        self._jwt = data["data"]["jwtToken"]
        self._logged_in_at = self.clock()
        log.info("Logged in to Angel One SmartAPI as %s", self.client_code)

    def request(self, route: str, payload: dict):
        """POST to a secure route, logging in first and once more if the session has expired."""
        if not self._jwt or self.clock() - self._logged_in_at > SESSION_MAX_AGE:
            self.login()
        for attempt in (1, 2):
            status, data = self._send(route, payload, auth=True)
            expired = status in (401, 403) or (isinstance(data, dict) and data.get("errorcode") in SESSION_ERRORS)
            if expired and attempt == 1:
                log.info("Angel One session expired; logging in again")
                self.login()
                continue
            if status >= 400 or not isinstance(data, dict) or not data.get("status"):
                msg = data.get("message") if isinstance(data, dict) else data
                code = data.get("errorcode") if isinstance(data, dict) else ""
                raise AngelOneError(f"Angel One {route} failed (HTTP {status} {code}): {msg}")
            return data.get("data")
        raise AngelOneError(f"Angel One {route} failed after logging in again")

    def find_symbol(self, symbol: str, exchange: str = "NSE") -> tuple[str, str]:
        """Return (tradingsymbol, symboltoken) for e.g. NIFTYBEES -> ("NIFTYBEES-EQ", "10576")."""
        wanted = symbol.upper()
        rows = self.request("search", {"exchange": exchange, "searchscrip": wanted}) or []
        for candidate in (f"{wanted}-EQ", wanted, f"{wanted}-BE"):
            for r in rows:
                if r.get("tradingsymbol", "").upper() == candidate:
                    return r["tradingsymbol"], str(r["symboltoken"])
        found = ", ".join(r.get("tradingsymbol", "?") for r in rows[:10]) or "nothing"
        raise AngelOneError(f"No {exchange} symbol {wanted}. Search found: {found}")

    def candles(self, token: str, timeframe: str = "1d", exchange: str = "NSE") -> pd.DataFrame:
        if timeframe not in INTERVALS:
            raise ValueError(f"Angel One timeframe must be one of {sorted(INTERVALS)}")
        interval, days, _ = INTERVALS[timeframe]
        now = pd.Timestamp(self.clock(), unit="s", tz="UTC").tz_convert(IST)
        rows = self.request("candles", {
            "exchange": exchange, "symboltoken": token, "interval": interval,
            "fromdate": (now - pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M"),
            "todate": now.strftime("%Y-%m-%d %H:%M"),
        }) or []
        df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True).dt.tz_convert(IST)
        return df.set_index("timestamp").sort_index().astype(float)

    def ltp(self, tradingsymbol: str, token: str, exchange: str = "NSE") -> float:
        data = self.request("ltp", {"exchange": exchange, "tradingsymbol": tradingsymbol, "symboltoken": token})
        return float(data["ltp"])


def closed_bars(df: pd.DataFrame, timeframe: str, now: pd.Timestamp) -> pd.DataFrame:
    """Drop the candle that is still forming, so strategies only see finished bars."""
    if df.empty:
        return df
    bar = INTERVALS[timeframe][2]
    return df[df.index + bar <= now]
