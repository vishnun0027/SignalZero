import httpx

from signalzero.pipeline import notify


def signal(type_="cross_field", **kw):
    details = {
        "cross_field": {"arxiv_id": "2401.00001", "title": "A paper", "all_citing_fields": ["Biology", "Physics"],
                        "total_citations": 12, "influential_count": 3},
        "vocab_drift": {"term": "state space", "current_rel_freq": 4.2, "mean_prior": 1.1},
        "convergent": {"papers": [{"arxiv_id": f"2401.0000{i}", "title": f"P{i}"} for i in range(4)]},
        "hn_community": {"arxiv_id": "2401.00001", "paper_title": "A paper", "hn_title": "Show HN",
                         "hn_url": "https://news.ycombinator.com/item?id=1", "points": 120, "comments": 40},
    }[type_]
    return {"id": 1, "type": type_, "confidence": 0.82, "status": "growing", "details": details,
            "brief": "## Core Novelty\nShort brief.", **kw}


def test_alert_shows_citing_fields():
    # 1.x alerts read a key the detector never wrote, so this line was always empty.
    text = notify.slack_alert(signal())["text"]
    assert "Biology, Physics" in text and "<https://arxiv.org/abs/2401.00001|A paper>" in text
    assert "Why this matters" in text


def test_every_type_has_details_in_both_markups():
    for t in ("cross_field", "vocab_drift", "convergent", "hn_community"):
        assert notify.detail_lines(signal(t), "md")
        assert notify.detail_lines(signal(t), "mrkdwn")


def test_discord_digest_splits_messages():
    messages = notify.discord_digest([signal(brief="x" * 900) for _ in range(25)])
    assert len(messages) > 1
    for m in messages:
        assert len(m["embeds"]) <= 10
        assert sum(len(e.get("title", "")) + len(e.get("description", "")) for e in m["embeds"]) <= 6000


def test_slack_digest_stays_within_block_limit():
    assert len(notify.slack_digest([signal() for _ in range(40)])["blocks"]) <= 50


def test_post_retries_rate_limits_and_hides_urls():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, headers={"Retry-After": "1"}) if len(calls) < 2 else httpx.Response(204)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert notify.post(client, "https://hooks.example/secret", {"text": "x"}, sleep=lambda _s: None) is None
    assert len(calls) == 2

    def broken(request):
        raise httpx.ConnectError("failed to reach https://hooks.example/secret")

    client = httpx.Client(transport=httpx.MockTransport(broken))
    error = notify.post(client, "https://hooks.example/secret", {"text": "x"}, sleep=lambda _s: None)
    assert error == "ConnectError"


def test_send_reports_per_channel():
    def handler(request):
        return httpx.Response(500) if "discord" in str(request.url) else httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    delivery = type("D", (), {"slack_webhook_url": "https://hooks.slack.com/x",
                              "discord_webhook_url": "https://discord.com/api/webhooks/x"})()
    accepted, errors = notify.send(client, delivery, {"text": "x"}, [{"content": "x"}], sleep=lambda _s: None)
    assert accepted and errors == ["Discord message 1/1: HTTP 500"]
