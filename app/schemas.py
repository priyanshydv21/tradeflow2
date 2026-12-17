"""Pydantic v2 schemas: validation for input, shape for output."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TransactionCreate(BaseModel):
    symbol: str
    exchange: str = "NSE"
    action: str
    quantity: float
    price: float
    trade_date: datetime | None = None
    notes: str | None = None

    @field_validator("symbol")
    @classmethod
    def _symbol_upper(cls, v: str) -> str:
        v = v.strip().upper()
        if not v:
            raise ValueError("Symbol is required")
        return v

    @field_validator("exchange")
    @classmethod
    def _exchange_ok(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in {"NSE", "BSE"}:
            raise ValueError("Exchange must be NSE or BSE")
        return v

    @field_validator("action")
    @classmethod
    def _action_ok(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in {"BUY", "SELL"}:
            raise ValueError("Action must be BUY or SELL")
        return v

    @field_validator("quantity", "price")
    @classmethod
    def _positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("Quantity and price must be greater than zero")
        return v

    @model_validator(mode="after")
    def _normalise(self) -> "TransactionCreate":
        """Make the Yahoo suffix match the exchange and drop timezones."""
        sym = self.symbol
        if not sym.startswith("^"):
            base = sym.rsplit(".", 1)[0] if sym.endswith((".NS", ".BO")) else sym
            self.symbol = base + (".BO" if self.exchange == "BSE" else ".NS")
        if self.trade_date is None:
            self.trade_date = datetime.now()
        elif self.trade_date.tzinfo is not None:
            self.trade_date = self.trade_date.replace(tzinfo=None)
        return self


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    symbol: str
    exchange: str
    action: str
    quantity: float
    price: float
    trade_date: datetime
    notes: str | None = None


class WatchlistCreate(BaseModel):
    symbol: str
    target_price: float | None = Field(default=None, gt=0)

    @field_validator("symbol")
    @classmethod
    def _symbol_upper(cls, v: str) -> str:
        v = v.strip().upper()
        if not v:
            raise ValueError("Symbol is required")
        if not v.startswith("^") and not v.endswith((".NS", ".BO")):
            v += ".NS"
        return v


class WatchlistOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    symbol: str
    target_price: float | None = None
    alert_triggered: bool = False
    added_on: datetime


class HoldingOut(BaseModel):
    symbol: str
    name: str
    sector: str
    quantity: float
    avg_price: float
    cmp: float
    invested: float
    current_value: float
    day_change: float
    day_change_pct: float
    unrealized_pnl: float
    unrealized_pnl_pct: float
    weight_pct: float
    sparkline: list[float] = []
    price_ok: bool = True


class KPI(BaseModel):
    net_worth: float = 0.0
    total_invested: float = 0.0
    total_pnl: float = 0.0
    total_pnl_pct: float = 0.0
    day_gain: float = 0.0
    day_gain_pct: float = 0.0
    sharpe: float = 0.0
    xirr: float = 0.0
    volatility: float = 0.0


class SectorWeight(BaseModel):
    sector: str
    value: float
    weight_pct: float


class BenchmarkSeries(BaseModel):
    dates: list[str] = []
    portfolio: list[float] = []
    nifty: list[float] = []
    alpha_pct: float = 0.0
    portfolio_return_pct: float = 0.0
    nifty_return_pct: float = 0.0


class RiskAxis(BaseModel):
    axis: str
    score: float
    detail: str = ""


class PortfolioSummary(BaseModel):
    kpis: KPI
    holdings: list[HoldingOut]
    sector_weights: list[SectorWeight]
    benchmark_series: BenchmarkSeries
    risk_dna: list[RiskAxis] = []


class TickerItem(BaseModel):
    symbol: str
    name: str
    price: float
    change: float
    change_pct: float
    market_state: str | None = None


class RebalanceRequest(BaseModel):
    targets: dict[str, float]

    @field_validator("targets")
    @classmethod
    def _targets_ok(cls, v: dict[str, float]) -> dict[str, float]:
        out: dict[str, float] = {}
        for sym, pct in v.items():
            if pct < 0 or pct > 100:
                raise ValueError(f"Target for {sym} must be between 0 and 100")
            out[sym.strip().upper()] = float(pct)
        return out


class RebalanceAction(BaseModel):
    symbol: str
    action: str
    price: float
    current_weight: float
    target_weight: float
    rupee_delta: float
    share_delta: int


class RebalanceResponse(BaseModel):
    actions: list[RebalanceAction]
    portfolio_value: float = 0.0
    target_total: float = 0.0
    cash_weight: float = 0.0
