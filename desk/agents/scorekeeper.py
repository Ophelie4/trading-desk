"""📒 Scorekeeper — paper-trades every BUY call, follows it bar by bar to its
stop or targets, and grades the desk so you can see if it has any edge."""
from __future__ import annotations

import math
from datetime import timedelta

from ..util import from_iso, iso, money, parse_hhmm, pnl, to_et
from . import levels

AGENT = "scorekeeper"


# ───────────────────────── recording calls ─────────────────────────

def record(ctx, c: dict, verdict: dict, plan: dict, risk: dict):
    st, sym, v = ctx.state, c["symbol"], verdict["verdict"]
    st["calls"].append({"at": iso(ctx.now), "symbol": sym, "market": c["market"], "verdict": v,
                        "price": c["price"], "side": plan["side"]})
    st["last_analyzed"][sym] = {"at": iso(ctx.now), "rvol": c["rvol"]}
    if v == "WAIT":
        mins = ctx.cfg["risk"]["wait_minutes"] * (2 if c["market"] == "crypto" else 1)
        st["wait_list"][sym] = {"market": c["market"], "side": plan["side"], "wait_for": verdict.get("wait_for"),
                                "until": iso(ctx.now + timedelta(minutes=mins))}
        return
    st["wait_list"].pop(sym, None)
    if v != "BUY":
        return
    last_ts = c["df"].index[-1].to_pydatetime()
    pos = {
        "id": f"{sym}-{ctx.now:%Y%m%d%H%M}", "symbol": sym, "market": c["market"], "side": plan["side"],
        "entry_type": plan["entry_type"], "entry": plan["entry"], "stop": plan["stop"],
        "initial_stop": plan["stop"], "t1": plan["t1"], "t2": plan["t2"], "qty": risk["qty"],
        "initial_qty": risk["qty"], "risk_per_unit": plan["risk_per_unit"],
        "status": "open" if plan["entry_type"] == "market" else "pending",
        "created_at": iso(ctx.now), "filled_at": iso(ctx.now) if plan["entry_type"] == "market" else None,
        "last_checked": iso(last_ts), "partial_done": False, "fills": [], "realized_pnl": 0.0,
        "opened_et_date": ctx.now_et.date().isoformat(),
    }
    st["positions"].append(pos)
    broker = getattr(ctx, "broker", None)
    if broker and broker.enabled:
        broker.place(pos)
    unit = "sh" if c["market"] == "stocks" else "coins"
    how = "filled" if pos["status"] == "open" else "working a limit order"
    ctx.chat.post(AGENT, f"Logged paper **{plan['side']} {sym}** {risk['qty']:g} {unit} — {how}. "
                         f"{levels.describe(plan)}. Open positions: "
                         f"{sum(1 for p in st['positions'] if p['status'] in ('open', 'pending'))}.")


# ───────────────────────── following positions ─────────────────────────

def _fill(ctx, p, price, qty, why, events):
    sgn = 1 if p["side"] == "long" else -1
    gain = sgn * (price - p["entry"]) * qty
    p["fills"].append({"price": price, "qty": qty, "why": why, "at": iso(ctx.now)})
    p["realized_pnl"] = p.get("realized_pnl", 0) + gain
    p["qty"] = round(p["qty"] - qty, 6)
    ctx.state["realized_total"] = ctx.state.get("realized_total", 0) + gain
    if p["qty"] <= 1e-9:
        p["status"] = "closed"
        p["closed_at"] = iso(ctx.now)
        p["closed_et_date"] = ctx.now_et.date().isoformat()
        p["r_multiple"] = p["realized_pnl"] / (p["risk_per_unit"] * p["initial_qty"])
        icon = "✅" if p["realized_pnl"] > 0 else "➖" if abs(p["r_multiple"]) < 0.05 else "❌"
        events.append(f"{icon} **{p['symbol']}** {why} at {money(price)} — closed "
                      f"{p['r_multiple']:+.2f}R ({pnl(p['realized_pnl'])})")
        broker = getattr(ctx, "broker", None)
        if broker:
            broker.close(p, why)
    else:
        events.append(f"✅ **{p['symbol']}** {why} at {money(price)} — took half "
                      f"({pnl(gain)}), stop moved to breakeven {money(p['entry'])}")


def _half(p):
    if p["market"] == "stocks" and float(p["qty"]).is_integer():
        h = math.floor(p["qty"] / 2)
        return h if h > 0 else p["qty"]
    return round(p["qty"] / 2, 6)


def step_bar(ctx, p, bar, events):
    """Advance one position through one 5-minute bar. Stop is checked first (conservative)."""
    sgn = 1 if p["side"] == "long" else -1
    adverse = bar["Low"] if sgn > 0 else bar["High"]
    favorable = bar["High"] if sgn > 0 else bar["Low"]
    if sgn * (adverse - p["stop"]) <= 0:
        why = "breakeven stop" if p["partial_done"] else "stopped out"
        _fill(ctx, p, p["stop"], p["qty"], why, events)
        return
    if not p["partial_done"] and sgn * (favorable - p["t1"]) >= 0:
        _fill(ctx, p, p["t1"], _half(p), "hit target 1", events)
        p["partial_done"] = True
        p["stop"] = p["entry"]
        if p["status"] == "closed":
            return
        broker = getattr(ctx, "broker", None)
        if broker:
            broker.on_target1(p)
    if p["partial_done"] and sgn * (favorable - p["t2"]) >= 0:
        _fill(ctx, p, p["t2"], p["qty"], "hit target 2", events)


def update(ctx) -> list[str]:
    events: list[str] = []
    cfg = ctx.cfg
    for p in ctx.state["positions"]:
        if p["status"] not in ("open", "pending"):
            continue
        df = ctx.bars.get(p["symbol"])
        if df is not None and len(df):
            since = from_iso(p["last_checked"])
            for ts, bar in df[df.index > since].iterrows():
                if p["status"] == "pending":
                    sgn = 1 if p["side"] == "long" else -1
                    touched = (bar["Low"] <= p["entry"]) if sgn > 0 else (bar["High"] >= p["entry"])
                    if touched:
                        p["status"], p["filled_at"] = "open", iso(ts.to_pydatetime())
                        events.append(f"🟢 **{p['symbol']}** limit filled at {money(p['entry'])}")
                        if getattr(ctx, "broker", None):
                            ctx.broker.on_filled(p)
                elif p["status"] == "open":
                    step_bar(ctx, p, bar, events)
                p["last_checked"] = iso(ts.to_pydatetime())
                if p["status"] == "closed":
                    break
            last_px = float(df.Close.iloc[-1])
        else:
            last_px = None

        if p["status"] == "pending":
            limit = cfg["risk"]["pending_entry_minutes"] * (2 if p["market"] == "crypto" else 1)
            if ctx.now - from_iso(p["created_at"]) > timedelta(minutes=limit):
                p["status"] = "cancelled"
                events.append(f"⌛ **{p['symbol']}** limit at {money(p['entry'])} never filled — cancelled")
                if getattr(ctx, "broker", None):
                    ctx.broker.cancel(p)
                continue
        if p["status"] != "open" or last_px is None:
            continue
        if p["market"] == "stocks":
            flat = parse_hhmm(cfg["stocks"]["flatten_at"])
            opened = to_et(from_iso(p["filled_at"] or p["created_at"])).date()
            if ctx.session["stocks"] != "live" or ctx.now_et.time() >= flat or opened < ctx.now_et.date():
                _fill(ctx, p, float(df.Close.iloc[-1]), p["qty"], "flattened into the close", events)
        else:
            if ctx.now - from_iso(p["filled_at"]) > timedelta(hours=cfg["crypto"]["max_hold_hours"]):
                _fill(ctx, p, last_px, p["qty"], f"time stop ({cfg['crypto']['max_hold_hours']}h)", events)
    # stock limit orders still pending after the session are cancelled too
    for p in ctx.state["positions"]:
        if p["status"] == "pending" and p["market"] == "stocks" and ctx.session["stocks"] != "live":
            p["status"] = "cancelled"
            events.append(f"⌛ **{p['symbol']}** limit cancelled at the close")
            if getattr(ctx, "broker", None):
                ctx.broker.cancel(p)
    if events:
        ctx.chat.post(AGENT, "\n".join(events))
    return events


# ───────────────────────── track record & recap ─────────────────────────

def track_record(state, n: int = 20) -> dict:
    closed = [p for p in state["positions"] if p["status"] == "closed"][-n:]
    if not closed:
        return {"closed_trades": 0, "note": "no history yet"}
    rs = [p.get("r_multiple", 0) for p in closed]
    wins = sum(1 for r in rs if r > 0.05)
    return {"closed_trades": len(closed), "win_rate_pct": round(100 * wins / len(closed)),
            "avg_r": round(sum(rs) / len(rs), 2), "total_r": round(sum(rs), 2),
            "last_5": [f"{p['symbol']} {p['side']} {p.get('r_multiple', 0):+.1f}R" for p in closed[-5:]]}


def recap(ctx):
    st, flags = ctx.state, ctx.state["flags"]
    today = ctx.now_et.date().isoformat()
    since = from_iso(flags["last_recap_at"]) if flags.get("last_recap_at") else ctx.now - timedelta(days=1)
    closed = [p for p in st["positions"] if p["status"] == "closed" and from_iso(p["closed_at"]) > since]
    calls = [c for c in st["calls"] if from_iso(c["at"]) > since]
    counts = {v: sum(1 for c in calls if c["verdict"] == v) for v in ("BUY", "WAIT", "SKIP")}
    eq = float(ctx.cfg["desk"]["paper_account"]) + st.get("realized_total", 0)
    start = float(ctx.cfg["desk"]["paper_account"])
    lines = [f"**Daily recap — {ctx.now_et:%a %b %-d}**",
             f"Calls: {len(calls)} (BUY {counts['BUY']} · WAIT {counts['WAIT']} · SKIP {counts['SKIP']})"]
    if closed:
        rs = [p["r_multiple"] for p in closed]
        total = sum(p["realized_pnl"] for p in closed)
        wins = sum(1 for r in rs if r > 0.05)
        lines.append(f"Closed trades: {len(closed)} — {wins} won, {len(closed) - wins} didn't · "
                     f"{sum(rs):+.2f}R · {pnl(total)}")
        for p in closed[:10]:
            lines.append(f"• {p['symbol']} {p['side']} {p['r_multiple']:+.2f}R ({pnl(p['realized_pnl'])}) — "
                         f"{p['fills'][-1]['why']}")
    else:
        lines.append("No paper trades closed.")
    still = [p for p in st["positions"] if p["status"] in ("open", "pending")]
    if still:
        lines.append("Still open: " + ", ".join(f"{p['symbol']} {p['side']}" for p in still))
    tr = track_record(st, 1000)
    lines.append(f"Paper equity {money(eq)} ({(eq / start - 1) * 100:+.1f}% since start)"
                 + (f" · all-time win rate {tr['win_rate_pct']}% over {tr['closed_trades']} trades, "
                    f"avg {tr['avg_r']:+.2f}R" if tr["closed_trades"] else ""))
    broker = getattr(ctx, "broker", None)
    acct = broker.account() if broker and broker.enabled else None
    if acct:
        eq_b, last_b = float(acct.get("equity", 0)), float(acct.get("last_equity", 0) or 0)
        lines.append(f"🏦 {broker.label}: equity {money(eq_b)}"
                     + (f" ({pnl(eq_b - last_b)} today)" if last_b else ""))
    ctx.chat.post(AGENT, "\n".join(lines))
    flags["recap"] = today
    flags["last_recap_at"] = iso(ctx.now)
