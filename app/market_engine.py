"""Market data layer: quotes, history, indices, search and market hours.

Every network call is wrapped so a Yahoo outage degrades to cached or
neutral values instead of crashing the dashboard.
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import pandas as pd
import yfinance as yf
from cachetools import TTLCache

try:  # optional fallback source
    from nselib import capital_market as _nse_capital_market
except Exception:  # pragma: no cover - nselib is optional
    _nse_capital_market = None

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

BASE_DIR = Path(__file__).resolve().parent.parent
UNIVERSE_PATH = BASE_DIR / "data" / "nifty500.json"

INDIAN_INDICES = {
    "^NSEI": "NIFTY 50",
    "^BSESN": "SENSEX",
    "^NSEBANK": "BANK NIFTY",
    "^INDIAVIX": "INDIA VIX",
}

# Companies that changed their Yahoo ticker after a rename or demerger.
# The stored symbol never changes; we only retry with the alias on failure.
FALLBACK_TICKERS = {
    "ZOMATO.NS": "ETERNAL.NS",
    "TATAMOTORS.NS": "TMPV.NS",
}

_SECTOR_GROUPS = {
    "Energy": ["RELIANCE", "ONGC", "BPCL", "IOC", "GAIL", "OIL", "PETRONET"],
    "Utilities": ["NTPC", "POWERGRID", "TATAPOWER", "ADANIGREEN", "ADANIPOWER", "NHPC"],
    "IT": ["TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "LTIM", "PERSISTENT",
           "COFORGE", "MPHASIS", "KPITTECH"],
    "Financials": ["HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK",
                   "INDUSINDBK", "BANKBARODA", "PNB", "BAJFINANCE", "BAJAJFINSV",
                   "SBILIFE", "HDFCLIFE", "SHRIRAMFIN", "JIOFIN", "LICI",
                   "CHOLAFIN", "MUTHOOTFIN", "IRFC", "PFC", "RECLTD"],
    "Pharma": ["SUNPHARMA", "DIVISLAB", "DRREDDY", "CIPLA", "LUPIN", "TORNTPHARM",
               "ZYDUSLIFE", "AUROPHARMA"],
    "Healthcare": ["APOLLOHOSP", "MAXHEALTH"],
    "FMCG": ["ITC", "HINDUNILVR", "NESTLEIND", "BRITANNIA", "TATACONSUM", "DABUR",
             "GODREJCP", "MARICO", "VBL"],
    "Auto": ["TATAMOTORS", "MARUTI", "M&M", "EICHERMOT", "HEROMOTOCO", "BAJAJ-AUTO",
             "TVSMOTOR", "ASHOKLEY"],
    "Consumer Tech": ["ZOMATO", "PAYTM", "NYKAA", "POLICYBZR", "NAUKRI", "SWIGGY"],
    "Industrials": ["LT", "SIEMENS", "ABB", "HAVELLS", "ADANIENT", "BHEL", "POLYCAB",
                    "CGPOWER"],
    "Defence": ["BEL", "HAL", "MAZDOCK"],
    "Infrastructure": ["RVNL", "ADANIPORTS", "CONCOR"],
    "Telecom": ["BHARTIARTL", "IDEA", "INDUSTOWER"],
    "Consumer Discretionary": ["TITAN", "ASIANPAINT", "DMART", "TRENT", "PAGEIND"],
    "Metals": ["TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "COALINDIA", "SAIL", "NMDC"],
    "Cement": ["ULTRACEMCO", "GRASIM", "SHREECEM", "AMBUJACEM"],
    "Chemicals": ["PIDILITIND", "UPL", "SRF", "PIIND"],
}
SECTOR_MAP = {f"{s}.NS": sec for sec, syms in _SECTOR_GROUPS.items() for s in syms}

_lock = threading.Lock()
_quote_cache: TTLCache = TTLCache(maxsize=256, ttl=60)
_hist_cache: TTLCache = TTLCache(maxsize=256, ttl=300)
_stale_quotes: dict[str, dict] = {}
_stale_hist: dict[tuple, pd.DataFrame] = {}
_name_cache: dict[str, str] = {}

HIST_COLS = ["Date", "Open", "High", "Low", "Close", "Volume"]


# --------------------------------------------------------------------------- #
# Universe, names and sectors
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=1)
def _load_universe() -> list[dict]:
    try:
        return json.loads(UNIVERSE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


@lru_cache(maxsize=1)
def _universe_index() -> dict[str, dict]:
    return {row["symbol"].upper(): row for row in _load_universe()}


def _alt_suffix(symbol: str) -> str:
    return symbol[:-3] + ".NS" if symbol.endswith(".BO") else symbol


def get_sector(symbol: str) -> str:
    sym = _alt_suffix(symbol.upper())
    if sym in SECTOR_MAP:
        return SECTOR_MAP[sym]
    row = _universe_index().get(sym)
    return row.get("sector", "Other") if row else "Other"


def get_name(symbol: str) -> str:
    sym = symbol.upper()
    if sym in INDIAN_INDICES:
        return INDIAN_INDICES[sym]
    if sym in _name_cache:
        return _name_cache[sym]
    row = _universe_index().get(_alt_suffix(sym))
    if row:
        _name_cache[sym] = row["name"]
        return row["name"]
    name = None
    try:
        info = yf.Ticker(sym).info
        name = info.get("longName") or info.get("shortName")
    except Exception:
        name = None
    _name_cache[sym] = name or sym.rsplit(".", 1)[0]
    return _name_cache[sym]


def search_symbols(query: str) -> list[dict]:
    q = query.strip().lower()
    if not q:
        return []
    starts, contains = [], []
    for row in _load_universe():
        sym = row["symbol"].lower()
        base = sym.rsplit(".", 1)[0]
        name = row["name"].lower()
        if base.startswith(q) or name.startswith(q):
            starts.append(row)
        elif q in sym or q in name:
            contains.append(row)
    hits = starts + contains
    return [
        {"symbol": r["symbol"], "name": r["name"], "exchange": r.get("exchange", "NSE")}
        for r in hits[:15]
    ]


# --------------------------------------------------------------------------- #
# Quotes
# --------------------------------------------------------------------------- #
def _empty_series() -> pd.Series:
    return pd.Series(dtype=float)


def _close_series(df: pd.DataFrame | None, ticker: str) -> pd.Series:
    """Pull one ticker's Close column from yfinance's differing layouts."""
    try:
        if df is None or df.empty:
            return _empty_series()
        cols = df.columns
        if isinstance(cols, pd.MultiIndex):
            if ticker in cols.get_level_values(0):
                s = df[ticker]["Close"]
            elif ticker in cols.get_level_values(1):
                s = df["Close"][ticker]
            else:
                return _empty_series()
        else:
            s = df["Close"]
        return pd.to_numeric(s, errors="coerce").dropna()
    except Exception:
        return _empty_series()


def _download_closes(tickers: list[str]) -> dict[str, pd.Series]:
    if not tickers:
        return {}
    try:
        df = yf.download(
            tickers, period="5d", interval="1d", progress=False,
            group_by="ticker", auto_adjust=False, threads=True,
        )
    except Exception:
        return {}
    out = {}
    for t in tickers:
        s = _close_series(df, t)
        if len(s) >= 1:
            out[t] = s
    return out


def _quote_from_closes(symbol: str, closes: pd.Series) -> dict:
    last = float(closes.iloc[-1])
    prev = float(closes.iloc[-2]) if len(closes) > 1 else last
    change = last - prev
    return {
        "symbol": symbol,
        "price": last,
        "prev_close": prev,
        "change": change,
        "change_pct": (change / prev * 100.0) if prev else 0.0,
        "currency": "INR",
        "name": get_name(symbol),
    }


def _placeholder(symbol: str) -> dict:
    return {
        "symbol": symbol, "price": 0.0, "prev_close": 0.0, "change": 0.0,
        "change_pct": 0.0, "currency": "INR", "name": get_name(symbol),
    }


def get_quotes(symbols: list[str]) -> dict[str, dict]:
    """Batch quotes keyed by symbol.

    Uses a 5-day window (not 2) so holidays and weekends still leave two
    closes to compare. Falls back to stale values, then a zero placeholder.
    """
    syms = [s.strip().upper() for s in dict.fromkeys(symbols) if s and s.strip()]
    out: dict[str, dict] = {}
    missing: list[str] = []
    with _lock:
        for s in syms:
            cached = _quote_cache.get(s)
            if cached is not None:
                out[s] = cached
            else:
                missing.append(s)
    if not missing:
        return out

    closes = _download_closes(missing)
    retry = {s: FALLBACK_TICKERS[s] for s in missing if s not in closes and s in FALLBACK_TICKERS}
    if retry:
        alt = _download_closes(list(retry.values()))
        for s, t in retry.items():
            if t in alt:
                closes[s] = alt[t]
    for s in missing:  # optional nselib last resort
        if s not in closes and s.endswith(".NS"):
            hist = _nselib_history(s, 10)
            if not hist.empty:
                closes[s] = hist["Close"].reset_index(drop=True)

    for s in missing:
        if s in closes and len(closes[s]):
            q = _quote_from_closes(s, closes[s])
            with _lock:
                _quote_cache[s] = q
                _stale_quotes[s] = q
            out[s] = q
        else:
            out[s] = _stale_quotes.get(s) or _placeholder(s)
    return out


# --------------------------------------------------------------------------- #
# History
# --------------------------------------------------------------------------- #
def _empty_history() -> pd.DataFrame:
    return pd.DataFrame(columns=HIST_COLS)


def _tidy_history(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.reset_index()
    df = df.rename(columns={df.columns[0]: "Date"})
    df["Date"] = pd.to_datetime(df["Date"])
    if getattr(df["Date"].dt, "tz", None) is not None:
        df["Date"] = df["Date"].dt.tz_localize(None)
    for c in ("Open", "High", "Low", "Close", "Volume"):
        if c not in df.columns:
            df[c] = 0.0
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df[HIST_COLS].dropna(subset=["Close"])
    df["Volume"] = df["Volume"].fillna(0)
    return df.sort_values("Date").reset_index(drop=True)


_PERIOD_DAYS = {"5d": 7, "1mo": 31, "3mo": 93, "6mo": 186, "1y": 360, "2y": 360,
                "5y": 360, "max": 360, "ytd": 200}


def _nselib_history(symbol: str, days: int) -> pd.DataFrame:
    """Best-effort NSE daily bars via nselib. Returns empty on any problem."""
    if _nse_capital_market is None or not symbol.endswith(".NS"):
        return _empty_history()
    try:
        end = datetime.now()
        start = end - timedelta(days=min(days, 360))
        raw = _nse_capital_market.price_volume_and_deliverable_position_data(
            symbol=symbol[:-3],
            from_date=start.strftime("%d-%m-%Y"),
            to_date=end.strftime("%d-%m-%Y"),
        )
        lower = {str(c).lower().replace(" ", ""): c for c in raw.columns}

        def pick(*names):
            for n in names:
                if n in lower:
                    return raw[lower[n]]
            return None

        def num(s):
            return pd.to_numeric(s.astype(str).str.replace(",", ""), errors="coerce")

        close = pick("closeprice", "close")
        date = pick("date")
        if close is None or date is None:
            return _empty_history()
        close_n = num(close)

        def col_or(default, *names):
            s = pick(*names)
            return num(s) if s is not None else default

        df = pd.DataFrame({
            "Date": pd.to_datetime(date, dayfirst=True, errors="coerce"),
            "Open": col_or(close_n, "openprice", "open"),
            "High": col_or(close_n, "highprice", "high"),
            "Low": col_or(close_n, "lowprice", "low"),
            "Close": close_n,
            "Volume": col_or(close_n * 0, "totaltradedquantity", "volume"),
        })
        return df.dropna(subset=["Date", "Close"]).sort_values("Date").reset_index(drop=True)
    except Exception:
        return _empty_history()


def _fetch_history(symbol: str, period: str, interval: str) -> pd.DataFrame:
    tickers = [symbol] + ([FALLBACK_TICKERS[symbol]] if symbol in FALLBACK_TICKERS else [])
    for t in tickers:
        try:
            raw = yf.Ticker(t).history(period=period, interval=interval, auto_adjust=False)
            if raw is not None and not raw.empty:
                return _tidy_history(raw)
        except Exception:
            continue
    if interval in ("1d", "1wk", "1mo"):
        return _nselib_history(symbol, _PERIOD_DAYS.get(period, 360))
    return _empty_history()


def get_history(symbol: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
    """OHLCV frame with columns Date, Open, High, Low, Close, Volume."""
    sym = symbol.strip().upper()
    key = (sym, period, interval)
    with _lock:
        cached = _hist_cache.get(key)
    if cached is not None:
        return cached.copy()
    df = _fetch_history(sym, period, interval)
    if df is None or df.empty:
        stale = _stale_hist.get(key)
        return stale.copy() if stale is not None else _empty_history()
    with _lock:
        _hist_cache[key] = df
        _stale_hist[key] = df
    return df.copy()


def get_histories(symbols: list[str], period: str = "1y") -> dict[str, pd.DataFrame]:
    """Fetch several histories in parallel (network latency dominates)."""
    syms = list(dict.fromkeys(s.upper() for s in symbols))
    if not syms:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(syms))) as pool:
        frames = list(pool.map(lambda s: get_history(s, period), syms))
    return dict(zip(syms, frames))


# --------------------------------------------------------------------------- #
# Indices and market state
# --------------------------------------------------------------------------- #
def get_index_snapshot() -> list[dict]:
    quotes = get_quotes(list(INDIAN_INDICES))
    out = []
    for sym, name in INDIAN_INDICES.items():
        q = quotes.get(sym) or _placeholder(sym)
        out.append({
            "symbol": sym, "name": name, "price": q["price"],
            "change": q["change"], "change_pct": q["change_pct"],
        })
    return out


def _ist() -> timezone:
    if ZoneInfo is not None:
        try:
            return ZoneInfo("Asia/Kolkata")  # type: ignore[return-value]
        except Exception:
            pass
    return timezone(timedelta(hours=5, minutes=30))


def _next_open(now: datetime) -> datetime:
    cand = now.replace(hour=9, minute=15, second=0, microsecond=0)
    if now >= cand:
        cand += timedelta(days=1)
    while cand.weekday() >= 5:
        cand += timedelta(days=1)
    return cand


def get_market_state(now: datetime | None = None) -> dict:
    """NSE/BSE session state in IST. Exchange holidays are not modelled."""
    try:
        tz = _ist()
        now = (now or datetime.now(tz)).astimezone(tz)
        weekday = now.weekday() < 5
        t = now.time()
        is_open = weekday and time(9, 15) <= t <= time(15, 30)
        if is_open:
            detail = "Live"
        elif weekday and time(9, 0) <= t < time(9, 15):
            detail = "Pre-open"
        else:
            detail = "Showing last close"
        return {
            "is_open": bool(is_open),
            "label": "MARKET OPEN" if is_open else "MARKET CLOSED",
            "detail": detail,
            "next_open_ist": _next_open(now).isoformat(),
        }
    except Exception:
        return {"is_open": False, "label": "MARKET CLOSED",
                "detail": "Showing last close", "next_open_ist": None}
