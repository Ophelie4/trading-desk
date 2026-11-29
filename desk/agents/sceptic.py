"""🤨 Sceptic — pushes back on every trade, then gives the desk the final
call: BUY, WAIT or SKIP."""
from __future__ import annotations

import json

from ..chat import COLORS
from ..util import money
from . import levels

AGENT = "sceptic"

SYSTEM = """You are the sceptic on a small day-trading desk. Every other seat wants to trade;
your job is to find what is wrong with the idea before any money is at risk.
Assume most volume spikes are noise and most chases lose. Push back hard and specifically:
stale or missing news, a chart that disagrees, entries that chase, targets with no room,
a hostile market tape, a desk that has been losing on this kind of setup.
Then give exactly one verdict:
- BUY: the story, chart, levels and risk all line up and you can't find a serious hole.
- WAIT: it could work but needs a specific trigger first (name a price or condition).
- SKIP: not worth it.
Default to SKIP when unsure. Never BUY if risk did not approve.
JSON keys: "verdict" (BUY/WAIT/SKIP), "pushback" (2-4 short, specific objections),
"reason" (one sentence to the desk), "wait_for" (trigger for WAIT, else null),
"confidence" (0-100)."""


def decide(ctx, c: dict, news: dict, chart: dict, plan: dict, risk: dict, macro: dict, record: dict) -> dict:
    if risk["verdict"] == "reject":
        res = {"verdict": "SKIP", "pushback": risk["reasons"][:3],
               "reason": "Risk already said no, nothing to argue about.", "wait_for": None, "confidence": 90}
    else:
        res = None
        if ctx.ai.available():
            dossier = {
                "symbol": c["symbol"], "market": c["market"], "move_pct": round(c["move_pct"], 2),
                "relative_volume": round(c["rvol"], 1), "last_15m_volume_vs_normal": round(c["spike"], 1),
                "rechecking_from_wait_list": c.get("on_wait", False),
                "previous_wait_trigger": (c.get("wait") or {}).get("wait_for"),
                "news": {k: news.get(k) for k in ("why", "catalyst", "sentiment", "fresh", "confidence")},
                "chart": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in chart.items()},
                "plan": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in plan.items()},
                "risk": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in risk.items()},
                "market_tape": macro.get(c["market"], {}),
                "desk_track_record": record,
                "time_et": ctx.now_et.strftime("%a %H:%M"),
            }
            res = ctx.ai.json("sceptic_model", SYSTEM, json.dumps(dossier, default=str), 500)
        if not res or str(res.get("verdict", "")).upper() not in ("BUY", "WAIT", "SKIP"):
            res = rules(c, news, chart, plan, macro)
    res["verdict"] = str(res["verdict"]).upper()
    if res["verdict"] == "BUY" and risk["verdict"] == "reject":
        res["verdict"] = "SKIP"
    if res["verdict"] == "WAIT" and not res.get("wait_for"):
        res["wait_for"] = f"a pullback toward {money(chart['vwap'])} that holds"
    res.setdefault("pushback", [])
    _post(ctx, c, res, plan, risk)
    return res


def rules(c, news, chart, plan, macro) -> dict:
    """Fallback when there's no AI: a points system that leans towards SKIP."""
    sgn = 1 if plan["side"] == "long" else -1
    pts, push = 0, []
    if news.get("catalyst") not in (None, "none") and news.get("fresh"):
        pts += 1
    else:
        push.append("no fresh news explains this — could be noise or someone else's exit")
    tone = news.get("sentiment")
    if (tone == "bullish" and sgn > 0) or (tone == "bearish" and sgn < 0):
        pts += 1
    elif tone in ("bullish", "bearish"):
        push.append(f"headlines read {tone}, which fights a {plan['side']}")
    if chart["score"] * sgn >= 2:
        pts += 1
    else:
        push.append(f"chart is {chart['bias']} — not a clean {plan['side']}")
    if c["rvol"] >= 3:
        pts += 1
    else:
        push.append(f"volume is {c['rvol']:.1f}× normal — unusual, not exceptional")
    regime = macro.get(c["market"], {}).get("regime", "neutral")
    if (regime == "risk-on" and sgn > 0) or (regime == "risk-off" and sgn < 0):
        pts += 1
    elif regime != "neutral":
        push.append(f"market tape is {regime}")
    if chart["extended"]:
        push.append("price is stretched — buying here is chasing")
        return {"verdict": "WAIT", "pushback": push[:4], "reason": "Good story maybe, bad price. Let it come back.",
                "wait_for": f"pullback toward {money(plan['entry'])}", "confidence": 55}
    if pts >= 4:
        return {"verdict": "BUY", "pushback": push[:3] or ["can't find a serious hole — size stays small anyway"],
                "reason": "Story, chart and volume line up. Take it at the planned size, honor the stop.",
                "wait_for": None, "confidence": 60}
    if pts == 3:
        return {"verdict": "WAIT", "pushback": push[:4], "reason": "Not convinced yet.",
                "wait_for": f"a 5-minute close above {money(chart['swing_high'])}" if sgn > 0
                else f"a 5-minute close below {money(chart['swing_low'])}", "confidence": 45}
    return {"verdict": "SKIP", "pushback": push[:4], "reason": "Too many holes. Pass.",
            "wait_for": None, "confidence": 65}


def _post(ctx, c, res, plan, risk):
    v = res["verdict"]
    desc = "\n".join(f"• {p}" for p in res["pushback"][:4])
    desc += f"\n\n**{res.get('reason', '')}**"
    fields = []
    if v == "BUY":
        unit = "sh" if c["market"] == "stocks" else "coins"
        fields.append({"name": "Plan", "value": f"{risk['qty']:g} {unit} — {levels.describe(plan)}"})
    if v == "WAIT" and res.get("wait_for"):
        fields.append({"name": "Waiting for", "value": str(res["wait_for"])[:1000]})
    if res.get("confidence") is not None:
        fields.append({"name": "Confidence", "value": f"{res['confidence']}%", "inline": True})
    embed = {"title": f"{v} — {c['symbol']}", "description": desc[:4000], "color": COLORS[v], "fields": fields}
    ping = v == "BUY" and ctx.cfg.get("discord", {}).get("ping_on_buy", False)
    ctx.chat.post(AGENT, "", embed=embed, ping=ping)
