"""Ingest stage: new arXiv papers, their embeddings, and citations from Semantic Scholar.

Citations arrive weeks or months after a paper is published, so besides the new
papers, a few older papers are re-checked on every run (oldest check first).
"""

from typing import Any

from loguru import logger

from signalzero import db, embeddings, graph, sources
from signalzero.detectors import baseline
from signalzero.pipeline import StageContext, StageError
from signalzero.sources import SourceError, arxiv
from signalzero.sources.semantic_scholar import SemanticScholar

RECHECK_NEW_AFTER_DAYS = 7
REFRESH_AFTER_DAYS = 14
MAX_S2_ERRORS_IN_A_ROW = 3

_PAPER_COLUMNS = "id, arxiv_id, title, primary_category, published_date"


def store_paper(p: dict[str, Any]) -> dict:
    """Inserts or updates a paper and its graph node. Returns id, whether it is new,
    whether it needs an embedding, and when Semantic Scholar was last asked."""
    with db.conn() as c:
        row = c.execute(
            """INSERT INTO signalzero.papers (arxiv_id, title, abstract, authors, published_date, primary_category,
                                              categories)
               VALUES (%(arxiv_id)s, %(title)s, %(abstract)s, %(authors)s, %(published_date)s, %(primary_category)s,
                       %(categories)s)
               ON CONFLICT (arxiv_id) DO UPDATE SET
                   title = EXCLUDED.title, authors = EXCLUDED.authors, categories = EXCLUDED.categories,
                   primary_category = EXCLUDED.primary_category,
                   embedding = CASE WHEN papers.abstract = EXCLUDED.abstract THEN papers.embedding END,
                   abstract = EXCLUDED.abstract
               RETURNING id, (xmax = 0) AS inserted, embedding IS NULL AS needs_embedding,
                         s2_checked_at > now() - make_interval(days => %(recheck)s) AS recently_checked""",
            {**p, "recheck": RECHECK_NEW_AFTER_DAYS},
        ).fetchone()
        graph.upsert_paper_work(c, p)
    return row


def add_embedding(paper_id: int, text: str) -> None:
    vector = embeddings.embed(text)
    db.execute("UPDATE signalzero.papers SET embedding = %s::vector WHERE id = %s",
               (db.vector_literal(vector), paper_id))


def enrich(s2: SemanticScholar, paper: dict) -> int:
    """Stores counts and citations for one paper. Returns the number of citation edges,
    or -1 if Semantic Scholar does not know the paper yet."""
    data = s2.paper(paper["arxiv_id"])
    with db.conn() as c:
        if data is None:
            c.execute("UPDATE signalzero.papers SET s2_checked_at = now() WHERE id = %s", (paper["id"],))
            return -1
        c.execute(
            """UPDATE signalzero.papers SET s2_paper_id = %s, citation_count = %s, reference_count = %s,
                      influential_citation_count = %s, s2_checked_at = now() WHERE id = %s""",
            (data.get("paperId"), data.get("citationCount") or 0, data.get("referenceCount") or 0,
             data.get("influentialCitationCount") or 0, paper["id"]),
        )
        key = graph.upsert_paper_work(c, paper)
        return graph.add_citations(c, key, data)


def due_for_refresh(limit: int, exclude: list[int]) -> list[dict]:
    if limit <= 0:
        return []
    return db.fetch_all(
        f"""SELECT {_PAPER_COLUMNS} FROM signalzero.papers
             WHERE (s2_checked_at IS NULL OR s2_checked_at < now() - make_interval(days => %s))
               AND NOT (id = ANY(%s))
             ORDER BY s2_checked_at NULLS FIRST, published_date DESC LIMIT %s""",
        (REFRESH_AFTER_DAYS, exclude, limit),
    )


def _enrich_all(ctx: StageContext, s2: SemanticScholar, papers: list[dict], stats: dict, errors: list[str],
                key: str) -> None:
    in_a_row = 0
    for paper in papers:
        if ctx.stopping():
            return
        try:
            edges = enrich(s2, paper)
        except SourceError as e:
            stats["s2_errors"] += 1
            errors.append(str(e))
            in_a_row += 1
            if in_a_row >= MAX_S2_ERRORS_IN_A_ROW:
                logger.error(f"Semantic Scholar failed {in_a_row} times in a row; skipping the rest: {e}")
                return
            continue
        in_a_row = 0
        if edges < 0:
            stats["s2_unknown"] += 1
        else:
            stats[key] += 1
            stats["citation_edges"] += edges


def run(ctx: StageContext) -> dict[str, Any]:
    cfg = ctx.cfg.sources
    stats: dict[str, Any] = {"fetched": 0, "new": 0, "updated": 0, "embedded": 0, "enriched": 0, "refreshed": 0,
                             "s2_unknown": 0, "s2_errors": 0, "citation_edges": 0}
    ctx.stats["ingest"] = stats
    if not cfg.arxiv_query:
        raise StageError("The arXiv query is empty. Set it in Settings, Sources.")
    try:
        found = arxiv.fetch(cfg.arxiv_query, cfg.papers_per_run)
    except SourceError as e:
        raise StageError(str(e)) from None
    stats["fetched"] = len(found)
    if not found:
        raise StageError("arXiv returned no papers for the query.")

    to_enrich: list[dict] = []
    embed_errors: list[str] = []
    for p in found:
        if ctx.stopping():
            break
        row = store_paper(p)
        stats["new" if row["inserted"] else "updated"] += 1
        if row["needs_embedding"]:
            try:
                add_embedding(row["id"], p["abstract"])
                stats["embedded"] += 1
            except Exception as e:  # noqa: BLE001 - model download or load failure; the paper is still stored
                embed_errors.append(f"{type(e).__name__}: {str(e)[:200]}")
        if not row["recently_checked"]:
            to_enrich.append({"id": row["id"], "arxiv_id": p["arxiv_id"], "title": p["title"],
                              "primary_category": p["primary_category"], "published_date": p["published_date"]})
    logger.info(f"arXiv: {stats['new']} new and {stats['updated']} known papers")

    s2_errors: list[str] = []
    with sources.new_client() as http:
        s2 = SemanticScholar(http, cfg.semantic_scholar_api_key)
        _enrich_all(ctx, s2, to_enrich, stats, s2_errors, "enriched")
        refresh = due_for_refresh(cfg.citation_refresh_per_run, [p["id"] for p in to_enrich])
        _enrich_all(ctx, s2, refresh, stats, s2_errors, "refreshed")
    stats["baseline_fields"] = baseline.compute()

    problems = []
    if embed_errors:
        problems.append(f"{len(embed_errors)} abstract(s) could not be embedded ({embed_errors[0]})")
    attempted = stats["enriched"] + stats["refreshed"] + stats["s2_unknown"] + stats["s2_errors"]
    if s2_errors and stats["s2_errors"] == attempted:
        problems.append(f"Semantic Scholar could not be read ({s2_errors[-1]})")
    if problems:
        raise StageError("; ".join(problems))
    return stats
