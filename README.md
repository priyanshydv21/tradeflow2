# TradeFlow

TradeFlow — a locally hosted Indian equity portfolio tracker.

## Quickstart

Run these from inside the `tradeflow` folder.

1. Create and activate a virtual environment.
   - macOS / Linux: `python -m venv venv && source venv/bin/activate`
   - Windows: `python -m venv venv && venv\Scripts\activate`
2. `pip install -r requirements.txt`
3. `python seed.py`
4. `uvicorn app.main:app --reload`
5. Open `http://127.0.0.1:8000`

`seed.py` loads a sample portfolio and is safe to run again. Skip it to start with an empty dashboard, then use **Add trade**.

## Market hours

NSE and BSE trade Monday to Friday, 09:15 to 15:30 IST. Outside those hours the badge turns amber, prices show the last close, and the browser stops polling for live quotes. Exchange holidays are not modelled, so on a holiday the badge may say "open" while prices stay unchanged.

## Notes

- Prices come from Yahoo Finance and are delayed. This is not investment advice.
- NSE symbols end in `.NS` and BSE symbols end in `.BO`.
- Percentages in the API are plain numbers: `1.23` means 1.23%.
- Volatility, Sharpe and the NIFTY comparison assume you held today's shares for the whole period. XIRR uses your real dated trades.
- Some companies change their Yahoo ticker after a rename or demerger (for example Zomato became Eternal). `FALLBACK_TICKERS` in `app/market_engine.py` retries with the new ticker; add more there if a stock shows "no live price".
- Your data lives in `tradeflow.db` in the folder you start uvicorn from.

## API

- `GET /` — dashboard page
- `GET /api/live-ticker` — market state, indices, held-stock quotes and watchlist quotes
- `GET /api/portfolio/summary` — KPIs, holdings, sector weights, benchmark series and risk scores
- `GET /api/holdings` — holdings only
- `GET /api/transactions` — every recorded trade, newest first
- `POST /api/transactions` — add a trade; returns the trade and a refreshed summary
- `DELETE /api/transactions/{id}` — delete one trade; returns a refreshed summary
- `DELETE /api/positions/{symbol}` — delete every trade for one stock; returns a refreshed summary
- `GET /api/watchlist` — list watchlist items
- `POST /api/watchlist` — add a watchlist item
- `DELETE /api/watchlist/{id}` — remove a watchlist item
- `GET /api/search?q=` — symbol autocomplete from `data/nifty500.json`
- `GET /api/history/{symbol}?period=6mo&interval=1d` — OHLCV candles for charts
- `POST /api/rebalance` — body `{"targets": {"INFY.NS": 15}}`; simulation only, nothing is traded
- `GET /api/benchmark?period=1y` — portfolio vs NIFTY 50, both rebased to 100
