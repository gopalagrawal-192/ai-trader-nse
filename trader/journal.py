"""Performance analytics and daily Markdown trading journal generator."""

from __future__ import annotations

import math
from pathlib import Path

import config
from trader.ledger import PaperLedger, today_ist_str


def compute_performance_metrics(ledger: PaperLedger) -> dict:
    """Compute institutional-style risk & performance statistics from ledger history."""
    state = ledger.compute_portfolio_state()
    closed = ledger.get_closed_trades(limit=10000)
    snapshots = ledger.get_snapshots()

    total_trades = len(closed)
    wins = [t for t in closed if float(t["net_pnl"]) > 0]
    losses = [t for t in closed if float(t["net_pnl"]) < 0]

    gross_profit = sum(float(t["net_pnl"]) for t in wins)
    gross_loss_abs = abs(sum(float(t["net_pnl"]) for t in losses))
    net_realized_pnl = sum(float(t["net_pnl"]) for t in closed)

    win_rate_pct = (len(wins) / total_trades) * 100.0 if total_trades > 0 else 0.0
    if gross_loss_abs > 0:
        profit_factor = round(gross_profit / gross_loss_abs, 2)
    elif gross_profit > 0:
        profit_factor = float("inf")
    else:
        profit_factor = 0.0

    avg_win = (gross_profit / len(wins)) if wins else 0.0
    avg_loss = (-gross_loss_abs / len(losses)) if losses else 0.0
    expectancy = (net_realized_pnl / total_trades) if total_trades > 0 else 0.0

    r_vals = [float(t["r_multiple"]) for t in closed if t["r_multiple"] is not None]
    avg_r = (sum(r_vals) / len(r_vals)) if r_vals else None

    # Max drawdown from equity curve (prepend initial capital)
    equity_curve = [state["initial_capital"]] + [float(s["total_equity"]) for s in snapshots]
    if not snapshots or abs(equity_curve[-1] - state["total_equity"]) > 0.01:
        equity_curve.append(state["total_equity"])

    peak = equity_curve[0]
    max_dd_pct = 0.0
    for eq in equity_curve:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = ((peak - eq) / peak) * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd

    # Annualized Sharpe when >= 5 daily snapshots exist
    annualized_sharpe: float | None = None
    if len(snapshots) >= 5:
        eq_series = [state["initial_capital"]] + [float(s["total_equity"]) for s in snapshots]
        daily_rets = [
            (eq_series[i] - eq_series[i - 1]) / eq_series[i - 1]
            for i in range(1, len(eq_series))
            if eq_series[i - 1] > 0
        ]
        if len(daily_rets) >= 5:
            mean_ret = sum(daily_rets) / len(daily_rets)
            rf_daily = config.RISK_FREE_ANNUAL_RATE / 252.0
            excess = [r - rf_daily for r in daily_rets]
            mean_ex = sum(excess) / len(excess)
            var_ex = sum((x - mean_ex) ** 2 for x in excess) / (len(excess) - 1)
            std_ex = math.sqrt(var_ex)
            if std_ex > 1e-12:
                annualized_sharpe = round((mean_ex / std_ex) * math.sqrt(252.0), 2)
            elif mean_ret > rf_daily:
                annualized_sharpe = float("inf")
            else:
                annualized_sharpe = 0.0

    # Benchmark alpha from latest snapshot with Nifty data
    nifty_return_pct = None
    alpha_vs_nifty_pct = None
    for s in reversed(snapshots):
        if s.get("nifty_return_pct") is not None:
            nifty_return_pct = float(s["nifty_return_pct"])
            alpha_vs_nifty_pct = float(s["alpha_vs_nifty_pct"])
            break

    return {
        "trading_days": len(snapshots),
        "total_trades": total_trades,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(win_rate_pct, 1),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(-gross_loss_abs, 2),
        "profit_factor": profit_factor,
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "expectancy_rupees": round(expectancy, 2),
        "avg_r_multiple": round(avg_r, 2) if avg_r is not None else None,
        "total_fees_paid": state["total_fees_paid"],
        "net_realized_pnl": round(net_realized_pnl, 2),
        "cumulative_return_pct": state["cumulative_return_pct"],
        "max_drawdown_pct": round(max_dd_pct, 2),
        "annualized_sharpe": annualized_sharpe,
        "nifty_return_pct": nifty_return_pct,
        "alpha_vs_nifty_pct": alpha_vs_nifty_pct,
    }


def _fmt_pf(val: float) -> str:
    return "∞" if math.isinf(val) else f"{val:.2f}"


def _fmt_sharpe(val: float | None) -> str:
    if val is None:
        return "N/A (<5 days)"
    return "∞" if math.isinf(val) else f"{val:.2f}"


def generate_daily_report(
    ledger: PaperLedger,
    trade_date: str | None = None,
    output_dir: Path | str = config.REPORTS_DIR,
) -> Path:
    """Generate a structured Markdown EOD journal report in reports/YYYY-MM-DD.md."""
    tdate = trade_date or today_ist_str()
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / f"{tdate}.md"

    state = ledger.compute_portfolio_state(trade_date=tdate)
    metrics = compute_performance_metrics(ledger)
    orders = ledger.get_orders(trade_date=tdate, limit=200)
    research = ledger.get_research_logs(trade_date=tdate, limit=200)

    nifty_str = (
        f"{metrics['nifty_return_pct']:+.2f}%"
        if metrics["nifty_return_pct"] is not None
        else "N/A"
    )
    alpha_str = (
        f"{metrics['alpha_vs_nifty_pct']:+.2f}%"
        if metrics["alpha_vs_nifty_pct"] is not None
        else "N/A"
    )
    kill_status = (
        "TRIGGERED (Trading Locked)"
        if state["kill_switch_triggered"]
        else f"ACTIVE (₹{state['kill_switch_headroom']:,.2f} headroom)"
    )

    lines: list[str] = [
        f"# AI Trader Daily Report — {tdate}",
        "",
        "## 1. Portfolio Summary",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
        f"| Starting Capital | ₹{state['initial_capital']:,.2f} |",
        f"| Cash Available | ₹{state['cash']:,.2f} |",
        f"| Deployed Capital / Margin | ₹{state['deployed_value']:,.2f} |",
        f"| Unrealized P&L | ₹{state['unrealized_pnl']:+,.2f} |",
        f"| **Total Equity** | **₹{state['total_equity']:,.2f}** |",
        f"| Day P&L | ₹{state['day_pnl']:+,.2f} ({state['day_pnl_pct']:+.2f}%) |",
        f"| Cumulative P&L | ₹{state['cumulative_pnl']:+,.2f} ({state['cumulative_return_pct']:+.2f}%) |",
        f"| Total Fees Paid (All-Time) | ₹{state['total_fees_paid']:,.2f} |",
        f"| Nifty 50 Return (Since Start) | {nifty_str} |",
        f"| Alpha vs. Nifty 50 | {alpha_str} |",
        "",
        "## 2. Risk Guardrail Status",
        "",
        "| Guardrail | Status |",
        "| :--- | :--- |",
        f"| Daily Loss Kill-Switch (-{config.MAX_DAILY_LOSS_PCT * 100:.1f}%) | {kill_status} |",
        f"| Open Positions | {state['open_positions_count']} / {config.MAX_OPEN_POSITIONS} |",
        f"| New Entries Today | {state['entries_today']} / {config.MAX_NEW_ENTRIES_PER_DAY} |",
        f"| Max Risk Per Trade | {config.MAX_RISK_PER_TRADE_PCT * 100:.1f}% (₹{state['total_equity'] * config.MAX_RISK_PER_TRADE_PCT:,.2f}) |",
        f"| Max Single Position | {config.MAX_SINGLE_POSITION_PCT * 100:.0f}% (₹{state['total_equity'] * config.MAX_SINGLE_POSITION_PCT:,.2f}) |",
        "",
        "## 3. Open Positions",
        "",
    ]

    if state["positions_detail"]:
        lines.extend(
            [
                "| Symbol | Product | Side | Qty | Avg Entry | Mark | Unrealized P&L | SL | Target |",
                "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for p in state["positions_detail"]:
            sl = f"₹{p['stop_loss']:,.2f}" if p["stop_loss"] else "—"
            tp = f"₹{p['target_price']:,.2f}" if p["target_price"] else "—"
            lines.append(
                f"| {p['symbol']} | {p['product']} | {p['side']} | {p['qty']} | "
                f"₹{p['avg_entry_price']:,.2f} | ₹{p['mark_price']:,.2f} | "
                f"₹{p['unrealized_pnl']:+,.2f} ({p['unrealized_pct']:+.2f}%) | {sl} | {tp} |"
            )
    else:
        lines.append("_No open positions at EOD._")

    lines.extend(["", "## 4. Today's Orders (Executed & Rejected)", ""])
    if orders:
        lines.extend(
            [
                "| ID | Task | Symbol | Product | Side | Qty | Ref | Fill | Fees | Status | Notes / Rejection |",
                "| ---: | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- |",
            ]
        )
        for o in orders:
            note = o["rejection_reason"] if o["status"] == "REJECTED" else (o["thesis"] or "—")
            note = note.replace("|", "/").replace("\n", " ")
            lines.append(
                f"| {o['id']} | {o['task_slot']} | {o['symbol']} | {o['product']} | {o['side']} | "
                f"{o['qty']} | ₹{o['ref_price']:,.2f} | ₹{o['exec_price']:,.2f} | "
                f"₹{o['total_fees']:,.2f} | {o['status']} | {note} |"
            )
    else:
        lines.append("_No orders placed today._")

    lines.extend(["", "## 5. Today's AI Research Log", ""])
    if research:
        for r in research:
            lines.append(
                f"- **{r['symbol']}** (`{r['task_slot']}`, verdict: `{r['verdict']}`, confidence: `{r['confidence']:.0%}`)"
            )
            if r["bull_case"]:
                lines.append(f"  - Bull: {r['bull_case']}")
            if r["bear_case"]:
                lines.append(f"  - Bear: {r['bear_case']}")
            if r["sources"]:
                lines.append(f"  - Sources: {r['sources']}")
    else:
        lines.append("_No research logs recorded today._")

    # Promotion gate checklist
    gate_days = metrics["trading_days"] >= config.PROMOTION_MIN_DAYS
    gate_trades = metrics["total_trades"] >= config.PROMOTION_MIN_TRADES
    gate_net_pos = state["cumulative_pnl"] > 0
    gate_sharpe = (
        metrics["annualized_sharpe"] is not None
        and metrics["annualized_sharpe"] > config.PROMOTION_MIN_SHARPE
    )
    gate_pf = metrics["profit_factor"] > config.PROMOTION_MIN_PROFIT_FACTOR
    gate_mdd = metrics["max_drawdown_pct"] < config.PROMOTION_MAX_DRAWDOWN_PCT

    lines.extend(
        [
            "",
            "## 6. Cumulative Performance & Promotion Gate (Paper → Real Capital)",
            "",
            f"- Closed Trades: **{metrics['total_trades']}** (Win Rate: {metrics['win_rate_pct']:.1f}%, "
            f"Expectancy: ₹{metrics['expectancy_rupees']:+,.2f}/trade)",
            f"- Profit Factor: **{_fmt_pf(metrics['profit_factor'])}** | "
            f"Annualized Sharpe: **{_fmt_sharpe(metrics['annualized_sharpe'])}** | "
            f"Max Drawdown: **{metrics['max_drawdown_pct']:.2f}%**",
            "",
            "| Gate | Criterion | Current | Status |",
            "| :--- | :--- | :--- | :--- |",
            f"| Track Record Days | ≥ {config.PROMOTION_MIN_DAYS} days | {metrics['trading_days']} | {'PASS' if gate_days else 'PENDING'} |",
            f"| Closed Trades | ≥ {config.PROMOTION_MIN_TRADES} trades | {metrics['total_trades']} | {'PASS' if gate_trades else 'PENDING'} |",
            f"| Net Profitable | > ₹0.00 after fees | ₹{state['cumulative_pnl']:+,.2f} | {'PASS' if gate_net_pos else 'PENDING'} |",
            f"| Sharpe Ratio | > {config.PROMOTION_MIN_SHARPE:.1f} | {_fmt_sharpe(metrics['annualized_sharpe'])} | {'PASS' if gate_sharpe else 'PENDING'} |",
            f"| Profit Factor | > {config.PROMOTION_MIN_PROFIT_FACTOR:.1f} | {_fmt_pf(metrics['profit_factor'])} | {'PASS' if gate_pf else 'PENDING'} |",
            f"| Max Drawdown | < {config.PROMOTION_MAX_DRAWDOWN_PCT:.1f}% | {metrics['max_drawdown_pct']:.2f}% | {'PASS' if gate_mdd else 'PENDING'} |",
            "",
        ]
    )

    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path
