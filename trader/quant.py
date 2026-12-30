"""Deterministic quantitative pre-filter and technical setup scorer (zero LLM cost)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pandas as pd

import config
from trader.market_data import MarketDataUnavailableError, fetch_yahoo_candles


def _compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(100.0).where(~((avg_gain == 0.0) & (avg_loss == 0.0)), 50.0)


def _compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_close = df["close"].astype(float).shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, min_periods=min(period, len(df)), adjust=False).mean()


def analyze_ohlcv(symbol: str, df: pd.DataFrame) -> dict:
    """Compute technical indicators, regime classification, and setup score for a ticker."""
    if df is None or len(df) < 20:
        raise ValueError(f"Need at least 20 OHLCV bars to analyze {symbol}; got {0 if df is None else len(df)}.")

    work = df.copy().reset_index(drop=True)
    close = work["close"].astype(float)
    vol = work["volume"].astype(float)

    ema20_series = close.ewm(span=20, adjust=False).mean()
    ema50_series = close.ewm(span=50, adjust=False).mean()
    rsi_series = _compute_rsi(close, 14)
    atr_series = _compute_atr(work, 14)

    latest_close = float(close.iloc[-1])
    prev_close = float(close.iloc[-2]) if len(close) >= 2 else latest_close
    ema20 = float(ema20_series.iloc[-1])
    ema50 = float(ema50_series.iloc[-1])
    rsi14 = float(rsi_series.iloc[-1])
    atr14 = float(atr_series.iloc[-1])
    atr_pct = (atr14 / latest_close) * 100.0 if latest_close > 0 else 0.0

    day_change_pct = ((latest_close - prev_close) / prev_close) * 100.0 if prev_close > 0 else 0.0
    ret_5d_pct = (
        ((latest_close - float(close.iloc[-6])) / float(close.iloc[-6])) * 100.0
        if len(close) >= 6
        else 0.0
    )
    ret_20d_pct = (
        ((latest_close - float(close.iloc[-21])) / float(close.iloc[-21])) * 100.0
        if len(close) >= 21
        else ((latest_close - float(close.iloc[0])) / float(close.iloc[0])) * 100.0
    )

    vol_20d_avg = float(vol.tail(20).mean())
    rel_volume = (float(vol.iloc[-1]) / vol_20d_avg) if vol_20d_avg > 0 else 1.0

    high_20d = float(work["high"].astype(float).tail(20).max())
    dist_20d_high_pct = ((latest_close - high_20d) / high_20d) * 100.0 if high_20d > 0 else 0.0

    # Regime classification
    if latest_close > ema20 > ema50:
        regime = "STRONG_UPTREND"
    elif latest_close > ema50 and 40.0 <= rsi14 <= 58.0:
        regime = "PULLBACK_UPTREND"
    elif latest_close < ema20 < ema50:
        regime = "DOWNTREND"
    else:
        regime = "SIDEWAYS"

    # Setup score (0-100) rewarding clean trend, non-exhausted momentum, volume, controlled ATR
    score = 0.0
    # 1. Trend alignment (max 35)
    if regime == "STRONG_UPTREND":
        score += 35.0
    elif regime == "PULLBACK_UPTREND":
        score += 30.0
    elif latest_close > ema50:
        score += 18.0
    elif regime == "SIDEWAYS":
        score += 10.0

    # 2. RSI sweet spot (max 25)
    if 45.0 <= rsi14 <= 65.0:
        score += 25.0
    elif 65.0 < rsi14 <= 72.0:
        score += 15.0
    elif 38.0 <= rsi14 < 45.0:
        score += 14.0
    elif rsi14 > 75.0:
        score += 2.0  # overbought penalty
    else:
        score += 6.0

    # 3. Relative volume expansion (max 20)
    if rel_volume >= 1.5:
        score += 20.0
    elif rel_volume >= 1.2:
        score += 15.0
    elif rel_volume >= 0.9:
        score += 10.0
    else:
        score += 4.0

    # 4. Controlled volatility for ₹20k sizing (max 15)
    if 1.0 <= atr_pct <= 3.5:
        score += 15.0
    elif 3.5 < atr_pct <= 4.5:
        score += 10.0
    elif 0.6 <= atr_pct < 1.0:
        score += 8.0
    else:
        score += 3.0

    # 5. Proximity to 20d high (max 5)
    if -4.0 <= dist_20d_high_pct <= 0.0:
        score += 5.0
    elif -8.0 <= dist_20d_high_pct < -4.0:
        score += 3.0

    setup_score = round(min(100.0, max(0.0, score)), 1)
    suggested_stop = round(max(0.05, latest_close - 1.5 * atr14), 2)
    suggested_target = round(latest_close + 3.0 * atr14, 2)

    return {
        "symbol": symbol.upper().strip(),
        "close": round(latest_close, 2),
        "prev_close": round(prev_close, 2),
        "day_change_pct": round(day_change_pct, 2),
        "ema20": round(ema20, 2),
        "ema50": round(ema50, 2),
        "rsi14": round(rsi14, 1),
        "atr14": round(atr14, 2),
        "atr_pct": round(atr_pct, 2),
        "rel_volume": round(rel_volume, 2),
        "ret_5d_pct": round(ret_5d_pct, 2),
        "ret_20d_pct": round(ret_20d_pct, 2),
        "dist_20d_high_pct": round(dist_20d_high_pct, 2),
        "regime": regime,
        "setup_score": setup_score,
        "suggested_stop": suggested_stop,
        "suggested_target": suggested_target,
    }


def scan_universe(
    symbols: list[str] | None = None,
    fetcher: Callable[[str], pd.DataFrame] = fetch_yahoo_candles,
    top_n: int = 5,
) -> dict:
    """Scan a list of NSE tickers and return ranked top setups plus market regime."""
    universe = symbols or list(config.NSE_UNIVERSE)
    results: list[dict] = []
    errors: list[dict] = []

    for sym in universe:
        try:
            df = fetcher(sym)
            results.append(analyze_ohlcv(sym, df))
        except (MarketDataUnavailableError, ValueError) as exc:
            errors.append({"symbol": sym, "error": str(exc)})
        except Exception as exc:
            errors.append({"symbol": sym, "error": str(exc)})

    results.sort(key=lambda r: (r["setup_score"], r["rel_volume"]), reverse=True)

    market_regime: dict = {}
    for key, bsym in (("nifty", config.BENCHMARK_SYMBOL), ("india_vix", config.VIX_SYMBOL)):
        try:
            bdf = fetcher(bsym)
            meta = bdf.attrs.get("meta", {})
            px = float(meta.get("price", bdf["close"].iloc[-1]))
            prev = float(
                meta.get("prev_close", bdf["close"].iloc[-2] if len(bdf) >= 2 else px)
            )
            chg = ((px - prev) / prev) * 100.0 if prev > 0 else 0.0
            market_regime[key] = {
                "symbol": bsym,
                "price": round(px, 2),
                "day_change_pct": round(chg, 2),
            }
        except Exception:
            market_regime[key] = None

    return {
        "scanned": len(universe),
        "succeeded": len(results),
        "failed": len(errors),
        "market_regime": market_regime,
        "top_candidates": results[:top_n],
        "all_results": results,
        "errors": errors,
    }
