"""HackerNews stories that link to an arXiv paper (Algolia search API)."""

import re
import time
from typing import Any

import httpx

from signalzero import cache
from signalzero.sources import SourceError, base_arxiv_id

SEARCH_URL = "https://hn.algolia.com/api/v1/search"
FOUND_TTL = 24 * 3600
NOT_FOUND_TTL = 4 * 3600
PACE = 0.5


def links_to_paper(url: str | None, arxiv_id: str) -> bool:
    """True if the URL contains exactly this arXiv ID, ignoring the version suffix."""
    base_id = base_arxiv_id(arxiv_id)
    return re.search(rf"(?<![\d.]){re.escape(base_id)}(?!\d)", url or "") is not None


def top_story(client: httpx.Client, arxiv_id: str, sleep=time.sleep) -> dict[str, Any] | None:
    """The most upvoted story linking to the paper, or None. Results are cached."""
    key = f"hn:{base_arxiv_id(arxiv_id)}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    sleep(PACE)
    # Algolia matches loosely by default, which linked papers to unrelated posts.
    params = {"query": base_arxiv_id(arxiv_id), "tags": "story", "restrictSearchableAttributes": "url",
              "typoTolerance": "false"}
    try:
        response = client.get(SEARCH_URL, params=params)
    except httpx.HTTPError as e:
        raise SourceError(f"HackerNews search unreachable: {type(e).__name__}") from None
    if response.status_code != 200:
        raise SourceError(f"HackerNews search answered HTTP {response.status_code}")
    hits = [h for h in response.json().get("hits", []) if links_to_paper(h.get("url"), arxiv_id)]
    if not hits:
        cache.put(key, {}, NOT_FOUND_TTL)
        return None
    top = max(hits, key=lambda h: h.get("points") or 0)
    story = {
        "story_id": top.get("objectID"),
        "title": top.get("title"),
        "points": top.get("points") or 0,
        "comments": top.get("num_comments") or 0,
        "url": f"https://news.ycombinator.com/item?id={top.get('objectID')}",
        "created_at": top.get("created_at"),
    }
    cache.put(key, story, FOUND_TTL)
    return story
