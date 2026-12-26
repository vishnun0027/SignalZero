"""One-time import of SignalZero 1.x data.

Sources, each optional except the first:
- the old Supabase database (public.papers, public.paper_embeddings, public.signals,
  public.cross_field_baselines), from LEGACY_DATABASE_URL;
- the Neo4j citation graph, from NEO4J_URI, NEO4J_USERNAME and NEO4J_PASSWORD;
- the Redis vocabulary history (keys vocab_freq:<term>), from REDIS_URL.

The sources are only read. Running the import again adds nothing twice. A successful run
is recorded so that `signalzero import-legacy --once` (used by deploy.sh) skips later runs.
"""

import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

import psycopg
from loguru import logger
from psycopg.types.json import Jsonb

from signalzero import db, graph
from signalzero.embeddings import DIMENSIONS
from signalzero.signals import STATUSES, TYPES
from signalzero.sources import base_arxiv_id

BATCH = 500
# Signals newer than this without a brief are left for the analysis stage; older ones are not
# worth an LLM call now.
ANALYSE_RECENT_DAYS = 7


class ImportErrorWithHint(RuntimeError):
    pass


IPV6_HINT = (
    "The old database host resolved to an IPv6 address, and Docker networks usually have no IPv6. "
    "Use the Supabase Session pooler instead: in the Supabase dashboard open Connect, copy the "
    "Session pooler string (host aws-0-<region>.pooler.supabase.com, port 5432, user postgres.<project-ref>), "
    "fill in your database password, set it as LEGACY_DATABASE_URL in .env, run `docker compose up -d`, then "
    "`docker compose exec app signalzero import-legacy`."
)

_SERVER_ADDRESS = re.compile(r'connection to server at "([^"]+)"')


def connection_hint(error: Exception) -> str:
    """A message for a failed connection to the old database. libpq messages name the host and
    port but never the password."""
    text = str(error)
    detail = " ".join(text.split())[:300]
    unreachable = "Network is unreachable" in text or "Cannot assign requested address" in text
    address = _SERVER_ADDRESS.search(text)
    if unreachable and address and ":" in address.group(1):
        return f"Could not reach the old database over IPv6 ({detail}). {IPV6_HINT}"
    if unreachable:
        return (f"Could not reach the old database ({detail}). "
                "Check the host in LEGACY_DATABASE_URL and the server's network.")
    if "password authentication failed" in text:
        return "The old database rejected the password. Copy the connection string again from the Supabase dashboard."
    return f"Could not connect to the old database: {detail}"


def _connect_source(source_url: str) -> psycopg.Connection:
    try:
        return db.connect(source_url, connect_timeout=15)
    except psycopg.OperationalError as e:
        raise ImportErrorWithHint(connection_hint(e)) from None


def _split(text: str | None) -> list[str]:
    return [p.strip() for p in (text or "").split(",") if p.strip()]


def _table_exists(src: psycopg.Connection, name: str) -> bool:
    return src.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (f"public.{name}",)).fetchone()["ok"]


def _batches(cursor: Iterable[dict], size: int = BATCH) -> Iterable[list[dict]]:
    batch: list[dict] = []
    for row in cursor:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


# ── Postgres ──────────────────────────────────────────────────────────────────


def _import_papers(src: psycopg.Connection) -> int:
    added = 0
    with src.cursor(name="legacy_papers") as cur:
        cur.execute("""SELECT arxiv_id, title, summary, published_date, authors, primary_category, all_categories,
                              semantic_scholar_id, citation_count, reference_count, influential_citation_count,
                              created_at
                         FROM public.papers ORDER BY id""")
        for rows in _batches(cur):
            with db.conn() as c:
                for r in rows:
                    paper = {
                        "arxiv_id": base_arxiv_id(r["arxiv_id"]),
                        "title": r["title"],
                        "abstract": r["summary"] or "",
                        "published_date": r["published_date"],
                        "authors": _split(r["authors"]),
                        "primary_category": r["primary_category"],
                        "categories": _split(r["all_categories"]) or [r["primary_category"]],
                    }
                    out = c.execute(
                        """INSERT INTO signalzero.papers
                               (arxiv_id, title, abstract, authors, published_date, primary_category, categories,
                                s2_paper_id, citation_count, reference_count, influential_citation_count, created_at)
                           VALUES (%(arxiv_id)s, %(title)s, %(abstract)s, %(authors)s, %(published_date)s,
                                   %(primary_category)s, %(categories)s, %(s2)s, %(cc)s, %(rc)s, %(icc)s, %(created)s)
                           ON CONFLICT (arxiv_id) DO NOTHING RETURNING id""",
                        {**paper, "s2": r["semantic_scholar_id"], "cc": r["citation_count"] or 0,
                         "rc": r["reference_count"] or 0, "icc": r["influential_citation_count"] or 0,
                         "created": r["created_at"] or datetime.now(timezone.utc)},
                    ).fetchone()
                    if out:
                        added += 1
                        graph.upsert_paper_work(c, paper)
    return added


def _import_embeddings(src: psycopg.Connection) -> int:
    added = 0
    if not _table_exists(src, "paper_embeddings"):
        return 0
    with src.cursor(name="legacy_embeddings") as cur:
        cur.execute("SELECT paper_id, embedding::text AS embedding FROM public.paper_embeddings ORDER BY id")
        for rows in _batches(cur):
            with db.conn() as c:
                for r in rows:
                    try:
                        vector = db.parse_vector(r["embedding"])
                    except (ValueError, TypeError):
                        vector = None
                    if not vector or len(vector) != DIMENSIONS:
                        continue
                    added += c.execute(
                        "UPDATE signalzero.papers SET embedding = %s::vector WHERE arxiv_id = %s AND embedding IS NULL",
                        (db.vector_literal(vector), base_arxiv_id(r["paper_id"])),
                    ).rowcount
    return added


def _signal_identity(type_: str, details: dict) -> tuple[str, list[str]] | None:
    if type_ in ("cross_field", "hn_community"):
        arxiv_id = details.get("arxiv_id")
        return (base_arxiv_id(arxiv_id), [base_arxiv_id(arxiv_id)]) if arxiv_id else None
    if type_ == "vocab_drift":
        return (details["term"], []) if details.get("term") else None
    ids = sorted({base_arxiv_id(p["arxiv_id"]) for p in details.get("papers", []) if p.get("arxiv_id")})
    return (",".join(ids), ids) if ids else None


def _import_signals(src: psycopg.Connection) -> int:
    added = 0
    recent = datetime.now(timezone.utc) - timedelta(days=ANALYSE_RECENT_DAYS)
    rows = src.execute("SELECT type, confidence, trigger_details, brief, status, created_at, updated_at "
                       "FROM public.signals ORDER BY id").fetchall()
    with db.conn() as c:
        for r in rows:
            if r["type"] not in TYPES:
                continue
            try:
                details = json.loads(r["trigger_details"]) if isinstance(r["trigger_details"], str) \
                    else dict(r["trigger_details"] or {})
            except ValueError:
                details = {}
            identity = _signal_identity(r["type"], details)
            if not identity:
                continue
            subject, paper_ids = identity
            created = r["created_at"] or datetime.now(timezone.utc)
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if c.execute("SELECT 1 FROM signalzero.signals WHERE type = %s AND subject = %s AND created_at = %s",
                         (r["type"], subject, created)).fetchone():
                continue
            brief = r["brief"] or None
            give_up = brief is None and created < recent
            c.execute(
                """INSERT INTO signalzero.signals
                       (type, subject, paper_ids, confidence, details, brief, status, attempts, last_error,
                        analysed_at, notified_at, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (r["type"], subject, paper_ids, float(r["confidence"]), Jsonb(details), brief,
                 r["status"] if r["status"] in STATUSES else "emerging",
                 3 if give_up else 0, "Imported from 1.x without a brief." if give_up else None,
                 created if brief else None,
                 created,  # 1.x already alerted, or chose not to; never alert again
                 created, r["updated_at"] or created),
            )
            added += 1
    return added


def _import_baselines(src: psycopg.Connection) -> int:
    if not _table_exists(src, "cross_field_baselines"):
        return 0
    rows = src.execute("SELECT origin_field, avg_field_spread, stddev_field_spread, paper_count, computed_at "
                       "FROM public.cross_field_baselines").fetchall()
    with db.conn() as c:
        for r in rows:
            c.execute("""INSERT INTO signalzero.cross_field_baselines
                             (origin_field, avg_field_spread, stddev_field_spread, paper_count, computed_at)
                         VALUES (%s, %s, %s, %s, coalesce(%s, now())) ON CONFLICT (origin_field) DO NOTHING""",
                      (r["origin_field"], r["avg_field_spread"], r["stddev_field_spread"], r["paper_count"] or 0,
                       r["computed_at"]))
    return len(rows)


# ── Neo4j ─────────────────────────────────────────────────────────────────────


def _node_key(node: dict) -> str | None:
    if node.get("arxiv_id"):
        return graph.work_key(base_arxiv_id(node["arxiv_id"]))
    if node.get("s2_id"):
        return f"s2:{node['s2_id']}"
    return None


CITES_QUERY = """MATCH (a:Paper)-[r:CITES]->(b:Paper)
RETURN a{.arxiv_id, .s2_id, .title, .primary_field} AS citing,
       b{.arxiv_id, .s2_id, .title, .primary_field} AS cited,
       coalesce(r.is_influential, false) AS is_influential, r.citation_context AS context"""


def import_citations(records: Iterable[dict]) -> int:
    """Stores (citing, cited, is_influential, context) records read from Neo4j."""
    added = 0
    for rows in _batches(records):
        with db.conn() as c:
            for r in rows:
                keys = []
                for node in (r["citing"], r["cited"]):
                    key = _node_key(node or {})
                    if key:
                        field = node.get("primary_field")
                        c.execute(
                            """INSERT INTO signalzero.works (key, title, primary_field) VALUES (%s, %s, %s)
                               ON CONFLICT (key) DO UPDATE SET title = COALESCE(works.title, EXCLUDED.title),
                                   primary_field = COALESCE(works.primary_field, EXCLUDED.primary_field)""",
                            (key, (node.get("title") or "")[:500] or None,
                             None if field in (None, "", "unknown") else field),
                        )
                    keys.append(key)
                if None in keys or keys[0] == keys[1]:
                    continue
                added += c.execute(
                    """INSERT INTO signalzero.citations (citing_key, cited_key, is_influential, context)
                       VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    (keys[0], keys[1], bool(r["is_influential"]), (r.get("context") or "")[:500] or None),
                ).rowcount
    return added


def _read_neo4j(uri: str, user: str, password: str) -> Iterable[dict]:
    import neo4j

    driver = neo4j.GraphDatabase.driver(uri, auth=(user, password), connection_timeout=20)
    try:
        with driver.session() as session:
            for record in session.run(CITES_QUERY):
                yield record.data()
    finally:
        driver.close()


# ── Redis ─────────────────────────────────────────────────────────────────────


def import_term_history(items: Iterable[tuple[str, str]]) -> int:
    """Stores (key, json) pairs of vocab_freq:<term> values: lists of {"date", "val"}."""
    added = 0
    with db.conn() as c:
        for key, raw in items:
            term = key.removeprefix("vocab_freq:")
            try:
                history = json.loads(raw)
            except (TypeError, ValueError):
                continue
            for point in history if isinstance(history, list) else []:
                try:
                    day = date.fromisoformat(str(point["date"]))
                    value = float(point["val"])
                except (KeyError, TypeError, ValueError):
                    continue
                added += c.execute("INSERT INTO signalzero.term_history (term, day, rel_freq) VALUES (%s, %s, %s) "
                                   "ON CONFLICT DO NOTHING", (term, day, value)).rowcount
    return added


def _read_redis(url: str) -> Iterable[tuple[str, str]]:
    import redis

    client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=20)
    try:
        for key in client.scan_iter(match="vocab_freq:*", count=500):
            value = client.get(key)
            if value is not None:
                yield key, value
    finally:
        client.close()


# ── Entry point ───────────────────────────────────────────────────────────────


def run(source_url: str, neo4j_uri: str = "", neo4j_user: str = "neo4j", neo4j_password: str = "",
        redis_url: str = "", read_neo4j: Callable[..., Iterable[dict]] = _read_neo4j,
        read_redis: Callable[[str], Iterable[tuple[str, str]]] = _read_redis) -> dict[str, Any]:
    """Imports everything it can reach. Raises ImportErrorWithHint if a configured source
    failed; what was read before the failure stays, and a rerun completes it."""
    counts: dict[str, Any] = {"papers": 0, "embeddings": 0, "signals": 0, "baselines": 0,
                              "citations": 0, "term_points": 0}
    with _connect_source(source_url) as src:
        if not _table_exists(src, "papers"):
            raise ImportErrorWithHint("The old database has no public.papers table. Is this the SignalZero 1.x database?")
        counts["papers"] = _import_papers(src)
        counts["embeddings"] = _import_embeddings(src)
        if _table_exists(src, "signals"):
            counts["signals"] = _import_signals(src)
        counts["baselines"] = _import_baselines(src)
    logger.info(f"Imported from the old database: {counts}")

    failures = []
    if neo4j_uri:
        try:
            counts["citations"] = import_citations(read_neo4j(neo4j_uri, neo4j_user, neo4j_password))
        except Exception as e:  # noqa: BLE001 - any driver error is reported the same way
            failures.append(f"Neo4j: {type(e).__name__}: {' '.join(str(e).split())[:200]}")
    else:
        counts["citations"] = "skipped (NEO4J_URI not set)"
    if redis_url:
        try:
            counts["term_points"] = import_term_history(read_redis(redis_url))
        except Exception as e:  # noqa: BLE001
            failures.append(f"Redis: {type(e).__name__}: {' '.join(str(e).split())[:200]}")
    else:
        counts["term_points"] = "skipped (REDIS_URL not set)"
    if failures:
        raise ImportErrorWithHint("Postgres data was imported, but " + "; ".join(failures)
                                  + ". Fix the connection and run the import again.")

    db.execute(
        "INSERT INTO signalzero.runtime_state (key, value, updated_at) VALUES ('legacy_import', %s, now()) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        (Jsonb(counts),),
    )
    logger.info(f"Legacy import finished: {counts}")
    return counts


def last_import() -> dict | None:
    """The result of the last successful import, or None if there was none."""
    row = db.fetch_one("SELECT value, updated_at FROM signalzero.runtime_state WHERE key = 'legacy_import'")
    return {**row["value"], "at": row["updated_at"]} if row else None
