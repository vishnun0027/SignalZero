"""Convergent discovery detector.

Groups recent papers whose abstracts are semantically close, keeps groups whose
author lists do not overlap (independent groups reaching the same idea), and
scores them by size and novelty against older papers.
"""

import datetime
import json
from typing import Any

import numpy as np
from loguru import logger

from signalzero import db, signals

DEDUP_DAYS = 30
HISTORY_SAMPLE = 100


def _matrix(vectors: list[list[float]]) -> np.ndarray:
    m = np.array(vectors, dtype=np.float64)
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return m / norms


def clusters(vectors: list[list[float]], threshold: float, min_size: int) -> list[list[int]]:
    """Connected components of the graph that links pairs with cosine similarity >= threshold."""
    if len(vectors) < min_size:
        return []
    m = _matrix(vectors)
    linked = (m @ m.T) >= threshold
    np.fill_diagonal(linked, False)
    seen: set[int] = set()
    out = []
    for start in range(len(vectors)):
        if start in seen:
            continue
        component, stack = [], [start]
        seen.add(start)
        while stack:
            node = stack.pop()
            component.append(node)
            for nb in np.flatnonzero(linked[node]):
                if int(nb) not in seen:
                    seen.add(int(nb))
                    stack.append(int(nb))
        if len(component) >= min_size:
            out.append(sorted(component))
    return out


def independent(author_lists: list[list[str]]) -> bool:
    """True when no two papers share an author (compared by last name)."""
    sets = [{name.strip().lower().split()[-1] for name in authors if name.strip()} for authors in author_lists]
    return all(not (sets[i] & sets[j]) for i in range(len(sets)) for j in range(i + 1, len(sets)))


def novelty(centroid: np.ndarray, older: list[list[float]]) -> float:
    """1 minus the highest similarity of the cluster centre to an older paper."""
    if not older:
        return 1.0
    m = _matrix(older)
    c = centroid / (np.linalg.norm(centroid) or 1.0)
    return max(0.0, 1.0 - float(np.max(m @ c)))


def _vectors(rows: list[dict]) -> list[list[float]]:
    return [json.loads(r["embedding"]) for r in rows]


def run(cfg: Any, today: datetime.date | None = None) -> dict[str, Any]:
    d = cfg.detection
    cutoff = (today or datetime.date.today()) - datetime.timedelta(days=d.convergent_lookback_days)
    rows = db.fetch_all(
        "SELECT arxiv_id, title, authors, published_date, embedding::text AS embedding FROM signalzero.papers "
        "WHERE published_date >= %s AND embedding IS NOT NULL ORDER BY published_date, arxiv_id", (cutoff,))
    if len(rows) < d.convergent_min_cluster_size:
        return {"papers": len(rows), "clusters": 0, "signals": 0}
    vectors = _vectors(rows)
    found = clusters(vectors, d.convergent_similarity_threshold, d.convergent_min_cluster_size)
    older = _vectors(db.fetch_all(
        "SELECT embedding::text AS embedding FROM signalzero.papers WHERE published_date < %s "
        "AND embedding IS NOT NULL ORDER BY published_date DESC LIMIT %s", (cutoff, HISTORY_SAMPLE)))

    created = independent_count = 0
    for idx in found:
        group = [rows[i] for i in idx]
        if not independent([g["authors"] for g in group]):
            logger.info(f"Cluster {[g['arxiv_id'] for g in group]} shares authors; not independent")
            continue
        independent_count += 1
        centroid = np.mean(_matrix([vectors[i] for i in idx]), axis=0)
        nov = novelty(centroid, older)
        confidence = min(0.99, 0.4 + min(1.0, len(group) / 10.0) * 0.3 + nov * 0.3)
        ids = [g["arxiv_id"] for g in group]
        details = {
            "papers": [{"arxiv_id": g["arxiv_id"], "title": g["title"], "authors": ", ".join(g["authors"]),
                        "published_date": str(g["published_date"])} for g in group],
            "cluster_size": len(group),
            "novelty_score": round(nov, 4),
        }
        if signals.record("convergent", ",".join(sorted(ids)), confidence, details, DEDUP_DAYS,
                          paper_ids=ids, match_papers=True):
            created += 1
    return {"papers": len(rows), "clusters": len(found), "independent": independent_count, "signals": created}
