"""Clients for the external data sources: arXiv, Semantic Scholar and HackerNews."""

import re

import httpx

from signalzero import __version__

USER_AGENT = f"SignalZero/{__version__} (self-hosted research tool)"


class SourceError(RuntimeError):
    """A source could not be read. The message is safe to show and never contains keys."""


def base_arxiv_id(arxiv_id: str) -> str:
    """2612.06311v2 -> 2612.06311. Old-style ids such as cs/0112017v1 work too."""
    return re.sub(r"v\d+$", "", (arxiv_id or "").strip())


def new_client(timeout: float = 20.0) -> httpx.Client:
    return httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
