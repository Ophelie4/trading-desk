"""Offline tests: run with  python -m pytest -q"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from desk import floor
from desk.agents import levels, risk, scorekeeper, sceptic
from desk.ai import AI, extract_json
from desk.chat import ConsoleChat, _chunks
from desk.data import FakeData
from desk.indicators import crypto_volume_stats, rsi, stock_volume_stats
from desk.state import empty_state
from desk.util import ET, iso, load_config

CFG = load_config()
CFG["broker"]["mode"] = "off"
NOW = datetime(2026, 11, 23, 16, 40, tzinfo=timezone.utc)  # Mon 11:40 ET


def ctx_for(now=NOW, state=None, session="live"):
    return SimpleNamespace(cfg=CFG, now=now, now_et=now.astimezone(ET), chat=ConsoleChat(CFG),
                           state=state or empty_state(), session={"stocks": session, "crypto": "live"}, bars={},
                           ai=AI(CFG, enabled=False))


def stock_days(vol_today_mult=1.0, n_today=20):
    parts = []
    for d in pd.bdate_range("2026-11-17", "2026-11-23"):
        start = pd.Timestamp(d.year, d.month, d.day, 9, 30, tz=ET)
        n = n_today if d.date().isoformat() == "2026-11-23" else 78
        idx = pd.date_range(start, periods=n, freq="5min")
        v = np.full(n, 1_000_000.0) * (vol_today_mult if n == n_today else 1)
        parts.append(pd.DataFrame({"Open": 100.0, "High": 100.5, "Low": 99.5, "Close": 100.0, "Volume": v}, index=idx))
    return pd.concat(parts)


# ───────── indicators ─────────

def test_rvol_is_time_of_day_aware():
    st = stock_volume_stats(stock_days(3.0), datetime(2026, 11, 23).date())
    assert st["rvol"] == pytest.approx(3.0)
    assert st["spike"] == pytest.approx(3.0)
    st1 = stock_volume_stats(stock_days(1.0), datetime(2026, 11, 23).date())
    assert st1["rvol"] == pytest.approx(1.0)


def test_rvol_none_when_no_bars_today():
    assert stock_volume_stats(stock_days(), datetime(2026, 11, 24).date()) is None


def test_crypto_stats_and_rsi_bounds():
    df = FakeData(NOW).intraday(["SOL-USD"])["SOL-USD"]
    st = crypto_volume_stats(df)
    assert st["rvol"] > 2 and st["move_pct"] > 0
    r = rsi(df.Close)
    assert r.between(0, 100).all()


# ───────── levels ─────────

CH = dict(price=100.0, vwap=99.6, atr=0.5, swing_low=99.4, swing_high=100.2, day_high=101.5, day_low=98.0)


def test_long_plan_ordering():
    p = levels.build("long", CH)
    assert p["stop"] < p["entry"] < p["t1"] < p["t2"]
    assert p["entry_type"] == "market"
    assert p["risk_per_unit"] >= 0.5  # at least 1 ATR


def test_stretched_price_gets_pullback_limit():
    p = levels.build("long", {**CH, "price": 101.2})
    assert p["entry_type"] == "limit" and p["entry"] < 101.2


def test_short_plan_ordering():
    p = levels.build("short", {**CH, "price": 98.8, "vwap": 99.2, "swing_high": 99.1, "day_low": 97.0})
    assert p["t2"] < p["t1"] < p["entry"] < p["stop"]


# ───────── risk ─────────

def ev(plan, **kw):
    base = dict(market="stocks", regime="neutral", eq=10_000, open_count=0, trades_today=0, pnl_today=0,
                now_et=NOW.astimezone(ET))
    base.update(kw)
    return risk.evaluate(CFG, base["market"], plan, base["regime"], base["eq"], base["open_count"],
                         base["trades_today"], base["pnl_today"], base["now_et"])


def test_risk_sizes_to_one_percent():
    p = levels.build("long", CH)
    r = ev(p)
    assert r["verdict"].startswith("approve")
    assert r["dollar_risk"] <= 100.0 + 1e-6
    assert r["position_value"] <= 2500 + 1e-6


def test_risk_rejects_shorts_limits_and_late_entries():
    assert ev(levels.build("short", CH))["verdict"] == "reject"
    assert ev(levels.build("long", CH), pnl_today=-400)["verdict"] == "reject"
    assert ev(levels.build("long", CH), open_count=3)["verdict"] == "reject"
    late = datetime(2026, 11, 23, 20, 40, tzinfo=timezone.utc).astimezone(ET)  # 15:40 ET
    assert ev(levels.build("long", CH), now_et=late)["verdict"] == "reject"
    assert ev(levels.build("long", CH), market="crypto", now_et=late)["verdict"].startswith("approve")


def test_risk_off_halves_size():
    p = levels.build("long", {**CH, "atr": 2.0})
    assert ev(p, regime="risk-off")["dollar_risk"] < ev(p)["dollar_risk"]


# ───────── scorekeeper ─────────

def pos(**kw):
    p = {"symbol": "TEST", "market": "stocks", "side": "long", "entry": 100.0, "stop": 99.0, "initial_stop": 99.0,
         "t1": 101.5, "t2": 103.0, "qty": 10, "initial_qty": 10, "risk_per_unit": 1.0, "status": "open",
         "partial_done": False, "fills": [], "realized_pnl": 0.0, "entry_type": "market",
         "created_at": iso(NOW), "filled_at": iso(NOW), "last_checked": iso(NOW)}
    p.update(kw)
    return p


def bar(lo, hi):
    return {"Low": lo, "High": hi}


def test_stop_out_is_minus_one_r():
    ctx, p, ev_ = ctx_for(), pos(), []
    scorekeeper.step_bar(ctx, p, bar(98.9, 100.2), ev_)
    assert p["status"] == "closed" and p["r_multiple"] == pytest.approx(-1.0)
    assert ctx.state["realized_total"] == pytest.approx(-10.0)


def test_target1_then_breakeven():
    ctx, p, ev_ = ctx_for(), pos(), []
    scorekeeper.step_bar(ctx, p, bar(100.1, 101.6), ev_)
    assert p["partial_done"] and p["qty"] == 5 and p["stop"] == 100.0
    scorekeeper.step_bar(ctx, p, bar(99.9, 100.5), ev_)
    assert p["status"] == "closed" and p["r_multiple"] == pytest.approx(0.75)


def test_target1_and_target2():
    ctx, p, ev_ = ctx_for(), pos(), []
    scorekeeper.step_bar(ctx, p, bar(100.1, 101.6), ev_)
    scorekeeper.step_bar(ctx, p, bar(101.0, 103.2), ev_)
    assert p["status"] == "closed" and p["r_multiple"] == pytest.approx(2.25)


def test_short_position_math():
    ctx, p, ev_ = ctx_for(), pos(side="short", stop=101.0, t1=98.5, t2=97.0), []
    scorekeeper.step_bar(ctx, p, bar(98.4, 99.9), ev_)
    scorekeeper.step_bar(ctx, p, bar(96.9, 98.0), ev_)
    assert p["r_multiple"] == pytest.approx(2.25)


def test_pending_limit_fills_then_cancels_when_stale():
    idx = pd.date_range(NOW.astimezone(ET) + timedelta(minutes=5), periods=3, freq="5min")
    df = pd.DataFrame({"Open": 100.5, "High": [100.8, 100.6, 100.4], "Low": [100.4, 99.95, 100.1],
                       "Close": 100.3, "Volume": 1}, index=idx)
    later = NOW + timedelta(minutes=20)
    ctx = ctx_for(now=later)
    ctx.state["positions"] = [pos(status="pending", entry_type="limit", filled_at=None)]
    ctx.bars = {"TEST": df}
    scorekeeper.update(ctx)
    assert ctx.state["positions"][0]["status"] == "open"

    ctx2 = ctx_for(now=NOW + timedelta(minutes=90))
    ctx2.state["positions"] = [pos(status="pending", entry_type="limit", filled_at=None, entry=90.0, stop=89.0)]
    ctx2.bars = {"TEST": df}
    scorekeeper.update(ctx2)
    assert ctx2.state["positions"][0]["status"] == "cancelled"


def test_stocks_flattened_after_close():
    idx = pd.date_range(NOW.astimezone(ET) + timedelta(minutes=5), periods=2, freq="5min")
    df = pd.DataFrame({"Open": 100.5, "High": 100.9, "Low": 100.2, "Close": 100.8, "Volume": 1}, index=idx)
    after = datetime(2026, 11, 23, 21, 10, tzinfo=timezone.utc)  # 16:10 ET
    ctx = ctx_for(now=after, session="close")
    ctx.state["positions"] = [pos()]
    ctx.bars = {"TEST": df}
    scorekeeper.update(ctx)
    p = ctx.state["positions"][0]
    assert p["status"] == "closed" and p["fills"][-1]["why"] == "flattened into the close"
    assert p["r_multiple"] == pytest.approx(0.8)


# ───────── sceptic & plumbing ─────────

def test_sceptic_never_buys_what_risk_rejected():
    ctx = ctx_for()
    c = {"symbol": "X", "market": "stocks", "move_pct": 3, "rvol": 5, "spike": 5, "price": 100}
    plan = levels.build("long", CH)
    v = sceptic.decide(ctx, c, {"catalyst": "earnings", "fresh": True, "sentiment": "bullish"},
                       {**CH, "score": 3, "bias": "bullish", "extended": False}, plan,
                       {"verdict": "reject", "reasons": ["nope"], "qty": 0}, {"stocks": {"regime": "risk-on"}}, {})
    assert v["verdict"] == "SKIP"


def test_extract_json_and_chunks():
    assert extract_json('```json\n{"verdict": "WAIT"}\n```') == {"verdict": "WAIT"}
    assert extract_json("no json here") is None
    assert all(len(c) <= 50 for c in _chunks("line\n" * 40 + "x" * 120, 50))


def test_full_round_on_fake_market_is_quiet_after_hours_and_busy_in_session():
    st = empty_state()
    chat = ConsoleChat(CFG)
    floor.run(CFG, NOW, FakeData(NOW), chat, AI(CFG, enabled=False), st)
    speakers = {a for a, _ in chat.log}
    assert {"scanner", "news", "chart", "levels", "risk", "sceptic", "macro"} <= speakers
    assert st["calls"], "sceptic should have made calls"

    night = datetime(2026, 11, 24, 7, 0, tzinfo=timezone.utc)  # 2am ET: crypto only
    chat2 = ConsoleChat(CFG)
    ctx = floor.run(CFG, night, FakeData(night, hot={}), chat2, AI(CFG, enabled=False), empty_state())
    assert ctx.session["stocks"] == "closed"
    assert all(not s.endswith(("NVDA", "AMD")) for s in ctx.bars)
    assert any("Quiet tape" in t for _, t in chat2.log)


def test_data_outage_is_reported_not_mistaken_for_quiet():
    class Down(FakeData):
        def intraday(self, symbols):
            return {}
    chat = ConsoleChat(CFG)
    floor.run(CFG, NOW, Down(NOW), chat, AI(CFG, enabled=False), empty_state())
    assert any("Couldn't download" in t for _, t in chat.log)
    assert not any("Quiet tape" in t for _, t in chat.log)


# ───────── Alpaca execution (fake HTTP) ─────────
import copy
import json as _json

from desk.broker import Broker


class FakeAlpaca:
    def __init__(self):
        self.calls = []
        self.n = 0

    def request(self, method, url, timeout=None, headers=None, json=None):
        self.calls.append((method, url.split(".markets")[1], json))
        self.n += 1
        body = {"id": f"o{self.n}", "equity": "100000", "last_equity": "99000"}
        if json and json.get("order_class") == "bracket":
            body["legs"] = [{"id": f"tp{self.n}", "type": "limit"}, {"id": f"sl{self.n}", "type": "stop"}]
        return SimpleNamespace(status_code=200, text="", content=b"x", json=lambda: body)


def broker_for(mode="paper", env=None, monkeypatch=None):
    cfg = copy.deepcopy(CFG)
    cfg["broker"]["mode"] = mode
    for k, v in {"ALPACA_KEY_ID": "k", "ALPACA_SECRET_KEY": "s", **(env or {})}.items():
        monkeypatch.setenv(k, v)
    fake = FakeAlpaca()
    return Broker(cfg, None, session=fake), fake


def test_live_mode_refuses_without_confirmation(monkeypatch):
    monkeypatch.delenv("ALPACA_LIVE_CONFIRM", raising=False)
    b, _ = broker_for("live", monkeypatch=monkeypatch)
    assert not b.enabled and "ALPACA_LIVE_CONFIRM" in b.problem
    b2, _ = broker_for("live", {"ALPACA_LIVE_CONFIRM": "yes-real-money"}, monkeypatch)
    assert b2.enabled and b2.base == "https://api.alpaca.markets"
    b3, _ = broker_for("paper", monkeypatch=monkeypatch)
    assert b3.base == "https://paper-api.alpaca.markets"


def test_stock_buy_becomes_two_brackets_and_t1_moves_stop(monkeypatch):
    b, fake = broker_for(monkeypatch=monkeypatch)
    p = pos(qty=10, initial_qty=10, id="TEST-1")
    b.place(p)
    orders = [c for c in fake.calls if c[0] == "POST"]
    assert len(orders) == 2 and all(o[2]["order_class"] == "bracket" for o in orders)
    assert [o[2]["qty"] for o in orders] == ["5", "5"]
    assert orders[0][2]["take_profit"]["limit_price"] == "101.50"
    assert orders[1][2]["take_profit"]["limit_price"] == "103.00"
    assert orders[0][2]["stop_loss"]["stop_price"] == "99.00"
    b.on_target1(p)
    assert fake.calls[-1][0] == "PATCH" and fake.calls[-1][2] == {"stop_price": "100.00"}
    n = len(fake.calls)
    b.close(p, "stopped out")  # Alpaca's own stop leg handles this
    assert len(fake.calls) == n
    b.close(p, "flattened into the close")
    assert fake.calls[-1][0] == "DELETE" and fake.calls[-1][1] == "/v2/positions/TEST"


def test_crypto_buy_gets_protective_stop_and_t1_sells_half(monkeypatch):
    b, fake = broker_for(monkeypatch=monkeypatch)
    p = pos(symbol="SOL-USD", market="crypto", qty=0.3, initial_qty=0.3, id="SOL-1")
    b.place(p)
    entry, stop = fake.calls[0][2], fake.calls[1][2]
    assert entry["symbol"] == "SOL/USD" and entry["qty"] == "0.3" and entry["time_in_force"] == "gtc"
    assert stop["type"] == "stop_limit" and stop["stop_price"] == "99"
    b.on_target1(p)
    sells = [c[2] for c in fake.calls if c[0] == "POST" and c[2]["side"] == "sell"]
    assert sells[-2]["type"] == "market" and sells[-2]["qty"] == "0.15"
    assert sells[-1]["stop_price"] == "100"


def test_full_round_sends_buy_to_broker(monkeypatch):
    from desk.agents import sceptic as sc
    monkeypatch.setattr(sc, "rules", lambda *a, **k: {"verdict": "BUY", "pushback": ["x"], "reason": "r",
                                                      "wait_for": None, "confidence": 60})
    b, fake = broker_for(monkeypatch=monkeypatch)
    st = empty_state()
    floor.run(CFG, NOW, FakeData(NOW), ConsoleChat(CFG), AI(CFG, enabled=False), st, broker=b)
    sent = [c for c in fake.calls if c[0] == "POST"]
    assert sent, "BUY calls should reach the broker"
    assert any(p.get("broker") for p in st["positions"])


def test_hundred_dollar_account_buys_fractional_shares(monkeypatch):
    p = levels.build("long", {**CH, "price": 180.0, "vwap": 179.6, "atr": 0.6, "swing_low": 179.4,
                              "swing_high": 180.2, "day_high": 183.0, "day_low": 178.0})
    r = ev(p, eq=100)
    assert r["verdict"].startswith("approve") and 0 < r["qty"] < 1
    assert r["position_value"] <= 25.0 + 1e-6 and r["dollar_risk"] <= 1.0 + 1e-6

    b, fake = broker_for(monkeypatch=monkeypatch)
    pos_ = pos(symbol="NVDA", qty=r["qty"], initial_qty=r["qty"], entry=p["entry"], stop=p["stop"],
               t1=p["t1"], t2=p["t2"], id="NVDA-1")
    b.place(pos_)
    entry, stop = fake.calls[0][2], fake.calls[1][2]
    assert "order_class" not in entry and entry["type"] == "market" and entry["time_in_force"] == "day"
    assert float(entry["qty"]) == pytest.approx(r["qty"])
    assert stop["type"] == "stop" and stop["side"] == "sell"
    b.on_target1(pos_)
    assert any(c[2] and c[2].get("type") == "market" and c[2]["side"] == "sell" for c in fake.calls)
    b.close(pos_, "stopped out")  # desk-managed, so it must close it
    assert fake.calls[-1][0] == "DELETE" and fake.calls[-1][1] == "/v2/positions/NVDA"


def test_fractional_limit_waits_then_buys_at_market(monkeypatch):
    b, fake = broker_for(monkeypatch=monkeypatch)
    p = pos(symbol="AMD", qty=0.1, initial_qty=0.1, entry=150.0, stop=149.0, t1=151.5, t2=153.0,
            status="pending", entry_type="limit", id="AMD-1")
    b.place(p)
    assert not [c for c in fake.calls if c[0] == "POST"]
    b.on_filled(p)
    posts = [c[2] for c in fake.calls if c[0] == "POST"]
    assert posts[0]["type"] == "market" and posts[1]["type"] == "stop"


def test_tiny_orders_under_one_dollar_are_skipped(monkeypatch):
    b, fake = broker_for(monkeypatch=monkeypatch)
    b.place(pos(qty=0.005, initial_qty=0.005, id="T-1"))
    assert not fake.calls
