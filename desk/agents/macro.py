"""🌍 Macro — reads the overall market mood (indexes, VIX, yields, dollar,
Bitcoin) so the desk knows whether the tide is with it or against it."""
from __future__ import annotations

import json

from ..data import MACRO_SYMBOLS
from ..indicators import crypto_volume_stats
from ..util import pct

AGENT = "macro"

BRIEF_SYSTEM = """You write the pre-market briefing for a small day-trading desk. In 3-5 short
lines: what is driving markets today, any scheduled events named in the headlines (earnings,
Fed speakers, economic data), and the overall tone. Use ONLY the numbers and headlines given.
No predictions, no advice. Plain text, no headings."""


def snapshot(ctx) -> dict:
    daily = ctx.data.daily(list(MACRO_SYMBOLS))
    vals = {}
    for s, df in daily.items():
        if len(df) >= 2:
            last, prev = float(df.Close.iloc[-1]), float(df.Close.iloc[-2])
            vals[s] = {"last": last, "chg": (last / prev - 1) * 100}
    btc = ctx.bars.get("BTC-USD")
    if btc is not None:
        st = crypto_volume_stats(btc)
        if st:
            vals["BTC-USD"] = {"last": st["price"], "chg": st["move_pct"]}

    spy, vix = vals.get("SPY", {}).get("chg"), vals.get("^VIX", {})
    if spy is None:
        s_reg = "neutral"
    elif spy <= -1 or vix.get("last", 0) >= 25 or vix.get("chg", 0) >= 10:
        s_reg = "risk-off"
    elif spy >= 0.5 and vix.get("chg", 0) <= 0:
        s_reg = "risk-on"
    else:
        s_reg = "neutral"
    b = vals.get("BTC-USD", {}).get("chg")
    c_reg = "neutral" if b is None else "risk-off" if b <= -3 else "risk-on" if b >= 2 else "neutral"
    return {"values": vals, "stocks": {"regime": s_reg}, "crypto": {"regime": c_reg}}


def tape_line(vals: dict) -> str:
    parts = []
    for s, label in MACRO_SYMBOLS.items():
        v = vals.get(s)
        if not v:
            continue
        if s == "^TNX":
            parts.append(f"{label} {v['last']:.2f}%")
        elif s == "^VIX":
            parts.append(f"{label} {v['last']:.1f} ({pct(v['chg'])})")
        else:
            parts.append(f"{label} {pct(v['chg'])}")
    return " · ".join(parts)


def run(ctx, snap: dict):
    flags, today = ctx.state["flags"], ctx.now_et.date().isoformat()
    line = tape_line(snap["values"])
    s_reg, c_reg = snap["stocks"]["regime"], snap["crypto"]["regime"]
    stocks_on = "stocks" in ctx.cfg["desk"]["markets"]
    crypto_on = "crypto" in ctx.cfg["desk"]["markets"]

    if stocks_on and ctx.session["stocks"] == "premarket" and flags.get("premarket") != today:
        flags["premarket"] = today
        heads = ctx.data.headlines("stock market today", ctx.now)[:6]
        if crypto_on:
            heads += ctx.data.headlines("crypto market", ctx.now)[:3]
        brief = None
        if heads and ctx.ai.available():
            brief = ctx.ai.text("macro_model", BRIEF_SYSTEM, json.dumps(
                {"numbers": line, "headlines": [h["title"] for h in heads]}), 350)
        if not brief:
            brief = "\n".join(f"› {h['title']}" + (f" — {h['source']}" if h.get("source") else "")
                              for h in heads[:4]) or "No headlines pulled."
        ctx.chat.post(AGENT, f"☕ **Pre-market briefing — {ctx.now_et:%a %b %-d}**\n{line}\n"
                             f"Stocks tape leaning **{s_reg}**"
                             + (f", crypto **{c_reg}**" if crypto_on else "") + f".\n\n{brief}")
        flags["stocks_regime"], flags["crypto_regime"] = s_reg, c_reg
        return

    if stocks_on and ctx.session["stocks"] == "live":
        if flags.get("open_bell") != today:
            flags["open_bell"] = today
            ctx.chat.post(AGENT, f"🔔 **Market's open.** {line}\nTape: **{s_reg}**. Desk is live on stocks"
                                 + (" and crypto." if crypto_on else "."))
            flags["stocks_regime"] = s_reg
        elif flags.get("stocks_regime") != s_reg:
            ctx.chat.post(AGENT, f"Heads up — stock tape flipped from {flags.get('stocks_regime')} to "
                                 f"**{s_reg}**. {line}")
            flags["stocks_regime"] = s_reg

    if crypto_on and flags.get("crypto_regime") != c_reg:
        if flags.get("crypto_regime") is not None:
            btc = snap["values"].get("BTC-USD", {}).get("chg")
            ctx.chat.post(AGENT, f"Crypto tape flipped from {flags['crypto_regime']} to **{c_reg}**"
                                 + (f" (Bitcoin {pct(btc)} over 24h)." if btc is not None else "."))
        flags["crypto_regime"] = c_reg
