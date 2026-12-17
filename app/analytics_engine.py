"""Portfolio analytics: FIFO ledger, P&L, risk, benchmark and rebalancing.

All the maths lives here so the browser only has to draw results.

Simplification (documented on purpose): every historical series below
(volatility, Sharpe, benchmark comparison) assumes today's holdings were
held unchanged for the whole window. That measures how the *current*
portfolio behaved, not the exact path of past cash flows. XIRR is the
exception: it uses your real dated transactions.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np
import pandas as pd
from scipy.optimize import brentq, newton
from sqlalchemy.orm import Session

from . import market_engine as mkt
from .database import Transaction

RISK_FREE_RATE = 0.065  # India 10Y G-Sec proxy
TRADING_DAYS = 252
_PERIODS = {"1M": "1mo", "3M": "3mo", "6M": "6mo", "1Y": "1y", "MAX": "max",
            "YTD": "ytd", "2Y": "2y", "5Y": "5y"}
_VALID_YF = set(_PERIODS.values())
RISK_AXES = ["Volatility", "Sharpe", "Diversification",
             "Sector Concentration", "Liquidity", "Momentum"]


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _f(x, default: float = 0.0) -> float:
    """float() that never returns NaN or infinity."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return default if (math.isnan(v) or math.isinf(v)) else v


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def clean(obj):
    """Recursively convert numpy types and strip NaN so JSON never breaks."""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        return _f(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    return obj


def normalize_period(period: str) -> str:
    p = (period or "1y").strip()
    if p.upper() in _PERIODS:
        return _PERIODS[p.upper()]
    return p.lower() if p.lower() in _VALID_YF else "1y"


def _downsample(values, n: int = 20) -> list[float]:
    vals = [_f(v) for v in values]
    if len(vals) <= n:
        return [round(v, 2) for v in vals]
    idx = np.linspace(0, len(vals) - 1, n).round().astype(int)
    return [round(vals[i], 2) for i in idx]


# --------------------------------------------------------------------------- #
# Ledger (FIFO)
# --------------------------------------------------------------------------- #
def _sorted(transactions) -> list:
    return sorted(transactions, key=lambda t: (t.trade_date, t.id or 0))


def run_ledger(transactions) -> tuple[dict[str, deque], dict[str, float]]:
    """Replay trades in order. Returns open FIFO lots and realized P&L per symbol."""
    lots: dict[str, deque] = {}
    realized: dict[str, float] = {}
    for tx in _sorted(transactions):
        queue = lots.setdefault(tx.symbol, deque())
        realized.setdefault(tx.symbol, 0.0)
        if tx.action == "BUY":
            queue.append([tx.quantity, tx.price])
            continue
        remaining = tx.quantity
        while remaining > 1e-9 and queue:
            lot = queue[0]
            take = min(lot[0], remaining)
            realized[tx.symbol] += (tx.price - lot[1]) * take
            lot[0] -= take
            remaining -= take
            if lot[0] <= 1e-9:
                queue.popleft()
    return lots, realized


def ledger_error(transactions) -> str | None:
    """Return a message if any SELL exceeds the shares held on that date."""
    held: dict[str, float] = {}
    for tx in _sorted(transactions):
        cur = held.get(tx.symbol, 0.0)
        if tx.action == "BUY":
            held[tx.symbol] = cur + tx.quantity
        else:
            if tx.quantity > cur + 1e-9:
                return (f"Cannot sell {tx.quantity:g} shares of {tx.symbol} on "
                        f"{tx.trade_date:%d %b %Y}: only {cur:g} held at that date.")
            held[tx.symbol] = cur - tx.quantity
    return None


def positions_from(transactions) -> dict[str, tuple[float, float]]:
    """symbol -> (quantity, weighted average cost) for open positions."""
    lots, _ = run_ledger(transactions)
    out = {}
    for sym, queue in lots.items():
        qty = sum(lot[0] for lot in queue)
        if qty > 1e-9:
            out[sym] = (qty, sum(lot[0] * lot[1] for lot in queue) / qty)
    return out


def get_positions(db: Session) -> dict[str, tuple[float, float]]:
    """Open positions without any network access."""
    return positions_from(db.query(Transaction).all())


def realized_pnl(db: Session) -> dict[str, float]:
    """Realized P&L per symbol from SELL trades (kept separate from holdings)."""
    _, realized = run_ledger(db.query(Transaction).all())
    return {k: round(v, 2) for k, v in realized.items()}


# --------------------------------------------------------------------------- #
# Holdings
# --------------------------------------------------------------------------- #
def compute_holdings(db: Session, transactions=None) -> list[dict]:
    if transactions is None:
        transactions = db.query(Transaction).all()
    positions = positions_from(transactions)
    if not positions:
        return []
    symbols = list(positions)
    quotes = mkt.get_quotes(symbols)
    histories = mkt.get_histories(symbols, "1mo")

    rows = []
    for sym, (qty, avg) in positions.items():
        q = quotes.get(sym) or {}
        cmp_, prev = _f(q.get("price")), _f(q.get("prev_close"))
        price_ok = cmp_ > 0
        if not price_ok:  # no live price: value at cost so the UI stays sane
            cmp_, prev = avg, avg
        elif prev <= 0:
            prev = cmp_
        hist = histories.get(sym)
        closes = [] if hist is None or hist.empty else hist["Close"].dropna().tolist()
        invested = qty * avg
        current = qty * cmp_
        pnl = current - invested
        rows.append({
            "symbol": sym,
            "name": q.get("name") or mkt.get_name(sym),
            "sector": mkt.get_sector(sym),
            "quantity": round(qty, 4),
            "avg_price": round(avg, 2),
            "cmp": round(cmp_, 2),
            "invested": round(invested, 2),
            "current_value": round(current, 2),
            "day_change": round((cmp_ - prev) * qty, 2),
            "day_change_pct": round((cmp_ - prev) / prev * 100, 2) if prev else 0.0,
            "unrealized_pnl": round(pnl, 2),
            "unrealized_pnl_pct": round(pnl / invested * 100, 2) if invested else 0.0,
            "weight_pct": 0.0,
            "sparkline": _downsample(closes, 20),
            "price_ok": price_ok,
        })
    total = sum(r["current_value"] for r in rows)
    for r in rows:
        r["weight_pct"] = round(r["current_value"] / total * 100, 2) if total else 0.0
    rows.sort(key=lambda r: r["current_value"], reverse=True)
    return rows


# --------------------------------------------------------------------------- #
# Historical series
# --------------------------------------------------------------------------- #
def _close_by_date(df: pd.DataFrame) -> pd.Series:
    s = df.set_index(pd.to_datetime(df["Date"]).dt.normalize())["Close"].astype(float)
    return s[~s.index.duplicated(keep="last")].sort_index()


def portfolio_value_series(holdings: list[dict], period: str = "1y") -> pd.Series:
    """Value of today's holdings across history (constant share counts)."""
    if not holdings:
        return pd.Series(dtype=float)
    frames = mkt.get_histories([h["symbol"] for h in holdings], period)
    cols = {}
    for h in holdings:
        df = frames.get(h["symbol"])
        if df is not None and not df.empty:
            cols[h["symbol"]] = _close_by_date(df) * h["quantity"]
    if not cols:
        return pd.Series(dtype=float)
    panel = pd.DataFrame(cols).sort_index().ffill()
    full = panel.dropna()
    if len(full) < 5:  # a recently listed stock shortens the window; backfill it
        full = panel.bfill().dropna()
    return full.sum(axis=1)


def compute_xirr(transactions, terminal_value: float) -> float:
    """Annualised return (%) on dated cash flows plus today's value."""
    flows = [(t.trade_date, -t.quantity * t.price if t.action == "BUY"
              else t.quantity * t.price) for t in transactions]
    if terminal_value > 0:
        flows.append((pd.Timestamp.now().to_pydatetime(), terminal_value))
    if len(flows) < 2:
        return 0.0
    flows.sort(key=lambda x: x[0])
    t0 = flows[0][0]
    years = np.array([(d - t0).total_seconds() / 86400 / 365.0 for d, _ in flows])
    amts = np.array([a for _, a in flows])
    if not (amts < 0).any() or not (amts > 0).any():
        return 0.0

    def f(r: float) -> float:
        return float(np.sum(amts / np.power(1.0 + r, years)))

    def fprime(r: float) -> float:
        return float(np.sum(-years * amts / np.power(1.0 + r, years + 1.0)))

    rate = None
    try:
        rate = newton(f, 0.1, fprime=fprime, maxiter=100)
    except (RuntimeError, OverflowError, ZeroDivisionError, FloatingPointError):
        rate = None
    if rate is None or not np.isfinite(rate) or rate <= -0.9999:
        try:
            rate = brentq(f, -0.9999, 100.0, maxiter=300)
        except (ValueError, RuntimeError):
            return 0.0
    return round(_clamp(float(rate) * 100, -100.0, 10000.0), 2)


# --------------------------------------------------------------------------- #
# KPIs, sectors, risk profile
# --------------------------------------------------------------------------- #
def compute_kpis(holdings: list[dict], transactions=None) -> dict:
    if not holdings:
        return {k: 0.0 for k in ("net_worth", "total_invested", "total_pnl",
                                 "total_pnl_pct", "day_gain", "day_gain_pct",
                                 "sharpe", "xirr", "volatility")}
    net = sum(h["current_value"] for h in holdings)
    invested = sum(h["invested"] for h in holdings)
    day_gain = sum(h["day_change"] for h in holdings)
    prev_value = net - day_gain
    pnl = net - invested

    vol = sharpe = 0.0
    series = portfolio_value_series(holdings, "1y")
    rets = series.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
    if len(rets) >= 20:
        daily_std = float(rets.std())
        vol_dec = daily_std * math.sqrt(TRADING_DAYS)
        vol = vol_dec * 100
        if vol_dec > 0:
            sharpe = (float(rets.mean()) * TRADING_DAYS - RISK_FREE_RATE) / vol_dec
    xirr = compute_xirr(transactions, net) if transactions else 0.0
    return {
        "net_worth": round(net, 2),
        "total_invested": round(invested, 2),
        "total_pnl": round(pnl, 2),
        "total_pnl_pct": round(pnl / invested * 100, 2) if invested else 0.0,
        "day_gain": round(day_gain, 2),
        "day_gain_pct": round(day_gain / prev_value * 100, 2) if prev_value else 0.0,
        "sharpe": round(_f(sharpe), 2),
        "xirr": round(_f(xirr), 2),
        "volatility": round(_f(vol), 2),
    }


def sector_weights(holdings: list[dict]) -> list[dict]:
    totals: dict[str, float] = {}
    for h in holdings:
        sec = h.get("sector") or mkt.get_sector(h["symbol"])
        totals[sec] = totals.get(sec, 0.0) + h["current_value"]
    grand = sum(totals.values())
    out = [{"sector": s, "value": round(v, 2),
            "weight_pct": round(v / grand * 100, 2) if grand else 0.0}
           for s, v in totals.items()]
    return sorted(out, key=lambda r: r["value"], reverse=True)


def risk_dna(holdings: list[dict], kpis: dict, sectors: list[dict]) -> list[dict]:
    """Six 0-100 scores (higher is healthier) for the radar chart."""
    if not holdings:
        return [{"axis": a, "score": 0.0, "detail": "No holdings yet"} for a in RISK_AXES]
    total = sum(h["current_value"] for h in holdings) or 1.0
    weights = np.array([h["current_value"] / total for h in holdings])

    vol = kpis.get("volatility", 0.0)
    s_vol = _clamp(100 - (vol - 8) / (40 - 8) * 100) if vol else 0.0
    sharpe = kpis.get("sharpe", 0.0)
    s_sharpe = _clamp((sharpe + 1) / 3 * 100)
    eff_n = 1.0 / float(np.sum(weights ** 2))
    s_div = _clamp((eff_n - 1) / 11 * 100)
    top_sector = max((s["weight_pct"] for s in sectors), default=100.0)
    s_conc = _clamp(100 - (top_sector - 20) / 80 * 100)

    frames = mkt.get_histories([h["symbol"] for h in holdings], "1y")
    liquid_value = 0.0
    mom_weighted = 0.0
    mom_weight = 0.0
    for h in holdings:
        df = frames.get(h["symbol"])
        cap = h["current_value"]
        if df is not None and len(df) >= 20:
            traded = (df["Close"] * df["Volume"]).tail(20).mean()
            if np.isfinite(traded) and traded > 0:
                cap = 0.10 * float(traded)  # sell at most 10% of daily turnover
            closes = df["Close"].dropna()
            back = closes.iloc[-64] if len(closes) >= 64 else closes.iloc[0]
            if back > 0:
                mom_weighted += (closes.iloc[-1] / back - 1) * h["current_value"]
                mom_weight += h["current_value"]
        liquid_value += min(h["current_value"], cap)
    s_liq = _clamp(liquid_value / total * 100)
    mom = (mom_weighted / mom_weight) if mom_weight else 0.0
    s_mom = _clamp(50 + mom * 100 * 2)

    top_name = sectors[0]["sector"] if sectors else "n/a"
    return [
        {"axis": "Volatility", "score": round(s_vol, 1),
         "detail": f"{vol:.1f}% annualised swing"},
        {"axis": "Sharpe", "score": round(s_sharpe, 1),
         "detail": f"Sharpe {sharpe:.2f} against 6.5% risk-free"},
        {"axis": "Diversification", "score": round(s_div, 1),
         "detail": f"Behaves like {eff_n:.1f} equal-sized stocks"},
        {"axis": "Sector Concentration", "score": round(s_conc, 1),
         "detail": f"{top_name} is {top_sector:.0f}% of the portfolio"},
        {"axis": "Liquidity", "score": round(s_liq, 1),
         "detail": f"{s_liq:.0f}% sellable in one day at 10% of volume"},
        {"axis": "Momentum", "score": round(s_mom, 1),
         "detail": f"{mom * 100:+.1f}% over roughly 3 months"},
    ]


# --------------------------------------------------------------------------- #
# Benchmark, summary, rebalance
# --------------------------------------------------------------------------- #
def _empty_benchmark() -> dict:
    return {"dates": [], "portfolio": [], "nifty": [], "alpha_pct": 0.0,
            "portfolio_return_pct": 0.0, "nifty_return_pct": 0.0}


def benchmark_series(db: Session, holdings: list[dict] | None = None,
                     period: str = "1y") -> dict:
    """Portfolio and NIFTY 50 rebased to 100 at the window start."""
    yf_period = normalize_period(period)
    if holdings is None:  # quantities are enough; no live quotes needed
        holdings = [{"symbol": s, "quantity": q} for s, (q, _) in get_positions(db).items()]
    if not holdings:
        return _empty_benchmark()
    port = portfolio_value_series(holdings, yf_period)
    nifty_df = mkt.get_history("^NSEI", yf_period)
    if port.empty or nifty_df.empty:
        return _empty_benchmark()
    joined = pd.concat({"p": port, "n": _close_by_date(nifty_df)}, axis=1)
    joined = joined.sort_index().ffill().dropna()
    if len(joined) < 2:
        return _empty_benchmark()
    p = joined["p"] / joined["p"].iloc[0] * 100
    n = joined["n"] / joined["n"].iloc[0] * 100
    return clean({
        "dates": [d.strftime("%Y-%m-%d") for d in joined.index],
        "portfolio": [round(v, 2) for v in p],
        "nifty": [round(v, 2) for v in n],
        "alpha_pct": round(p.iloc[-1] - n.iloc[-1], 2),
        "portfolio_return_pct": round(p.iloc[-1] - 100, 2),
        "nifty_return_pct": round(n.iloc[-1] - 100, 2),
    })


def portfolio_summary(db: Session) -> dict:
    transactions = db.query(Transaction).all()
    holdings = compute_holdings(db, transactions)
    kpis = compute_kpis(holdings, transactions)
    sectors = sector_weights(holdings)
    return clean({
        "kpis": kpis,
        "holdings": holdings,
        "sector_weights": sectors,
        "benchmark_series": benchmark_series(db, holdings, "1y"),
        "risk_dna": risk_dna(holdings, kpis, sectors),
    })


def simulate_rebalance(db: Session, targets: dict[str, float]) -> dict:
    """What-if only: how many rupees and shares move to hit target weights.

    Held symbols missing from `targets` keep their current weight.
    """
    holdings = compute_holdings(db)
    total = sum(h["current_value"] for h in holdings)
    if total <= 0:
        return {"actions": [], "portfolio_value": 0.0, "target_total": 0.0, "cash_weight": 0.0}
    held = {h["symbol"]: h for h in holdings}
    extra = [s for s in targets if s not in held]
    extra_quotes = mkt.get_quotes(extra) if extra else {}
    actions = []
    target_total = 0.0
    for sym in sorted(set(held) | set(targets)):
        cur_val = held[sym]["current_value"] if sym in held else 0.0
        price = held[sym]["cmp"] if sym in held else _f(extra_quotes.get(sym, {}).get("price"))
        cur_w = cur_val / total * 100
        tgt_w = targets.get(sym, cur_w)
        target_total += tgt_w
        delta = total * tgt_w / 100 - cur_val
        shares = int(round(delta / price)) if price > 0 else 0
        actions.append({
            "symbol": sym,
            "action": "BUY" if shares > 0 else "SELL" if shares < 0 else "HOLD",
            "price": round(price, 2),
            "current_weight": round(cur_w, 2),
            "target_weight": round(tgt_w, 2),
            "rupee_delta": round(delta, 2),
            "share_delta": shares,
        })
    actions.sort(key=lambda a: abs(a["rupee_delta"]), reverse=True)
    return clean({"actions": actions, "portfolio_value": round(total, 2),
                  "target_total": round(target_total, 2),
                  "cash_weight": round(max(0.0, 100 - target_total), 2)})
