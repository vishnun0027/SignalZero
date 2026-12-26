"""Pipeline stages against a real database, with arXiv, Semantic Scholar, HackerNews,
the LLM and the webhooks replaced by fakes."""

import datetime
import functools
import json

import httpx
import pytest
from conftest import fake_embed
from tests_support import add_paper, add_signal

from signalzero import db, graph, settings
from signalzero.detectors import convergent, cross_field, hackernews, vocab_drift
from signalzero.pipeline import StageContext, StageError, analyse, detect, digest, ingest, purge
from signalzero.sources import semantic_scholar

pytestmark = pytest.mark.usefixtures("clean_db")
TODAY = datetime.date.today()


def ctx(llm=None):
    return StageContext(cfg=settings.load(), llm=llm)


def arxiv_paper(arxiv_id, title="A paper", abstract="An abstract about sparse routing.", authors=("Ann Lee",)):
    return {"arxiv_id": arxiv_id, "title": title, "abstract": abstract, "authors": list(authors),
            "published_date": TODAY, "primary_category": "cs.LG", "categories": ["cs.LG"]}


def s2_handler(known):
    """Semantic Scholar stand-in: `known` maps arXiv ids to (paper JSON, citations JSON)."""
    def handler(request):
        path = request.url.path
        arxiv_id = path.split("arXiv:")[1].split("/")[0]
        if arxiv_id not in known:
            return httpx.Response(404, json={"error": "Paper not found"})
        paper, cited_by = known[arxiv_id]
        if path.endswith("/citations"):
            assert "isInfluential" in request.url.params["fields"]
            return httpx.Response(200, json={"data": cited_by})
        assert "citations." not in request.url.params["fields"]
        return httpx.Response(200, json=paper)
    return handler


@pytest.fixture
def sources(monkeypatch):
    state = {"arxiv": [], "s2": {}, "s2_status": None}

    def handler(request):
        if state["s2_status"]:
            return httpx.Response(state["s2_status"], text="busy")
        return s2_handler(state["s2"])(request)

    monkeypatch.setattr(ingest.arxiv, "fetch", lambda query, limit, sleep=None: state["arxiv"][:limit])
    monkeypatch.setattr(ingest.sources, "new_client",
                        lambda timeout=20.0: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(ingest, "SemanticScholar", functools.partial(semantic_scholar.SemanticScholar,
                                                                     sleep=lambda _s: None))
    return state


def citing(paper_id, field, influential=False, context=None, arxiv=None):
    return {"isInfluential": influential, "contexts": [context] if context else [],
            "citingPaper": {"paperId": paper_id, "title": f"Citing {paper_id}", "fieldsOfStudy": [field],
                            "externalIds": {"ArXiv": arxiv} if arxiv else {}}}


# ── Ingest ────────────────────────────────────────────────────────────────────

def test_ingest_stores_papers_embeddings_and_citations(sources):
    sources["arxiv"] = [arxiv_paper("2412.00001"), arxiv_paper("2412.00002", title="Unknown to S2")]
    sources["s2"]["2412.00001"] = (
        {"paperId": "p1", "citationCount": 3, "referenceCount": 1, "influentialCitationCount": 1,
         "references": [{"paperId": "r1", "title": "Ref", "fieldsOfStudy": ["Mathematics"],
                         "externalIds": {"ArXiv": "2101.00001"}}]},
        [citing("c1", "Biology", True, "We build on their routing."), citing("c2", "Physics")],
    )
    stats = ingest.run(ctx())
    assert stats["new"] == 2 and stats["embedded"] == 2 and stats["enriched"] == 1 and stats["s2_unknown"] == 1
    p = db.fetch_one("SELECT * FROM signalzero.papers WHERE arxiv_id = '2412.00001'")
    # 1.x read the counts with the wrong key, so they stayed 0.
    assert (p["citation_count"], p["influential_citation_count"], p["s2_paper_id"]) == (3, 1, "p1")
    edges = db.fetch_all("SELECT citing_key, cited_key, is_influential, context FROM signalzero.citations "
                         "ORDER BY citing_key")
    assert [(e["citing_key"], e["cited_key"]) for e in edges] == [
        ("arxiv:2412.00001", "arxiv:2101.00001"), ("s2:c1", "arxiv:2412.00001"), ("s2:c2", "arxiv:2412.00001")]
    assert edges[1]["is_influential"] and edges[1]["context"] == "We build on their routing."
    unknown = db.fetch_one("SELECT s2_checked_at FROM signalzero.papers WHERE arxiv_id = '2412.00002'")
    assert unknown["s2_checked_at"] is not None

    again = ingest.run(ctx())  # checked within a week: not asked again
    assert again["new"] == 0 and again["updated"] == 2 and again["enriched"] == 0 and again["embedded"] == 0


def test_ingest_refreshes_old_papers_citations(sources):
    add_paper("2301.00001", published=TODAY - datetime.timedelta(days=300))
    sources["arxiv"] = [arxiv_paper("2412.00001")]
    sources["s2"]["2301.00001"] = ({"paperId": "old", "citationCount": 9}, [citing("c9", "Economics")])
    settings.save_group("sources", {"citation_refresh_per_run": 5})
    stats = ingest.run(ctx())
    assert stats["refreshed"] == 1 and stats["s2_unknown"] == 1
    assert db.fetch_one("SELECT citation_count FROM signalzero.papers WHERE arxiv_id = '2301.00001'")[
        "citation_count"] == 9


def test_ingest_fails_when_semantic_scholar_is_down_but_keeps_papers(sources):
    sources["arxiv"] = [arxiv_paper("2412.00001"), arxiv_paper("2412.00002")]
    sources["s2_status"] = 500
    with pytest.raises(StageError, match="Semantic Scholar"):
        ingest.run(ctx())
    assert db.fetch_one("SELECT count(*) AS n FROM signalzero.papers")["n"] == 2


def test_ingest_fails_on_empty_arxiv(sources):
    with pytest.raises(StageError, match="no papers"):
        ingest.run(ctx())


# ── Detectors ─────────────────────────────────────────────────────────────────

def test_cross_field_detects_diverse_citations_once():
    add_paper("2412.00001", title="Universal routing")
    with db.conn() as c:
        graph.add_citations(c, "arxiv:2412.00001", {"citations": [
            {"paperId": f"c{i}", "fieldsOfStudy": [field], "isInfluential": True,
             "contexts": ["We adopt their routing."]}
            for i, field in enumerate(["Biology", "Physics", "Medicine", "Economics"])]})
    assert cross_field.run(settings.load())["signals"] == 1
    s = db.fetch_one("SELECT * FROM signalzero.signals")
    assert s["subject"] == "2412.00001" and s["paper_ids"] == ["2412.00001"]
    assert sorted(s["details"]["all_citing_fields"]) == ["Biology", "Economics", "Medicine", "Physics"]
    assert cross_field.run(settings.load())["signals"] == 0  # deduplicated


def test_vocab_drift_detects_a_rising_term():
    words = "routing study evaluation network"
    for i in range(14):
        db.execute("INSERT INTO signalzero.term_history (term, day, rel_freq) VALUES ('liquid routing', %s, 1.0)",
                   (TODAY - datetime.timedelta(days=14 - i),))
    for i in range(6):
        add_paper(f"2412.0000{i}", abstract=f"We study liquid routing in networks. {words}")
    stats = vocab_drift.run(settings.load(), today=TODAY)
    assert stats["signals"] >= 1
    terms = [r["subject"] for r in db.fetch_all("SELECT subject FROM signalzero.signals WHERE type = 'vocab_drift'")]
    assert "liquid routing" in terms
    assert vocab_drift.run(settings.load(), today=TODAY)["signals"] == 0


def test_convergent_needs_independent_authors():
    text = "Diffusion policies for robot grasping with tactile feedback"
    for i, author in enumerate(["Ann Lee", "Bo Chen", "Cy Diaz"]):
        add_paper(f"2412.0001{i}", abstract=text, authors=(author,))
    add_paper("2412.00020", abstract="Something entirely different about compilers", authors=("Di Eve",))
    assert convergent.run(settings.load(), today=TODAY)["signals"] == 1
    s = db.fetch_one("SELECT * FROM signalzero.signals WHERE type = 'convergent'")
    assert s["paper_ids"] == ["2412.00010", "2412.00011", "2412.00012"]
    assert convergent.run(settings.load(), today=TODAY)["signals"] == 0

    db.execute("DELETE FROM signalzero.signals")
    db.execute("UPDATE signalzero.papers SET authors = ARRAY['Ann Lee'] WHERE arxiv_id LIKE '2412.0001%%'")
    assert convergent.run(settings.load(), today=TODAY)["signals"] == 0


def test_hackernews_detector_and_cache():
    add_paper("2412.00001", title="Tiny models")
    add_paper("2412.00002", title="Quiet paper")
    calls = []

    def handler(request):
        calls.append(request.url.params["query"])
        if request.url.params["query"] == "2412.00001":
            return httpx.Response(200, json={"hits": [
                {"objectID": "1", "title": "Tiny models are great", "url": "https://arxiv.org/abs/2412.00001v2",
                 "points": 120, "num_comments": 30, "created_at": "2026-12-20T00:00:00Z"},
                {"objectID": "2", "title": "Unrelated", "url": "https://arxiv.org/abs/2412.000019",
                 "points": 999, "num_comments": 5}]})
        return httpx.Response(200, json={"hits": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stats = hackernews.run(settings.load(), client=client, sleep=lambda _s: None, today=TODAY)
    assert stats["signals"] == 1 and stats["discussed"] == 1
    s = db.fetch_one("SELECT * FROM signalzero.signals WHERE type = 'hn_community'")
    assert s["details"]["points"] == 120  # the look-alike id with 999 points was ignored
    hackernews.run(settings.load(), client=client, sleep=lambda _s: None, today=TODAY)
    assert len(calls) == 2  # second run answered from the cache


def test_hackernews_reports_total_failure():
    add_paper("2412.00001")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(Exception, match="HackerNews"):
        hackernews.run(settings.load(), client=client, sleep=lambda _s: None, today=TODAY)


def test_detect_stage_runs_every_detector_and_reports_failures(monkeypatch):
    monkeypatch.setattr(detect.convergent, "run", lambda cfg: (_ for _ in ()).throw(RuntimeError("boom")))
    settings.save_group("sources", {"hackernews_enabled": False})
    c = ctx()
    with pytest.raises(StageError, match="convergent: boom"):
        detect.run(c)
    assert set(c.stats["detect"]) >= {"vocab_drift", "cross_field", "convergent", "hn_community"}


# ── Analyse, alerts, digest ───────────────────────────────────────────────────

@pytest.fixture
def webhooks(monkeypatch):
    sent = []

    def handler(request):
        sent.append((request.url.host, json.loads(request.content)))
        return httpx.Response(204)

    monkeypatch.setattr(analyse.notify, "new_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    settings.save_group("delivery", {"slack_webhook_url": "https://hooks.slack.com/services/T/B/x"})
    return sent


def test_analyse_writes_briefs_judges_and_alerts(fake_llm, webhooks):
    add_paper("2412.00001", title="Universal routing", abstract="Routing everywhere.")
    add_paper("2412.00002", title="Trendy", abstract="We use the fad term a lot.")
    strong = add_signal("cross_field", "2412.00001", confidence=0.75,
                        details={"arxiv_id": "2412.00001", "title": "Universal routing",
                                 "all_citing_fields": ["Biology", "Physics"]})
    weak = add_signal("vocab_drift", "fad term", confidence=0.6, details={"term": "fad term"}, paper_ids=[])
    llm = fake_llm(replies={"fad term": {"brief": "A passing fad.", "assessment": "incremental"}},
                   default={"brief": "## Core Novelty\nNovel and broad.", "assessment": "breakthrough"})
    stats = analyse.run(ctx(llm))
    assert stats["analysed"] == 2 and stats["alerts_sent"] == 1
    s = db.fetch_one("SELECT * FROM signalzero.signals WHERE id = %s", (strong,))
    assert s["assessment"] == "breakthrough" and s["confidence"] == pytest.approx(0.85) and s["status"] == "growing"
    assert s["notified_at"] is not None
    w = db.fetch_one("SELECT * FROM signalzero.signals WHERE id = %s", (weak,))
    assert w["status"] == "false_positive" and w["notified_at"] is None
    assert "Universal routing" in llm.prompts[0] or "Universal routing" in llm.prompts[1]
    assert webhooks[0][0] == "hooks.slack.com" and "Biology, Physics" in webhooks[0][1]["text"]

    assert analyse.run(ctx(llm))["queued"] == 0  # nothing analysed or alerted twice
    assert len(webhooks) == 1


def test_analyse_without_provider_does_not_burn_attempts():
    add_signal("cross_field", "2412.00001")
    stats = analyse.run(ctx())
    assert stats["analysed"] == 0 and "no AI provider" in stats["note"]
    assert db.fetch_one("SELECT attempts FROM signalzero.signals")["attempts"] == 0


def test_analyse_gives_up_on_signals_without_material(fake_llm):
    add_signal("cross_field", "9999.99999", details={"arxiv_id": "9999.99999"})
    with pytest.raises(StageError, match="No source material"):
        analyse.run(ctx(fake_llm()))
    row = db.fetch_one("SELECT attempts, brief FROM signalzero.signals")
    assert row["attempts"] == analyse.MAX_ATTEMPTS and row["brief"] is None


def test_llm_failure_is_retried_on_later_runs(fake_llm):
    add_paper("2412.00001", title="Universal routing")
    add_signal("cross_field", "2412.00001", details={"arxiv_id": "2412.00001", "title": "Universal routing"})
    with pytest.raises(StageError):
        analyse.run(ctx(fake_llm(fail=("Universal routing",))))
    assert db.fetch_one("SELECT attempts FROM signalzero.signals")["attempts"] == 1
    assert analyse.run(ctx(fake_llm()))["analysed"] == 1


def test_digest_sends_top_signals(webhooks, monkeypatch):
    monkeypatch.setattr(digest.notify, "new_client", analyse.notify.new_client)
    add_signal("cross_field", "2412.00001", confidence=0.9, brief="Top.", status="growing")
    add_signal("cross_field", "2412.00002", confidence=0.5, brief=None)
    add_signal("cross_field", "2412.00003", confidence=0.95, brief="Wrong.", status="false_positive")
    stats = digest.run(ctx())
    assert stats["signals"] == 1 and stats["sent"]
    text = json.dumps(webhooks[-1][1])
    assert "Top." in text and "Wrong." not in text


def test_digest_without_channel_is_not_an_error():
    assert digest.run(ctx())["note"] == "no delivery channel configured"


# ── Purge ─────────────────────────────────────────────────────────────────────

def test_purge_keeps_recent_data_and_signals():
    old = TODAY - datetime.timedelta(days=400)
    add_paper("2001.00001", published=old)
    add_paper("2412.00001")
    with db.conn() as c:
        graph.add_citations(c, "arxiv:2001.00001", {"citations": [{"paperId": "x", "fieldsOfStudy": ["Biology"]}]})
    add_signal("cross_field", "2001.00001")
    db.execute("INSERT INTO signalzero.term_history VALUES ('t', %s, 1), ('t', %s, 1)", (old, TODAY))
    stats = purge.run(ctx())
    assert stats["papers"] == 1 and stats["term_history"] == 1 and stats["works"] == 2
    assert [r["arxiv_id"] for r in db.fetch_all("SELECT arxiv_id FROM signalzero.papers")] == ["2412.00001"]
    assert db.fetch_one("SELECT count(*) AS n FROM signalzero.signals")["n"] == 1
    assert db.fetch_one("SELECT count(*) AS n FROM signalzero.citations")["n"] == 0


def test_fake_embed_is_384_dimensions():
    assert len(fake_embed("x")) == 384
