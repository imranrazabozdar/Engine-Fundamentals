"""Share cards: 1200x630 PNGs for high-risk pairs, for posting by the user.

Pillow only (already in the environment). Text is taken from the feed row, so
every card shows real data from the same run as the daily page.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1200, 630
BG, FG, MUTED = (15, 23, 42), (226, 232, 240), (148, 163, 184)
LEVEL_COLOUR = {"high": (248, 113, 113), "medium": (251, 191, 36), "low": (74, 222, 128)}
MAX_CARDS = 10


def _font(size: int, bold: bool = False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for path in (f"/usr/share/fonts/truetype/dejavu/{name}",
                 f"/usr/share/fonts/TTF/{name}"):
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def card_text(row: dict) -> dict:
    """The text on a card, built only from fields in the feed row."""
    addr = row.get("tokenAddress", "")
    short = addr[:8] + "…" + addr[-6:] if len(addr) > 16 else addr
    reasons = row.get("reasons") or []
    flags = "; ".join(reasons) or "no red flags found"
    outcome = (row.get("outcome") or "new").replace("_", " ")
    return {
        "verdict": f"{str(row.get('riskLevel', '')).upper()}  {row.get('riskScore', 0):.0f}/100",
        "chain": f"{row.get('chain', '').upper()} · {short}",
        "why": flags,
        "outcome": f"Outcome since first seen: {outcome}",
        "footer": "Not investment advice · imranrazabozdar.github.io/Engine-Fundamentals",
    }


def render_card(row: dict, path: Path) -> None:
    t = card_text(row)
    level = row.get("riskLevel", "low")
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 12], fill=LEVEL_COLOUR.get(level, MUTED))
    d.text((60, 60), t["verdict"], font=_font(96, True), fill=LEVEL_COLOUR.get(level, FG))
    d.text((60, 190), t["chain"], font=_font(38), fill=FG)
    y = 260
    for line in textwrap.wrap(t["why"], width=52)[:4]:
        d.text((60, y), line, font=_font(34), fill=FG)
        y += 48
    d.text((60, 470), t["outcome"], font=_font(34, True), fill=FG)
    d.text((60, H - 70), t["footer"], font=_font(24), fill=MUTED)
    img.save(path, "PNG", optimize=True)


def build_cards(rows: list[dict], out_dir: Path) -> list[str]:
    """Write up to MAX_CARDS cards for the highest-risk rows. Returns file names."""
    out_dir.mkdir(parents=True, exist_ok=True)
    picks = sorted((r for r in rows if r.get("riskLevel") == "high"),
                   key=lambda r: -(r.get("riskScore") or 0))[:MAX_CARDS]
    names = []
    for i, row in enumerate(picks, 1):
        name = f"card-{i:02d}.png"
        render_card(row, out_dir / name)
        names.append(name)
    return names
