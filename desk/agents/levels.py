"""🎯 Levels — picks where to get in and where to get out: entry, stop-loss
and two profit targets, built from VWAP, the last hour's swing and ATR."""
from __future__ import annotations

from ..util import money, rp

AGENT = "levels"


def plan(ctx, c: dict, chart: dict) -> dict:
    side = "long" if c["move_pct"] >= 0 else "short"
    if c.get("on_wait") and c.get("wait"):
        side = c["wait"].get("side", side)
    p = build(side, chart)
    _post(ctx, c, p)
    return p


def build(side: str, ch: dict) -> dict:
    """Pure function so it can be unit-tested."""
    price, vw, a = ch["price"], ch["vwap"], ch["atr"]
    sgn = 1 if side == "long" else -1
    notes = []

    # Entry: take it now unless price is stretched far from VWAP; then ask for a pullback.
    if sgn * (price - vw) > 1.5 * a:
        entry_type, entry = "limit", vw + sgn * 0.5 * a
        notes.append("stretched from VWAP, so the entry is a pullback limit, not a chase")
    else:
        entry_type, entry = "market", price

    # Stop: just beyond the nearest support (long) / resistance (short) on the other side of entry.
    if side == "long":
        supports = [x for x in (ch["swing_low"], vw) if x < entry]
        base = max(supports) if supports else entry - a
        stop = base - 0.3 * a
    else:
        resist = [x for x in (ch["swing_high"], vw) if x > entry]
        base = min(resist) if resist else entry + a
        stop = base + 0.3 * a
    risk = abs(entry - stop)
    if risk < 1.0 * a:
        risk = 1.0 * a
        notes.append("stop widened to 1 ATR so normal 5-minute noise doesn't hit it")
    elif risk > 3.0 * a:
        risk = 3.0 * a
        notes.append("stop capped at 3 ATR (structure is far away)")
    stop = entry - sgn * risk
    t1, t2 = entry + sgn * 1.5 * risk, entry + sgn * 3 * risk

    # Is the day's high/low sitting in the way of target 1?
    wall = ch["day_high"] if side == "long" else ch["day_low"]
    room_r = (wall - entry) * sgn / risk if risk else 0
    if 0 < room_r < 1.5:
        notes.append(f"{'day high' if side == 'long' else 'day low'} {money(wall)} is in the way "
                     f"({room_r:.1f}R of room)")

    return {"side": side, "entry_type": entry_type, "entry": rp(entry), "stop": rp(stop),
            "t1": rp(t1), "t2": rp(t2), "risk_per_unit": risk, "room_r": room_r,
            "price": price, "notes": notes}


def describe(p: dict) -> str:
    verb = "Buy" if p["side"] == "long" else "Short"
    how = f"{verb} now ~{money(p['entry'])}" if p["entry_type"] == "market" else \
          f"{verb} limit {money(p['entry'])} (pullback)"
    return f"{how} · stop {money(p['stop'])} · T1 {money(p['t1'])} (+1.5R) · T2 {money(p['t2'])} (+3R)"


def _post(ctx, c, p):
    tail = f" Note: {'; '.join(p['notes'])}." if p["notes"] else ""
    ctx.chat.post(AGENT, f"**{c['symbol']}** {p['side']} plan: {describe(p)}. "
                         f"Risk {money(p['risk_per_unit'])} per unit.{tail}")
