"""Brokers execute orders. PaperBroker simulates fills: this bot never sends a real order."""
from __future__ import annotations

import logging
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

log = logging.getLogger(__name__)


@dataclass
class Fill:
    time: datetime | None
    side: str  # "buy" | "sell"
    qty: float
    price: float
    fee: float
    reason: str = ""


class Broker(ABC):
    @property
    @abstractmethod
    def cash(self) -> float: ...

    @property
    @abstractmethod
    def position(self) -> float: ...

    @abstractmethod
    def buy(self, qty: float, price: float, time=None, reason: str = "") -> Fill | None: ...

    @abstractmethod
    def sell(self, qty: float, price: float, time=None, reason: str = "") -> Fill | None: ...

    def equity(self, price: float) -> float:
        return self.cash + self.position * price


@dataclass
class PaperBroker(Broker):
    """Simulated broker with proportional fees and slippage. Long-only, no leverage.

    unit_size: trade only whole multiples of this. NSE shares and ETFs trade in whole units, so
    the default is 1; None allows fractional quantities (handy for synthetic-data experiments)."""

    starting_cash: float = 10_000.0
    fee_rate: float = 0.001
    slippage: float = 0.0005
    fills: list[Fill] = field(default_factory=list)
    unit_size: float | None = 1

    def __post_init__(self):
        self._cash = float(self.starting_cash)
        self._position = 0.0

    @property
    def cash(self) -> float:
        return self._cash

    def get_state(self) -> dict:
        return {"cash": self._cash, "position": self._position}

    def set_state(self, state: dict) -> None:
        self._cash = float(state["cash"])
        self._position = float(state["position"])

    @property
    def position(self) -> float:
        return self._position

    def buy(self, qty, price, time=None, reason=""):
        px = price * (1 + self.slippage)
        # Never spend more than available cash, including the fee.
        qty = min(qty, self._cash / (px * (1 + self.fee_rate)))
        if self.unit_size:
            qty = math.floor(qty / self.unit_size + 1e-9) * self.unit_size
        if qty <= 1e-12:
            return None
        fee = qty * px * self.fee_rate
        self._cash -= qty * px + fee
        self._position += qty
        fill = Fill(time, "buy", qty, px, fee, reason)
        self.fills.append(fill)
        return fill

    def sell(self, qty, price, time=None, reason=""):
        qty = min(qty, self._position)
        if qty <= 1e-12:
            return None
        px = price * (1 - self.slippage)
        fee = qty * px * self.fee_rate
        self._cash += qty * px - fee
        self._position -= qty
        fill = Fill(time, "sell", qty, px, fee, reason)
        self.fills.append(fill)
        return fill
