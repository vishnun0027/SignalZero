"""Newest papers matching an arXiv API query."""

import time
from typing import Any

import arxiv
from loguru import logger

from signalzero.sources import SourceError, base_arxiv_id

ATTEMPTS = 3
WAITS = (15.0, 60.0)


def _paper(result: Any) -> dict[str, Any]:
    return {
        "arxiv_id": base_arxiv_id(result.get_short_id()),
        "title": " ".join((result.title or "").split()),
        "abstract": " ".join((result.summary or "").split()),
        "authors": [a.name for a in result.authors],
        "published_date": result.published.date(),
        "primary_category": result.primary_category,
        "categories": list(result.categories),
    }


def fetch(query: str, limit: int, sleep=time.sleep) -> list[dict[str, Any]]:
    """Returns up to `limit` papers, newest submission first. Raises SourceError when
    arXiv cannot be read after a few attempts (it rate-limits with HTTP 429 and 503)."""
    # The arxiv client waits delay_seconds between pages and retries each page itself.
    client = arxiv.Client(page_size=min(limit, 100), delay_seconds=5.0, num_retries=3)
    search = arxiv.Search(query=query, max_results=limit, sort_by=arxiv.SortCriterion.SubmittedDate)
    last = "no response"
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return [_paper(r) for r in client.results(search)]
        except Exception as e:  # noqa: BLE001 - the arxiv package raises several unrelated types
            last = f"{type(e).__name__}: {str(e)[:200]}"
            if attempt < ATTEMPTS:
                wait = WAITS[attempt - 1]
                logger.warning(f"arXiv request failed ({last}); retry {attempt}/{ATTEMPTS - 1} in {wait:.0f}s")
                sleep(wait)
    raise SourceError(f"arXiv could not be read: {last}")
