"""Price and volume math the agents share. All inputs are 5-minute bars
with columns Open, High, Low, Close, Volume and an ET-timezone index."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

BARS_PER_DAY_CRYPTO = 288  # 24h of 5-minute bars


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    r = 100 - 100 / (1 + rs)
    r = r.where(~((dn == 0) & (up > 0)), 100.0)
    return r.fillna(50.0)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df.Close.shift()
    tr = pd.concat([df.High - df.Low, (df.High - pc).abs(), (df.Low - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def vwap(df: pd.DataFrame) -> pd.Series:
    tp = (df.High + df.Low + df.Close) / 3
    return (tp * df.Volume).cumsum() / df.Volume.cumsum().replace(0, np.nan)


def rolling_vwap(df: pd.DataFrame, bars: int) -> pd.Series:
    tp = (df.High + df.Low + df.Close) / 3
    pv = (tp * df.Volume).rolling(bars, min_periods=1).sum()
    v = df.Volume.rolling(bars, min_periods=1).sum()
    return pv / v.replace(0, np.nan)


def today_bars(df: pd.DataFrame) -> pd.DataFrame:
    last = df.index[-1].date()
    return df[df.index.date == last]


def _mean(xs):
    xs = [x for x in xs if x and x > 0]
    return sum(xs) / len(xs) if xs else float("nan")


def _median_positive(s: pd.Series) -> float:
    s = s[s > 0]
    return float(s.median()) if len(s) else float("nan")


def stock_volume_stats(df: pd.DataFrame, today) -> dict | None:
    """Time-of-day relative volume for a stock.

    rvol  = volume so far today / average volume by this time on prior days
    spike = last 15 minutes / the same 15 minutes on prior days
    """
    d = df.dropna(subset=["Close", "Volume"])
    if d.empty:
        return None
    dates = np.array(d.index.date)
    if dates[-1] != today:
        return None  # no bars today (market closed / holiday / stale data)
    t = d[dates == today]
    n = len(t)
    if n < 2:
        return None
    prev_days = sorted(set(dates[dates < today]))[-4:]
    if not prev_days:
        return None
    k = min(3, n)
    cum_prev, spike_prev, dollar = [], [], []
    for pd_ in prev_days:
        p = d[dates == pd_]
        dollar.append(float((p.Volume * p.Close).sum()))
        if len(p) >= n:
            cum_prev.append(float(p.Volume.iloc[:n].sum()))
            spike_prev.append(float(p.Volume.iloc[n - k:n].sum()))
    prev_close = float(d[dates == prev_days[-1]].Close.iloc[-1])
    price = float(t.Close.iloc[-1])
    base_cum, base_spike = _mean(cum_prev), _mean(spike_prev)
    return {
        "price": price,
        "prev_close": prev_close,
        "move_pct": (price / prev_close - 1) * 100,
        "rvol": float(t.Volume.sum()) / base_cum if base_cum == base_cum else float("nan"),
        "spike": float(t.Volume.iloc[-k:].sum()) / base_spike if base_spike == base_spike else float("nan"),
        "avg_dollar_volume": _mean(dollar),
        "bars_today": n,
    }


def crypto_volume_stats(df: pd.DataFrame) -> dict | None:
    """Rolling relative volume for 24/7 markets.

    rvol  = last hour vs the median hour of the prior days
    spike = last 15 minutes vs the median 15 minutes
    """
    d = df.dropna(subset=["Close", "Volume"])
    if len(d) < BARS_PER_DAY_CRYPTO + 24:
        return None
    vol = d.Volume
    hourly = vol.iloc[:-12].rolling(12).sum().iloc[11::12]
    q15 = vol.iloc[:-3].rolling(3).sum().iloc[2::3]
    base_h, base_q = _median_positive(hourly), _median_positive(q15)
    price = float(d.Close.iloc[-1])
    ref = float(d.Close.iloc[-BARS_PER_DAY_CRYPTO - 1])
    return {
        "price": price,
        "prev_close": ref,
        "move_pct": (price / ref - 1) * 100,
        "rvol": float(vol.iloc[-12:].sum()) / base_h if base_h == base_h else float("nan"),
        "spike": float(vol.iloc[-3:].sum()) / base_q if base_q == base_q else float("nan"),
        "avg_dollar_volume": float((vol * d.Close).iloc[-BARS_PER_DAY_CRYPTO:].sum()),
        "bars_today": BARS_PER_DAY_CRYPTO,
    }


def nz(x, default=0.0):
    return default if x is None or (isinstance(x, float) and math.isnan(x)) else x
