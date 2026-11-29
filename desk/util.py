"""Small helpers: config loading, time, number formatting."""
from __future__ import annotations

import math
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")


def load_config(path: str | None = None) -> dict:
    p = Path(path) if path else ROOT / "config.yaml"
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_et(dt: datetime) -> datetime:
    return dt.astimezone(ET)


def parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def decimals_for(price: float) -> int:
    a = abs(price)
    if a >= 1:
        return 2
    if a >= 0.01:
        return 4
    return 6


def rp(price: float) -> float:
    """Round a price to a sensible number of decimals."""
    return round(float(price), decimals_for(price))


def money(x: float | None) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    d = decimals_for(x)
    return f"${x:,.{d}f}" if x >= 0 else f"-${abs(x):,.{d}f}"


def pnl(x: float) -> str:
    return f"+${x:,.2f}" if x >= 0 else f"-${abs(x):,.2f}"


def pct(x: float) -> str:
    return f"{x:+.1f}%"


def mult(x: float) -> str:
    return "—" if x is None or math.isnan(x) else f"{x:.1f}×"


def minutes_ago(dt: datetime, now: datetime) -> str:
    m = int((now - dt).total_seconds() // 60)
    if m < 60:
        return f"{max(m, 0)}m ago"
    if m < 60 * 48:
        return f"{m // 60}h ago"
    return f"{m // 1440}d ago"


def base_symbol(sym: str) -> str:
    return sym.split("-")[0]
