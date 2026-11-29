"""The group chat. Every agent posts through one Discord webhook with its own
name and avatar, so the channel reads like a real desk conversation."""
from __future__ import annotations

import logging
import time
from urllib.parse import quote

import requests

log = logging.getLogger("desk.chat")
COLORS = {"BUY": 0x2ECC71, "WAIT": 0xF1C40F, "SKIP": 0xE74C3C, "INFO": 0x5865F2}


class BaseChat:
    def __init__(self, cfg: dict):
        self.agents = cfg["agents"]
        self.style = cfg.get("discord", {}).get("avatar_style", "")
        self.posted = 0

    def name(self, agent: str) -> str:
        return self.agents[agent]["name"]

    def speaks(self, agent: str) -> bool:
        return self.agents[agent].get("speaks", True)

    def avatar(self, agent: str) -> str | None:
        if not self.style:
            return None
        return f"https://api.dicebear.com/9.x/{self.style}/png?seed={quote(agent)}"

    def post(self, agent: str, text: str = "", embed: dict | None = None, ping: bool = False):
        if not self.speaks(agent):
            return
        self._send(agent, text, embed, ping)
        self.posted += 1

    def _send(self, agent, text, embed, ping):
        raise NotImplementedError


class ConsoleChat(BaseChat):
    """Prints the conversation instead of posting it (dry runs and tests)."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.log: list[tuple[str, str]] = []

    def _send(self, agent, text, embed, ping):
        body = text
        if embed:
            body += ("\n" if body else "") + f"[{embed.get('title', '')}]\n{embed.get('description', '')}"
            for f in embed.get("fields", []):
                body += f"\n  {f['name']}: {f['value']}"
        if ping:
            body = "@everyone " + body
        self.log.append((agent, body))
        print(f"\n{self.name(agent)}:\n{body}")


class DiscordChat(BaseChat):
    def __init__(self, cfg, webhook_url: str):
        super().__init__(cfg)
        self.url = webhook_url

    def _send(self, agent, text, embed, ping):
        chunks = _chunks(text, 1900) if text else [""]
        for i, chunk in enumerate(chunks):
            last = i == len(chunks) - 1
            content = ("@everyone " if ping and i == 0 else "") + chunk
            payload = {
                "username": self.name(agent)[:80],
                "content": content or None,
                "allowed_mentions": {"parse": ["everyone"] if ping else []},
            }
            av = self.avatar(agent)
            if av:
                payload["avatar_url"] = av
            if embed and last:
                payload["embeds"] = [embed]
            if not payload["content"] and "embeds" not in payload:
                continue
            self._post(payload)

    def _post(self, payload):
        for _ in range(5):
            try:
                r = requests.post(self.url, json=payload, timeout=20)
            except requests.RequestException as e:
                log.warning("discord post failed: %s", e)
                time.sleep(2)
                continue
            if r.status_code == 429:
                time.sleep(float(r.json().get("retry_after", 2)) + 0.25)
                continue
            if r.status_code >= 400:
                log.error("discord rejected message (%s): %s", r.status_code, r.text[:300])
            time.sleep(0.5)  # stay well under webhook rate limits
            return


def _chunks(text: str, n: int) -> list[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > n:
            out.append(line[:n])
            line = line[n:]
        if len(cur) + len(line) + 1 > n:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out
