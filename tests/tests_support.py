"""Helpers shared by integration tests."""

import datetime
from urllib.parse import urlparse, urlunparse

from conftest import TEST_DATABASE_URL, fake_embed

from signalzero import db, graph


def legacy_url() -> str:
    """A second database on the test server, created on demand, for the 1.x schema."""
    parsed = urlparse(TEST_DATABASE_URL)
    admin = urlunparse(parsed._replace(path="/postgres"))
    with db.connect(admin, autocommit=True) as c:
        exists = c.execute("SELECT 1 FROM pg_database WHERE datname = 'signalzero_legacy_test'").fetchone()
        if not exists:
            c.execute("CREATE DATABASE signalzero_legacy_test")
    return urlunparse(parsed._replace(path="/signalzero_legacy_test"))


def add_paper(arxiv_id: str, title: str = "", abstract: str = "", authors=("A. Author",), category: str = "cs.LG",
              published: datetime.date | None = None, embed: bool = True) -> int:
    published = published or datetime.date.today()
    title = title or f"Paper {arxiv_id}"
    abstract = abstract or f"Abstract of {title}."
    with db.conn() as c:
        row = c.execute(
            """INSERT INTO signalzero.papers (arxiv_id, title, abstract, authors, published_date, primary_category,
                                              categories, embedding)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector) RETURNING id""",
            (arxiv_id, title, abstract, list(authors), published, category, [category],
             db.vector_literal(fake_embed(abstract)) if embed else None),
        ).fetchone()
        graph.upsert_paper_work(c, {"arxiv_id": arxiv_id, "title": title, "primary_category": category,
                                    "published_date": published})
    return row["id"]


def add_signal(type_: str = "cross_field", subject: str = "2401.00001", confidence: float = 0.7, **cols) -> int:
    values = {"type": type_, "subject": subject, "confidence": confidence,
              "paper_ids": cols.pop("paper_ids", [subject] if type_ != "vocab_drift" else []), **cols}
    from psycopg.types.json import Jsonb

    if "details" in values:
        values["details"] = Jsonb(values["details"])
    names = ", ".join(values)
    marks = ", ".join(f"%({k})s" for k in values)
    return db.fetch_one(f"INSERT INTO signalzero.signals ({names}) VALUES ({marks}) RETURNING id", values)["id"]
