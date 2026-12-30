"""Hard-coded deterministic Risk Manager (cannot be overridden by LLM prompts)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import config
from trader.fees import calculate_charges, estimate_round_trip_charges

ENTRY_SIDES = {"BUY", "SHORT"}
EXIT_SIDES = {"SELL", "COVER"}


@dataclass
class RiskDecision:
    approved: bool
    reasons: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)


def suggest_position_size(
    equity: float,
    available_cash: float,
    entry_price: float,
    stop_loss: float,
    product: str = "CNC",
    side: str = "BUY",
    max_risk_pct: float = config.MAX_RISK_PER_TRADE_PCT,
    max_single_pos_pct: float = config.MAX_SINGLE_POSITION_PCT,
) -> dict:
    """Compute conservative integer share count obeying risk, concentration, and cash caps."""
    if equity <= 0 or entry_price <= 0:
        raise ValueError("equity and entry_price must be positive.")

    norm_side = side.upper().strip()
    norm_product = product.upper().strip()

    if norm_side == "SHORT" and norm_product != "MIS":
        raise ValueError("Retail SHORT orders in India are permitted only in MIS (intraday).")

    if norm_side == "BUY" and stop_loss >= entry_price:
        raise ValueError("For BUY, stop_loss must be strictly below entry_price.")
    if norm_side == "SHORT" and stop_loss <= entry_price:
        raise ValueError("For SHORT, stop_loss must be strictly above entry_price.")

    max_risk_rupees = equity * max_risk_pct
    risk_per_share = abs(entry_price - stop_loss)

    qty_by_risk = math.floor(max_risk_rupees / risk_per_share)
    qty_by_position_cap = math.floor((equity * max_single_pos_pct) / entry_price)
    qty_by_cash = math.floor(available_cash / entry_price) if available_cash > 0 else 0

    qty = max(0, min(qty_by_risk, qty_by_position_cap, qty_by_cash))

    # Ensure cash covers notional + entry-leg fees
    while qty > 0:
        entry_fee = calculate_charges(norm_product, norm_side, qty, entry_price).total_charges
        if qty * entry_price + entry_fee <= available_cash + 1e-9:
            break
        qty -= 1

    notional = round(qty * entry_price, 2)
    max_loss = round(qty * risk_per_share, 2)
    rt_fees = estimate_round_trip_charges(norm_product, qty, entry_price, entry_price, side=norm_side)
    breakeven_pct = round((rt_fees / notional) * 100.0, 3) if notional > 0 else 0.0

    limiting_factor = "none"
    if qty == 0:
        limiting_factor = "insufficient_budget_or_cash"
    elif qty == qty_by_risk and qty_by_risk <= qty_by_position_cap and qty_by_risk <= qty_by_cash:
        limiting_factor = "risk_budget"
    elif qty == qty_by_position_cap and qty_by_position_cap <= qty_by_cash:
        limiting_factor = "single_position_cap"
    else:
        limiting_factor = "available_cash"

    return {
        "product": norm_product,
        "side": norm_side,
        "entry_price": round(entry_price, 2),
        "stop_loss": round(stop_loss, 2),
        "risk_per_share": round(risk_per_share, 2),
        "max_risk_budget": round(max_risk_rupees, 2),
        "max_position_cap": round(equity * max_single_pos_pct, 2),
        "qty_by_risk": qty_by_risk,
        "qty_by_position_cap": qty_by_position_cap,
        "qty_by_cash": qty_by_cash,
        "recommended_qty": qty,
        "limiting_factor": limiting_factor,
        "notional_value": notional,
        "max_loss_rupees": max_loss,
        "estimated_round_trip_fees": rt_fees,
        "breakeven_move_pct": breakeven_pct,
        "min_target_1_5r": round(
            entry_price + 1.5 * risk_per_share if norm_side == "BUY" else entry_price - 1.5 * risk_per_share,
            2,
        ),
        "suggested_target_2r": round(
            entry_price + 2.0 * risk_per_share if norm_side == "BUY" else entry_price - 2.0 * risk_per_share,
            2,
        ),
    }


def validate_order(
    portfolio_state: dict,
    existing_position: dict | None,
    side: str,
    product: str,
    qty: int,
    exec_price: float,
    fees: float,
    stop_loss: float | None = None,
    target_price: float | None = None,
) -> RiskDecision:
    """Validate an order against all hard-coded risk rules.

    Exits (SELL closing LONG, COVER closing SHORT) are always allowed up to held quantity
    so the daily kill-switch never blocks protective exits.
    """
    norm_side = side.upper().strip()
    norm_product = product.upper().strip()
    reasons: list[str] = []
    metrics: dict = {
        "side": norm_side,
        "product": norm_product,
        "qty": qty,
        "exec_price": round(exec_price, 2),
        "fees": round(fees, 2),
    }

    if qty <= 0:
        return RiskDecision(approved=False, reasons=["INVALID_QTY: Quantity must be > 0."], metrics=metrics)
    if exec_price <= 0:
        return RiskDecision(approved=False, reasons=["INVALID_PRICE: Execution price must be > 0."], metrics=metrics)

    # ---- Risk-reducing exits ----
    if norm_side in EXIT_SIDES:
        expected_pos_side = "LONG" if norm_side == "SELL" else "SHORT"
        if not existing_position or existing_position.get("side") != expected_pos_side:
            return RiskDecision(
                approved=False,
                reasons=[f"NO_POSITION: No open {expected_pos_side} {norm_product} position to {norm_side}."],
                metrics=metrics,
            )
        held_qty = int(existing_position["qty"])
        if qty > held_qty:
            return RiskDecision(
                approved=False,
                reasons=[f"EXCEEDS_POSITION: Cannot {norm_side} {qty} shares; only {held_qty} held."],
                metrics=metrics,
            )
        return RiskDecision(approved=True, reasons=["EXIT_ALLOWED"], metrics=metrics)

    # ---- New entries (BUY / SHORT) ----
    if norm_side not in ENTRY_SIDES:
        return RiskDecision(approved=False, reasons=[f"INVALID_SIDE: Unsupported side '{side}'."], metrics=metrics)

    # 1. Retail short-selling rule (India: intraday MIS only)
    if norm_side == "SHORT" and norm_product != "MIS":
        reasons.append("SHORT_CNC_FORBIDDEN: Retail equity short-selling in India is allowed only in MIS (intraday).")

    total_equity = float(portfolio_state["total_equity"])
    available_cash = float(portfolio_state["cash"])
    start_of_day_equity = float(portfolio_state["start_of_day_equity"])
    day_pnl = float(portfolio_state["day_pnl"])
    entries_today = int(portfolio_state["entries_today"])
    open_positions_count = len(portfolio_state["positions_detail"])

    # 2. Daily loss kill-switch (-2.5% of start-of-day equity)
    daily_loss_limit = start_of_day_equity * config.MAX_DAILY_LOSS_PCT
    metrics["day_pnl"] = round(day_pnl, 2)
    metrics["daily_loss_limit"] = round(daily_loss_limit, 2)
    if day_pnl <= -daily_loss_limit:
        reasons.append(
            f"KILL_SWITCH_TRIGGERED: Day P&L ₹{day_pnl:,.2f} hit daily loss limit -₹{daily_loss_limit:,.2f}."
        )

    # 3. Max new entries per day
    metrics["entries_today"] = entries_today
    if entries_today >= config.MAX_NEW_ENTRIES_PER_DAY:
        reasons.append(
            f"MAX_ENTRIES_EXCEEDED: Already executed {entries_today}/{config.MAX_NEW_ENTRIES_PER_DAY} new entries today."
        )

    # 4. Max open positions (only applies when opening a new symbol/product/side bucket)
    is_scaling_existing = existing_position is not None and int(existing_position.get("qty", 0)) > 0
    metrics["open_positions_count"] = open_positions_count
    if not is_scaling_existing and open_positions_count >= config.MAX_OPEN_POSITIONS:
        reasons.append(
            f"MAX_OPEN_POSITIONS: Already holding {open_positions_count}/{config.MAX_OPEN_POSITIONS} open positions."
        )

    # 5. Mandatory Stop-Loss, Target, and Reward:Risk >= 1.5
    risk_per_share = 0.0
    reward_per_share = 0.0
    sl_valid = False
    tp_valid = False

    if stop_loss is None or stop_loss <= 0:
        reasons.append("MISSING_STOP_LOSS: Every new entry must define a positive stop_loss.")
    elif norm_side == "BUY" and stop_loss >= exec_price:
        reasons.append(f"INVALID_STOP_LOSS: For BUY at ₹{exec_price:.2f}, stop_loss ₹{stop_loss:.2f} must be below entry.")
    elif norm_side == "SHORT" and stop_loss <= exec_price:
        reasons.append(f"INVALID_STOP_LOSS: For SHORT at ₹{exec_price:.2f}, stop_loss ₹{stop_loss:.2f} must be above entry.")
    else:
        sl_valid = True
        risk_per_share = abs(exec_price - stop_loss)

    if target_price is None or target_price <= 0:
        reasons.append("MISSING_TARGET: Every new entry must define a positive target_price.")
    elif norm_side == "BUY" and target_price <= exec_price:
        reasons.append(f"INVALID_TARGET: For BUY at ₹{exec_price:.2f}, target_price ₹{target_price:.2f} must be above entry.")
    elif norm_side == "SHORT" and target_price >= exec_price:
        reasons.append(f"INVALID_TARGET: For SHORT at ₹{exec_price:.2f}, target_price ₹{target_price:.2f} must be below entry.")
    else:
        tp_valid = True
        reward_per_share = abs(target_price - exec_price)

    if sl_valid and tp_valid and risk_per_share > 0:
        rr_ratio = reward_per_share / risk_per_share
        metrics["reward_risk_ratio"] = round(rr_ratio, 2)
        if rr_ratio < config.MIN_REWARD_RISK_RATIO:
            reasons.append(
                f"LOW_REWARD_RISK: R:R {rr_ratio:.2f} is below minimum {config.MIN_REWARD_RISK_RATIO:.2f}."
            )

    # 6. Max Risk Per Trade (1.5% of current equity)
    if sl_valid:
        trade_risk = qty * risk_per_share
        max_allowed_risk = total_equity * config.MAX_RISK_PER_TRADE_PCT
        metrics["trade_risk_rupees"] = round(trade_risk, 2)
        metrics["max_allowed_risk_rupees"] = round(max_allowed_risk, 2)
        if trade_risk > max_allowed_risk + 1e-6:
            reasons.append(
                f"MAX_RISK_EXCEEDED: Risk ₹{trade_risk:.2f} exceeds {config.MAX_RISK_PER_TRADE_PCT * 100:.1f}% limit (₹{max_allowed_risk:.2f})."
            )

    # 7. Max Single Position Allocation (60% of current equity)
    existing_notional = 0.0
    if is_scaling_existing:
        existing_notional = float(existing_position["qty"]) * float(existing_position["avg_entry_price"])
    new_notional = existing_notional + qty * exec_price
    max_single_notional = total_equity * config.MAX_SINGLE_POSITION_PCT
    metrics["position_notional"] = round(new_notional, 2)
    metrics["max_single_notional"] = round(max_single_notional, 2)
    if new_notional > max_single_notional + 1e-6:
        reasons.append(
            f"MAX_POSITION_CAP: Notional ₹{new_notional:,.2f} exceeds {config.MAX_SINGLE_POSITION_PCT * 100:.0f}% cap (₹{max_single_notional:,.2f})."
        )

    # 8. Cash Sufficiency (order notional + entry-leg fees)
    required_cash = qty * exec_price + fees
    metrics["required_cash"] = round(required_cash, 2)
    metrics["available_cash"] = round(available_cash, 2)
    if required_cash > available_cash + 1e-6:
        reasons.append(
            f"INSUFFICIENT_CASH: Need ₹{required_cash:,.2f} (incl. ₹{fees:.2f} fees), have ₹{available_cash:,.2f}."
        )

    return RiskDecision(approved=len(reasons) == 0, reasons=reasons, metrics=metrics)
