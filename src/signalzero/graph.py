"""The citation graph in Postgres (works and citations), which replaces Neo4j.

A work is keyed 'arxiv:<id>' when it has an arXiv id, else 's2:<paperId>', so
the same paper is one node whether it was ingested, cited or citing.
"""

from typing import Any

import psycopg

from signalzero.sources import base_arxiv_id

MAX_CONTEXT = 500


def work_key(arxiv_id: str | None = None, s2_id: str | None = None) -> str | None:
    if arxiv_id:
        return f"arxiv:{base_arxiv_id(arxiv_id)}"
    if s2_id:
        return f"s2:{s2_id}"
    return None


def _s2_key(item: dict) -> str | None:
    external = item.get("externalIds") or {}
    return work_key(external.get("ArXiv"), item.get("paperId"))


def _s2_field(item: dict) -> str | None:
    fields = item.get("fieldsOfStudy") or []
    return fields[0] if fields else None


def upsert_paper_work(c: psycopg.Connection, paper: dict[str, Any]) -> str:
    """The node of an ingested paper. Ingested data wins over what citations said about it."""
    key = work_key(paper["arxiv_id"])
    c.execute(
        """INSERT INTO signalzero.works (key, title, primary_field, published_date) VALUES (%s, %s, %s, %s)
           ON CONFLICT (key) DO UPDATE SET title = EXCLUDED.title, primary_field = EXCLUDED.primary_field,
                                           published_date = EXCLUDED.published_date""",
        (key, paper["title"], paper["primary_category"], paper["published_date"]),
    )
    return key


def _upsert_work(c: psycopg.Connection, key: str, item: dict) -> None:
    c.execute(
        """INSERT INTO signalzero.works (key, title, primary_field) VALUES (%s, %s, %s)
           ON CONFLICT (key) DO UPDATE SET title = COALESCE(works.title, EXCLUDED.title),
                                           primary_field = COALESCE(works.primary_field, EXCLUDED.primary_field)""",
        (key, (item.get("title") or "")[:500] or None, _s2_field(item)),
    )


def add_citations(c: psycopg.Connection, paper_key: str, s2: dict[str, Any]) -> int:
    """Stores the paper's references (outbound) and citations (inbound, with influence and
    context). Returns the number of edges written."""
    edges = 0
    for ref in s2.get("references") or []:
        key = _s2_key(ref)
        if not key or key == paper_key:
            continue
        _upsert_work(c, key, ref)
        c.execute("INSERT INTO signalzero.citations (citing_key, cited_key) VALUES (%s, %s) "
                  "ON CONFLICT DO NOTHING", (paper_key, key))
        edges += 1
    for cit in s2.get("citations") or []:
        key = _s2_key(cit)
        if not key or key == paper_key:
            continue
        _upsert_work(c, key, cit)
        contexts = cit.get("contexts") or []
        context = (contexts[0] or "")[:MAX_CONTEXT] if contexts else None
        c.execute(
            """INSERT INTO signalzero.citations (citing_key, cited_key, is_influential, context)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (citing_key, cited_key) DO UPDATE
                   SET is_influential = EXCLUDED.is_influential, context = EXCLUDED.context""",
            (key, paper_key, bool(cit.get("isInfluential")), context or None),
        )
        edges += 1
    return edges


def neighbourhood(c: psycopg.Connection, arxiv_id: str, limit: int = 200) -> dict[str, list[dict]]:
    """Papers citing and cited by one paper, for the graph endpoint."""
    key = work_key(arxiv_id)
    center = c.execute("SELECT key, title, primary_field FROM signalzero.works WHERE key = %s", (key,)).fetchone()
    if not center:
        return {"nodes": [], "links": []}
    rows = c.execute(
        """SELECT 'citing' AS direction, w.key, w.title, w.primary_field FROM signalzero.citations e
             JOIN signalzero.works w ON w.key = e.citing_key WHERE e.cited_key = %(k)s
           UNION ALL
           SELECT 'cited', w.key, w.title, w.primary_field FROM signalzero.citations e
             JOIN signalzero.works w ON w.key = e.cited_key WHERE e.citing_key = %(k)s
           LIMIT %(limit)s""",
        {"k": key, "limit": limit},
    ).fetchall()
    nodes = [{"id": center["key"], "label": center["title"] or arxiv_id, "group": center["primary_field"], "val": 15}]
    seen = {center["key"]}
    links = []
    for r in rows:
        if r["key"] not in seen:
            seen.add(r["key"])
            nodes.append({"id": r["key"], "label": r["title"] or r["key"], "group": r["primary_field"], "val": 10})
        source, target = (r["key"], key) if r["direction"] == "citing" else (key, r["key"])
        links.append({"source": source, "target": target, "type": "CITES"})
    return {"nodes": nodes, "links": links}
