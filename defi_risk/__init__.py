"""DeFi risk module: contract security audit, flow sustainability, bonding-curve and launch checks.

Self-contained. Writes only to data/defi_risk.db and data/output/defi_risk_*.
Importing the package loads the repo-root .env (keys are never overridden).
Run the CLI with:  python -m defi_risk.cli --help
"""
from .env import load_env_file as _load_env_file

_load_env_file()
