"""Retention: delete papers, citations and history older than the configured number of days.
Signals are kept."""

from typing import Any

from loguru import logger

from signalzero import cache, db
from signalzero.pipeline import StageContext


def run(ctx: StageContext) -> dict[str, Any]:
    days = ctx.cfg.retention.retention_days
    with db.conn() as c:
        papers = c.execute(
            "DELETE FROM signalzero.papers WHERE published_date < current_date - %s", (days,)).rowcount
        # Ingested works of deleted papers, with their citations (cascade).
        works = c.execute(
            "DELETE FROM signalzero.works WHERE published_date < current_date - %s", (days,)).rowcount
        # Works that no citation refers to any more.
        orphans = c.execute(
            """DELETE FROM signalzero.works w WHERE w.published_date IS NULL
                 AND NOT EXISTS (SELECT 1 FROM signalzero.citations e WHERE e.citing_key = w.key)
                 AND NOT EXISTS (SELECT 1 FROM signalzero.citations e WHERE e.cited_key = w.key)""").rowcount
        terms = c.execute(
            "DELETE FROM signalzero.term_history WHERE day < current_date - %s", (days,)).rowcount
        runs = c.execute(
            "DELETE FROM signalzero.job_runs WHERE status NOT IN ('queued', 'running') "
            "AND queued_at < now() - make_interval(days => %s)", (days,)).rowcount
        calls = c.execute(
            "DELETE FROM signalzero.llm_calls WHERE created_at < now() - make_interval(days => %s)", (days,)).rowcount
    stats = {"days": days, "papers": papers, "works": works + orphans, "term_history": terms, "job_runs": runs,
             "llm_calls": calls, "cache": cache.purge_expired()}
    ctx.stats["purge"] = stats
    logger.info(f"Purged data older than {days} days: {stats}")
    return stats
