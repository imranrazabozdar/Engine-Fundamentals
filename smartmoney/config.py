"""Central configuration: endpoints, universe, time windows, filters and paths."""
from pathlib import Path

INFO_URL = "https://api.hyperliquid.xyz/info"
LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"

# Markets to collect candles / funding / open interest for.
COINS = ["BTC", "ETH", "SOL", "HYPE", "SUI"]
INTERVALS = ["1h", "4h"]

# Research window (days). 3 years by default.
HISTORY_DAYS = 3 * 365

# --- Wallet pre-filter (leaderboard -> candidates) --------------------------
MIN_ACCOUNT_VALUE = 50_000          # USD
MAX_VOLUME_TO_EQUITY = 150          # 30d volume / account value; excludes MM / delta-neutral bots
CANDIDATE_WALLETS = 300             # number of candidates whose fills we pull (by all-time PnL)

# --- HFT early exit ----------------------------------------------------------
# If the first page of fills (2000 fills) spans less than this, the wallet is flagged is_hft.
HFT_MIN_SPAN_DAYS = 7

# --- Fill / funding pagination ----------------------------------------------
FILLS_PAGE_LIMIT = 2000    # the API returns at most 2000 fills per call
MAX_FILL_PAGES = 500       # safety cap per wallet
MAX_FUNDING_PAGES = 500

# --- Swing-trader gates and ranking -----------------------------------------
MIN_MEDIAN_HOLD_HOURS = 4
MIN_ROUND_TRIPS = 25
MIN_PROFIT_FACTOR = 1.4
TOP_N = 25

# Scale-independent ranking weights (percentile-based). Drawdown/Sharpe are
# reported but not used for ranking because historical equity is not public.
RANK_WEIGHTS = {
    "r_expectancy": 1.0,
    "profit_factor": 1.0,
    "consistency": 1.0,
}

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "smartmoney.sqlite"
PARQUET_DIR = DATA_DIR / "parquet"
OUTPUT_DIR = DATA_DIR / "output"

# Pause between info API calls (seconds) to stay under rate limits.
REQUEST_INTERVAL = 0.5
