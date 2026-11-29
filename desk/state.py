"""The desk's memory between runs: paper positions, the WAIT list, what was
already discussed, and the score. Saved as JSON and committed back to the repo
by the GitHub Action, so you can also read it there."""
from __future__ import annotations

import json
from pathlib import Path

from .util import ROOT

STATE_PATH = ROOT / "state" / "desk_state.json"


def empty_state() -> dict:
    return {
        "positions": [],        # paper trades: pending / open / closed
        "wait_list": {},        # symbol -> {market, side, until, wait_for}
        "last_analyzed": {},    # symbol -> {at, rvol}
        "calls": [],            # every BUY / WAIT / SKIP the sceptic made
        "realized_total": 0.0,  # paper P&L since the desk started
        "flags": {},            # once-a-day posts already sent, last regimes, heartbeat
    }


def load_state(path: Path = STATE_PATH) -> dict:
    if path.exists():
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        base = empty_state()
        base.update(st)
        return base
    return empty_state()


def save_state(st: dict, path: Path = STATE_PATH):
    st["calls"] = st["calls"][-500:]
    closed = [p for p in st["positions"] if p["status"] in ("closed", "cancelled")]
    live = [p for p in st["positions"] if p["status"] not in ("closed", "cancelled")]
    st["positions"] = closed[-300:] + live
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, default=str)
    tmp.replace(path)
