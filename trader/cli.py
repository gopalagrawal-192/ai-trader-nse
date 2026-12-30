"""Command-line interface for the Virtual NSE AI Paper-Trading System."""

from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

import config
from trader.journal import compute_performance_metrics, generate_daily_report
from trader.ledger import PaperLedger
from trader.market_data import MarketDataUnavailableError, fetch_live_quote
from trader.quant import scan_universe
from trader.risk import suggest_position_size

app = typer.Typer(
    name="ai-trader",
    help="Auditable ₹20,000 Virtual NSE AI Paper-Trading Engine.",
    add_completion=False,
)
console = Console()


def _get_ledger() -> PaperLedger:
    ledger = PaperLedger(config.DB_PATH)
    if not ledger.is_initialized():
        console.print("[red]Wallet not initialized. Run `run_trader.py init` first.[/red]")
        raise typer.Exit(code=1)
    return ledger


@app.command()
def init(
    capital: float = typer.Option(config.INITIAL_CAPITAL, "--capital", help="Starting virtual capital in INR."),
    reset: bool = typer.Option(False, "--reset", help="Reset database and wipe all prior history."),
) -> None:
    """Initialize (or reset) the virtual trading wallet in SQLite."""
    ledger = PaperLedger(config.DB_PATH)
    res = ledger.init_db(initial_capital=capital, reset=reset)
    console.print(
        f"[green]Initialized virtual wallet:[/green] {res['db_path']} | "
        f"Capital: ₹{res['initial_capital']:,.2f} | Cash: ₹{res['cash']:,.2f}"
    )


@app.command()
def status() -> None:
    """Show live portfolio status, cash, positions, and risk guardrail headroom."""
    ledger = _get_ledger()
    state = ledger.compute_portfolio_state()
    metrics = compute_performance_metrics(ledger)

    summary = Table(title=f"AI Trader Portfolio — {state['trade_date']}", show_header=True)
    summary.add_column("Metric", style="cyan")
    summary.add_column("Value", justify="right")

    summary.add_row("Starting Capital", f"₹{state['initial_capital']:,.2f}")
    summary.add_row("Cash", f"₹{state['cash']:,.2f}")
    summary.add_row("Deployed / Margin", f"₹{state['deployed_value']:,.2f}")
    summary.add_row("Unrealized P&L", f"₹{state['unrealized_pnl']:+,.2f}")
    summary.add_row("Total Equity", f"₹{state['total_equity']:,.2f}")
    summary.add_row("Day P&L", f"₹{state['day_pnl']:+,.2f} ({state['day_pnl_pct']:+.2f}%)")
    summary.add_row(
        "Cumulative P&L",
        f"₹{state['cumulative_pnl']:+,.2f} ({state['cumulative_return_pct']:+.2f}%)",
    )
    summary.add_row("Total Fees Paid", f"₹{state['total_fees_paid']:,.2f}")
    summary.add_row("Open Positions", f"{state['open_positions_count']} / {config.MAX_OPEN_POSITIONS}")
    summary.add_row("Entries Today", f"{state['entries_today']} / {config.MAX_NEW_ENTRIES_PER_DAY}")

    ks_text = (
        f"[red]TRIGGERED[/red] (₹0.00 remaining)"
        if state["kill_switch_triggered"]
        else f"[green]ACTIVE[/green] (₹{state['kill_switch_headroom']:,.2f} remaining)"
    )
    summary.add_row("Kill-Switch", ks_text)
    summary.add_row("Closed Trades", f"{metrics['total_trades']} (Win Rate: {metrics['win_rate_pct']:.1f}%)")
    console.print(summary)

    if state["positions_detail"]:
        ptbl = Table(title="Open Positions", show_header=True)
        for col in ("Symbol", "Product", "Side", "Qty", "Avg Entry", "Mark", "uP&L", "SL", "Target"):
            ptbl.add_column(col)
        for p in state["positions_detail"]:
            ptbl.add_row(
                p["symbol"],
                p["product"],
                p["side"],
                str(p["qty"]),
                f"₹{p['avg_entry_price']:,.2f}",
                f"₹{p['mark_price']:,.2f}",
                f"₹{p['unrealized_pnl']:+,.2f} ({p['unrealized_pct']:+.2f}%)",
                f"₹{p['stop_loss']:,.2f}" if p["stop_loss"] else "—",
                f"₹{p['target_price']:,.2f}" if p["target_price"] else "—",
            )
        console.print(ptbl)


@app.command("set-quote")
def set_quote(
    symbol: str = typer.Argument(..., help="NSE ticker symbol (e.g. RELIANCE.NS)."),
    price: float = typer.Argument(..., help="Latest traded price (INR)."),
    bid: Optional[float] = typer.Option(None, "--bid", help="Best bid price."),
    ask: Optional[float] = typer.Option(None, "--ask", help="Best ask price."),
    prev_close: Optional[float] = typer.Option(None, "--prev-close", help="Previous close price."),
    source: str = typer.Option("manual", "--source", help="Source label (e.g. web_search, yahoo, manual)."),
) -> None:
    """Cache a quote for mark-to-market, stop checks, and execution."""
    ledger = _get_ledger()
    q = ledger.upsert_quote(
        symbol=symbol, price=price, bid=bid, ask=ask, prev_close=prev_close, source=source
    )
    console.print(f"[green]Quote saved:[/green] {q['symbol']} @ ₹{q['price']:,.2f} ({q['source']})")


@app.command("fetch-quote")
def fetch_quote(
    symbol: str = typer.Argument(..., help="NSE ticker symbol (e.g. RELIANCE.NS)."),
) -> None:
    """Fetch live quote from Yahoo Finance and cache it in the ledger."""
    ledger = _get_ledger()
    try:
        q = fetch_live_quote(symbol)
    except MarketDataUnavailableError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        raise typer.Exit(code=1)
    saved = ledger.upsert_quote(**q)
    console.print(
        f"[green]Live quote fetched:[/green] {saved['symbol']} @ ₹{saved['price']:,.2f} "
        f"(prev: ₹{saved['prev_close']:,.2f})"
    )


@app.command()
def size(
    symbol: str = typer.Argument(..., help="NSE ticker symbol."),
    entry: float = typer.Option(..., "--entry", help="Planned entry price."),
    stop: float = typer.Option(..., "--stop", help="Hard stop-loss price."),
    product: str = typer.Option("CNC", "--product", help="CNC (delivery) or MIS (intraday)."),
    side: str = typer.Option("BUY", "--side", help="BUY or SHORT."),
) -> None:
    """Calculate risk-capped position size and round-trip fee impact."""
    ledger = _get_ledger()
    state = ledger.compute_portfolio_state()
    plan = suggest_position_size(
        equity=state["total_equity"],
        available_cash=state["cash"],
        entry_price=entry,
        stop_loss=stop,
        product=product,
        side=side,
    )
    tbl = Table(title=f"Position Size Plan — {symbol.upper()} ({plan['product']} {plan['side']})")
    tbl.add_column("Field", style="cyan")
    tbl.add_column("Value", justify="right")
    tbl.add_row("Recommended Qty", str(plan["recommended_qty"]))
    tbl.add_row("Limiting Factor", plan["limiting_factor"])
    tbl.add_row("Notional Value", f"₹{plan['notional_value']:,.2f}")
    tbl.add_row("Max Loss @ Stop", f"₹{plan['max_loss_rupees']:,.2f} (cap: ₹{plan['max_risk_budget']:,.2f})")
    tbl.add_row("Est. Round-Trip Fees", f"₹{plan['estimated_round_trip_fees']:,.2f}")
    tbl.add_row("Breakeven Move", f"{plan['breakeven_move_pct']:.3f}%")
    tbl.add_row("Min Target (1.5R)", f"₹{plan['min_target_1_5r']:,.2f}")
    tbl.add_row("Suggested Target (2.0R)", f"₹{plan['suggested_target_2r']:,.2f}")
    console.print(tbl)


@app.command()
def scan(
    top: int = typer.Option(5, "--top", help="Number of top candidates to display."),
    symbols: Optional[str] = typer.Option(None, "--symbols", help="Comma-separated ticker override."),
) -> None:
    """Run deterministic quantitative scanner across the NSE universe."""
    sym_list = [s.strip().upper() for s in symbols.split(",") if s.strip()] if symbols else None
    result = scan_universe(symbols=sym_list, top_n=top)

    console.print(
        f"Scanned {result['scanned']} tickers | Succeeded: {result['succeeded']} | Failed: {result['failed']}"
    )
    mr = result["market_regime"]
    if mr.get("nifty"):
        console.print(
            f"Nifty 50: ₹{mr['nifty']['price']:,.2f} ({mr['nifty']['day_change_pct']:+.2f}%)"
        )
    if mr.get("india_vix"):
        console.print(
            f"India VIX: {mr['india_vix']['price']:.2f} ({mr['india_vix']['day_change_pct']:+.2f}%)"
        )

    if not result["top_candidates"]:
        console.print("[yellow]No live setups available (check network access or Yahoo Finance availability).[/yellow]")
        return

    tbl = Table(title=f"Top {len(result['top_candidates'])} Quant Setups")
    for col in ("Symbol", "Close", "Day%", "Regime", "RSI14", "ATR%", "RelVol", "Score", "SL (1.5A)", "TP (3.0A)"):
        tbl.add_column(col)
    for r in result["top_candidates"]:
        tbl.add_row(
            r["symbol"],
            f"₹{r['close']:,.2f}",
            f"{r['day_change_pct']:+.2f}%",
            r["regime"],
            f"{r['rsi14']:.1f}",
            f"{r['atr_pct']:.2f}%",
            f"{r['rel_volume']:.2f}x",
            f"{r['setup_score']:.1f}",
            f"₹{r['suggested_stop']:,.2f}",
            f"₹{r['suggested_target']:,.2f}",
        )
    console.print(tbl)


@app.command()
def trade(
    symbol: str = typer.Option(..., "--symbol", help="NSE ticker symbol."),
    side: str = typer.Option(..., "--side", help="BUY, SELL, SHORT, or COVER."),
    qty: int = typer.Option(..., "--qty", help="Integer share quantity."),
    product: str = typer.Option("CNC", "--product", help="CNC (delivery) or MIS (intraday)."),
    price: Optional[float] = typer.Option(None, "--price", help="Reference price (defaults to cached quote)."),
    stop: Optional[float] = typer.Option(None, "--stop", help="Mandatory stop-loss for new entries."),
    target: Optional[float] = typer.Option(None, "--target", help="Mandatory target price for new entries."),
    thesis: str = typer.Option("", "--thesis", help="Short trade thesis."),
    bull: str = typer.Option("", "--bull", help="Bull case argument."),
    bear: str = typer.Option("", "--bear", help="Bear case argument."),
    task: str = typer.Option("task1", "--task", help="Daily task slot: task1, task2, or task3."),
    exit_reason: str = typer.Option("", "--exit-reason", help="Reason when exiting a position."),
) -> None:
    """Execute a virtual order through the Risk Manager, Slippage, and NSE Fee Engine."""
    ledger = _get_ledger()
    res = ledger.execute_order(
        symbol=symbol,
        side=side,
        qty=qty,
        product=product,
        ref_price=price,
        stop_loss=stop,
        target_price=target,
        thesis=thesis,
        bull_case=bull,
        bear_case=bear,
        task_slot=task,
        exit_reason=exit_reason,
    )
    if res["status"] == "REJECTED":
        console.print(f"[red]ORDER REJECTED (#{res['order_id']}):[/red]")
        for reason in res["reasons"]:
            console.print(f"  - {reason}")
        raise typer.Exit(code=1)

    console.print(
        f"[green]ORDER FILLED (#{res['order_id']}):[/green] "
        f"{res['side']} {res['qty']} {res['symbol']} ({res['product']}) "
        f"@ ₹{res['exec_price']:,.2f} (ref ₹{res['ref_price']:,.2f}, slip ₹{res['slippage_cost']:.2f}) | "
        f"Fees: ₹{res['fees']['total_charges']:.2f} | Cash After: ₹{res['cash_after']:,.2f}"
    )
    if res.get("realized_net_pnl") is not None:
        console.print(f"  Closed Trade #{res['closed_trade_id']} Net P&L: ₹{res['realized_net_pnl']:+,.2f}")


@app.command("update-stop")
def update_stop(
    symbol: str = typer.Option(..., "--symbol", help="NSE ticker symbol."),
    product: str = typer.Option("CNC", "--product", help="CNC or MIS."),
    side: str = typer.Option("LONG", "--side", help="LONG or SHORT."),
    stop: Optional[float] = typer.Option(None, "--stop", help="New stop-loss price."),
    target: Optional[float] = typer.Option(None, "--target", help="New target price."),
) -> None:
    """Update trailing stop-loss or target on an open position."""
    ledger = _get_ledger()
    pos = ledger.update_stop_target(
        symbol=symbol, product=product, side=side, stop_loss=stop, target_price=target
    )
    console.print(
        f"[green]Updated {pos['symbol']} ({pos['product']} {pos['side']}):[/green] "
        f"SL=₹{pos['stop_loss']:,.2f} | Target=₹{pos['target_price']:,.2f}"
    )


@app.command("check-stops")
def check_stops(
    execute: bool = typer.Option(False, "--execute", help="Auto-execute triggered exits."),
    task: str = typer.Option("task2", "--task", help="Task slot label."),
) -> None:
    """Check all open positions against cached quotes for stop-loss / target triggers."""
    ledger = _get_ledger()
    hits = ledger.check_stops_and_targets(auto_execute=execute, task_slot=task)
    if not hits:
        console.print("[green]No stop-loss or target triggers hit.[/green]")
        return
    for h in hits:
        exec_flag = "EXECUTED" if h["executed"] else "FLAGGED"
        console.print(
            f"[yellow]{h['trigger']} [{exec_flag}]:[/yellow] "
            f"{h['symbol']} ({h['product']} {h['position_side']}) LTP=₹{h['ltp']:,.2f} "
            f"SL={h['stop_loss']} TP={h['target_price']}"
        )


@app.command("log-research")
def log_research(
    symbol: str = typer.Option(..., "--symbol", help="NSE ticker symbol."),
    verdict: str = typer.Option(..., "--verdict", help="BUY, SHORT, WATCH, or PASS."),
    confidence: float = typer.Option(0.5, "--confidence", help="Confidence between 0.0 and 1.0."),
    bull: str = typer.Option("", "--bull", help="Bull thesis / catalyst."),
    bear: str = typer.Option("", "--bear", help="Bear thesis / risk."),
    sources: str = typer.Option("", "--sources", help="Cited URLs or filings."),
    task: str = typer.Option("task1", "--task", help="Daily task slot."),
) -> None:
    """Record an auditable Bull vs. Bear research note (including PASS decisions)."""
    ledger = _get_ledger()
    rid = ledger.log_research(
        symbol=symbol,
        verdict=verdict,
        confidence=confidence,
        bull_case=bull,
        bear_case=bear,
        sources=sources,
        task_slot=task,
    )
    console.print(f"[green]Research logged (#{rid}):[/green] {symbol.upper()} -> {verdict.upper()}")


@app.command()
def eod(
    date: Optional[str] = typer.Option(None, "--date", help="Trade date YYYY-MM-DD (defaults to today IST)."),
    nifty: Optional[float] = typer.Option(None, "--nifty", help="Nifty 50 closing level for benchmark alpha."),
    notes: str = typer.Option("", "--notes", help="End-of-day commentary / lessons learned."),
) -> None:
    """Save daily equity snapshot and generate Markdown journal report in reports/."""
    ledger = _get_ledger()
    snap = ledger.record_daily_snapshot(trade_date=date, nifty_price=nifty, notes=notes)
    report_path = generate_daily_report(ledger, trade_date=snap["trade_date"])
    console.print(
        f"[green]EOD Snapshot saved ({snap['trade_date']}):[/green] "
        f"Equity=₹{snap['total_equity']:,.2f} | Day P&L=₹{snap['day_pnl']:+,.2f} | "
        f"Cum={snap['cumulative_return_pct']:+.2f}%"
    )
    console.print(f"[green]Report written:[/green] {report_path}")


@app.command()
def history(
    limit: int = typer.Option(20, "--limit", help="Maximum rows per table."),
) -> None:
    """View recent orders and closed trades."""
    ledger = _get_ledger()
    orders = ledger.get_orders(limit=limit)
    closed = ledger.get_closed_trades(limit=limit)

    otbl = Table(title=f"Recent Orders (last {len(orders)})")
    for col in ("ID", "Date", "Symbol", "Prod", "Side", "Qty", "Fill", "Fees", "Status"):
        otbl.add_column(col)
    for o in orders:
        otbl.add_row(
            str(o["id"]),
            o["trade_date"],
            o["symbol"],
            o["product"],
            o["side"],
            str(o["qty"]),
            f"₹{o['exec_price']:,.2f}",
            f"₹{o['total_fees']:.2f}",
            o["status"],
        )
    console.print(otbl)

    if closed:
        ctbl = Table(title=f"Closed Trades (last {len(closed)})")
        for col in ("ID", "Symbol", "Side", "Qty", "Entry", "Exit", "Fees", "Net P&L", "R-Mult", "Reason"):
            ctbl.add_column(col)
        for t in closed:
            ctbl.add_row(
                str(t["id"]),
                t["symbol"],
                t["side"],
                str(t["qty"]),
                f"₹{t['avg_entry_price']:,.2f}",
                f"₹{t['exit_price']:,.2f}",
                f"₹{t['total_fees']:.2f}",
                f"₹{t['net_pnl']:+,.2f}",
                f"{t['r_multiple']:+.2f}R" if t["r_multiple"] is not None else "—",
                t["exit_reason"],
            )
        console.print(ctbl)
