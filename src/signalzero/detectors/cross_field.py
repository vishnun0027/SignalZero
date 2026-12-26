"""Cross-field citation anomaly detector, robust against citation inflation.

Flags ingested papers cited from several distinct fields, which suggests a
general-purpose mechanism. Four strategies keep AI-assisted literature tools,
which raise cross-field citation rates everywhere, from making every paper look
anomalous:

1. Influential citations (Semantic Scholar's isInfluential) weigh more.
2. Citation contexts are classified as methodology use or background mention.
3. Field spread becomes a Z-score against papers from the same origin field.
4. Those baselines are recomputed after every ingestion.

See docs/cross_field_inflation_hardening.md.
"""

import re
from typing import Any

from loguru import logger

from signalzero import db, signals
from signalzero.detectors import baseline

DEDUP_DAYS = 30
CANDIDATES = 10
CORE_AI_FIELDS = {"cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.NE"}

METHODOLOGY_PATTERNS = [
    r"\bwe use\b", r"\bwe adopt\b", r"\bwe follow\b", r"\bwe employ\b",
    r"\bwe apply\b", r"\bwe extend\b", r"\bwe build on\b", r"\bwe modify\b",
    r"\bbased on\b", r"\bfollowing the approach\b", r"\busing the method\b",
    r"\barchitecture from\b", r"\bour model is based on\b", r"\bwe fine-tune\b",
    r"\bwe leverage\b", r"\bwe implement\b", r"\binspired by\b",
    r"\badapted from\b", r"\bwe trained\b", r"\bwe pretrain\b",
]
BACKGROUND_PATTERNS = [
    r"\bhas been shown\b", r"\bprevious work\b", r"\bprior work\b",
    r"\brelated work\b", r"\bprior study\b", r"\bit is known that\b",
    r"\bliterature\b", r"\bsurvey\b", r"\breview of\b",
    r"\bexisting methods\b", r"\brecent advances\b", r"\bstate of the art\b",
    r"\bhas demonstrated\b", r"\bhave shown\b",
]
_METHODOLOGY_RE = [re.compile(p, re.IGNORECASE) for p in METHODOLOGY_PATTERNS]
_BACKGROUND_RE = [re.compile(p, re.IGNORECASE) for p in BACKGROUND_PATTERNS]


def classify_citation_intent(context: str | None) -> str:
    """'methodology', 'background' or 'unknown', from keywords in the citation context.
    Semantic Scholar's own intents field is mostly empty."""
    if not context:
        return "unknown"
    methodology = sum(1 for p in _METHODOLOGY_RE if p.search(context))
    background = sum(1 for p in _BACKGROUND_RE if p.search(context))
    if methodology > background:
        return "methodology"
    if background > methodology:
        return "background"
    return "unknown"


def relative_zscore(field_spread: float, base: dict | None) -> float:
    """How unusual the spread is for papers from the same origin field. Without a reliable
    baseline, a conservative prior (mean 1.5, deviation 1.0) is used."""
    if not base or base["paper_count"] < baseline.MIN_PAPERS:
        return (field_spread - 1.5) / 1.0
    return (field_spread - base["avg_field_spread"]) / max(0.1, base["stddev_field_spread"])


def score(record: dict[str, Any], base: dict | None) -> tuple[float, dict[str, Any]]:
    """Confidence and signal details for one candidate paper."""
    all_fields = list(record["all_citing_fields"] or [])
    influential_fields = list(record["influential_citing_fields"] or [])
    field_spread = len(all_fields)
    influential_spread = len(influential_fields)
    influential_count = int(record["influential_count"] or 0)

    # Strategy 1: citations that never leave core AI, or one broad domain, count for less.
    broad = {f.split(".")[0] for f in all_fields}
    core_ai = sum(1 for f in all_fields if f in CORE_AI_FIELDS)
    effective_spread = float(field_spread)
    if core_ai == len(all_fields) and len(all_fields) > 1:
        effective_spread = max(1.0, field_spread * 0.6)
    elif len(broad) == 1:
        effective_spread = max(1.0, field_spread * 0.8)

    # Strategy 2: methodology use versus background mention.
    intents = [classify_citation_intent(c) for c in record["citation_contexts"] or []]
    methodology, background = intents.count("methodology"), intents.count("background")
    methodology_ratio = methodology / (methodology + background) if methodology + background else 0.5

    # Strategies 3 and 4: Z-score against the rolling baseline of the origin field.
    z_score = relative_zscore(effective_spread, base)

    # Weights: rarity 35%, influential spread 30%, intent 20%, influential count up to 15%.
    confidence = min(0.99, max(0.05,
        min(1.0, z_score / 4.0) * 0.35
        + min(1.0, influential_spread / 5.0) * 0.30
        + methodology_ratio * 0.20
        + min(0.15, influential_count / 20.0)
    ))
    details = {
        "arxiv_id": record["arxiv_id"],
        "title": record["title"],
        "origin_field": record["origin_field"],
        "field_spread": field_spread,
        "influential_field_spread": influential_spread,
        "all_citing_fields": all_fields,
        "influential_citing_fields": influential_fields,
        "total_citations": int(record["total_citations"] or 0),
        "influential_count": influential_count,
        "methodology_ratio": round(methodology_ratio, 3),
        "z_score": round(z_score, 3),
        "effective_spread": round(effective_spread, 3),
        "published_date": str(record["published_date"]),
    }
    return confidence, details


def candidates(min_fields: int, limit: int = CANDIDATES) -> list[dict[str, Any]]:
    return db.fetch_all(
        """SELECT substr(w.key, 7) AS arxiv_id, w.title, w.published_date,
                  coalesce(w.primary_field, 'unknown') AS origin_field,
                  array_agg(DISTINCT cw.primary_field) FILTER (WHERE cw.primary_field IS NOT NULL)
                      AS all_citing_fields,
                  array_agg(DISTINCT cw.primary_field) FILTER (WHERE e.is_influential AND cw.primary_field IS NOT NULL)
                      AS influential_citing_fields,
                  count(*) AS total_citations,
                  count(*) FILTER (WHERE e.is_influential) AS influential_count,
                  array_agg(e.context) FILTER (WHERE e.context IS NOT NULL) AS citation_contexts
             FROM signalzero.works w
             JOIN signalzero.citations e ON e.cited_key = w.key
             JOIN signalzero.works cw ON cw.key = e.citing_key
            WHERE w.published_date IS NOT NULL AND w.key LIKE 'arxiv:%%'
            GROUP BY w.key
           HAVING count(DISTINCT cw.primary_field) >= %(min_fields)s
            ORDER BY count(DISTINCT cw.primary_field) FILTER (WHERE e.is_influential) DESC,
                     count(DISTINCT cw.primary_field) DESC, w.key
            LIMIT %(limit)s""",
        {"min_fields": min_fields, "limit": limit},
    )


def run(cfg: Any) -> dict[str, Any]:
    bases = baseline.load()
    found = candidates(cfg.detection.cross_field_min_fields)
    created = 0
    for record in found:
        confidence, details = score(record, bases.get(record["origin_field"]))
        if signals.record("cross_field", record["arxiv_id"], confidence, details, DEDUP_DAYS,
                          paper_ids=[record["arxiv_id"]]):
            created += 1
            logger.info(f"Cross-field: {record['title']} z={details['z_score']} "
                        f"influential_spread={details['influential_field_spread']} conf={confidence:.2f}")
    return {"candidates": len(found), "signals": created}
