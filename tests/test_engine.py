"""Comprehensive tests for fees, slippage, risk rules, accounting, quant, and reporting."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from trader.fees import apply_slippage, calculate_charges, estimate_round_trip_charges
from trader.journal import compute_performance_metrics, generate_daily_report
from trader.ledger import PaperLedger
from trader.quant import analyze_ohlcv, scan_universe
from trader.risk import suggest_position_size


# ---------- 1. Fees & Slippage ----------

def test_mis_fees_small_and_capped_brokerage():
    # Small turnover (₹20,000): 0.03% = ₹6 < ₹20 cap
    buy_small = calculate_charges("MIS", "BUY", 10, 2000.0)
    assert buy_small.brokerage == pytest.approx(6.0, abs=1e-4)
    assert buy_small.stt == 0.0
    assert buy_small.stamp_duty == pytest.approx(20000.0 * 0.00003, abs=1e-4)
    assert buy_small.exchange_txn == pytest.approx(20000.0 * 0.0000322, abs=1e-4)
    assert buy_small.dp_charge == 0.0
    expected_gst = 0.18 * (
        buy_small.brokerage + buy_small.exchange_txn + buy_small.sebi_fee + buy_small.ipft
    )
    assert buy_small.gst == pytest.approx(expected_gst, abs=1e-3)

    # Large turnover (₹1,00,000): 0.03% = ₹30 -> capped at ₹20
    sell_big = calculate_charges("MIS", "SELL", 100, 1000.0)
    assert sell_big.brokerage == 20.0
    assert sell_big.stt == pytest.approx(100000.0 * 0.00025, abs=1e-4)
    assert sell_big.stamp_duty == 0.0
    assert sell_big.dp_charge == 0.0


def test_cnc_fees_stt_both_sides_and_dp_sell_only():
    buy_cnc = calculate_charges("CNC", "BUY", 10, 1000.0)
    assert buy_cnc.brokerage == 0.0
    assert buy_cnc.stt == pytest.approx(10.0, abs=1e-4)
    assert buy_cnc.stamp_duty == pytest.approx(1.5, abs=1e-4)
    assert buy_cnc.dp_charge == 0.0

    sell_cnc = calculate_charges("CNC", "SELL", 10, 1000.0)
    assert sell_cnc.brokerage == 0.0
    assert sell_cnc.stt == pytest.approx(10.0, abs=1e-4)
    assert sell_cnc.stamp_duty == 0.0
    assert sell_cnc.dp_charge == pytest.approx(15.93, abs=1e-4)

    rt = estimate_round_trip_charges("CNC", 10, 1000.0, 1000.0)
    assert rt == pytest.approx(buy_cnc.total_charges + sell_cnc.total_charges, abs=0.01)


def test_slippage_direction_and_bid_ask_override():
    # Without bid/ask
    px_buy, slip_buy = apply_slippage(1000.0, "BUY", slippage_bps=8.0)
    px_cov, _ = apply_slippage(1000.0, "COVER", slippage_bps=8.0)
    px_sell, slip_sell = apply_slippage(1000.0, "SELL", slippage_bps=8.0)
    px_short, _ = apply_slippage(1000.0, "SHORT", slippage_bps=8.0)

    assert px_buy == 1000.80
    assert px_cov == 1000.80
    assert slip_buy == pytest.approx(0.80, abs=1e-4)
    assert px_sell == 999.20
    assert px_short == 999.20
    assert slip_sell == pytest.approx(0.80, abs=1e-4)

    # With bid/ask
    px_buy_ask, _ = apply_slippage(1000.0, "BUY", slippage_bps=8.0, bid=999.0, ask=1001.0)
    px_sell_bid, _ = apply_slippage(1000.0, "SELL", slippage_bps=8.0, bid=999.0, ask=1001.0)
    assert px_buy_ask == round(1001.0 * 1.0008, 2)
    assert px_sell_bid == round(999.0 * 0.9992, 2)


# ---------- 2. Risk Manager & Position Sizing ----------

def _fresh_ledger(tmp_path: Path) -> PaperLedger:
    ledger = PaperLedger(tmp_path / "test_trader.db")
    ledger.init_db(initial_capital=20000.0, reset=True)
    return ledger


def test_position_sizing_caps():
    plan = suggest_position_size(
        equity=20000.0,
        available_cash=20000.0,
        entry_price=1000.0,
        stop_loss=950.0,
        product="CNC",
    )
    # Max risk = ₹300, risk/share = ₹50 -> 6 shares (notional ₹6,000 <= ₹12,000 cap)
    assert plan["recommended_qty"] == 6
    assert plan["limiting_factor"] == "risk_budget"
    assert plan["max_loss_rupees"] == 300.0
    assert plan["estimated_round_trip_fees"] > 0

    # Tight stop -> single position cap (60% of 20k = 12k) dominates
    tight = suggest_position_size(
        equity=20000.0,
        available_cash=20000.0,
        entry_price=1000.0,
        stop_loss=990.0,
        product="CNC",
    )
    assert tight["recommended_qty"] == 12
    assert tight["limiting_factor"] == "single_position_cap"


def test_risk_rejections_missing_sl_wrong_side_rr_risk_cap_cnc_short(tmp_path: Path):
    ledger = _fresh_ledger(tmp_path)

    # Missing stop-loss
    r1 = ledger.execute_order("TCS.NS", "BUY", 2, product="CNC", ref_price=1000.0, target_price=1100.0, slippage_bps=0)
    assert r1["status"] == "REJECTED"
    assert any("MISSING_STOP_LOSS" in m for m in r1["reasons"])

    # Stop on wrong side (above entry for BUY)
    r2 = ledger.execute_order("TCS.NS", "BUY", 2, product="CNC", ref_price=1000.0, stop_loss=1050.0, target_price=1150.0, slippage_bps=0)
    assert r2["status"] == "REJECTED"
    assert any("INVALID_STOP_LOSS" in m for m in r2["reasons"])

    # R:R < 1.5
    r3 = ledger.execute_order("TCS.NS", "BUY", 2, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1060.0, slippage_bps=0)
    assert r3["status"] == "REJECTED"
    assert any("LOW_REWARD_RISK" in m for m in r3["reasons"])

    # Risk > 1.5% (₹300): 8 shares * ₹50 = ₹400 > ₹300
    r4 = ledger.execute_order("TCS.NS", "BUY", 8, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0)
    assert r4["status"] == "REJECTED"
    assert any("MAX_RISK_EXCEEDED" in m for m in r4["reasons"])

    # Position > 60% (₹12,000): 13 shares * ₹1000 = ₹13,000
    r5 = ledger.execute_order("TCS.NS", "BUY", 13, product="CNC", ref_price=1000.0, stop_loss=990.0, target_price=1030.0, slippage_bps=0)
    assert r5["status"] == "REJECTED"
    assert any("MAX_POSITION_CAP" in m for m in r5["reasons"])

    # SHORT in CNC rejected
    r6 = ledger.execute_order("TCS.NS", "SHORT", 2, product="CNC", ref_price=1000.0, stop_loss=1050.0, target_price=900.0, slippage_bps=0)
    assert r6["status"] == "REJECTED"
    assert any("SHORT_CNC_FORBIDDEN" in m for m in r6["reasons"])


def test_max_open_positions_and_max_entries_per_day(tmp_path: Path):
    ledger = _fresh_ledger(tmp_path)
    tdate = "2026-12-30"

    # Entry 1 (open)
    e1 = ledger.execute_order("INFY.NS", "BUY", 4, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0, trade_date=tdate)
    assert e1["status"] == "FILLED"

    # Entry 2 (open)
    e2 = ledger.execute_order("TCS.NS", "BUY", 4, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0, trade_date=tdate)
    assert e2["status"] == "FILLED"

    # 3rd simultaneous open position rejected
    e3_blocked = ledger.execute_order("SBIN.NS", "BUY", 2, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0, trade_date=tdate)
    assert e3_blocked["status"] == "REJECTED"
    assert any("MAX_OPEN_POSITIONS" in m for m in e3_blocked["reasons"])

    # Close Entry 2 to free a position slot, then open Entry 3 (allowed: 3rd entry today)
    close2 = ledger.execute_order("TCS.NS", "SELL", 4, product="CNC", ref_price=1010.0, slippage_bps=0, trade_date=tdate)
    assert close2["status"] == "FILLED"

    e3 = ledger.execute_order("SBIN.NS", "BUY", 2, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0, trade_date=tdate)
    assert e3["status"] == "FILLED"

    # Close Entry 3, then attempt 4th entry today -> rejected by MAX_ENTRIES_EXCEEDED
    close3 = ledger.execute_order("SBIN.NS", "SELL", 2, product="CNC", ref_price=1010.0, slippage_bps=0, trade_date=tdate)
    assert close3["status"] == "FILLED"

    e4 = ledger.execute_order("LT.NS", "BUY", 2, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0, trade_date=tdate)
    assert e4["status"] == "REJECTED"
    assert any("MAX_ENTRIES_EXCEEDED" in m for m in e4["reasons"])


def test_kill_switch_blocks_entries_but_allows_exits(tmp_path: Path):
    ledger = _fresh_ledger(tmp_path)
    tdate = "2026-12-30"

    # Open 6 shares at ₹1,000 (stop ₹950 -> ₹300 risk at SL)
    e1 = ledger.execute_order("RELIANCE.NS", "BUY", 6, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0, trade_date=tdate)
    assert e1["status"] == "FILLED"

    # Market drops sharply: unrealized loss = -6 * 90 = -₹540 (> 2.5% = ₹500 kill-switch)
    ledger.upsert_quote("RELIANCE.NS", price=910.0, source="test")
    state = ledger.compute_portfolio_state(trade_date=tdate)
    assert state["kill_switch_triggered"] is True

    # New entry must be blocked
    blocked = ledger.execute_order("INFY.NS", "BUY", 2, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0, trade_date=tdate)
    assert blocked["status"] == "REJECTED"
    assert any("KILL_SWITCH_TRIGGERED" in m for m in blocked["reasons"])

    # Protective exit SELL must still be ALLOWED
    exit_res = ledger.execute_order("RELIANCE.NS", "SELL", 6, product="CNC", ref_price=910.0, slippage_bps=0, trade_date=tdate, exit_reason="STOP_LOSS_HIT")
    assert exit_res["status"] == "FILLED"
    assert ledger.get_positions() == []


# ---------- 3. Accounting Conservation ----------

def test_cnc_long_partial_and_full_accounting_conservation(tmp_path: Path):
    ledger = _fresh_ledger(tmp_path)
    tdate = "2026-12-30"

    buy = ledger.execute_order("ITC.NS", "BUY", 10, product="CNC", ref_price=500.0, stop_loss=475.0, target_price=560.0, slippage_bps=8.0, trade_date=tdate)
    assert buy["status"] == "FILLED"

    # Partial sell (4 shares)
    s1 = ledger.execute_order("ITC.NS", "SELL", 4, product="CNC", ref_price=530.0, slippage_bps=8.0, trade_date=tdate, exit_reason="PARTIAL_TP")
    assert s1["status"] == "FILLED"
    pos_mid = ledger.get_position("ITC.NS", "CNC", "LONG")
    assert pos_mid is not None and pos_mid["qty"] == 6

    # Final sell (6 shares)
    s2 = ledger.execute_order("ITC.NS", "SELL", 6, product="CNC", ref_price=545.0, slippage_bps=8.0, trade_date=tdate, exit_reason="TARGET_HIT")
    assert s2["status"] == "FILLED"
    assert ledger.get_positions() == []

    closed = ledger.get_closed_trades()
    assert len(closed) == 2
    sum_net_pnl = sum(float(t["net_pnl"]) for t in closed)
    final_cash = ledger.get_cash()
    assert final_cash == pytest.approx(20000.0 + sum_net_pnl, abs=0.02)


def test_mis_short_and_cover_accounting_conservation(tmp_path: Path):
    ledger = _fresh_ledger(tmp_path)
    tdate = "2026-12-30"

    sh = ledger.execute_order("SBIN.NS", "SHORT", 10, product="MIS", ref_price=800.0, stop_loss=825.0, target_price=740.0, slippage_bps=8.0, trade_date=tdate)
    assert sh["status"] == "FILLED"
    assert len(ledger.get_positions()) == 1

    # Check MTM when price drops in favor of short
    ledger.upsert_quote("SBIN.NS", price=770.0, source="test")
    mid_state = ledger.compute_portfolio_state(trade_date=tdate)
    assert mid_state["unrealized_pnl"] > 0

    cov = ledger.execute_order("SBIN.NS", "COVER", 10, product="MIS", ref_price=765.0, slippage_bps=8.0, trade_date=tdate, exit_reason="TARGET_HIT")
    assert cov["status"] == "FILLED"
    assert ledger.get_positions() == []

    closed = ledger.get_closed_trades()
    assert len(closed) == 1
    assert closed[0]["side"] == "SHORT"
    assert closed[0]["net_pnl"] > 0
    assert ledger.get_cash() == pytest.approx(20000.0 + closed[0]["net_pnl"], abs=0.02)


# ---------- 4. Stops & Targets ----------

def test_check_stops_and_targets(tmp_path: Path):
    ledger = _fresh_ledger(tmp_path)
    ledger.execute_order("HDFCBANK.NS", "BUY", 4, product="CNC", ref_price=1500.0, stop_loss=1450.0, target_price=1600.0, slippage_bps=0)
    ledger.execute_order("ICICIBANK.NS", "BUY", 4, product="CNC", ref_price=1000.0, stop_loss=950.0, target_price=1100.0, slippage_bps=0)

    ledger.upsert_quote("HDFCBANK.NS", price=1445.0, source="test")  # SL hit
    ledger.upsert_quote("ICICIBANK.NS", price=1105.0, source="test")  # TP hit

    flagged = ledger.check_stops_and_targets(auto_execute=False)
    assert len(flagged) == 2
    triggers = {h["symbol"]: h["trigger"] for h in flagged}
    assert triggers["HDFCBANK.NS"] == "STOP_LOSS_HIT"
    assert triggers["ICICIBANK.NS"] == "TARGET_HIT"
    assert len(ledger.get_positions()) == 2  # not executed yet

    executed = ledger.check_stops_and_targets(auto_execute=True)
    assert all(h["executed"] for h in executed)
    assert ledger.get_positions() == []


# ---------- 5. Quant Scanner ----------

def _make_synthetic_ohlcv(start_price: float = 1000.0, drift: float = 3.0, n: int = 60) -> pd.DataFrame:
    rng = np.random.default_rng(42)
    closes = [start_price]
    for i in range(1, n):
        noise = rng.normal(0, 4.0)
        closes.append(max(50.0, closes[-1] + drift + noise))
    closes_arr = np.array(closes)
    opens = closes_arr - rng.uniform(-3.0, 3.0, size=n)
    highs = np.maximum(opens, closes_arr) + rng.uniform(4.0, 12.0, size=n)
    lows = np.minimum(opens, closes_arr) - rng.uniform(4.0, 12.0, size=n)
    vols = rng.integers(500000, 1200000, size=n)
    vols[-1] = 2000000  # volume expansion on latest bar
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-10-01", periods=n, freq="B").strftime("%Y-%m-%d"),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes_arr,
            "volume": vols,
        }
    )


def test_quant_analyze_and_scan_universe():
    up_df = _make_synthetic_ohlcv(1000.0, drift=4.0, n=60)
    down_df = _make_synthetic_ohlcv(1000.0, drift=-4.0, n=60)

    up_res = analyze_ohlcv("TRENT.NS", up_df)
    assert up_res["ema20"] > up_res["ema50"]
    assert 0.0 <= up_res["rsi14"] <= 100.0
    assert up_res["atr14"] > 0
    assert up_res["suggested_stop"] < up_res["close"] < up_res["suggested_target"]
    assert 0.0 <= up_res["setup_score"] <= 100.0

    down_res = analyze_ohlcv("BEAR.NS", down_df)
    assert up_res["setup_score"] > down_res["setup_score"]

    data_map = {"TRENT.NS": up_df, "BEAR.NS": down_df, "^NSEI": up_df}
    scan = scan_universe(symbols=["BEAR.NS", "TRENT.NS"], fetcher=lambda s: data_map[s], top_n=2)
    assert scan["succeeded"] == 2
    assert scan["top_candidates"][0]["symbol"] == "TRENT.NS"


# ---------- 6. Daily Snapshot, Alpha & Report Generation ----------

def test_daily_snapshot_alpha_and_markdown_report(tmp_path: Path):
    ledger = _fresh_ledger(tmp_path)
    report_dir = tmp_path / "reports"

    # Day 1: flat with Nifty = 24000
    ledger.log_research(
        symbol="RELIANCE.NS",
        verdict="PASS",
        confidence=0.45,
        bull_case="Refining margin uptick",
        bear_case="Low relative volume",
        sources="https://example.com/filing",
        task_slot="task1",
        trade_date="2026-12-29",
    )
    s1 = ledger.record_daily_snapshot(trade_date="2026-12-29", nifty_price=24000.0, notes="Flat day")
    assert s1["nifty_return_pct"] == 0.0
    assert s1["alpha_vs_nifty_pct"] == 0.0

    # Day 2: profitable trade + Nifty up 1% (24240)
    ledger.execute_order("LT.NS", "BUY", 5, product="CNC", ref_price=2000.0, stop_loss=1950.0, target_price=2150.0, slippage_bps=0, trade_date="2026-12-30", thesis="Order win breakout")
    ledger.execute_order("LT.NS", "SELL", 5, product="CNC", ref_price=2100.0, slippage_bps=0, trade_date="2026-12-30", exit_reason="BOOKED")
    s2 = ledger.record_daily_snapshot(trade_date="2026-12-30", nifty_price=24240.0, notes="Good execution")

    assert s2["nifty_return_pct"] == pytest.approx(1.0, abs=0.01)
    assert s2["cumulative_return_pct"] > 1.0
    assert s2["alpha_vs_nifty_pct"] == pytest.approx(s2["cumulative_return_pct"] - 1.0, abs=0.02)

    metrics = compute_performance_metrics(ledger)
    assert metrics["total_trades"] == 1
    assert metrics["wins"] == 1
    assert metrics["win_rate_pct"] == 100.0

    report_path = generate_daily_report(ledger, trade_date="2026-12-30", output_dir=report_dir)
    assert report_path.exists()
    content = report_path.read_text(encoding="utf-8")
    assert "# AI Trader Daily Report — 2026-12-30" in content
    assert "Alpha vs. Nifty 50" in content
    assert "Promotion Gate" in content
    assert "LT.NS" in content
