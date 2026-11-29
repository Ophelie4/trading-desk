"""🛡️ Risk — sizes the trade and enforces the desk's limits before the
sceptic ever sees it."""
from __future__ import annotations

import math

from ..util import money, parse_hhmm, pnl

AGENT = "risk"


def equity(cfg, state) -> float:
    return float(cfg["desk"]["paper_account"]) + float(state.get("realized_total", 0))


def today_pnl(ctx) -> float:
    d = ctx.now_et.date().isoformat()
    return sum(p.get("realized_pnl", 0) for p in ctx.state["positions"]
               if p["status"] == "closed" and p.get("closed_et_date") == d)


def trades_today(ctx) -> int:
    d = ctx.now_et.date().isoformat()
    return sum(1 for p in ctx.state["positions"] if p.get("opened_et_date") == d and p["status"] != "cancelled")


def review(ctx, c: dict, plan: dict, regime: str) -> dict:
    eq = getattr(ctx, "broker_equity", None) or equity(ctx.cfg, ctx.state)
    res = evaluate(ctx.cfg, c["market"], plan, regime, eq,
                   open_count=sum(1 for p in ctx.state["positions"] if p["status"] in ("open", "pending")),
                   trades_today=trades_today(ctx), pnl_today=today_pnl(ctx), now_et=ctx.now_et)
    _post(ctx, c, res)
    return res


def evaluate(cfg, market, plan, regime, eq, open_count, trades_today, pnl_today, now_et) -> dict:
    r = cfg["risk"]
    reasons, verdict = [], "approve"

    def reject(msg):
        nonlocal verdict
        verdict = "reject"
        reasons.append(msg)

    if plan["side"] == "short" and not r.get("allow_shorts", False):
        reject("desk is long-only (allow_shorts is off)")
    if pnl_today <= -eq * r["daily_loss_limit_pct"] / 100:
        reject(f"daily loss limit hit ({pnl(pnl_today)} today) — desk is done for the day")
    if open_count >= r["max_open_positions"]:
        reject(f"already {open_count} open/pending positions (max {r['max_open_positions']})")
    if trades_today >= r["max_trades_per_day"]:
        reject(f"{trades_today} trades today (max {r['max_trades_per_day']})")
    if market == "stocks" and now_et.time() >= parse_hhmm(cfg["stocks"]["no_new_entries_after"]):
        reject(f"too late in the session (no new stock entries after {cfg['stocks']['no_new_entries_after']} ET)")
    if 0 < plan["room_r"] < 1.0:
        reject(f"only {plan['room_r']:.1f}R of room before the day's extreme — reward doesn't pay for the risk")

    risk_dollars = eq * r["risk_per_trade_pct"] / 100
    qty = risk_dollars / plan["risk_per_unit"]
    cap = eq * r["max_position_pct"] / 100
    if qty * plan["entry"] > cap:
        qty = cap / plan["entry"]
        reasons.append(f"size capped at {r['max_position_pct']}% of the account")
    hostile = (regime == "risk-off" and plan["side"] == "long") or (regime == "risk-on" and plan["side"] == "short")
    if hostile:
        qty /= 2
        reasons.append(f"{regime} tape, so half size")
    if market == "stocks" and math.floor(qty) >= 1:
        qty = math.floor(qty)
    elif market == "stocks" and not r.get("fractional_stocks", True):
        qty = 0
    else:
        qty = math.floor(qty * 1e6) / 1e6
    if qty <= 0 or qty * plan["entry"] < 1:
        reject("position would be under $1 — too small for the account size")
    if verdict == "reject":
        reasons = [x for x in reasons if not x.startswith(("size capped", "risk-off tape", "risk-on tape"))]
    elif reasons:
        verdict = "approve_reduced"
    return {"verdict": verdict, "qty": qty, "dollar_risk": qty * plan["risk_per_unit"],
            "position_value": qty * plan["entry"], "equity": eq, "reasons": reasons}


def _post(ctx, c, res):
    unit = "sh" if c["market"] == "stocks" else "coins"
    if res["verdict"] == "reject":
        msg = f"**{c['symbol']}** ❌ not approved: " + "; ".join(res["reasons"]) + "."
    else:
        q = f"{res['qty']:g}"
        msg = (f"**{c['symbol']}** ✅ approved{' (reduced)' if res['verdict'] == 'approve_reduced' else ''}: "
               f"{q} {unit} ≈ {money(res['position_value'])}, risking {money(res['dollar_risk'])} "
               f"of {money(res['equity'])} equity.")
        if res["reasons"]:
            msg += " " + "; ".join(res["reasons"]).capitalize() + "."
    ctx.chat.post(AGENT, msg)
