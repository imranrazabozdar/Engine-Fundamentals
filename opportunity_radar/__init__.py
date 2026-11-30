"""Day-1 global launch radar: zero-key collectors, rule-based scoring, SQLite dedup.

Loads the repo-root .env on import, using the same loader as defi_risk.
Run:  python -m opportunity_radar.cli scan --min-score 60
"""
from defi_risk.env import load_env_file as _load_env_file

_load_env_file()
