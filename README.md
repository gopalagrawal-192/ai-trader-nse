# Virtual NSE AI Paper-Trading System (₹20,000)

An auditable, research-grade virtual paper-trading engine for **Indian Equities (NSE)** built around a **hybrid architecture**: deterministic Python handles market math, risk limits, slippage, and exact NSE statutory charges, while the AI handles catalyst research, Bull vs. Bear debate, and structured trade proposals.

> **Important:** Uses virtual money only (`data/trader.db`). No real capital or broker orders are connected.

---

## Python Command Alias (Windows)

Use the full Python 3.14 path (avoid bare `python` if it maps to the Windows Store stub):

```powershell
& "C:\Users\gopal\AppData\Local\Programs\Python\Python314\python.exe" run_trader.py status
```

---

## The 3-Task Daily Trading Routine (IST)

| Task Slot | Window (IST) | What the AI Does |
| :--- | :--- | :--- |
| **Task 1 — Open Scan & Entry** | 9:00 AM – 10:15 AM | Check overnight global/India cues, scan liquid NSE universe (`scan`), run web catalyst research + Bull/Bear debate (`log-research`), size valid setups (`size`), execute approved entries (`trade --task task1`) or explicitly `PASS`. |
| **Task 2 — Mid-Day Check & Risk** | 12:30 PM – 1:30 PM | Refresh quotes (`fetch-quote` / `set-quote`), check stop-loss & target triggers (`check-stops --execute`), review breaking news/filings, trail stops up on winners (`update-stop`), take rare high-conviction setup if slot open. |
| **Task 3 — Pre-Close & EOD Audit** | 3:05 PM – 3:45 PM | Square off any open intraday `MIS` positions before 3:15 PM IST, mark all positions to close, record Nifty 50 close, save daily snapshot & generate `reports/YYYY-MM-DD.md` (`eod --nifty <LEVEL>`). |

---

## Hard-Coded Risk Guardrails (LLM Cannot Override)

| Rule | Limit | Value at ₹20,000 |
| :--- | :--- | :--- |
| Max Risk Per Trade | 1.5% of equity | ₹300 |
| Daily Loss Kill-Switch | -2.5% of start-of-day equity | -₹500 (blocks new entries; allows exits) |
| Max Open Positions | 2 simultaneous | Prevents DP & fee fragmentation |
| Max New Entries / Day | 3 entries | Prevents LLM churn/overtrading |
| Max Single Position | 60% of equity | ₹12,000 |
| Min Reward : Risk Ratio | 1.5 : 1 | Mandatory SL & Target on every entry |
| Retail Short-Selling | `MIS` intraday only | Delivery (`CNC`) shorts rejected |
| Simulated Slippage | 8 bps (0.08%) | Plus Bid/Ask spread when supplied |

### Exact Indian Statutory Fees Modeled (`trader/fees.py`)
- **MIS (Intraday):** Brokerage `min(₹20, 0.03%)`, STT `0.025%` sell-side only, Stamp Duty `0.003%` buy-side only, NSE Txn `0.00322%`, SEBI `0.0001%`, IPFT `0.0001%`, GST `18%` on brokerage + exchange + SEBI + IPFT.
- **CNC (Delivery):** ₹0 brokerage, STT `0.1%` both sides, Stamp Duty `0.015%` buy-side only, NSE Txn `0.00307%`, SEBI `0.0001%`, IPFT `0.0001%`, GST `18%` on taxable fees, DP charge **₹15.93** (₹13.50 + 18% GST) on sell-side only.

---

## Key CLI Commands

```powershell
$PY = "C:\Users\gopal\AppData\Local\Programs\Python\Python314\python.exe"

# Initialize / check wallet
& $PY run_trader.py init
& $PY run_trader.py status

# Cache or fetch quotes
& $PY run_trader.py fetch-quote RELIANCE.NS
& $PY run_trader.py set-quote RELIANCE.NS 2500.0 --bid 2499.5 --ask 2500.5 --source web_search

# Scan universe & calculate risk-capped position size
& $PY run_trader.py scan --top 5
& $PY run_trader.py size RELIANCE.NS --entry 2500 --stop 2450 --product CNC

# Log research & execute orders
& $PY run_trader.py log-research --symbol RELIANCE.NS --verdict BUY --confidence 0.72 --bull "Strong volume breakout" --bear "Oil volatility"
& $PY run_trader.py trade --symbol RELIANCE.NS --side BUY --qty 4 --product CNC --price 2500 --stop 2450 --target 2600 --thesis "Breakout above EMA20" --task task1

# Manage stops & end-of-day audit
& $PY run_trader.py check-stops --execute
& $PY run_trader.py update-stop --symbol RELIANCE.NS --product CNC --side LONG --stop 2480
& $PY run_trader.py eod --nifty 24500.0 --notes "Day 1 disciplined execution"
& $PY run_trader.py history
```

---

## Promotion Gate (Paper → Real Money)

All 6 gates must show **PASS** before considering real capital:
1. **≥ 60 live trading days** recorded in `daily_snapshots`
2. **≥ 60 closed trades** recorded in `closed_trades`
3. **Net Profitable** (> ₹0.00 after all statutory fees & slippage)
4. **Annualized Sharpe Ratio > 1.0** (over 6.5% risk-free rate)
5. **Profit Factor > 1.3**
6. **Maximum Drawdown < 10.0%**
