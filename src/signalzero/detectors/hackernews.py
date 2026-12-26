"""HackerNews community detector: recent papers that gained traction on HackerNews."""

import datetime
import threading
import time
from typing import Any

import httpx
from loguru import logger

from signalzero import db, signals, sources
from signalzero.sources import SourceError, hackernews

LOOKBACK_DAYS = 14
DEDUP_DAYS = 14
MIN_POINTS = 15
MIN_COMMENTS = 10


def confidence(points: int, comments: int) -> float:
    return min(0.99, 0.4 + (points / 150.0) * 0.4 + (comments / 100.0) * 0.2)


def run(cfg: Any, client: httpx.Client | None = None, stop: threading.Event | None = None,
        sleep=time.sleep, today: datetime.date | None = None) -> dict[str, Any]:
    if not cfg.sources.hackernews_enabled:
        return {"note": "switched off in Settings"}
    cutoff = (today or datetime.date.today()) - datetime.timedelta(days=LOOKBACK_DAYS)
    papers = db.fetch_all("SELECT arxiv_id, title FROM signalzero.papers WHERE published_date >= %s "
                          "ORDER BY published_date DESC", (cutoff,))
    stats = {"papers": len(papers), "discussed": 0, "signals": 0, "errors": 0}
    own_client = client is None
    client = client or sources.new_client(timeout=10.0)
    last_error = ""
    try:
        for p in papers:
            if stop is not None and stop.is_set():
                break
            try:
                story = hackernews.top_story(client, p["arxiv_id"], sleep=sleep)
            except SourceError as e:
                stats["errors"] += 1
                last_error = str(e)
                continue
            if not story:
                continue
            stats["discussed"] += 1
            points, comments = story["points"], story["comments"]
            if points < MIN_POINTS and comments < MIN_COMMENTS:
                continue
            details = {"arxiv_id": p["arxiv_id"], "paper_title": p["title"], "hn_title": story["title"],
                       "hn_url": story["url"], "points": points, "comments": comments,
                       "hn_created_at": story["created_at"]}
            if signals.record("hn_community", p["arxiv_id"], confidence(points, comments), details, DEDUP_DAYS,
                              paper_ids=[p["arxiv_id"]]):
                stats["signals"] += 1
    finally:
        if own_client:
            client.close()
    if papers and stats["errors"] == len(papers):
        raise SourceError(last_error)
    if stats["errors"]:
        logger.warning(f"HackerNews search failed for {stats['errors']} of {len(papers)} papers")
    return stats
