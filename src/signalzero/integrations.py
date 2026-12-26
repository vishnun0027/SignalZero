"""Connection tests behind the UI's "Test connection" buttons.

Every test uses the given (possibly unsaved) values and returns
{"ok": bool, "message": str, "details": [str, ...]}; none of them raise.
"""

import time
from types import SimpleNamespace
from typing import Any

import httpx

from signalzero import sources
from signalzero.llm import LLMClient, LLMError, Provider
from signalzero.pipeline import notify
from signalzero.sources import SourceError, arxiv

TEST_TIMEOUT = 20.0


def _result(ok: bool, message: str, details: list[str] | None = None) -> dict[str, Any]:
    return {"ok": ok, "message": message, "details": details or []}


def test_llm(slot: str, values: SimpleNamespace) -> dict[str, Any]:
    if not values.base_url:
        return _result(False, "Enter the API base URL.")
    if not values.api_key:
        return _result(False, "Enter an API key.")
    if not values.model:
        return _result(False, "Enter a model name.")
    provider = Provider(slot.removeprefix("llm_"), values.base_url.rstrip("/"), values.api_key, values.model)
    client = LLMClient(None, providers=[provider], sleep=lambda _s: None)
    started = time.monotonic()
    try:
        client.chat([{"role": "user", "content": "Reply with the single word OK."}], temperature=0,
                    purpose="test", max_tokens=400)
    except LLMError as e:
        return _result(False, "The model did not answer.", [str(e).split(": ", 1)[-1][:300]])
    return _result(True, f"{values.model} answered in {time.monotonic() - started:.1f}s.")


def test_delivery(values: SimpleNamespace) -> dict[str, Any]:
    text = "SignalZero test message: this channel will receive signal alerts and the weekly digest."
    details, ok, tried = [], True, False
    with httpx.Client(timeout=TEST_TIMEOUT) as client:
        for name, url, payload in (("Slack", values.slack_webhook_url, {"text": text}),
                                   ("Discord", values.discord_webhook_url, {"content": text})):
            if not url:
                continue
            tried = True
            error = notify.post(client, url, payload, sleep=lambda _s: None)
            ok = ok and not error
            details.append(f"{name}: {error or 'message sent'}")
    if not tried:
        return _result(False, "Enter a Slack or Discord webhook first.")
    return _result(ok, "Test message delivered." if ok else "A channel refused the test message.", details)


def test_sources(values: SimpleNamespace) -> dict[str, Any]:
    details, ok = [], True
    if not values.arxiv_query:
        return _result(False, "Enter an arXiv query.")
    try:
        papers = arxiv.fetch(values.arxiv_query, 1, sleep=lambda _s: None)
        details.append(f"arXiv: newest match is \"{papers[0]['title']}\"" if papers
                       else "arXiv: the query matches no papers")
        ok = bool(papers)
    except SourceError as e:
        ok = False
        details.append(f"arXiv: {e}")
    headers = {"x-api-key": values.semantic_scholar_api_key} if values.semantic_scholar_api_key else {}
    try:
        with sources.new_client(TEST_TIMEOUT) as client:
            r = client.get("https://api.semanticscholar.org/graph/v1/paper/arXiv:1706.03762",
                           params={"fields": "citationCount"}, headers=headers)
        if r.status_code == 200:
            details.append("Semantic Scholar: works" + (" with your key" if headers else " (public rate limit)"))
        elif r.status_code == 429:
            details.append("Semantic Scholar: rate limited right now; the pipeline waits and retries")
        else:
            ok = False
            details.append(f"Semantic Scholar: HTTP {r.status_code}" + (" (is the key valid?)" if headers else ""))
    except httpx.HTTPError as e:
        ok = False
        details.append(f"Semantic Scholar: unreachable ({type(e).__name__})")
    return _result(ok, "Sources can be read." if ok else "A source could not be read.", details)


def test_monitoring(values: SimpleNamespace) -> dict[str, Any]:
    if not values.healthchecks_ping_key:
        return _result(False, "Enter a ping key.")
    base = (values.healthchecks_url or "https://hc-ping.com").rstrip("/")
    try:
        with httpx.Client(timeout=TEST_TIMEOUT, follow_redirects=True) as client:
            response = client.get(base)
    except httpx.HTTPError as e:
        return _result(False, f"Could not reach {base}: {type(e).__name__}")
    return _result(response.status_code < 500,
                   "The ping server is reachable. Healthchecks cannot verify a ping key without sending a "
                   "real ping, so check the first scheduled run on your Healthchecks dashboard.")


def run_test(target: str, values: SimpleNamespace) -> dict[str, Any]:
    try:
        if target.startswith("llm_"):
            return test_llm(target, values)
        if target == "delivery":
            return test_delivery(values)
        if target == "sources":
            return test_sources(values)
        if target == "monitoring":
            return test_monitoring(values)
    except Exception as e:  # noqa: BLE001 - tests report, never raise
        return _result(False, f"Test failed: {type(e).__name__}")
    return _result(False, f"No test for {target}.")
