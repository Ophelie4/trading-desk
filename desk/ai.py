"""Thin wrapper around the Claude API with a per-run call budget.
If there's no API key (or the budget runs out) every agent falls back to
its built-in rules, so the desk keeps working."""
from __future__ import annotations

import json
import logging
import os
import re

log = logging.getLogger("desk.ai")


class AI:
    def __init__(self, cfg: dict, enabled: bool = True):
        c = cfg.get("ai", {})
        self.cfg = c
        self.max_calls = int(c.get("max_calls_per_run", 10))
        self.calls = 0
        self.client = None
        if enabled and c.get("enabled", True) and os.environ.get("ANTHROPIC_API_KEY"):
            try:
                import anthropic
                self.client = anthropic.Anthropic()
            except Exception as e:
                log.warning("Claude API unavailable: %s", e)

    def available(self) -> bool:
        return self.client is not None and self.calls < self.max_calls

    def text(self, model_key: str, system: str, user: str, max_tokens: int = 600) -> str | None:
        if not self.available():
            return None
        self.calls += 1
        try:
            resp = self.client.messages.create(
                model=self.cfg.get(model_key, "claude-haiku-5-5"),
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
            return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        except Exception as e:
            log.warning("Claude call failed: %s", e)
            return None

    def json(self, model_key: str, system: str, user: str, max_tokens: int = 600) -> dict | None:
        out = self.text(model_key, system + "\nReply with a single JSON object and nothing else.", user, max_tokens)
        return extract_json(out) if out else None


def extract_json(text: str) -> dict | None:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
