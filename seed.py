"""Seed TradeFlow with a sample portfolio. Safe to run more than once."""
from datetime import datetime

from app.database import SessionLocal, Transaction, Watchlist, create_all

BUYS = [
    ("HDFCBANK.NS", 20, 1620, "2024-08-15"),
    ("INFY.NS", 30, 1830, "2024-09-10"),
    ("ITC.NS", 100, 445, "2024-09-25"),
    ("SUNPHARMA.NS", 40, 1680, "2024-10-05"),
    ("TATAMOTORS.NS", 50, 985, "2024-10-20"),
    ("RELIANCE.NS", 25, 2950, "2024-11-02"),
    ("ZOMATO.NS", 200, 265, "2024-11-15"),
    ("LT.NS", 10, 3600, "2024-12-01"),
    ("BHARTIARTL.NS", 40, 1650, "2024-12-10"),
    ("TITAN.NS", 15, 3350, "2025-01-05"),
]
SELLS = [("ITC.NS", 10, 480, "2025-01-15")]
WATCHLIST = [("TCS.NS", 4200), ("BAJFINANCE.NS", 7200), ("TATASTEEL.NS", 155)]


def _day(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d")


def main() -> None:
    create_all()
    db = SessionLocal()
    try:
        if db.query(Transaction).count() > 0:
            print("Database already has transactions; nothing to seed.")
            return
        rows = [Transaction(symbol=s, exchange="NSE", action="BUY", quantity=q,
                            price=p, trade_date=_day(d), notes="Seed data")
                for s, q, p, d in BUYS]
        rows += [Transaction(symbol=s, exchange="NSE", action="SELL", quantity=q,
                             price=p, trade_date=_day(d), notes="Seed data")
                 for s, q, p, d in SELLS]
        db.add_all(rows)
        if db.query(Watchlist).count() == 0:
            db.add_all([Watchlist(symbol=s, target_price=t) for s, t in WATCHLIST])
        db.commit()
        holdings = len({r.symbol for r in rows})
        print(f"✅ Seeded {len(rows)} transactions across {holdings} holdings. "
              "Run: uvicorn app.main:app --reload")
    finally:
        db.close()


if __name__ == "__main__":
    main()
