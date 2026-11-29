"""🏦 Execution — sends the desk's BUY calls to Alpaca.

Modes (config.yaml → broker.mode):
  off    the desk only keeps score internally (no broker)
  paper  orders go to your Alpaca PAPER account (fake money)
  live   orders go to your Alpaca LIVE account (real money). This only turns on if
         you also add the GitHub secret ALPACA_LIVE_CONFIRM with the value
         "yes-real-money". Without it, live mode refuses to start and nothing is sent.

Stocks: each BUY becomes bracket orders held by Alpaca: entry + stop-loss + take-profit.
        Half the shares target T1 and half target T2. When T1 hits, the desk moves the
        second half's stop to breakeven. Everything is closed before the bell.
Crypto: entry order, then a protective stop-limit once filled. Targets and the time
        stop are handled by the desk on each run. Long-only (Alpaca crypto can't short).
"""
from __future__ import annotations

import logging
import math
import os

import requests

log = logging.getLogger("desk.broker")
AGENT = "broker"
URLS = {"paper": "https://paper-api.alpaca.markets", "live": "https://api.alpaca.markets"}


def num(x: float) -> str:
    """Decimal string without scientific notation (Alpaca rejects '1e-05')."""
    return f"{x:.8f}".rstrip("0").rstrip(".")


def alpaca_symbol(sym: str) -> str:
    return sym.replace("-USD", "/USD")


def position_symbol(sym: str) -> str:
    return sym.replace("-USD", "USD")


class Broker:
    def __init__(self, cfg: dict, chat=None, session=None):
        b = cfg.get("broker", {})
        self.cfg, self.chat = b, chat
        self.mode = b.get("mode", "off")
        self.key = os.environ.get("ALPACA_KEY_ID", "").strip()
        self.secret = os.environ.get("ALPACA_SECRET_KEY", "").strip()
        self.problem = None
        if self.mode not in ("off", "paper", "live"):
            self.problem, self.mode = f"unknown broker.mode '{self.mode}'", "off"
        elif self.mode != "off" and not (self.key and self.secret):
            self.problem, self.mode = "ALPACA_KEY_ID / ALPACA_SECRET_KEY secrets are missing", "off"
        elif self.mode == "live" and os.environ.get("ALPACA_LIVE_CONFIRM", "") != "yes-real-money":
            self.problem, self.mode = ("live mode needs the ALPACA_LIVE_CONFIRM secret set to "
                                       "'yes-real-money' — staying OFF, nothing sent"), "off"
        self.session = session or requests.Session()
        self.base = URLS.get(self.mode, "")

    @property
    def enabled(self) -> bool:
        return self.mode in ("paper", "live")

    @property
    def label(self) -> str:
        return {"paper": "Alpaca PAPER (fake money)", "live": "Alpaca LIVE (real money)"}.get(self.mode, "off")

    # ───────── HTTP ─────────
    def _req(self, method, path, **kw):
        r = self.session.request(method, self.base + path, timeout=20, headers={
            "APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret}, **kw)
        if r.status_code >= 400:
            raise BrokerError(f"{r.status_code} {r.text[:300]}")
        return r.json() if r.content else {}

    def _say(self, text):
        if self.chat:
            self.chat.post(AGENT, f"[{self.label}] {text}")

    def account(self) -> dict | None:
        if not self.enabled:
            return None
        try:
            return self._req("GET", "/v2/account")
        except Exception as e:
            log.warning("account lookup failed: %s", e)
            return None

    def equity(self) -> float | None:
        a = self.account()
        return float(a["equity"]) if a and a.get("equity") else None

    # ───────── entries ─────────
    def cap_qty(self, pos) -> float:
        cap = float(self.cfg.get("max_order_value", 0) or 0)
        q = pos["qty"]
        if cap and q * pos["entry"] > cap:
            q = cap / pos["entry"]
        return math.floor(q) if pos["market"] == "stocks" else math.floor(q * 1e6) / 1e6

    def place(self, pos: dict):
        """Called when the sceptic says BUY. Stores order ids on pos['broker']."""
        if not self.enabled:
            return
        if pos["side"] != "long" and pos["market"] == "crypto":
            self._say(f"skipped {pos['symbol']} — Alpaca crypto can't be shorted.")
            return
        qty = self.cap_qty(pos)
        if qty <= 0:
            self._say(f"skipped {pos['symbol']} — size rounds to zero under max_order_value.")
            return
        pos["broker"] = {"qty": qty, "orders": [], "stop_leg": None, "crypto_stop": None}
        side = "buy" if pos["side"] == "long" else "sell"
        try:
            if pos["market"] == "stocks":
                q1 = qty // 2 if qty >= 2 else qty
                parts = [(q1, pos["t1"], "a")] + ([(qty - q1, pos["t2"], "b")] if qty - q1 > 0 else [])
                for q, tp, tag in parts:
                    body = {"symbol": pos["symbol"], "qty": str(int(q)), "side": side,
                            "type": pos["entry_type"], "time_in_force": "day", "order_class": "bracket",
                            "client_order_id": f"{pos['id']}-{tag}",
                            "take_profit": {"limit_price": f"{pos['t1' if tag == 'a' else 't2']:.2f}"},
                            "stop_loss": {"stop_price": f"{pos['stop']:.2f}"}}
                    if pos["entry_type"] == "limit":
                        body["limit_price"] = f"{pos['entry']:.2f}"
                    o = self._req("POST", "/v2/orders", json=body)
                    pos["broker"]["orders"].append(o["id"])
                    if tag == "b" or len(parts) == 1:
                        legs = [l for l in o.get("legs") or [] if l.get("type") in ("stop", "stop_limit")]
                        pos["broker"]["stop_leg"] = legs[0]["id"] if legs else None
                self._say(f"sent {pos['symbol']} bracket: {int(qty)} sh, "
                          f"{'market' if pos['entry_type'] == 'market' else 'limit ' + format(pos['entry'], '.2f')}"
                          f", stop {pos['stop']:.2f}, targets {pos['t1']:.2f} / {pos['t2']:.2f}.")
            else:
                body = {"symbol": alpaca_symbol(pos["symbol"]), "qty": num(qty), "side": "buy",
                        "type": pos["entry_type"], "time_in_force": "gtc", "client_order_id": pos["id"]}
                if pos["entry_type"] == "limit":
                    body["limit_price"] = num(pos["entry"])
                o = self._req("POST", "/v2/orders", json=body)
                pos["broker"]["orders"].append(o["id"])
                self._say(f"sent {pos['symbol']} {pos['entry_type']} buy for {qty:g}.")
                if pos["status"] == "open":
                    self.protect_crypto(pos)
        except Exception as e:
            pos["broker"]["error"] = str(e)
            self._say(f"⚠️ Alpaca rejected {pos['symbol']}: {e}")

    def protect_crypto(self, pos, stop=None, qty=None):
        b = pos.get("broker")
        if not self.enabled or not b or pos["market"] != "crypto":
            return
        stop = stop if stop is not None else pos["stop"]
        qty = qty if qty is not None else b["qty"]
        try:
            o = self._req("POST", "/v2/orders", json={
                "symbol": alpaca_symbol(pos["symbol"]), "qty": num(qty), "side": "sell", "type": "stop_limit",
                "time_in_force": "gtc", "stop_price": num(stop), "limit_price": num(round(stop * 0.99, 6))})
            b["crypto_stop"] = o["id"]
        except Exception as e:
            self._say(f"⚠️ couldn't place the protective stop on {pos['symbol']}: {e}")

    # ───────── exits (called by the scorekeeper) ─────────
    def on_filled(self, pos):
        """Our pending limit was touched. Crypto needs its protective stop now."""
        if pos["market"] == "crypto":
            self.protect_crypto(pos)

    def on_target1(self, pos):
        b = pos.get("broker")
        if not self.enabled or not b:
            return
        try:
            if pos["market"] == "stocks":
                if b.get("stop_leg") and len(b["orders"]) > 1:
                    self._req("PATCH", f"/v2/orders/{b['stop_leg']}", json={"stop_price": f"{pos['entry']:.2f}"})
                    self._say(f"{pos['symbol']}: T1 hit, moved the second half's stop to breakeven.")
            else:
                self._cancel(b.get("crypto_stop"))
                half = math.floor(b["qty"] / 2 * 1e6) / 1e6
                self._req("POST", "/v2/orders", json={"symbol": alpaca_symbol(pos["symbol"]), "qty": num(half),
                                                      "side": "sell", "type": "market", "time_in_force": "gtc"})
                b["qty"] = round(b["qty"] - half, 6)
                self.protect_crypto(pos, stop=pos["entry"], qty=b["qty"])
                self._say(f"{pos['symbol']}: sold half at T1, stop on the rest moved to breakeven.")
        except Exception as e:
            self._say(f"⚠️ T1 handling failed on {pos['symbol']}: {e}")

    def close(self, pos, why: str):
        """Exit everything left (stop, T2, time stop, flatten at the close)."""
        b = pos.get("broker")
        if not self.enabled or not b:
            return
        if pos["market"] == "stocks" and why in ("stopped out", "breakeven stop", "hit target 2"):
            return  # Alpaca's own bracket legs handle these
        try:
            for oid in b["orders"] + [b.get("crypto_stop")]:
                self._cancel(oid)
            sym = position_symbol(pos["symbol"])
            try:
                self._req("DELETE", f"/v2/positions/{sym}")
                self._say(f"closed {pos['symbol']} ({why}).")
            except BrokerError as e:
                if "404" not in str(e):
                    raise
        except Exception as e:
            self._say(f"⚠️ couldn't close {pos['symbol']}: {e} — check Alpaca.")

    def cancel(self, pos):
        b = pos.get("broker")
        if self.enabled and b:
            for oid in b["orders"]:
                self._cancel(oid)

    def _cancel(self, oid):
        if not oid:
            return
        try:
            self._req("DELETE", f"/v2/orders/{oid}")
        except BrokerError:
            pass  # already filled or cancelled


class BrokerError(Exception):
    pass
