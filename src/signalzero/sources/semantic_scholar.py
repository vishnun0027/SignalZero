"""Citation counts, references and citations (with context and influence) from Semantic Scholar.

Two requests per paper: the paper itself with its references, and its citations.
Citation contexts and the isInfluential flag exist only on the citations endpoint.
"""

import time
from typing import Any

import httpx
from loguru import logger

from signalzero.sources import SourceError

BASE = "https://api.semanticscholar.org/graph/v1"
PAPER_FIELDS = ("paperId,citationCount,referenceCount,influentialCitationCount,"
                "references.paperId,references.title,references.externalIds,references.fieldsOfStudy")
CITATION_FIELDS = ("contexts,isInfluential,citingPaper.paperId,citingPaper.title,"
                   "citingPaper.externalIds,citingPaper.fieldsOfStudy")
CITATION_LIMIT = 500
# The public pool allows about 100 requests per 5 minutes; a key allows 1 per second.
PACE_WITHOUT_KEY = 3.1
PACE_WITH_KEY = 1.05
RATE_LIMIT_ATTEMPTS = 3
RATE_LIMIT_WAIT = 60.0


class SemanticScholar:
    def __init__(self, client: httpx.Client, api_key: str = "", sleep=time.sleep):
        self.client = client
        self.api_key = api_key
        self.sleep = sleep
        self._last = 0.0

    def _pace(self) -> None:
        gap = PACE_WITH_KEY if self.api_key else PACE_WITHOUT_KEY
        wait = self._last + gap - time.monotonic()
        if wait > 0:
            self.sleep(wait)
        self._last = time.monotonic()

    def _get(self, path: str, params: dict[str, Any]) -> dict | None:
        """The JSON body, or None for 404. Raises SourceError for anything else."""
        headers = {"x-api-key": self.api_key} if self.api_key else {}
        for attempt in range(1, RATE_LIMIT_ATTEMPTS + 1):
            self._pace()
            try:
                response = self.client.get(f"{BASE}{path}", params=params, headers=headers)
            except httpx.HTTPError as e:
                raise SourceError(f"Semantic Scholar unreachable: {type(e).__name__}") from None
            if response.status_code == 200:
                return response.json()
            if response.status_code == 404:
                return None
            if response.status_code == 429 and attempt < RATE_LIMIT_ATTEMPTS:
                logger.warning(f"Semantic Scholar rate limit; waiting {RATE_LIMIT_WAIT:.0f}s")
                self.sleep(RATE_LIMIT_WAIT)
                continue
            detail = response.text[:200].replace("\n", " ")
            raise SourceError(f"Semantic Scholar answered HTTP {response.status_code}: {detail}")
        raise AssertionError("unreachable")

    def paper(self, arxiv_id: str) -> dict | None:
        """Counts, references and citations of an arXiv paper, or None if S2 does not know it yet."""
        data = self._get(f"/paper/arXiv:{arxiv_id}", {"fields": PAPER_FIELDS})
        if data is None:
            return None
        cited_by = self._get(f"/paper/arXiv:{arxiv_id}/citations",
                             {"fields": CITATION_FIELDS, "limit": CITATION_LIMIT}) or {}
        data["citations"] = [
            {**(c.get("citingPaper") or {}), "isInfluential": bool(c.get("isInfluential")),
             "contexts": c.get("contexts") or []}
            for c in cited_by.get("data") or []
        ]
        return data
