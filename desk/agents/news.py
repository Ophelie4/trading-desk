"""📰 News — reads the headlines to work out why the price is moving."""
from __future__ import annotations

import json
import re

from ..util import base_symbol, minutes_ago, pct

AGENT = "news"

SYSTEM = """You are the news analyst on a small day-trading desk. A ticker just showed unusual
volume. Using ONLY the headlines provided, explain in plain English why it is probably moving.
If the headlines don't explain the move, say so plainly — never invent a catalyst.
JSON keys: "why" (1-2 sentences), "catalyst" (one of: earnings, analyst, product, deal,
legal/regulatory, macro, sector, crypto-flows, other, none), "sentiment" (bullish, bearish,
mixed, unclear), "fresh" (true if the catalyst is from the last ~24h and plausibly not fully
priced in), "confidence" (0-100)."""

BULL = r"beat|beats|upgrade|raise[sd]?|record|surge|soar|jump|rall(y|ies)|approv|partnership|wins?|inflow|buyback|strong"
BEAR = r"miss|downgrade|cut[s]?|plunge|slide|slump|fall|drop|lawsuit|probe|investigat|recall|delay|outflow|hack|weak|warn"
CATALYSTS = [("earnings", r"earnings|quarter|guidance|revenue|eps"), ("analyst", r"upgrade|downgrade|price target|analyst"),
             ("deal", r"acqui|merger|deal|buyout|stake"), ("legal/regulatory", r"sec |lawsuit|probe|fda|regulat|court|antitrust"),
             ("crypto-flows", r"etf|inflow|outflow|whale|liquidat"), ("product", r"launch|unveil|chip|product|release"),
             ("macro", r"fed|inflation|cpi|jobs|tariff|rates")]


def query_for(ctx, sym: str, market: str) -> str:
    if market == "crypto":
        b = base_symbol(sym)
        return f"{ctx.cfg['crypto'].get('names', {}).get(b, b)} crypto"
    return f"{sym} stock"


def analyze(ctx, c: dict) -> dict:
    sym = c["symbol"]
    items = ctx.data.news(sym, query_for(ctx, sym, c["market"]), ctx.now)
    heads = [{"title": i["title"], "source": i.get("source") or "",
              "age": minutes_ago(i["published"], ctx.now) if i.get("published") else "?"} for i in items[:8]]
    res = None
    if heads and ctx.ai.available():
        user = json.dumps({"symbol": sym, "market": c["market"], "move_pct": round(c["move_pct"], 2),
                           "relative_volume": round(c["rvol"], 1), "headlines": heads})
        res = ctx.ai.json("news_model", SYSTEM, user, 400)
    if not res:
        res = rules(heads)
    res["headlines"] = items[:2]
    res.setdefault("catalyst", "none")
    res.setdefault("sentiment", "unclear")
    res.setdefault("fresh", False)
    res.setdefault("confidence", 0)
    _post(ctx, c, res)
    return res


def rules(heads: list[dict]) -> dict:
    if not heads:
        return {"why": "No headlines found — this looks like volume without a story.",
                "catalyst": "none", "sentiment": "unclear", "fresh": False, "confidence": 10}
    text = " ".join(h["title"].lower() for h in heads)
    b, s = len(re.findall(BULL, text)), len(re.findall(BEAR, text))
    sentiment = "bullish" if b > s else "bearish" if s > b else "mixed"
    catalyst = next((name for name, pat in CATALYSTS if re.search(pat, text)), "other")
    return {"why": f"Latest headline: \"{heads[0]['title']}\" ({heads[0]['source']}, {heads[0]['age']}).",
            "catalyst": catalyst, "sentiment": sentiment, "fresh": True, "confidence": 35}


def _post(ctx, c, res):
    lines = [f"**{c['symbol']}** {pct(c['move_pct'])} — {res['why']}",
             f"Catalyst: {res['catalyst']} · tone: {res['sentiment']} · "
             f"{'fresh' if res['fresh'] else 'old/unclear'} · confidence {res['confidence']}%"]
    for h in res["headlines"]:
        src = f" — {h['source']}" if h.get("source") else ""
        age = f", {minutes_ago(h['published'], ctx.now)}" if h.get("published") else ""
        link = f" · [read](<{h['link']}>)" if h.get("link") else ""
        lines.append(f"› {h['title']}{src}{age}{link}")
    ctx.chat.post(AGENT, "\n".join(lines))
