"""Command line:

  python -m desk run              one round of the desk, posted to Discord
  python -m desk run --dry-run    same, printed here instead (nothing saved)
  python -m desk run --dry-run --fake   offline test with made-up markets
  python -m desk test-chat        every seat says hello in Discord
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timezone

from . import floor
from .ai import AI
from .chat import ConsoleChat, DiscordChat
from .state import empty_state, load_state, save_state
from .util import load_config, utcnow

INTROS = {
    "scanner": "Scanner here. I sweep stocks and crypto for weird volume and send the best few to the desk.",
    "macro": "Macro. I read the overall market mood — indexes, VIX, yields, dollar, Bitcoin — and post the morning briefing.",
    "news": "News desk. When something lights up, I read the headlines and tell you why it's moving (or that nobody knows).",
    "chart": "Chart. I check VWAP, trend, RSI and the daily picture to see if the chart agrees with the move.",
    "levels": "Levels. I pick where to get in, where the stop goes, and two profit targets.",
    "risk": "Risk. I size every trade to 1% of the paper account and enforce the desk's limits.",
    "sceptic": "Sceptic. My job is to poke holes in every idea. I make the final call: BUY, WAIT or SKIP.",
    "scorekeeper": "Scorekeeper. I paper-trade every BUY, follow it to its stop or target, and post the daily score.",
    "broker": "Execution. I send BUY calls to Alpaca with the stop and targets attached, and close stocks before the bell.",
}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="desk")
    ap.add_argument("command", choices=["run", "test-chat"])
    ap.add_argument("--dry-run", action="store_true", help="print the chat instead of posting; don't save state")
    ap.add_argument("--fake", action="store_true", help="use made-up market data (offline test)")
    ap.add_argument("--no-ai", action="store_true", help="skip Claude and use the built-in rules")
    ap.add_argument("--now", help="pretend it's this time (ISO, e.g. 2026-11-23T15:10:00Z)")
    ap.add_argument("--config", help="path to config.yaml")
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = load_config(a.config)
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if a.dry_run or not hook:
        if not a.dry_run:
            logging.warning("DISCORD_WEBHOOK_URL not set — printing instead of posting")
        chat = ConsoleChat(cfg)
    else:
        chat = DiscordChat(cfg, hook)

    if a.command == "test-chat":
        from .broker import Broker
        chat.post("scanner", f"**{cfg['desk']['name']}** is connected. Roll call:")
        for agent, line in INTROS.items():
            chat.post(agent, line)
        b = Broker(cfg, chat)
        if b.enabled:
            acct = b.account()
            chat.post("broker", f"Connected to {b.label}: equity ${float(acct['equity']):,.2f}." if acct
                      else f"⚠️ {b.label}: keys were rejected — re-check ALPACA_KEY_ID / ALPACA_SECRET_KEY.")
        else:
            chat.post("broker", f"Broker is off ({b.problem or 'broker.mode is off'}).")
        return 0

    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if a.fake:
        from .data import FakeData
        data = FakeData(now)
    else:
        from .data import YahooData
        data = YahooData()
    state = empty_state() if (a.fake and a.dry_run) else load_state()
    floor.run(cfg, now, data, chat, AI(cfg, enabled=not a.no_ai), state)
    if not a.dry_run:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
