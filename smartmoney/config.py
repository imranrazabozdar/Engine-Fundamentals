"""Central configuration: endpoints, universe, time windows and paths."""
from pathlib import Path

INFO_URL = "https://api.hyperliquid.xyz/info"
LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"

# Markets to collect candles / funding / open interest for.
COINS = ["BTC", "ETH", "SOL", "HYPE", "SUI"]
INTERVALS = ["1h", "4h"]

# Research window (days). 3 years by default.
HISTORY_DAYS = 3 * 365

# Wallet selection and ranking
TOP_WALLETS = 200          # leaderboard wallets (by all-time PnL) whose fills we fetch
SWING_MIN_HOLD_HOURS = 4   # keep traders whose average holding time exceeds this
TOP_N = 20                 # output size of the ranking
FILLS_PAGE_LIMIT = 2000    # the API returns at most 2000 fills per call
MAX_FILL_PAGES = 500       # safety cap per wallet

# Ranking weights (equal by default). Keys must match columns in ranking.py.
RANK_WEIGHTS = {
    "sharpe": 1.0,
    "max_drawdown_pct": 1.0,   # lower is better
    "consistency": 1.0,
    "trade_count": 1.0,
    "avg_hold_hours": 0.5,
}

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "smartmoney.sqlite"
PARQUET_DIR = DATA_DIR / "parquet"
OUTPUT_DIR = DATA_DIR / "output"

# Pause between info API calls (seconds) to stay under rate limits.
REQUEST_INTERVAL = 0.25
