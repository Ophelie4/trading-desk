"""Market data, news and screeners.

YahooData uses free Yahoo Finance data (through yfinance) and Google News RSS.
FakeData produces made-up markets so the desk can be tested offline.
"""
from __future__ import annotations

import logging
import time as _time
import zlib
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import numpy as np
import pandas as pd

from .util import ET

log = logging.getLogger("desk.data")
FIELDS = ["Open", "High", "Low", "Close", "Volume"]
MACRO_SYMBOLS = {"SPY": "S&P 500", "QQQ": "Nasdaq 100", "IWM": "Russell 2000",
                 "^VIX": "VIX", "^TNX": "10Y yield", "DX-Y.NYB": "Dollar", "BTC-USD": "Bitcoin"}


def _split(df: pd.DataFrame | None, symbols: list[str]) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    if df is None or df.empty:
        return out
    if isinstance(df.columns, pd.MultiIndex):
        tickers = set(df.columns.get_level_values(0))
        for s in symbols:
            if s in tickers:
                sub = df[s]
                if all(f in sub.columns for f in FIELDS):
                    sub = sub[FIELDS].dropna(subset=["Close"]).copy()
                    if not sub.empty:
                        out[s] = sub
    elif len(symbols) == 1 and all(f in df.columns for f in FIELDS):
        out[symbols[0]] = df[FIELDS].dropna(subset=["Close"]).copy()
    for s, sub in out.items():
        idx = sub.index
        if idx.tz is None:
            idx = idx.tz_localize("UTC")
        sub.index = idx.tz_convert(ET)
        sub["Volume"] = sub["Volume"].fillna(0)
    return out


class YahooData:
    def __init__(self):
        import yfinance as yf  # imported lazily so tests don't need network
        self.yf = yf

    def _download(self, symbols, **kw) -> dict[str, pd.DataFrame]:
        symbols = sorted(set(symbols))
        if not symbols:
            return {}
        for attempt in range(3):
            try:
                df = self.yf.download(symbols, group_by="ticker", auto_adjust=False, progress=False,
                                      threads=True, multi_level_index=True, **kw)
                return _split(df, symbols)
            except Exception as e:  # rate limits, network blips
                log.warning("download failed (%s), retrying", e)
                _time.sleep(5 * (attempt + 1))
        return {}

    def intraday(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        return self._download(symbols, period="5d", interval="5m", prepost=False)

    def daily(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        return self._download(symbols, period="3mo", interval="1d")

    def screener(self, names: list[str]) -> list[str]:
        found: list[str] = []
        for name in names:
            try:
                res = self.yf.screen(name, count=25)
                found += [q["symbol"] for q in res.get("quotes", []) if q.get("symbol")]
            except Exception as e:
                log.warning("screener %s failed: %s", name, e)
        return found

    def news(self, symbol: str, query: str, now: datetime, max_age_h: int = 36) -> list[dict]:
        items: list[dict] = []
        try:
            for a in self.yf.Ticker(symbol).get_news(count=10) or []:
                c = a.get("content", a)
                when = c.get("pubDate") or c.get("displayTime") or c.get("providerPublishTime")
                if isinstance(when, (int, float)):
                    when = datetime.fromtimestamp(when, timezone.utc)
                elif isinstance(when, str):
                    when = datetime.fromisoformat(when.replace("Z", "+00:00"))
                prov = c.get("provider") or {}
                items.append({
                    "title": c.get("title", ""),
                    "source": prov.get("displayName") if isinstance(prov, dict) else c.get("publisher", ""),
                    "link": ((c.get("canonicalUrl") or {}).get("url") if isinstance(c.get("canonicalUrl"), dict)
                             else c.get("link", "")),
                    "published": when,
                })
        except Exception as e:
            log.warning("yahoo news %s failed: %s", symbol, e)
        items += google_news(query, now)
        return clean_news(items, now, max_age_h)

    def headlines(self, query: str, now: datetime, max_age_h: int = 18) -> list[dict]:
        return clean_news(google_news(query, now), now, max_age_h)


def google_news(query: str, now: datetime) -> list[dict]:
    import feedparser
    import requests
    url = (f"https://news.google.com/rss/search?q={quote(query + ' when:1d')}"
           "&hl=en-US&gl=US&ceid=US:en")
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0 trading-desk"})
        feed = feedparser.parse(r.text)
    except Exception as e:
        log.warning("google news failed: %s", e)
        return []
    out = []
    for e in feed.entries[:15]:
        title, source = e.get("title", ""), ""
        if " - " in title:
            title, source = title.rsplit(" - ", 1)
        try:
            when = parsedate_to_datetime(e.get("published"))
        except Exception:
            when = None
        out.append({"title": title, "source": source, "link": e.get("link", ""), "published": when})
    return out


def clean_news(items: list[dict], now: datetime, max_age_h: int) -> list[dict]:
    seen, out = set(), []
    for it in items:
        t = (it.get("title") or "").strip()
        key = t.lower()[:60]
        if not t or key in seen:
            continue
        when = it.get("published")
        if when and (now - when) > timedelta(hours=max_age_h):
            continue
        seen.add(key)
        out.append({**it, "title": t})
    out.sort(key=lambda x: x.get("published") or datetime(1970, 1, 1, tzinfo=timezone.utc), reverse=True)
    return out[:10]


# ─────────────────────────── offline test data ───────────────────────────

class FakeData:
    """Deterministic made-up markets. A few symbols get a volume + price surge
    on the latest bars so the whole desk has something to talk about."""

    def __init__(self, now: datetime, hot: dict[str, float] | None = None, seed: int = 7):
        self.now = now
        self.hot = hot if hot is not None else {"NVDA": +1, "AMD": -1, "SOL-USD": +1, "PLTR": +1}
        self.seed = seed

    def _bars(self, sym: str, crypto: bool) -> pd.DataFrame:
        rng = np.random.default_rng(zlib.crc32(f"{sym}:{self.seed}".encode()))
        now_et = self.now.astimezone(ET)
        end = now_et.replace(second=0, microsecond=0)
        end -= timedelta(minutes=end.minute % 5)
        if crypto:
            idx = pd.date_range(end=end, periods=288 * 5, freq="5min", tz=ET)
        else:
            days = pd.bdate_range(end=end.date(), periods=5)
            parts = []
            for d in days:
                start = pd.Timestamp(d.year, d.month, d.day, 9, 30, tz=ET)
                stop = min(pd.Timestamp(d.year, d.month, d.day, 15, 55, tz=ET), pd.Timestamp(end))
                if stop >= start:
                    parts.append(pd.date_range(start, stop, freq="5min"))
            idx = parts[0].append(parts[1:]) if len(parts) > 1 else parts[0]
        n = len(idx)
        base = 20 + rng.random() * 300
        rets = rng.normal(0, 0.0012, n)
        vol = rng.lognormal(mean=11, sigma=0.35, size=n)
        if not crypto:  # U-shaped intraday volume
            mins = np.array([(t.hour * 60 + t.minute) - 570 for t in idx])
            vol *= 1 + 1.5 * np.exp(-mins / 40) + 0.8 * np.exp(-(390 - mins) / 30)
        direction = self.hot.get(sym)
        if direction:
            k = 24  # last two hours
            rets[-k:] += direction * 0.0009
            vol[-k:] *= np.linspace(2.0, 5.5, k)
        close = base * np.exp(np.cumsum(rets))
        open_ = np.r_[close[0], close[:-1]]
        spread = np.abs(rng.normal(0, 0.0015, n)) * close
        df = pd.DataFrame({"Open": open_, "High": np.maximum(open_, close) + spread,
                           "Low": np.minimum(open_, close) - spread, "Close": close,
                           "Volume": vol.round()}, index=idx)
        return df

    def intraday(self, symbols):
        return {s: self._bars(s, s.endswith("-USD")) for s in set(symbols)}

    def daily(self, symbols):
        out = {}
        for s in set(symbols):
            rng = np.random.default_rng(zlib.crc32(f"{s}:daily".encode()))
            idx = pd.bdate_range(end=self.now.date(), periods=60, tz=ET)
            c = 100 * np.exp(np.cumsum(rng.normal(0.001, 0.015, 60)))
            fixed = {"^VIX": 16.0, "^TNX": 4.3, "DX-Y.NYB": 104.0}
            last = fixed.get(s) or self._bars(s, s.endswith("-USD")).Close.iloc[-1]
            c = c / c[-1] * last
            out[s] = pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                                   "Volume": 1e6}, index=idx)
        return out

    def screener(self, names):
        return ["PLTR", "SOFI"]

    def news(self, symbol, query, now, max_age_h=36):
        canned = {
            "NVDA": [("Nvidia shares rise after analyst lifts price target on data-center demand", "Reuters", 40),
                     ("Chip stocks rally as AI spending outlook improves", "Bloomberg", 95)],
            "AMD": [("AMD slides after report of delayed accelerator shipments", "CNBC", 30)],
            "SOL-USD": [("Solana jumps as ETF inflows pick up", "CoinDesk", 70)],
        }
        return [{"title": t, "source": s, "link": "https://example.com", "published": now - timedelta(minutes=m)}
                for t, s, m in canned.get(symbol, [])]

    def headlines(self, query, now, max_age_h=18):
        return [{"title": "Stocks edge higher ahead of Fed minutes; Nvidia earnings in focus", "source": "AP",
                 "link": "https://example.com", "published": now - timedelta(hours=2)}]
