"""Exact Indian NSE statutory fee, brokerage, DP charge, and slippage engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass

VALID_PRODUCTS = {"MIS", "CNC"}
BUY_SIDES = {"BUY", "COVER"}
SELL_SIDES = {"SELL", "SHORT"}
VALID_SIDES = BUY_SIDES | SELL_SIDES


@dataclass(frozen=True)
class FeeBreakdown:
    product: str
    side: str
    turnover: float
    brokerage: float
    stt: float
    stamp_duty: float
    exchange_txn: float
    sebi_fee: float
    ipft: float
    gst: float
    dp_charge: float
    total_charges: float

    def to_dict(self) -> dict:
        return asdict(self)


def _normalize_side(side: str) -> str:
    s = side.upper().strip()
    if s not in VALID_SIDES:
        raise ValueError(f"Invalid side '{side}'. Expected one of {sorted(VALID_SIDES)}.")
    return s


def _normalize_product(product: str) -> str:
    p = product.upper().strip()
    if p not in VALID_PRODUCTS:
        raise ValueError(f"Invalid product '{product}'. Expected one of {sorted(VALID_PRODUCTS)}.")
    return p


def apply_slippage(
    reference_price: float,
    side: str,
    slippage_bps: float = 8.0,
    bid: float | None = None,
    ask: float | None = None,
) -> tuple[float, float]:
    """Compute realistic fill price using bid/ask (if given) plus adverse slippage.

    Returns:
        (exec_price, per_share_slippage_cost) where per_share_slippage_cost >= 0
        measures adverse execution relative to reference_price (or base quote).
    """
    if reference_price <= 0:
        raise ValueError("reference_price must be positive.")
    if slippage_bps < 0:
        raise ValueError("slippage_bps cannot be negative.")

    norm_side = _normalize_side(side)
    slip_frac = slippage_bps / 10000.0

    if norm_side in BUY_SIDES:
        base_price = ask if (ask is not None and ask > 0) else reference_price
        exec_price = round(base_price * (1.0 + slip_frac), 2)
        per_share_slip = round(max(0.0, exec_price - reference_price), 4)
    else:
        base_price = bid if (bid is not None and bid > 0) else reference_price
        exec_price = round(base_price * (1.0 - slip_frac), 2)
        per_share_slip = round(max(0.0, reference_price - exec_price), 4)

    return exec_price, per_share_slip


def calculate_charges(product: str, side: str, qty: int, price: float) -> FeeBreakdown:
    """Calculate exact Indian NSE equity charges for a single order leg.

    Supports:
        - MIS (Equity Intraday): Discount brokerage min(₹20, 0.03%), STT 0.025% sell only,
          stamp duty 0.003% buy only, NSE txn 0.00322%, SEBI 0.0001%, IPFT 0.0001%,
          GST 18% on (brokerage + exchange_txn + sebi + ipft), zero DP charge.
        - CNC (Equity Delivery): ₹0 brokerage, STT 0.1% both sides, stamp duty 0.015% buy only,
          NSE txn 0.00307%, SEBI 0.0001%, IPFT 0.0001%, GST 18% on taxable components,
          DP charge ₹15.93 (₹13.50 + 18% GST) flat on sell side only.
    """
    norm_product = _normalize_product(product)
    norm_side = _normalize_side(side)

    if qty < 0:
        raise ValueError("qty cannot be negative.")
    if price < 0:
        raise ValueError("price cannot be negative.")

    if qty == 0 or price == 0:
        return FeeBreakdown(
            product=norm_product,
            side=norm_side,
            turnover=0.0,
            brokerage=0.0,
            stt=0.0,
            stamp_duty=0.0,
            exchange_txn=0.0,
            sebi_fee=0.0,
            ipft=0.0,
            gst=0.0,
            dp_charge=0.0,
            total_charges=0.0,
        )

    is_buy_leg = norm_side in BUY_SIDES
    turnover = qty * price

    sebi_fee = turnover * 0.000001
    ipft = turnover * 0.000001

    if norm_product == "MIS":
        brokerage = min(20.0, 0.0003 * turnover)
        stt = 0.0 if is_buy_leg else (0.00025 * turnover)
        stamp_duty = (0.00003 * turnover) if is_buy_leg else 0.0
        exchange_txn = 0.0000322 * turnover
        dp_charge = 0.0
    else:  # CNC
        brokerage = 0.0
        stt = 0.001 * turnover
        stamp_duty = (0.00015 * turnover) if is_buy_leg else 0.0
        exchange_txn = 0.0000307 * turnover
        dp_charge = 0.0 if is_buy_leg else 15.93

    gst = 0.18 * (brokerage + exchange_txn + sebi_fee + ipft)

    raw_total = brokerage + stt + stamp_duty + exchange_txn + sebi_fee + ipft + gst + dp_charge
    total_charges = round(raw_total, 2)

    return FeeBreakdown(
        product=norm_product,
        side=norm_side,
        turnover=round(turnover, 2),
        brokerage=round(brokerage, 4),
        stt=round(stt, 4),
        stamp_duty=round(stamp_duty, 4),
        exchange_txn=round(exchange_txn, 4),
        sebi_fee=round(sebi_fee, 4),
        ipft=round(ipft, 4),
        gst=round(gst, 4),
        dp_charge=round(dp_charge, 4),
        total_charges=total_charges,
    )


def estimate_round_trip_charges(
    product: str,
    qty: int,
    entry_price: float,
    exit_price: float | None = None,
    side: str = "BUY",
) -> float:
    """Estimate total round-trip charges (entry + exit leg) for planning and sizing."""
    if qty <= 0 or entry_price <= 0:
        return 0.0
    exit_px = entry_price if exit_price is None else exit_price
    norm_side = _normalize_side(side)
    if norm_side == "SHORT":
        entry_leg = calculate_charges(product, "SHORT", qty, entry_price)
        exit_leg = calculate_charges(product, "COVER", qty, exit_px)
    else:
        entry_leg = calculate_charges(product, "BUY", qty, entry_price)
        exit_leg = calculate_charges(product, "SELL", qty, exit_px)
    return round(entry_leg.total_charges + exit_leg.total_charges, 2)
