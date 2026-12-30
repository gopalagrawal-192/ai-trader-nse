"""Append-only auditable SQLite paper-broker ledger for virtual NSE trading."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config
from trader.fees import apply_slippage, calculate_charges
from trader.risk import RiskDecision, validate_order

IST = ZoneInfo(config.TIMEZONE)


def now_ist_iso() -> str:
    return datetime.now(IST).replace(microsecond=0).isoformat()


def today_ist_str() -> str:
    return datetime.now(IST).date().isoformat()


def normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quotes (
    symbol TEXT PRIMARY KEY,
    price REAL NOT NULL,
    bid REAL,
    ask REAL,
    prev_close REAL,
    volume INTEGER DEFAULT 0,
    source TEXT DEFAULT 'manual',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    symbol TEXT NOT NULL,
    product TEXT NOT NULL,
    side TEXT NOT NULL,
    qty INTEGER NOT NULL,
    avg_entry_price REAL NOT NULL,
    entry_fees REAL NOT NULL,
    margin_reserved REAL NOT NULL DEFAULT 0.0,
    stop_loss REAL,
    target_price REAL,
    opened_at TEXT NOT NULL,
    thesis TEXT DEFAULT '',
    PRIMARY KEY (symbol, product, side)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    task_slot TEXT NOT NULL,
    symbol TEXT NOT NULL,
    product TEXT NOT NULL,
    side TEXT NOT NULL,
    qty INTEGER NOT NULL,
    ref_price REAL NOT NULL,
    exec_price REAL NOT NULL,
    slippage_cost REAL NOT NULL DEFAULT 0.0,
    stop_loss REAL,
    target_price REAL,
    total_fees REAL NOT NULL DEFAULT 0.0,
    fee_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    rejection_reason TEXT DEFAULT '',
    thesis TEXT DEFAULT '',
    bull_case TEXT DEFAULT '',
    bear_case TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS closed_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    product TEXT NOT NULL,
    side TEXT NOT NULL,
    qty INTEGER NOT NULL,
    avg_entry_price REAL NOT NULL,
    exit_price REAL NOT NULL,
    gross_pnl REAL NOT NULL,
    total_fees REAL NOT NULL,
    net_pnl REAL NOT NULL,
    return_pct REAL NOT NULL,
    r_multiple REAL,
    opened_at TEXT NOT NULL,
    closed_at TEXT NOT NULL,
    exit_reason TEXT DEFAULT '',
    thesis TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    trade_date TEXT PRIMARY KEY,
    cash REAL NOT NULL,
    deployed_value REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    total_equity REAL NOT NULL,
    day_pnl REAL NOT NULL,
    cumulative_pnl REAL NOT NULL,
    cumulative_return_pct REAL NOT NULL,
    total_fees_paid REAL NOT NULL,
    open_positions INTEGER NOT NULL,
    trades_today INTEGER NOT NULL,
    nifty_price REAL,
    nifty_return_pct REAL,
    alpha_vs_nifty_pct REAL,
    notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS research_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    task_slot TEXT NOT NULL,
    symbol TEXT NOT NULL,
    verdict TEXT NOT NULL,
    confidence REAL NOT NULL,
    bull_case TEXT DEFAULT '',
    bear_case TEXT DEFAULT '',
    sources TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
"""


class PaperLedger:
    """SQLite-backed paper broker with realistic fills, fees, and risk checks."""

    def __init__(self, db_path: Path | str = config.DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def is_initialized(self) -> bool:
        if not self.db_path.exists():
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
            ).fetchone()
            if not row:
                return False
            cap = conn.execute("SELECT value FROM meta WHERE key='initial_capital'").fetchone()
            return cap is not None

    def init_db(self, initial_capital: float = config.INITIAL_CAPITAL, reset: bool = False) -> dict:
        if initial_capital <= 0:
            raise ValueError("initial_capital must be positive.")

        with self._connect() as conn:
            if reset:
                for tbl in (
                    "research_logs",
                    "daily_snapshots",
                    "closed_trades",
                    "orders",
                    "positions",
                    "quotes",
                    "meta",
                ):
                    conn.execute(f"DROP TABLE IF EXISTS {tbl}")

            conn.executescript(SCHEMA_SQL)

            existing = conn.execute("SELECT value FROM meta WHERE key='initial_capital'").fetchone()
            if existing is None:
                ts = now_ist_iso()
                defaults = {
                    "initial_capital": f"{initial_capital:.2f}",
                    "cash": f"{initial_capital:.2f}",
                    "created_at": ts,
                    "benchmark_symbol": config.BENCHMARK_SYMBOL,
                }
                conn.executemany(
                    "INSERT INTO meta (key, value) VALUES (?, ?)",
                    list(defaults.items()),
                )

            conn.commit()
        return {
            "db_path": str(self.db_path),
            "initial_capital": self.get_initial_capital(),
            "cash": self.get_cash(),
            "reset": reset,
        }

    # ---------- Metadata helpers ----------

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            conn.commit()

    def get_initial_capital(self) -> float:
        val = self.get_meta("initial_capital")
        if val is None:
            raise RuntimeError("Ledger not initialized. Run `init` first.")
        return float(val)

    def get_cash(self) -> float:
        val = self.get_meta("cash")
        if val is None:
            raise RuntimeError("Ledger not initialized. Run `init` first.")
        return float(val)

    # ---------- Quotes ----------

    def upsert_quote(
        self,
        symbol: str,
        price: float,
        bid: float | None = None,
        ask: float | None = None,
        prev_close: float | None = None,
        volume: int = 0,
        source: str = "manual",
    ) -> dict:
        if price <= 0:
            raise ValueError("Quote price must be positive.")
        sym = normalize_symbol(symbol)
        ts = now_ist_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO quotes (symbol, price, bid, ask, prev_close, volume, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    price=excluded.price,
                    bid=excluded.bid,
                    ask=excluded.ask,
                    prev_close=COALESCE(excluded.prev_close, quotes.prev_close),
                    volume=excluded.volume,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (sym, float(price), bid, ask, prev_close, int(volume), source, ts),
            )
            conn.commit()
        return self.get_quote(sym) or {}

    def get_quote(self, symbol: str) -> dict | None:
        sym = normalize_symbol(symbol)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM quotes WHERE symbol=?", (sym,)).fetchone()
            return dict(row) if row else None

    def get_all_quotes(self) -> dict[str, dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM quotes").fetchall()
            return {r["symbol"]: dict(r) for r in rows}

    # ---------- Positions ----------

    def get_positions(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM positions ORDER BY opened_at ASC, symbol ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_position(self, symbol: str, product: str, side: str) -> dict | None:
        sym = normalize_symbol(symbol)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM positions WHERE symbol=? AND product=? AND side=?",
                (sym, product.upper().strip(), side.upper().strip()),
            ).fetchone()
            return dict(row) if row else None

    def update_stop_target(
        self,
        symbol: str,
        product: str = "CNC",
        side: str = "LONG",
        stop_loss: float | None = None,
        target_price: float | None = None,
    ) -> dict:
        sym = normalize_symbol(symbol)
        prod = product.upper().strip()
        pos_side = side.upper().strip()
        pos = self.get_position(sym, prod, pos_side)
        if not pos:
            raise ValueError(f"No open {pos_side} {prod} position found for {sym}.")

        new_sl = pos["stop_loss"] if stop_loss is None else float(stop_loss)
        new_tp = pos["target_price"] if target_price is None else float(target_price)

        if new_sl is not None and new_sl <= 0:
            raise ValueError("stop_loss must be positive.")
        if new_tp is not None and new_tp <= 0:
            raise ValueError("target_price must be positive.")

        with self._connect() as conn:
            conn.execute(
                "UPDATE positions SET stop_loss=?, target_price=? WHERE symbol=? AND product=? AND side=?",
                (new_sl, new_tp, sym, prod, pos_side),
            )
            conn.commit()
        return self.get_position(sym, prod, pos_side) or {}

    # ---------- Portfolio State ----------

    def compute_portfolio_state(self, trade_date: str | None = None) -> dict:
        tdate = trade_date or today_ist_str()
        initial_capital = self.get_initial_capital()
        cash = self.get_cash()
        quotes = self.get_all_quotes()
        positions = self.get_positions()

        deployed_value = 0.0
        unrealized_pnl = 0.0
        positions_detail: list[dict] = []

        for p in positions:
            q_info = quotes.get(p["symbol"])
            mark_price = float(q_info["price"]) if q_info else float(p["avg_entry_price"])
            qty = int(p["qty"])
            avg_entry = float(p["avg_entry_price"])
            if p["side"] == "LONG":
                mtm_value = qty * mark_price
                upnl = (mark_price - avg_entry) * qty
                equity_contrib = mtm_value
                sl_dist_pct = (
                    ((mark_price - float(p["stop_loss"])) / mark_price) * 100.0
                    if p["stop_loss"]
                    else None
                )
                tp_dist_pct = (
                    ((float(p["target_price"]) - mark_price) / mark_price) * 100.0
                    if p["target_price"]
                    else None
                )
            else:  # SHORT (cash-secured MIS)
                margin_res = float(p["margin_reserved"])
                mtm_value = margin_res
                upnl = (avg_entry - mark_price) * qty
                equity_contrib = margin_res + upnl
                sl_dist_pct = (
                    ((float(p["stop_loss"]) - mark_price) / mark_price) * 100.0
                    if p["stop_loss"]
                    else None
                )
                tp_dist_pct = (
                    ((mark_price - float(p["target_price"])) / mark_price) * 100.0
                    if p["target_price"]
                    else None
                )

            deployed_value += mtm_value
            unrealized_pnl += upnl
            notional_entry = qty * avg_entry
            positions_detail.append(
                {
                    **p,
                    "mark_price": round(mark_price, 2),
                    "quote_source": q_info["source"] if q_info else "entry_fallback",
                    "market_value": round(equity_contrib, 2),
                    "notional_entry": round(notional_entry, 2),
                    "unrealized_pnl": round(upnl, 2),
                    "unrealized_pct": round((upnl / notional_entry) * 100.0, 2)
                    if notional_entry > 0
                    else 0.0,
                    "sl_distance_pct": round(sl_dist_pct, 2) if sl_dist_pct is not None else None,
                    "tp_distance_pct": round(tp_dist_pct, 2) if tp_dist_pct is not None else None,
                }
            )

        with self._connect() as conn:
            prev_snap = conn.execute(
                "SELECT total_equity FROM daily_snapshots WHERE trade_date < ? "
                "ORDER BY trade_date DESC LIMIT 1",
                (tdate,),
            ).fetchone()
            start_of_day_equity = float(prev_snap["total_equity"]) if prev_snap else initial_capital

            realized_total_row = conn.execute(
                "SELECT COALESCE(SUM(net_pnl), 0.0) AS s FROM closed_trades"
            ).fetchone()
            realized_pnl_total = float(realized_total_row["s"])

            realized_today_row = conn.execute(
                "SELECT COALESCE(SUM(net_pnl), 0.0) AS s FROM closed_trades WHERE substr(closed_at, 1, 10) = ?",
                (tdate,),
            ).fetchone()
            realized_pnl_today = float(realized_today_row["s"])

            fees_row = conn.execute(
                "SELECT COALESCE(SUM(total_fees), 0.0) AS s FROM orders WHERE status='FILLED'"
            ).fetchone()
            total_fees_paid = float(fees_row["s"])

            entries_today_row = conn.execute(
                "SELECT COUNT(*) AS c FROM orders WHERE trade_date=? AND status='FILLED' AND side IN ('BUY', 'SHORT')",
                (tdate,),
            ).fetchone()
            entries_today = int(entries_today_row["c"])

            trades_today_row = conn.execute(
                "SELECT COUNT(*) AS c FROM orders WHERE trade_date=? AND status='FILLED'",
                (tdate,),
            ).fetchone()
            trades_today = int(trades_today_row["c"])

        # Exact equity: cash + long mark value + short (margin_reserved + unrealized_pnl)
        total_equity = cash + sum(p["market_value"] for p in positions_detail)
        day_pnl = total_equity - start_of_day_equity
        cumulative_pnl = total_equity - initial_capital
        cumulative_return_pct = (cumulative_pnl / initial_capital) * 100.0
        daily_loss_limit = start_of_day_equity * config.MAX_DAILY_LOSS_PCT
        kill_switch_hit = day_pnl <= -daily_loss_limit
        kill_switch_headroom = max(0.0, daily_loss_limit + day_pnl)

        return {
            "trade_date": tdate,
            "initial_capital": round(initial_capital, 2),
            "cash": round(cash, 2),
            "deployed_value": round(deployed_value, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "total_equity": round(total_equity, 2),
            "start_of_day_equity": round(start_of_day_equity, 2),
            "day_pnl": round(day_pnl, 2),
            "day_pnl_pct": round((day_pnl / start_of_day_equity) * 100.0, 2)
            if start_of_day_equity > 0
            else 0.0,
            "realized_pnl_total": round(realized_pnl_total, 2),
            "realized_pnl_today": round(realized_pnl_today, 2),
            "cumulative_pnl": round(cumulative_pnl, 2),
            "cumulative_return_pct": round(cumulative_return_pct, 2),
            "total_fees_paid": round(total_fees_paid, 2),
            "entries_today": entries_today,
            "trades_today": trades_today,
            "open_positions_count": len(positions_detail),
            "daily_loss_limit": round(daily_loss_limit, 2),
            "kill_switch_triggered": kill_switch_hit,
            "kill_switch_headroom": round(kill_switch_headroom, 2),
            "positions_detail": positions_detail,
        }

    # ---------- Orders ----------

    def record_rejected_order(
        self,
        symbol: str,
        product: str,
        side: str,
        qty: int,
        ref_price: float,
        exec_price: float,
        reason: str,
        stop_loss: float | None = None,
        target_price: float | None = None,
        task_slot: str = "task1",
        trade_date: str | None = None,
        thesis: str = "",
        bull_case: str = "",
        bear_case: str = "",
    ) -> int:
        tdate = trade_date or today_ist_str()
        ts = now_ist_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO orders (
                    trade_date, task_slot, symbol, product, side, qty,
                    ref_price, exec_price, slippage_cost, stop_loss, target_price,
                    total_fees, fee_json, status, rejection_reason,
                    thesis, bull_case, bear_case, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, 0.0, '{}', 'REJECTED', ?, ?, ?, ?, ?)
                """,
                (
                    tdate,
                    task_slot,
                    normalize_symbol(symbol),
                    product.upper().strip(),
                    side.upper().strip(),
                    int(qty),
                    float(ref_price),
                    float(exec_price),
                    stop_loss,
                    target_price,
                    reason,
                    thesis,
                    bull_case,
                    bear_case,
                    ts,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def execute_order(
        self,
        symbol: str,
        side: str,
        qty: int,
        product: str = "CNC",
        ref_price: float | None = None,
        bid: float | None = None,
        ask: float | None = None,
        slippage_bps: float = config.DEFAULT_SLIPPAGE_BPS,
        stop_loss: float | None = None,
        target_price: float | None = None,
        thesis: str = "",
        bull_case: str = "",
        bear_case: str = "",
        task_slot: str = "task1",
        exit_reason: str = "",
        trade_date: str | None = None,
    ) -> dict:
        sym = normalize_symbol(symbol)
        norm_side = side.upper().strip()
        norm_product = product.upper().strip()
        tdate = trade_date or today_ist_str()
        ts = now_ist_iso()

        if ref_price is None:
            q_info = self.get_quote(sym)
            if not q_info:
                raise ValueError(
                    f"No cached quote for {sym}. Pass ref_price or record a quote with set-quote."
                )
            ref_price = float(q_info["price"])
            if bid is None:
                bid = q_info.get("bid")
            if ask is None:
                ask = q_info.get("ask")

        exec_price, per_share_slip = apply_slippage(
            reference_price=float(ref_price),
            side=norm_side,
            slippage_bps=slippage_bps,
            bid=bid,
            ask=ask,
        )
        total_slippage_cost = round(per_share_slip * qty, 2)
        fee_bd = calculate_charges(norm_product, norm_side, qty, exec_price)

        # Look up matching position bucket
        if norm_side in ("BUY", "SELL"):
            pos_side = "LONG"
        else:
            pos_side = "SHORT"
        existing_pos = self.get_position(sym, norm_product, pos_side)
        state = self.compute_portfolio_state(trade_date=tdate)

        decision: RiskDecision = validate_order(
            portfolio_state=state,
            existing_position=existing_pos,
            side=norm_side,
            product=norm_product,
            qty=qty,
            exec_price=exec_price,
            fees=fee_bd.total_charges,
            stop_loss=stop_loss,
            target_price=target_price,
        )

        if not decision.approved:
            reason_str = " | ".join(decision.reasons)
            order_id = self.record_rejected_order(
                symbol=sym,
                product=norm_product,
                side=norm_side,
                qty=qty,
                ref_price=float(ref_price),
                exec_price=exec_price,
                reason=reason_str,
                stop_loss=stop_loss,
                target_price=target_price,
                task_slot=task_slot,
                trade_date=tdate,
                thesis=thesis,
                bull_case=bull_case,
                bear_case=bear_case,
            )
            return {
                "order_id": order_id,
                "status": "REJECTED",
                "reasons": decision.reasons,
                "metrics": decision.metrics,
                "exec_price": exec_price,
                "fees": fee_bd.to_dict(),
            }

        # Execute atomically
        with self._connect() as conn:
            cash_row = conn.execute("SELECT value FROM meta WHERE key='cash'").fetchone()
            cash = float(cash_row["value"])
            closed_trade_id = None
            realized_net_pnl = None

            if norm_side == "BUY":
                cash -= qty * exec_price + fee_bd.total_charges
                if existing_pos:
                    old_qty = int(existing_pos["qty"])
                    old_avg = float(existing_pos["avg_entry_price"])
                    old_fees = float(existing_pos["entry_fees"])
                    new_qty = old_qty + qty
                    new_avg = (old_qty * old_avg + qty * exec_price) / new_qty
                    new_fees = old_fees + fee_bd.total_charges
                    conn.execute(
                        """
                        UPDATE positions
                        SET qty=?, avg_entry_price=?, entry_fees=?, stop_loss=?, target_price=?, thesis=?
                        WHERE symbol=? AND product=? AND side='LONG'
                        """,
                        (
                            new_qty,
                            new_avg,
                            new_fees,
                            stop_loss if stop_loss is not None else existing_pos["stop_loss"],
                            target_price if target_price is not None else existing_pos["target_price"],
                            thesis or existing_pos["thesis"],
                            sym,
                            norm_product,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO positions (
                            symbol, product, side, qty, avg_entry_price, entry_fees,
                            margin_reserved, stop_loss, target_price, opened_at, thesis
                        ) VALUES (?, ?, 'LONG', ?, ?, ?, 0.0, ?, ?, ?, ?)
                        """,
                        (
                            sym,
                            norm_product,
                            qty,
                            exec_price,
                            fee_bd.total_charges,
                            stop_loss,
                            target_price,
                            ts,
                            thesis,
                        ),
                    )

            elif norm_side == "SELL":
                assert existing_pos is not None
                held_qty = int(existing_pos["qty"])
                avg_entry = float(existing_pos["avg_entry_price"])
                alloc_entry_fees = float(existing_pos["entry_fees"]) * (qty / held_qty)
                gross_pnl = (exec_price - avg_entry) * qty
                total_rt_fees = alloc_entry_fees + fee_bd.total_charges
                net_pnl = gross_pnl - total_rt_fees
                cash += qty * exec_price - fee_bd.total_charges

                cost_basis = avg_entry * qty
                ret_pct = (net_pnl / cost_basis) * 100.0 if cost_basis > 0 else 0.0
                r_mult = None
                if existing_pos["stop_loss"] is not None:
                    init_risk = (avg_entry - float(existing_pos["stop_loss"])) * qty
                    if init_risk > 0:
                        r_mult = round(net_pnl / init_risk, 2)

                cur_ct = conn.execute(
                    """
                    INSERT INTO closed_trades (
                        symbol, product, side, qty, avg_entry_price, exit_price,
                        gross_pnl, total_fees, net_pnl, return_pct, r_multiple,
                        opened_at, closed_at, exit_reason, thesis
                    ) VALUES (?, ?, 'LONG', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sym,
                        norm_product,
                        qty,
                        avg_entry,
                        exec_price,
                        round(gross_pnl, 2),
                        round(total_rt_fees, 2),
                        round(net_pnl, 2),
                        round(ret_pct, 2),
                        r_mult,
                        existing_pos["opened_at"],
                        ts,
                        exit_reason or "MANUAL_EXIT",
                        existing_pos["thesis"],
                    ),
                )
                closed_trade_id = int(cur_ct.lastrowid)
                realized_net_pnl = round(net_pnl, 2)

                if qty == held_qty:
                    conn.execute(
                        "DELETE FROM positions WHERE symbol=? AND product=? AND side='LONG'",
                        (sym, norm_product),
                    )
                else:
                    conn.execute(
                        "UPDATE positions SET qty=?, entry_fees=? WHERE symbol=? AND product=? AND side='LONG'",
                        (
                            held_qty - qty,
                            float(existing_pos["entry_fees"]) - alloc_entry_fees,
                            sym,
                            norm_product,
                        ),
                    )

            elif norm_side == "SHORT":
                margin_add = qty * exec_price
                cash -= margin_add + fee_bd.total_charges
                if existing_pos:
                    old_qty = int(existing_pos["qty"])
                    old_avg = float(existing_pos["avg_entry_price"])
                    old_fees = float(existing_pos["entry_fees"])
                    old_margin = float(existing_pos["margin_reserved"])
                    new_qty = old_qty + qty
                    new_avg = (old_qty * old_avg + qty * exec_price) / new_qty
                    conn.execute(
                        """
                        UPDATE positions
                        SET qty=?, avg_entry_price=?, entry_fees=?, margin_reserved=?,
                            stop_loss=?, target_price=?, thesis=?
                        WHERE symbol=? AND product=? AND side='SHORT'
                        """,
                        (
                            new_qty,
                            new_avg,
                            old_fees + fee_bd.total_charges,
                            old_margin + margin_add,
                            stop_loss if stop_loss is not None else existing_pos["stop_loss"],
                            target_price if target_price is not None else existing_pos["target_price"],
                            thesis or existing_pos["thesis"],
                            sym,
                            norm_product,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO positions (
                            symbol, product, side, qty, avg_entry_price, entry_fees,
                            margin_reserved, stop_loss, target_price, opened_at, thesis
                        ) VALUES (?, ?, 'SHORT', ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sym,
                            norm_product,
                            qty,
                            exec_price,
                            fee_bd.total_charges,
                            margin_add,
                            stop_loss,
                            target_price,
                            ts,
                            thesis,
                        ),
                    )

            elif norm_side == "COVER":
                assert existing_pos is not None
                held_qty = int(existing_pos["qty"])
                avg_entry = float(existing_pos["avg_entry_price"])
                alloc_entry_fees = float(existing_pos["entry_fees"]) * (qty / held_qty)
                released_margin = float(existing_pos["margin_reserved"]) * (qty / held_qty)
                gross_pnl = (avg_entry - exec_price) * qty
                total_rt_fees = alloc_entry_fees + fee_bd.total_charges
                net_pnl = gross_pnl - total_rt_fees
                cash += released_margin + gross_pnl - fee_bd.total_charges

                cost_basis = avg_entry * qty
                ret_pct = (net_pnl / cost_basis) * 100.0 if cost_basis > 0 else 0.0
                r_mult = None
                if existing_pos["stop_loss"] is not None:
                    init_risk = (float(existing_pos["stop_loss"]) - avg_entry) * qty
                    if init_risk > 0:
                        r_mult = round(net_pnl / init_risk, 2)

                cur_ct = conn.execute(
                    """
                    INSERT INTO closed_trades (
                        symbol, product, side, qty, avg_entry_price, exit_price,
                        gross_pnl, total_fees, net_pnl, return_pct, r_multiple,
                        opened_at, closed_at, exit_reason, thesis
                    ) VALUES (?, ?, 'SHORT', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sym,
                        norm_product,
                        qty,
                        avg_entry,
                        exec_price,
                        round(gross_pnl, 2),
                        round(total_rt_fees, 2),
                        round(net_pnl, 2),
                        round(ret_pct, 2),
                        r_mult,
                        existing_pos["opened_at"],
                        ts,
                        exit_reason or "MANUAL_COVER",
                        existing_pos["thesis"],
                    ),
                )
                closed_trade_id = int(cur_ct.lastrowid)
                realized_net_pnl = round(net_pnl, 2)

                if qty == held_qty:
                    conn.execute(
                        "DELETE FROM positions WHERE symbol=? AND product=? AND side='SHORT'",
                        (sym, norm_product),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE positions
                        SET qty=?, entry_fees=?, margin_reserved=?
                        WHERE symbol=? AND product=? AND side='SHORT'
                        """,
                        (
                            held_qty - qty,
                            float(existing_pos["entry_fees"]) - alloc_entry_fees,
                            float(existing_pos["margin_reserved"]) - released_margin,
                            sym,
                            norm_product,
                        ),
                    )

            conn.execute(
                "UPDATE meta SET value=? WHERE key='cash'",
                (f"{cash:.6f}",),
            )
            cur_ord = conn.execute(
                """
                INSERT INTO orders (
                    trade_date, task_slot, symbol, product, side, qty,
                    ref_price, exec_price, slippage_cost, stop_loss, target_price,
                    total_fees, fee_json, status, rejection_reason,
                    thesis, bull_case, bear_case, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'FILLED', '', ?, ?, ?, ?)
                """,
                (
                    tdate,
                    task_slot,
                    sym,
                    norm_product,
                    norm_side,
                    qty,
                    float(ref_price),
                    exec_price,
                    total_slippage_cost,
                    stop_loss,
                    target_price,
                    fee_bd.total_charges,
                    json.dumps(fee_bd.to_dict()),
                    thesis,
                    bull_case,
                    bear_case,
                    ts,
                ),
            )
            conn.commit()
            order_id = int(cur_ord.lastrowid)

        return {
            "order_id": order_id,
            "status": "FILLED",
            "symbol": sym,
            "product": norm_product,
            "side": norm_side,
            "qty": qty,
            "ref_price": round(float(ref_price), 2),
            "exec_price": exec_price,
            "slippage_cost": total_slippage_cost,
            "fees": fee_bd.to_dict(),
            "closed_trade_id": closed_trade_id,
            "realized_net_pnl": realized_net_pnl,
            "cash_after": round(cash, 2),
        }

    # ---------- Stops & Targets ----------

    def check_stops_and_targets(
        self,
        auto_execute: bool = False,
        task_slot: str = "task2",
        trade_date: str | None = None,
    ) -> list[dict]:
        """Inspect open positions against cached quotes and flag/execute SL/TP hits."""
        quotes = self.get_all_quotes()
        positions = self.get_positions()
        triggers: list[dict] = []

        for p in positions:
            q_info = quotes.get(p["symbol"])
            if not q_info:
                continue
            ltp = float(q_info["price"])
            sl = float(p["stop_loss"]) if p["stop_loss"] is not None else None
            tp = float(p["target_price"]) if p["target_price"] is not None else None
            trigger_type = None

            if p["side"] == "LONG":
                if sl is not None and ltp <= sl:
                    trigger_type = "STOP_LOSS_HIT"
                elif tp is not None and ltp >= tp:
                    trigger_type = "TARGET_HIT"
                exit_side = "SELL"
            else:
                if sl is not None and ltp >= sl:
                    trigger_type = "STOP_LOSS_HIT"
                elif tp is not None and ltp <= tp:
                    trigger_type = "TARGET_HIT"
                exit_side = "COVER"

            if trigger_type:
                item = {
                    "symbol": p["symbol"],
                    "product": p["product"],
                    "position_side": p["side"],
                    "exit_side": exit_side,
                    "qty": int(p["qty"]),
                    "ltp": ltp,
                    "stop_loss": sl,
                    "target_price": tp,
                    "trigger": trigger_type,
                    "executed": False,
                    "order_result": None,
                }
                if auto_execute:
                    res = self.execute_order(
                        symbol=p["symbol"],
                        side=exit_side,
                        qty=int(p["qty"]),
                        product=p["product"],
                        ref_price=ltp,
                        bid=q_info.get("bid"),
                        ask=q_info.get("ask"),
                        task_slot=task_slot,
                        exit_reason=trigger_type,
                        trade_date=trade_date,
                    )
                    item["executed"] = res["status"] == "FILLED"
                    item["order_result"] = res
                triggers.append(item)

        return triggers

    # ---------- Research Logs ----------

    def log_research(
        self,
        symbol: str,
        verdict: str,
        confidence: float = 0.5,
        bull_case: str = "",
        bear_case: str = "",
        sources: str = "",
        task_slot: str = "task1",
        trade_date: str | None = None,
    ) -> int:
        tdate = trade_date or today_ist_str()
        ts = now_ist_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO research_logs (
                    trade_date, task_slot, symbol, verdict, confidence,
                    bull_case, bear_case, sources, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tdate,
                    task_slot,
                    normalize_symbol(symbol),
                    verdict.upper().strip(),
                    float(confidence),
                    bull_case,
                    bear_case,
                    sources,
                    ts,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    # ---------- Daily Snapshots ----------

    def record_daily_snapshot(
        self,
        trade_date: str | None = None,
        nifty_price: float | None = None,
        notes: str = "",
    ) -> dict:
        tdate = trade_date or today_ist_str()
        state = self.compute_portfolio_state(trade_date=tdate)

        nifty_return_pct = None
        alpha_vs_nifty_pct = None

        if nifty_price is not None and nifty_price > 0:
            start_nifty_str = self.get_meta("benchmark_start_price")
            if start_nifty_str is None:
                start_nifty = float(nifty_price)
                self.set_meta("benchmark_start_price", f"{start_nifty:.4f}")
            else:
                start_nifty = float(start_nifty_str)
            nifty_return_pct = round(((float(nifty_price) - start_nifty) / start_nifty) * 100.0, 2)
            alpha_vs_nifty_pct = round(state["cumulative_return_pct"] - nifty_return_pct, 2)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO daily_snapshots (
                    trade_date, cash, deployed_value, unrealized_pnl, total_equity,
                    day_pnl, cumulative_pnl, cumulative_return_pct, total_fees_paid,
                    open_positions, trades_today, nifty_price, nifty_return_pct,
                    alpha_vs_nifty_pct, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    cash=excluded.cash,
                    deployed_value=excluded.deployed_value,
                    unrealized_pnl=excluded.unrealized_pnl,
                    total_equity=excluded.total_equity,
                    day_pnl=excluded.day_pnl,
                    cumulative_pnl=excluded.cumulative_pnl,
                    cumulative_return_pct=excluded.cumulative_return_pct,
                    total_fees_paid=excluded.total_fees_paid,
                    open_positions=excluded.open_positions,
                    trades_today=excluded.trades_today,
                    nifty_price=COALESCE(excluded.nifty_price, daily_snapshots.nifty_price),
                    nifty_return_pct=COALESCE(excluded.nifty_return_pct, daily_snapshots.nifty_return_pct),
                    alpha_vs_nifty_pct=COALESCE(excluded.alpha_vs_nifty_pct, daily_snapshots.alpha_vs_nifty_pct),
                    notes=CASE WHEN excluded.notes != '' THEN excluded.notes ELSE daily_snapshots.notes END
                """,
                (
                    tdate,
                    state["cash"],
                    state["deployed_value"],
                    state["unrealized_pnl"],
                    state["total_equity"],
                    state["day_pnl"],
                    state["cumulative_pnl"],
                    state["cumulative_return_pct"],
                    state["total_fees_paid"],
                    state["open_positions_count"],
                    state["trades_today"],
                    nifty_price,
                    nifty_return_pct,
                    alpha_vs_nifty_pct,
                    notes,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM daily_snapshots WHERE trade_date=?", (tdate,)
            ).fetchone()
            return dict(row)

    # ---------- History Queries ----------

    def get_orders(self, trade_date: str | None = None, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            if trade_date:
                rows = conn.execute(
                    "SELECT * FROM orders WHERE trade_date=? ORDER BY id ASC LIMIT ?",
                    (trade_date, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    def get_closed_trades(self, limit: int = 100) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM closed_trades ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_snapshots(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM daily_snapshots ORDER BY trade_date ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_research_logs(self, trade_date: str | None = None, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            if trade_date:
                rows = conn.execute(
                    "SELECT * FROM research_logs WHERE trade_date=? ORDER BY id ASC LIMIT ?",
                    (trade_date, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM research_logs ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]
