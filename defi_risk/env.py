"""Shared .env loader (pure Python, no python-dotenv).

Loaded automatically when the package is imported (see defi_risk/__init__.py) and again by
the CLI, so library and command-line use behave the same way.
"""
from __future__ import annotations

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def load_env_file(path: Path | str = ENV_FILE) -> int:
    """Load KEY=VALUE lines into os.environ without overriding existing values.

    Blank lines and '#' comments are skipped, an optional leading 'export ' is ignored, and
    matching single or double quotes around a value are removed. Returns the number of
    variables newly set.
    """
    path = Path(path)
    if not path.is_file():
        return 0
    loaded = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ.setdefault(key, value)
            loaded += 1
    return loaded
