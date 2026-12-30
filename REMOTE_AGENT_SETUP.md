# Laptop-Closed Setup — Antigravity Remote Agents

Follow this 5-step checklist to run your **₹20,000 Virtual NSE AI Trader** automatically in the cloud (**even when your laptop is shut and Antigravity is closed**).

> **Persistence Note:** `data/trader.db` and `reports/` are intentionally tracked in Git (see `.gitignore`) so every isolated cloud run reads the latest wallet state and commits the updated ledger and daily Markdown report back to your private GitHub repository.

---

## 5-Step Setup Checklist

### 1. Push This Folder to a Private GitHub Repository
Create a new **private** repository on GitHub named `ai-trader-nse` (empty, no README/.gitignore), then run from `c:\Users\gopal\PROTOTYPE FOLDER\AI Trader`:

```powershell
git remote add origin https://github.com/<YOUR_USERNAME>/ai-trader-nse.git
git push -u origin main
```

### 2. Create an Antigravity Remote Project
1. Open **[https://antigravity.google.com](https://antigravity.google.com)** (or in the Antigravity Desktop App, switch your workspace target from **This Computer → Remote**).
2. Click **Create Project**.
3. Click **Add Resource → GitHub**, authorize GitHub if prompted, and attach your private `ai-trader-nse` repository.

### 3. Enable Research Plugins (Optional)
If your Remote Project supports plugins, enable **Bigdata.com** for cited earnings, filings, and macro research. *(Even without it, live Yahoo Finance quotes + web search work automatically.)*

### 4. Create the 3 Weekday Scheduled Automations Inside the Remote Project
Add three scheduled automations inside your **Remote Project** using the exact schedules and copy-paste prompts below (all times in **Asia/Kolkata / IST**, Monday–Friday).

---

#### Automation 1 — AI Trader Task 1 (Open Scan & Entry)
- **Schedule:** `CRON_TZ=Asia/Kolkata 20 9 * * 1-5` *(9:20 AM IST, Mon–Fri)*
- **Prompt:**
```text
Run Task 1 (Open Scan & Entry) for the Virtual NSE AI Trader in this repository.
1. Pull latest state: `git pull --rebase`
2. Ensure Python dependencies: `python3 -c "import typer, pandas, requests, rich" || pip install -q -r requirements.txt`
3. Run `python3 run_trader.py status` to check cash, open positions, and daily kill-switch headroom.
4. Run `python3 run_trader.py scan --top 5`. (If Yahoo Finance is blocked/unavailable, gather top liquid NSE movers and Nifty 50 via Bigdata.com / web search and cache prices with `python3 run_trader.py set-quote <SYMBOL> <PRICE> --source web_search`.)
5. Research the top 2–3 setups using Bigdata.com (`bigdata_search`, `bigdata_company_tearsheet`, `bigdata_events_calendar`) and/or web search.
6. Log explicit Bull vs. Bear analysis for EVERY evaluated candidate via `python3 run_trader.py log-research --task task1 ...` (including `PASS` decisions).
7. Only if conviction is high and a clear catalyst exists, calculate position size with `python3 run_trader.py size ...` and execute via `python3 run_trader.py trade --task task1 ...` respecting all hard-coded risk rules (max 1.5% risk, R:R >= 1.5, max 2 open positions; prefer CNC for swing or MIS for intraday catalysts). On NSE market holidays or weak setups, explicitly PASS — never force a trade.
8. Persist changes back to GitHub:
   `git add data/trader.db reports/`
   If staged changes exist, run:
   `git commit -m "chore(task1): $(date -u +%F) open scan" && git push`
9. Return a concise summary of wallet state, research verdicts, and any executed/rejected orders.
```

---

#### Automation 2 — AI Trader Task 2 (Mid-Day Risk & Review)
- **Schedule:** `CRON_TZ=Asia/Kolkata 0 13 * * 1-5` *(1:00 PM IST, Mon–Fri)*
- **Prompt:**
```text
Run Task 2 (Mid-Day Risk & Review) for the Virtual NSE AI Trader in this repository.
1. Pull latest state: `git pull --rebase`
2. Ensure Python dependencies: `python3 -c "import typer, pandas, requests, rich" || pip install -q -r requirements.txt`
3. Run `python3 run_trader.py status` to inspect open positions and daily kill-switch status.
4. Refresh quotes for every open position and Nifty 50 (`^NSEI`) using `python3 run_trader.py fetch-quote <SYMBOL>` (or `set-quote` from verified web/Bigdata quotes if needed).
5. Run `python3 run_trader.py check-stops --execute --task task2` to enforce stop-losses and targets automatically.
6. Check Bigdata.com / web news for breaking corporate filings or macro shocks affecting open positions; trail stops up with `python3 run_trader.py update-stop ...` if solidly in profit, or exit early if the thesis broke.
7. Only if an open slot remains and an exceptional mid-day catalyst appears, log research (`log-research --task task2`) and execute (`trade --task task2`).
8. Persist changes back to GitHub:
   `git add data/trader.db reports/`
   If staged changes exist, run:
   `git commit -m "chore(task2): $(date -u +%F) midday review" && git push`
9. Return a concise mid-day status, stop/target action, and risk summary.
```

---

#### Automation 3 — AI Trader Task 3 (Pre-Close & EOD Audit)
- **Schedule:** `CRON_TZ=Asia/Kolkata 5 15 * * 1-5` *(3:05 PM IST, Mon–Fri)*
- **Prompt:**
```text
Run Task 3 (Pre-Close & EOD Audit) for the Virtual NSE AI Trader in this repository.
1. Pull latest state: `git pull --rebase`
2. Ensure Python dependencies: `python3 -c "import typer, pandas, requests, rich" || pip install -q -r requirements.txt`
3. Run `python3 run_trader.py status` and refresh closing/pre-close quotes for all open positions and Nifty 50 (`^NSEI`).
4. Square off ANY open `MIS` intraday positions immediately via `python3 run_trader.py trade --task task3 --exit-reason MIS_EOD_SQUAREOFF` (before the 3:15 PM IST cutoff).
5. Run `python3 run_trader.py check-stops --execute --task task3` on any remaining CNC swing positions.
6. Run `python3 run_trader.py eod --nifty <NIFTY_50_LEVEL> --notes "<brief lesson/summary>"` to save today's snapshot and write `reports/YYYY-MM-DD.md`.
7. Persist changes back to GitHub:
   `git add data/trader.db reports/`
   If staged changes exist, run:
   `git commit -m "chore(task3): $(date -u +%F) eod audit" && git push`
8. Return a concise EOD summary with Total Equity, Day P&L, Alpha vs. Nifty 50, fees paid, and link/reference to today's report.
```

---

### 5. Keep Local Desktop Automations Disabled
Once your 3 **Remote** automations are active, leave the 3 local desktop automations **disabled** so your laptop and the cloud never write conflicting commits to `data/trader.db`.

You can monitor your virtual portfolio anytime—even with your laptop shut—from:
- **[antigravity.google.com](https://antigravity.google.com)**
- The **Antigravity Mobile app**
- Your GitHub repository's **`reports/YYYY-MM-DD.md`** journal files
