"""📡 Scanner — sweeps the market for weird volume and hands the best few
tickers to the rest of the desk."""
from __future__ import annotations

import math
from datetime import timedelta

from ..indicators import crypto_volume_stats, stock_volume_stats
from ..util import from_iso, mult, money, pct

AGENT = "scanner"


def scan(ctx, market: str) -> tuple[list[dict], list[dict]]:
    """Returns (everything flagged, the candidates sent to the desk)."""
    cfg, sc = ctx.cfg, ctx.cfg["scanner"]
    mcfg = cfg[market]
    held = {p["symbol"] for p in ctx.state["positions"] if p["status"] in ("open", "pending")}
    waiting = {s: w for s, w in ctx.state["wait_list"].items()
               if w["market"] == market and from_iso(w["until"]) > ctx.now}

    flagged = []
    for sym, df in ctx.bars.items():
        if (market == "crypto") != sym.endswith("-USD"):
            continue
        if market == "crypto":
            if ctx.now - df.index[-1].to_pydatetime() > timedelta(minutes=40):
                continue  # stale feed
            st = crypto_volume_stats(df)
        else:
            st = stock_volume_stats(df, ctx.now_et.date())
        if not st:
            continue
        if market == "stocks" and st["price"] < mcfg.get("min_price", 0):
            continue
        if st["avg_dollar_volume"] < mcfg.get("min_avg_dollar_volume", 0):
            continue
        rv = st["rvol"] if not math.isnan(st["rvol"]) else 0
        sp = st["spike"] if not math.isnan(st["spike"]) else 0
        unusual = rv >= sc["rvol_threshold"] or sp >= sc["spike_threshold"]
        moved = abs(st["move_pct"]) >= sc["min_move_pct"]
        on_wait = sym in waiting
        if not ((unusual and moved) or on_wait):
            continue
        score = max(rv, sp * 0.7) * (1 + abs(st["move_pct"]) / 5) + (5 if on_wait else 0)
        flagged.append({"symbol": sym, "market": market, "df": df, "score": score,
                        "on_wait": on_wait, "wait": waiting.get(sym), **st})

    flagged.sort(key=lambda c: c["score"], reverse=True)
    chosen = []
    for c in flagged:
        if c["symbol"] in held:
            c["skip_reason"] = "already holding"
            continue
        prev = ctx.state["last_analyzed"].get(c["symbol"])
        if prev and not c["on_wait"]:
            fresh = ctx.now - from_iso(prev["at"]) < timedelta(minutes=sc["reanalyze_after_minutes"])
            if fresh and c["rvol"] < 1.5 * prev.get("rvol", 0):
                c["skip_reason"] = "discussed recently"
                continue
        if len(chosen) < sc["max_candidates"]:
            chosen.append(c)
    return flagged, chosen


def post(ctx, market: str, flagged: list[dict], chosen: list[dict]):
    if not flagged:
        return
    label = "Stocks" if market == "stocks" else "Crypto"
    when = ctx.now_et.strftime("%-I:%M %p ET")
    chosen_syms = {c["symbol"] for c in chosen}
    lines = [f"**{label} — unusual volume** ({when})"]
    for c in flagged[:8]:
        tag = ("→ **sending to the desk**" if c["symbol"] in chosen_syms
               else f"({c.get('skip_reason', 'lower priority')})")
        if c["on_wait"] and c["symbol"] in chosen_syms:
            tag = "→ **re-check from the WAIT list**"
        lines.append(f"• **{c['symbol']}** {money(c['price'])} {pct(c['move_pct'])} · "
                     f"volume {mult(c['rvol'])} normal · last 15m {mult(c['spike'])} {tag}")
    if len(flagged) > 8:
        lines.append(f"…and {len(flagged) - 8} more.")
    ctx.chat.post(AGENT, "\n".join(lines))
