"""TradeFlow FastAPI application."""
from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from datetime import datetime, time
from pathlib import Path

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from . import analytics_engine as analytics
from . import market_engine as market
from .database import (PortfolioSnapshot, SessionLocal, Transaction, Watchlist,
                       create_all, get_db)
from .schemas import (HoldingOut, PortfolioSummary, RebalanceRequest,
                      RebalanceResponse, TransactionCreate, TransactionOut,
                      WatchlistCreate, WatchlistOut)

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

VALID_PERIODS = {"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"}
VALID_INTERVALS = {"1m", "5m", "15m", "30m", "60m", "1h", "1d", "1wk", "1mo"}


def _snapshot_job() -> None:
    """Write today's portfolio snapshot once. Runs off-thread so startup is instant."""
    db = SessionLocal()
    try:
        start = datetime.combine(datetime.now().date(), time.min)
        if db.query(PortfolioSnapshot).filter(PortfolioSnapshot.snapshot_date >= start).first():
            return
        holdings = analytics.compute_holdings(db)
        if not holdings:
            return
        db.add(PortfolioSnapshot(
            snapshot_date=datetime.now(),
            total_value=sum(h["current_value"] for h in holdings),
            total_invested=sum(h["invested"] for h in holdings),
        ))
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    create_all()
    threading.Thread(target=_snapshot_job, daemon=True).start()
    yield


app = FastAPI(title="TradeFlow", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
@app.get("/")
def dashboard(request: Request):
    return templates.TemplateResponse(request, "dashboard.html", {
        "market_state": market.get_market_state(),
        "indices": analytics.clean(market.get_index_snapshot()),
    })


# --------------------------------------------------------------------------- #
# Live data
# --------------------------------------------------------------------------- #
@app.get("/api/live-ticker")
def live_ticker(db: Session = Depends(get_db)):
    state = market.get_market_state()
    held = list(analytics.get_positions(db))
    watch = db.query(Watchlist).order_by(Watchlist.id).all()
    quotes = market.get_quotes(held + [w.symbol for w in watch])

    holding_quotes = [{
        "symbol": s, "name": quotes[s]["name"], "price": quotes[s]["price"],
        "change": quotes[s]["change"], "change_pct": quotes[s]["change_pct"],
    } for s in held]

    watch_out, dirty = [], False
    for w in watch:
        q = quotes[w.symbol]
        triggered = bool(w.target_price and q["price"] > 0 and q["price"] <= w.target_price)
        if triggered != w.alert_triggered:
            w.alert_triggered = triggered
            dirty = True
        watch_out.append({
            "id": w.id, "symbol": w.symbol, "name": q["name"], "price": q["price"],
            "change": q["change"], "change_pct": q["change_pct"],
            "target_price": w.target_price, "alert_triggered": triggered,
        })
    if dirty:
        db.commit()
    return analytics.clean({
        "market_state": state,
        "indices": market.get_index_snapshot(),
        "holding_quotes": holding_quotes,
        "watchlist_quotes": watch_out,
        "server_time": datetime.now().isoformat(timespec="seconds"),
    })


@app.get("/api/search")
def search(q: str = ""):
    return market.search_symbols(q)


@app.get("/api/history/{symbol}")
def history(symbol: str, period: str = "6mo", interval: str = "1d"):
    if period not in VALID_PERIODS:
        period = "6mo"
    if interval not in VALID_INTERVALS:
        interval = "1d"
    df = market.get_history(symbol, period, interval)
    intraday = interval not in {"1d", "1wk", "1mo"}
    rows, seen = [], set()
    for r in df.itertuples(index=False):
        ts = pd.Timestamp(r.Date)
        t = int(ts.timestamp()) if intraday else ts.strftime("%Y-%m-%d")
        if t in seen:
            continue
        seen.add(t)
        rows.append({"time": t, "open": float(r.Open), "high": float(r.High),
                     "low": float(r.Low), "close": float(r.Close),
                     "volume": float(r.Volume)})
    return analytics.clean(rows)


# --------------------------------------------------------------------------- #
# Portfolio
# --------------------------------------------------------------------------- #
@app.get("/api/portfolio/summary", response_model=PortfolioSummary)
def portfolio_summary(db: Session = Depends(get_db)):
    return analytics.portfolio_summary(db)


@app.get("/api/holdings", response_model=list[HoldingOut])
def holdings(db: Session = Depends(get_db)):
    return analytics.clean(analytics.compute_holdings(db))


@app.get("/api/benchmark")
def benchmark(period: str = "1y", db: Session = Depends(get_db)):
    return analytics.benchmark_series(db, None, period)


@app.post("/api/rebalance", response_model=RebalanceResponse)
def rebalance(body: RebalanceRequest, db: Session = Depends(get_db)):
    if sum(body.targets.values()) > 100.5:
        raise HTTPException(400, "Target weights add up to more than 100%.")
    return analytics.simulate_rebalance(db, body.targets)


# --------------------------------------------------------------------------- #
# Transactions
# --------------------------------------------------------------------------- #
@app.get("/api/transactions", response_model=list[TransactionOut])
def list_transactions(db: Session = Depends(get_db)):
    return db.query(Transaction).order_by(Transaction.trade_date.desc(), Transaction.id.desc()).all()


@app.post("/api/transactions")
def create_transaction(body: TransactionCreate, db: Session = Depends(get_db)):
    tx = Transaction(**body.model_dump())
    db.add(tx)
    db.flush()
    same = db.query(Transaction).filter(Transaction.symbol == tx.symbol).all()
    problem = analytics.ledger_error(same)
    if problem:
        db.rollback()
        raise HTTPException(400, problem)
    db.commit()
    db.refresh(tx)
    return {"transaction": TransactionOut.model_validate(tx).model_dump(mode="json"),
            "summary": analytics.portfolio_summary(db)}


@app.delete("/api/transactions/{tx_id}")
def delete_transaction(tx_id: int, db: Session = Depends(get_db)):
    tx = db.get(Transaction, tx_id)
    if tx is None:
        raise HTTPException(404, "Transaction not found.")
    db.delete(tx)
    db.commit()
    return {"deleted": tx_id, "summary": analytics.portfolio_summary(db)}


@app.delete("/api/positions/{symbol}")
def delete_position(symbol: str, db: Session = Depends(get_db)):
    """Remove every transaction for one symbol (the holdings-row delete)."""
    count = db.query(Transaction).filter(Transaction.symbol == symbol.upper()).delete()
    if not count:
        raise HTTPException(404, "No transactions found for that symbol.")
    db.commit()
    return {"deleted": count, "summary": analytics.portfolio_summary(db)}


# --------------------------------------------------------------------------- #
# Watchlist
# --------------------------------------------------------------------------- #
@app.get("/api/watchlist", response_model=list[WatchlistOut])
def list_watchlist(db: Session = Depends(get_db)):
    return db.query(Watchlist).order_by(Watchlist.id).all()


@app.post("/api/watchlist", response_model=WatchlistOut)
def add_watchlist(body: WatchlistCreate, db: Session = Depends(get_db)):
    if db.query(Watchlist).filter(Watchlist.symbol == body.symbol).first():
        raise HTTPException(400, f"{body.symbol} is already on your watchlist.")
    item = Watchlist(symbol=body.symbol, target_price=body.target_price)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@app.delete("/api/watchlist/{item_id}")
def delete_watchlist(item_id: int, db: Session = Depends(get_db)):
    item = db.get(Watchlist, item_id)
    if item is None:
        raise HTTPException(404, "Watchlist item not found.")
    db.delete(item)
    db.commit()
    return {"deleted": item_id}
