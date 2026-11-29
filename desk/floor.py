"""The trading floor: one run = one round of the desk talking in the group chat.

Order of a round:
  📒 Scorekeeper updates open paper trades
  🌍 Macro reads the tape (pre-market briefing, opening bell, mood changes)
  📡 Scanner flags weird volume
  for each flagged ticker:  📰 News → 📈 Chart → 🎯 Levels → 🛡️ Risk → 🤨 Sceptic (BUY / WAIT / SKIP)
  📒 Scorekeeper logs the call; daily recap after the close
"""
from __future__ import annotations

import logging
from datetime import time, timedelta
from types import SimpleNamespace

from .broker import Broker
from .agents import chart, levels, macro, news, risk, scanner, sceptic, scorekeeper
from .util import from_iso, iso, to_et

log = logging.getLogger("desk")


def stock_session(now_et) -> str:
    t, weekday = now_et.time(), now_et.weekday() < 5
    if weekday and time(8, 0) <= t < time(9, 30):
        return "premarket"
    if weekday and time(9, 30) <= t < time(16, 0):
        return "live"
    if time(16, 0) <= t < time(17, 0):
        return "close"
    return "closed"


def run(cfg, now, data, chat, ai, state, broker=None):
    now_et = to_et(now)
    ctx = SimpleNamespace(cfg=cfg, now=now, now_et=now_et, data=data, chat=chat, ai=ai, state=state,
                          session={"stocks": stock_session(now_et), "crypto": "live"}, bars={})
    markets = cfg["desk"]["markets"]
    flags = state["flags"]
    ctx.broker = broker if broker is not None else Broker(cfg, chat)
    ctx.broker.chat = chat
    if ctx.broker.problem and flags.get("broker_warned") != now_et.date().isoformat():
        chat.post("broker", f"⚠️ Broker not connected: {ctx.broker.problem}. The desk keeps score internally only.")
        flags["broker_warned"] = now_et.date().isoformat()
    ctx.broker_equity = ctx.broker.equity() if ctx.broker.enabled else None

    # forget expired WAIT calls
    state["wait_list"] = {s: w for s, w in state["wait_list"].items() if from_iso(w["until"]) > now}

    held = [p for p in state["positions"] if p["status"] in ("open", "pending")]
    stock_syms, crypto_syms = set(), set()
    if "stocks" in markets:
        if ctx.session["stocks"] == "live":
            stock_syms |= set(cfg["stocks"]["watchlist"]) | {"SPY"}
            stock_syms |= set(data.screener(cfg["stocks"].get("screeners", [])))
            stock_syms |= {s for s, w in state["wait_list"].items() if w["market"] == "stocks"}
        stock_syms |= {p["symbol"] for p in held if p["market"] == "stocks"}
    if "crypto" in markets:
        crypto_syms = set(cfg["crypto"]["watchlist"]) | {"BTC-USD"}
        crypto_syms |= {p["symbol"] for p in held if p["market"] == "crypto"}
        crypto_syms |= {s for s, w in state["wait_list"].items() if w["market"] == "crypto"}
    stock_syms = {s for s in stock_syms if s and "-USD" not in s and "=" not in s and "^" not in s}

    if stock_syms:
        ctx.bars.update(data.intraday(sorted(stock_syms)))
    if crypto_syms:
        ctx.bars.update(data.intraday(sorted(crypto_syms)))
    log.info("session %s · %d stock / %d crypto symbols · %d with data",
             ctx.session, len(stock_syms), len(crypto_syms), len(ctx.bars))

    if (stock_syms or crypto_syms) and not ctx.bars:
        log.error("no market data downloaded at all")
        last = flags.get("data_warn_at")
        if not last or now - from_iso(last) > timedelta(minutes=60):
            chat.post("scanner", "⚠️ Couldn't download any market data this round (Yahoo may be "
                                 "rate-limiting the server). The desk will retry next round.")
            flags["data_warn_at"] = iso(now)
        return ctx

    if ctx.session["stocks"] == "live":
        stock_dfs = [df for s, df in ctx.bars.items() if not s.endswith("-USD")]
        if stock_dfs and not any(df.index[-1].date() == now_et.date() for df in stock_dfs):
            ctx.session["stocks"] = "holiday"  # weekday with no trading today
            log.info("no stock bars today — treating as a market holiday")

    # 1. Scorekeeper follows open trades
    scorekeeper.update(ctx)

    # 2. Macro reads the tape
    try:
        snap = macro.snapshot(ctx)
    except Exception as e:  # macro is nice-to-have; never let it stop the desk
        log.warning("macro snapshot failed: %s", e)
        snap = {"values": {}, "stocks": {"regime": "neutral"}, "crypto": {"regime": "neutral"}}
    macro.run(ctx, snap)

    # 3. Daily recap after the close (weekends too, for crypto)
    if ctx.session["stocks"] == "close" and flags.get("recap") != now_et.date().isoformat():
        scorekeeper.recap(ctx)

    # 4. Scan and debate
    live = [m for m in markets if m == "crypto" or ctx.session["stocks"] == "live"]
    record = scorekeeper.track_record(state)
    for m in live:
        flagged, chosen = scanner.scan(ctx, m)
        scanner.post(ctx, m, flagged, chosen)
        daily = data.daily([c["symbol"] for c in chosen]) if chosen else {}
        for c in chosen:
            try:
                n = news.analyze(ctx, c)
                ch = chart.analyze(ctx, c, daily.get(c["symbol"]))
                pl = levels.plan(ctx, c, ch)
                rk = risk.review(ctx, c, pl, snap[m]["regime"])
                vd = sceptic.decide(ctx, c, n, ch, pl, rk, snap, record)
                scorekeeper.record(ctx, c, vd, pl, rk)
            except Exception:
                log.exception("desk failed on %s", c["symbol"])

    # 5. Heartbeat so you know the desk is alive on quiet days
    if chat.posted:
        flags["last_post_at"] = iso(now)
    else:
        last = flags.get("last_post_at")
        gap = timedelta(minutes=cfg["scanner"]["quiet_heartbeat_minutes"])
        if not last or now - from_iso(last) > gap:
            n_st = sum(1 for s in ctx.bars if not s.endswith("-USD"))
            n_cr = sum(1 for s in ctx.bars if s.endswith("-USD"))
            open_n = sum(1 for p in state["positions"] if p["status"] in ("open", "pending"))
            where = (f"{n_st} stocks and {n_cr} coins" if "stocks" in live
                     else f"{n_cr} coins (stock market's closed)")
            chat.post("scanner", f"Quiet tape — scanned {where}, nothing unusual. "
                                  f"Open paper positions: {open_n}.")
            flags["last_post_at"] = iso(now)
    return ctx
