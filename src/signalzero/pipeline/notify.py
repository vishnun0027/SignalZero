"""Alert and digest messages for Slack and Discord, and posting them.

A message counts as sent only when a channel accepted it. Errors never contain
the webhook URL, because anyone who has it can post to the channel.
"""

import time
from typing import Any

import httpx

from signalzero.signals import TYPE_LABELS

USERNAME = "SignalZero"
FOOTER = "SignalZero technology intelligence"
DISCORD_FIELD = 1024
DISCORD_EMBEDS_PER_MESSAGE = 10
DISCORD_CHARS_PER_MESSAGE = 5500   # Discord allows 6000 across all embeds of a message
SLACK_TEXT = 2900                  # Slack allows 3000 per section
DIGEST_BRIEF = 400
MAX_POST_ATTEMPTS = 5
MAX_RATE_LIMIT_WAIT = 30.0
GREEN, ORANGE, BLUE = 0x2ECC71, 0xE67E22, 0x3498DB


def shorten(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…" if limit > 0 else ""


def arxiv_url(arxiv_id: str) -> str:
    return f"https://arxiv.org/abs/{arxiv_id}"


def _pct(confidence: float) -> str:
    return f"{float(confidence) * 100:.1f}%"


def _citing_fields(d: dict) -> str:
    # The detector stores all_citing_fields; citing_fields is read too in case a signal has it.
    return ", ".join(d.get("all_citing_fields") or d.get("citing_fields") or []) or "none recorded"


def detail_lines(s: dict, markup: str) -> list[str]:
    """Key facts of a signal, in Discord ('md') or Slack ('mrkdwn') link syntax."""
    d = s.get("details") or {}

    def link(url: str, text: str) -> str:
        return f"[{text}]({url})" if markup == "md" else f"<{url}|{text}>"

    b = "**" if markup == "md" else "*"
    t = s["type"]
    if t == "cross_field":
        return [f"{b}Paper:{b} {link(arxiv_url(d.get('arxiv_id', '')), d.get('title') or 'Unknown title')}",
                f"{b}Citing fields:{b} {_citing_fields(d)}",
                f"{b}Citations:{b} {d.get('total_citations', 0)} ({d.get('influential_count', 0)} influential)"]
    if t == "vocab_drift":
        return [f"{b}Term:{b} `{d.get('term', '')}`",
                f"{b}Frequency:{b} {float(d.get('current_rel_freq', 0)):.4f} per 10k words "
                f"(before: {float(d.get('mean_prior', 0)):.4f})"]
    if t == "convergent":
        papers = d.get("papers") or []
        lines = [f"{b}Independent papers:{b} {len(papers)}"]
        lines += [f"- {link(arxiv_url(p.get('arxiv_id', '')), shorten(p.get('title') or '', 150))}" for p in papers[:3]]
        return lines
    if t == "hn_community":
        return [f"{b}Paper:{b} {link(arxiv_url(d.get('arxiv_id', '')), d.get('paper_title') or 'Unknown title')}",
                f"{b}HackerNews:{b} {link(d.get('hn_url') or '', shorten(d.get('hn_title') or 'post', 150))}",
                f"{b}Traction:{b} {d.get('points', 0)} points, {d.get('comments', 0)} comments"]
    return []


# ── Alerts (one signal) ───────────────────────────────────────────────────────


def discord_alert(s: dict) -> dict[str, Any]:
    fields = [{"name": "Confidence", "value": _pct(s["confidence"]), "inline": True},
              {"name": "Status", "value": s["status"].replace("_", " "), "inline": True},
              {"name": "Details", "value": shorten("\n".join(detail_lines(s, "md")), DISCORD_FIELD), "inline": False}]
    if s.get("brief"):
        fields.append({"name": "Why this matters", "value": shorten(s["brief"], DISCORD_FIELD), "inline": False})
    embed = {"title": f"New signal: {TYPE_LABELS.get(s['type'], s['type'])}",
             "color": GREEN if s["confidence"] >= 0.8 else ORANGE, "fields": fields, "footer": {"text": FOOTER}}
    return {"username": USERNAME, "embeds": [embed]}


def slack_alert(s: dict) -> dict[str, Any]:
    head = (f"*SignalZero: new {TYPE_LABELS.get(s['type'], s['type']).lower()}*\n"
            f"*Confidence:* {_pct(s['confidence'])} | *Status:* {s['status'].replace('_', ' ')}\n")
    text = head + "\n".join(detail_lines(s, "mrkdwn"))
    if s.get("brief"):
        text += f"\n\n*Why this matters:*\n{s['brief']}"
    return {"text": shorten(text, 39000)}


# ── Weekly digest ─────────────────────────────────────────────────────────────


def _digest_entry(i: int, s: dict, markup: str) -> tuple[str, str]:
    title = f"#{i}: {TYPE_LABELS.get(s['type'], s['type'])} (confidence {_pct(s['confidence'])})"
    body = "\n".join(detail_lines(s, markup))
    if s.get("brief"):
        italic = "*" if markup == "md" else "_"
        body += f"\n\n{italic}Brief:{italic}\n{shorten(s['brief'], DIGEST_BRIEF)}"
    return title, body


def discord_digest(signals: list[dict]) -> list[dict[str, Any]]:
    """One or more messages, each within Discord's embed count and size limits."""
    header = {"title": "SignalZero weekly digest", "color": BLUE, "footer": {"text": FOOTER},
              "description": f"The top {len(signals)} emerging technology signals of the last 7 days."}
    messages: list[list[dict]] = [[header]]
    size = len(header["title"]) + len(header["description"])
    for i, s in enumerate(signals, 1):
        title, body = _digest_entry(i, s, "md")
        embed = {"title": shorten(title, 256), "description": shorten(body, 4000),
                 "color": GREEN if s["confidence"] >= 0.8 else ORANGE}
        cost = len(embed["title"]) + len(embed["description"])
        if len(messages[-1]) >= DISCORD_EMBEDS_PER_MESSAGE or size + cost > DISCORD_CHARS_PER_MESSAGE:
            messages.append([])
            size = 0
        messages[-1].append(embed)
        size += cost
    return [{"username": USERNAME, "embeds": embeds} for embeds in messages]


def slack_digest(signals: list[dict]) -> dict[str, Any]:
    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": "SignalZero weekly digest"}},
        {"type": "section", "text": {"type": "mrkdwn",
                                     "text": f"The top *{len(signals)}* emerging technology signals of the last 7 days."}},
        {"type": "divider"},
    ]
    for i, s in enumerate(signals, 1):
        title, body = _digest_entry(i, s, "mrkdwn")
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": shorten(f"*{title}*\n{body}", SLACK_TEXT)}})
        blocks.append({"type": "divider"})
    return {"blocks": blocks[:50]}


# ── Posting ───────────────────────────────────────────────────────────────────


def post(client: httpx.Client, url: str, payload: dict, sleep=time.sleep) -> str | None:
    """Posts to a webhook, waiting and retrying when rate limited. Returns an error or None."""
    response = None
    for attempt in range(1, MAX_POST_ATTEMPTS + 1):
        try:
            response = client.post(url, json=payload, timeout=15)
        except Exception as e:  # noqa: BLE001 - the message may contain the URL; report the type only
            return type(e).__name__
        if response.is_success:
            return None
        if response.status_code != 429 or attempt == MAX_POST_ATTEMPTS:
            break
        try:
            wait = float(response.headers.get("Retry-After", 2))
        except ValueError:
            wait = 2.0
        if wait > MAX_RATE_LIMIT_WAIT:
            break
        sleep(max(wait, 0.5))
    return f"HTTP {response.status_code}"


def send(client: httpx.Client, delivery: Any, slack: dict | None, discord: list[dict],
         sleep=time.sleep) -> tuple[bool, list[str]]:
    """Sends to every configured channel. Returns (accepted by at least one channel, errors)."""
    accepted, errors = False, []
    if delivery.slack_webhook_url and slack is not None:
        error = post(client, delivery.slack_webhook_url, slack, sleep)
        if error:
            errors.append(f"Slack: {error}")
        else:
            accepted = True
    if delivery.discord_webhook_url and discord:
        ok = True
        for i, payload in enumerate(discord, 1):
            error = post(client, delivery.discord_webhook_url, payload, sleep)
            if error:
                ok = False
                errors.append(f"Discord message {i}/{len(discord)}: {error}")
                break
        accepted = accepted or ok
    return accepted, errors


def new_client() -> httpx.Client:
    return httpx.Client(timeout=15.0)
