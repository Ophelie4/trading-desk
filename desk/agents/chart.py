"""📈 Chart — checks whether the chart backs up the move: VWAP, trend, RSI,
and the bigger daily picture."""
from __future__ import annotations

from ..indicators import BARS_PER_DAY_CRYPTO, atr, ema, rolling_vwap, rsi, today_bars, vwap
from ..util import money

AGENT = "chart"


def analyze(ctx, c: dict, daily) -> dict:
    df = c["df"]
    if c["market"] == "stocks":
        t = today_bars(df)
        vw = float(vwap(t).iloc[-1])
        day_hi, day_lo = float(t.High.max()), float(t.Low.min())
    else:
        vw = float(rolling_vwap(df, BARS_PER_DAY_CRYPTO).iloc[-1])
        day_hi = float(df.High.iloc[-BARS_PER_DAY_CRYPTO:].max())
        day_lo = float(df.Low.iloc[-BARS_PER_DAY_CRYPTO:].min())
    close = df.Close
    price = float(close.iloc[-1])
    e9, e20 = float(ema(close, 9).iloc[-1]), float(ema(close, 20).iloc[-1])
    r = float(rsi(close).iloc[-1])
    a = float(atr(df).iloc[-1]) or price * 0.002
    swing_lo = float(df.Low.iloc[-12:].min())
    swing_hi = float(df.High.iloc[-12:].max())

    score, notes = 0, []
    if price > vw:
        score += 1
        notes.append(f"above VWAP {money(vw)}")
    else:
        score -= 1
        notes.append(f"below VWAP {money(vw)}")
    if e9 > e20:
        score += 1
        notes.append("9 EMA over 20 EMA (short-term uptrend)")
    else:
        score -= 1
        notes.append("9 EMA under 20 EMA (short-term downtrend)")
    if daily is not None and len(daily) >= 20:
        sma20 = float(daily.Close.rolling(20).mean().iloc[-1])
        if price > sma20:
            score += 1
            notes.append("above its 20-day average")
        else:
            score -= 1
            notes.append("below its 20-day average")

    ext = (price - vw) / a
    extended = abs(ext) > 2.5 or r > 78 or r < 22
    if r > 70:
        notes.append(f"RSI {r:.0f} — overbought, chasing risk")
    elif r < 30:
        notes.append(f"RSI {r:.0f} — oversold, bounce risk for shorts")
    else:
        notes.append(f"RSI {r:.0f}")
    if extended:
        notes.append(f"stretched {abs(ext):.1f} ATR from VWAP")

    bias = "bullish" if score >= 2 else "bearish" if score <= -2 else "mixed"
    res = {"bias": bias, "score": score, "price": price, "vwap": vw, "atr": a, "rsi": r,
           "ema9": e9, "ema20": e20, "day_high": day_hi, "day_low": day_lo,
           "swing_low": swing_lo, "swing_high": swing_hi, "extended": extended,
           "ext_atr": ext, "notes": notes}
    period = "Day" if c["market"] == "stocks" else "24h"
    ctx.chat.post(AGENT, f"**{c['symbol']}** chart is **{bias}** ({score:+d}). " + "; ".join(notes) +
                  f". {period} range {money(day_lo)}–{money(day_hi)}.")
    return res
