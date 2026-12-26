"""Storing detected signals without repeating recent ones."""

from typing import Any

from loguru import logger
from psycopg.types.json import Jsonb

from signalzero import db

TYPES = ("cross_field", "vocab_drift", "convergent", "hn_community")
STATUSES = ("emerging", "growing", "mainstream", "false_positive")
TYPE_LABELS = {
    "cross_field": "Cross-field citation anomaly",
    "vocab_drift": "Vocabulary emergence",
    "convergent": "Convergent discovery",
    "hn_community": "HackerNews community signal",
}


def record(type_: str, subject: str, confidence: float, details: dict[str, Any], dedup_days: int,
           paper_ids: list[str] | None = None, match_papers: bool = False) -> int | None:
    """Inserts a signal unless one of the same type was recorded for the same subject (or,
    with match_papers, for any of the same papers) within dedup_days. Returns the new id."""
    paper_ids = paper_ids or []
    with db.conn() as c:
        # Serialise per type so two detectors runs cannot both insert the same subject.
        c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"signal:{type_}",))
        existing = c.execute(
            """SELECT id FROM signalzero.signals
                WHERE type = %(type)s AND created_at > now() - make_interval(days => %(days)s)
                  AND (subject = %(subject)s OR (%(match)s AND paper_ids && %(papers)s::text[]))
                LIMIT 1""",
            {"type": type_, "days": dedup_days, "subject": subject, "match": match_papers, "papers": paper_ids},
        ).fetchone()
        if existing:
            return None
        row = c.execute(
            "INSERT INTO signalzero.signals (type, subject, paper_ids, confidence, details) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (type_, subject, paper_ids, round(float(confidence), 4), Jsonb(details)),
        ).fetchone()
    logger.info(f"New {type_} signal #{row['id']}: {subject} (confidence {confidence:.2f})")
    return int(row["id"])
