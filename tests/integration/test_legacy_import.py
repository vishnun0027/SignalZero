"""Import from a simulated SignalZero 1.x database, Neo4j graph and Redis history."""

import datetime
import json

import pytest
from tests_support import legacy_url

from signalzero import db, legacy_import

pytestmark = pytest.mark.usefixtures("clean_db")

LEGACY_SCHEMA = """
DROP TABLE IF EXISTS public.paper_embeddings, public.signals, public.cross_field_baselines, public.papers;
CREATE TABLE public.papers (
    id SERIAL PRIMARY KEY, arxiv_id VARCHAR(50) UNIQUE NOT NULL, title VARCHAR(255) NOT NULL, summary TEXT NOT NULL,
    published_date DATE NOT NULL, authors TEXT NOT NULL, primary_category VARCHAR(50) NOT NULL,
    all_categories VARCHAR(255) NOT NULL, semantic_scholar_id VARCHAR(100), citation_count INT DEFAULT 0,
    reference_count INT DEFAULT 0, influential_citation_count INT DEFAULT 0, created_at TIMESTAMP);
CREATE TABLE public.paper_embeddings (
    id SERIAL PRIMARY KEY, paper_id VARCHAR(50) UNIQUE NOT NULL REFERENCES public.papers(arxiv_id) ON DELETE CASCADE,
    embedding TEXT NOT NULL);
CREATE TABLE public.signals (
    id SERIAL PRIMARY KEY, type VARCHAR(50) NOT NULL, confidence FLOAT NOT NULL, trigger_details TEXT NOT NULL,
    brief TEXT, status VARCHAR(50), created_at TIMESTAMP, updated_at TIMESTAMP);
CREATE TABLE public.cross_field_baselines (
    id SERIAL PRIMARY KEY, origin_field VARCHAR(50) UNIQUE NOT NULL, avg_field_spread FLOAT,
    stddev_field_spread FLOAT, paper_count INT, computed_at TIMESTAMP);
"""

NOW = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
OLD = NOW - datetime.timedelta(days=30)


@pytest.fixture
def legacy():
    url = legacy_url()
    with db.connect(url, autocommit=True) as c:
        c.execute(LEGACY_SCHEMA)
        c.execute("""INSERT INTO public.papers (arxiv_id, title, summary, published_date, authors, primary_category,
                         all_categories, semantic_scholar_id, citation_count, created_at) VALUES
                     ('2412.00001v2', 'Universal routing', 'Routing everywhere.', '2026-12-01', 'Ann Lee, Bo Chen',
                      'cs.LG', 'cs.LG, stat.ML', 's2-1', 4, %s),
                     ('2412.00002v1', 'Second', 'More.', '2026-12-02', 'Cy Diaz', 'cs.CL', 'cs.CL', NULL, 0, %s)""",
                  (OLD, OLD))
        c.execute("INSERT INTO public.paper_embeddings (paper_id, embedding) VALUES (%s, %s), (%s, %s)",
                  ("2412.00001v2", json.dumps([0.1] * 384), "2412.00002v1", json.dumps([0.1] * 10)))
        c.execute("""INSERT INTO public.signals (type, confidence, trigger_details, brief, status, created_at,
                         updated_at) VALUES
                     ('cross_field', 0.8, %s, 'An old brief.', 'growing', %s, %s),
                     ('convergent', 0.6, %s, NULL, 'emerging', %s, %s),
                     ('vocab_drift', 0.7, %s, NULL, 'emerging', %s, %s),
                     ('unknown_type', 0.5, '{}', NULL, 'emerging', %s, %s)""",
                  (json.dumps({"arxiv_id": "2412.00001v2", "all_citing_fields": ["Biology"]}), OLD, OLD,
                   json.dumps({"papers": [{"arxiv_id": "2412.00002v1"}, {"arxiv_id": "2412.00001v2"}]}), OLD, OLD,
                   json.dumps({"term": "liquid routing"}), NOW, NOW, OLD, OLD))
        c.execute("INSERT INTO public.cross_field_baselines (origin_field, avg_field_spread, stddev_field_spread, "
                  "paper_count, computed_at) VALUES ('cs.LG', 2.0, 0.5, 40, %s)", (OLD,))
    return url


def fake_neo4j(uri, user, password):
    assert (uri, user, password) == ("neo4j+s://graph.example", "neo4j", "pw")
    return iter([
        {"citing": {"s2_id": "c1", "title": "Bio paper", "primary_field": "Biology"},
         "cited": {"arxiv_id": "2412.00001v2", "title": "Universal routing", "primary_field": "cs.LG"},
         "is_influential": True, "context": "We adopt this routing."},
        {"citing": {"arxiv_id": "2412.00001v1"},
         "cited": {"arxiv_id": "2101.00001", "title": "Ref", "primary_field": "unknown"},
         "is_influential": False, "context": None},
        {"citing": {"title": "no id"}, "cited": {"arxiv_id": "2412.00001"}, "is_influential": False, "context": None},
    ])


def fake_redis(url):
    assert url == "rediss://cache.example"
    return iter([("vocab_freq:liquid routing", json.dumps([{"date": "2026-12-01", "val": 1.5},
                                                           {"date": "2026-12-02", "val": 2.5}])),
                 ("vocab_freq:broken", "not json")])


def run(url, **kw):
    return legacy_import.run(url, "neo4j+s://graph.example", "neo4j", "pw", "rediss://cache.example",
                             read_neo4j=fake_neo4j, read_redis=fake_redis, **kw)


def test_full_import_is_idempotent(legacy):
    counts = run(legacy)
    assert counts == {"papers": 2, "embeddings": 1, "signals": 3, "baselines": 1, "citations": 2, "term_points": 2}

    p = db.fetch_one("SELECT * FROM signalzero.papers WHERE arxiv_id = '2412.00001'")
    assert p["authors"] == ["Ann Lee", "Bo Chen"] and p["categories"] == ["cs.LG", "stat.ML"]
    assert p["embedding"] is not None and p["citation_count"] == 4 and p["s2_checked_at"] is None

    signals = {s["type"]: s for s in db.fetch_all("SELECT * FROM signalzero.signals")}
    assert signals["cross_field"]["subject"] == "2412.00001" and signals["cross_field"]["brief"] == "An old brief."
    assert signals["convergent"]["paper_ids"] == ["2412.00001", "2412.00002"]
    # Never alerted again; old signals without a brief are not sent to the LLM now.
    assert all(s["notified_at"] is not None for s in signals.values())
    assert signals["convergent"]["attempts"] == 3
    assert signals["vocab_drift"]["attempts"] == 0

    edges = db.fetch_all("SELECT citing_key, cited_key, is_influential FROM signalzero.citations ORDER BY 1")
    assert [(e["citing_key"], e["cited_key"]) for e in edges] == [
        ("arxiv:2412.00001", "arxiv:2101.00001"), ("s2:c1", "arxiv:2412.00001")]
    assert db.fetch_one("SELECT primary_field FROM signalzero.works WHERE key = 'arxiv:2101.00001'")[
        "primary_field"] is None
    assert db.fetch_one("SELECT count(*) AS n FROM signalzero.term_history")["n"] == 2
    assert legacy_import.last_import()["papers"] == 2

    again = run(legacy)
    assert again == {"papers": 0, "embeddings": 0, "signals": 0, "baselines": 1, "citations": 0, "term_points": 0}


def test_optional_sources_are_skipped_when_not_configured(legacy):
    counts = legacy_import.run(legacy)
    assert counts["citations"].startswith("skipped") and counts["term_points"].startswith("skipped")
    assert counts["papers"] == 2


def test_a_failing_optional_source_keeps_postgres_data_and_records_no_success(legacy):
    def broken(*args):
        raise ConnectionError("Neo4j is gone")

    with pytest.raises(legacy_import.ImportErrorWithHint, match="Neo4j"):
        legacy_import.run(legacy, "neo4j+s://graph.example", "neo4j", "pw", read_neo4j=broken)
    assert db.fetch_one("SELECT count(*) AS n FROM signalzero.papers")["n"] == 2
    assert legacy_import.last_import() is None


def test_not_a_signalzero_database(legacy):
    with db.connect(legacy, autocommit=True) as c:
        c.execute("DROP TABLE public.paper_embeddings, public.papers")
    with pytest.raises(legacy_import.ImportErrorWithHint, match="public.papers"):
        legacy_import.run(legacy)
