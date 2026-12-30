"""Configuration and hard-coded risk guardrails for the Virtual NSE AI Trader."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "trader.db"
REPORTS_DIR = BASE_DIR / "reports"

# Virtual starting capital (INR)
INITIAL_CAPITAL = 20000.0

# Hard-coded deterministic risk guardrails (cannot be overridden by LLM prompts)
MAX_RISK_PER_TRADE_PCT = 0.015       # 1.5% of current equity (₹300 at ₹20k)
MAX_DAILY_LOSS_PCT = 0.025           # 2.5% of start-of-day equity (₹500 kill-switch)
MAX_OPEN_POSITIONS = 2               # Prevents fee/DP fragmentation on ₹20k
MAX_NEW_ENTRIES_PER_DAY = 3          # Caps daily entries to avoid churn
MAX_SINGLE_POSITION_PCT = 0.60       # Max 60% of equity (₹12,000 at ₹20k) per symbol
MIN_REWARD_RISK_RATIO = 1.5          # Minimum Reward:Risk ratio on new entries

# Execution realism parameters
DEFAULT_SLIPPAGE_BPS = 8.0           # 0.08% simulated spread + inference latency
RISK_FREE_ANNUAL_RATE = 0.065        # 6.5% India T-bill / Liquid ETF baseline

# Benchmarks
BENCHMARK_SYMBOL = "^NSEI"           # Nifty 50 Index
VIX_SYMBOL = "^INDIAVIX"             # India VIX

# Liquid NSE equity & ETF universe (30 tickers)
NSE_UNIVERSE = [
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "ICICIBANK.NS",
    "INFY.NS",
    "SBIN.NS",
    "BHARTIARTL.NS",
    "ITC.NS",
    "LT.NS",
    "AXISBANK.NS",
    "KOTAKBANK.NS",
    "BAJFINANCE.NS",
    "SUNPHARMA.NS",
    "MARUTI.NS",
    "TITAN.NS",
    "TATASTEEL.NS",
    "NTPC.NS",
    "POWERGRID.NS",
    "M&M.NS",
    "HCLTECH.NS",
    "ULTRACEMCO.NS",
    "ADANIPORTS.NS",
    "COALINDIA.NS",
    "TRENT.NS",
    "BEL.NS",
    "HAL.NS",
    "DLF.NS",
    "INDIGO.NS",
    "JSWSTEEL.NS",
    "NIFTYBEES.NS",
]

# Promotion gate thresholds (paper -> real money readiness)
PROMOTION_MIN_DAYS = 60
PROMOTION_MIN_TRADES = 60
PROMOTION_MIN_SHARPE = 1.0
PROMOTION_MIN_PROFIT_FACTOR = 1.3
PROMOTION_MAX_DRAWDOWN_PCT = 10.0

TIMEZONE = "Asia/Kolkata"
