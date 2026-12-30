"""Market data adapters for live NSE quotes and historical OHLCV candles."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests

import config

IST = ZoneInfo(config.TIMEZONE)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


class MarketDataUnavailableError(RuntimeError):
    """Raised when live market data cannot be fetched (offline, rate-limit, or bad symbol)."""


class BrokerFeedAdapter(ABC):
    """Abstract adapter interface for plugging in free Indian broker APIs later.

    Implementations (Angel One SmartAPI, Fyers API v3, Upstox API, DhanHQ) can replace
    Yahoo Finance polling without changing the ledger, risk manager, or quant scanner.
    Note: Per SEBI's April 2026 retail algo framework, live broker order APIs require
    daily OAuth/TOTP auth and a whitelisted Static IP.
    """

    @abstractmethod
    def get_quote(self, symbol: str) -> dict:
        """Return {'symbol', 'price', 'bid', 'ask', 'prev_close', 'volume', 'source'}."""

    @abstractmethod
    def get_candles(self, symbol: str, range_str: str = "3mo", interval: str = "1d") -> pd.DataFrame:
        """Return OHLCV DataFrame indexed by date with columns open, high, low, close, volume."""


def fetch_yahoo_candles(
    symbol: str,
    range_str: str = "3mo",
    interval: str = "1d",
    timeout: int = 10,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Fetch OHLCV candles from Yahoo Finance chart API for an NSE ticker (e.g. RELIANCE.NS)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    params = {"range": range_str, "interval": interval, "includePrePost": "false"}
    sess = session or requests.Session()

    try:
        resp = sess.get(url, params=params, headers=DEFAULT_HEADERS, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        raise MarketDataUnavailableError(
            f"Unable to fetch live market data for {symbol} ({exc}). "
            "Check network access or record prices manually with `set-quote`."
        ) from exc

    chart = payload.get("chart", {})
    err = chart.get("error")
    if err:
        raise MarketDataUnavailableError(f"Yahoo Finance error for {symbol}: {err}")

    results = chart.get("result") or []
    if not results:
        raise MarketDataUnavailableError(f"No chart data returned for {symbol}.")

    res = results[0]
    meta = res.get("meta") or {}
    timestamps = res.get("timestamp") or []
    quote_block = ((res.get("indicators") or {}).get("quote") or [{}])[0]

    if not timestamps:
        raise MarketDataUnavailableError(f"Empty timestamp series for {symbol}.")

    dates = [datetime.fromtimestamp(ts, tz=IST).date().isoformat() for ts in timestamps]
    df = pd.DataFrame(
        {
            "date": dates,
            "open": quote_block.get("open"),
            "high": quote_block.get("high"),
            "low": quote_block.get("low"),
            "close": quote_block.get("close"),
            "volume": quote_block.get("volume"),
        }
    )
    df = df.dropna(subset=["open", "high", "low", "close"]).copy()
    df["volume"] = df["volume"].fillna(0).astype(int)
    df = df.drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)

    if df.empty:
        raise MarketDataUnavailableError(f"All OHLCV rows were empty/NaN for {symbol}.")

    df.attrs["meta"] = {
        "symbol": symbol.upper(),
        "price": meta.get("regularMarketPrice", float(df["close"].iloc[-1])),
        "prev_close": meta.get(
            "chartPreviousClose",
            float(df["close"].iloc[-2]) if len(df) >= 2 else float(df["close"].iloc[-1]),
        ),
        "volume": int(meta.get("regularMarketVolume", df["volume"].iloc[-1])),
        "currency": meta.get("currency", "INR"),
    }
    return df


def fetch_live_quote(symbol: str, timeout: int = 10) -> dict:
    """Fetch latest quote snapshot for an NSE ticker via Yahoo Finance."""
    df = fetch_yahoo_candles(symbol, range_str="5d", interval="1d", timeout=timeout)
    meta = df.attrs.get("meta", {})
    price = float(meta.get("price", df["close"].iloc[-1]))
    prev_close = float(meta.get("prev_close", df["close"].iloc[-1]))
    volume = int(meta.get("volume", df["volume"].iloc[-1]))
    return {
        "symbol": symbol.upper(),
        "price": round(price, 2),
        "bid": None,
        "ask": None,
        "prev_close": round(prev_close, 2),
        "volume": volume,
        "source": "yahoo_finance",
    }
