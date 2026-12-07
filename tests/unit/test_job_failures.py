from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine

from scripts import main
from signalzero.services import database, ingestion, notifications
from signalzero.services.database import InMemoryNeo4j
from signalzero.utils.config import settings


@pytest.fixture(name="pipeline")
def fixture_pipeline():
    """Runs the daily pipeline with every step mocked and no signals waiting for analysis."""
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value = []
    with patch.multiple(
        main, init_postgres=MagicMock(), require_configured_database=MagicMock(), get_db=lambda: iter([db]),
        get_neo4j=MagicMock(), ingest_daily_papers=MagicMock(), run_vocab_emergence_detector=MagicMock(),
        run_cross_field_detector=MagicMock(), run_convergent_discovery_detector=MagicMock(), run_hn_detector=MagicMock(),
    ):
        yield main


def test_healthy_pipeline_reports_no_failures(pipeline):
    assert pipeline.run_pipeline() == 0
    pipeline.run_cross_field_detector.assert_called_once()


def test_failed_ingestion_is_reported_and_detectors_still_run(pipeline):
    pipeline.ingest_daily_papers.side_effect = RuntimeError("arXiv down")
    assert pipeline.run_pipeline() == 1
    pipeline.run_hn_detector.assert_called_once()


def test_neo4j_outage_is_reported_and_creates_no_demo_signals(pipeline):
    pipeline.get_neo4j.return_value = InMemoryNeo4j()
    assert pipeline.run_pipeline() == 1
    pipeline.run_cross_field_detector.assert_not_called()


def test_no_papers_is_an_error():
    with patch.object(ingestion, "fetch_arxiv_papers", return_value=[]), pytest.raises(RuntimeError, match="no papers"):
        ingestion.ingest_daily_papers(MagicMock())


def test_sqlite_fallback_is_an_error(monkeypatch):
    monkeypatch.setattr(database, "engine", create_engine("sqlite://"))
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql://example")
    with pytest.raises(RuntimeError, match="not reachable"):
        database.require_configured_database()


def test_undelivered_digest_is_an_error(monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_WEBHOOK_URL", "https://example.invalid")
    with patch.object(notifications, "send_weekly_digest_discord", return_value=False), pytest.raises(RuntimeError):
        notifications.compile_and_send_weekly_digest(MagicMock(**{
            "query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value": [1]}))
