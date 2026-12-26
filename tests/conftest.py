"""Shared test setup.

The real .env is never read: it can hold production credentials. Integration
tests run against TEST_DATABASE_URL (a disposable Postgres with pgvector) and are
skipped when it is not set.
"""

import hashlib
import math
import os
import re

import pytest

ENV_FROM_SETTINGS = (
    "GROQ_API_KEY", "GROQ_MODEL", "NVIDIA_API_KEY", "NVIDIA_MODEL", "OPENAI_API_KEY", "OPENAI_MODEL",
    "SLACK_WEBHOOK_URL", "DISCORD_WEBHOOK_URL", "ARXIV_QUERY", "SEMANTIC_SCHOLAR_API_KEY",
    "CROSS_FIELD_MIN_FIELDS", "VOCAB_DRIFT_MIN_COUNT", "CONVERGENT_MIN_CLUSTER_SIZE", "CONVERGENT_LOOKBACK_DAYS",
    "CONVERGENT_SIMILARITY_THRESHOLD", "MAX_AGENT_ANALYSIS_PER_RUN", "SIGNALZERO_TIMEZONE", "DATA_RETENTION_DAYS",
    "HC_PING_KEY", "HC_PING_URL", "SIGNALZERO_API_KEY", "LEGACY_DATABASE_URL", "NEO4J_URI", "NEO4J_USERNAME",
    "NEO4J_PASSWORD", "REDIS_URL",
)
for _name in ENV_FROM_SETTINGS:
    os.environ.pop(_name, None)
os.environ["SIGNALZERO_ENV_FILE"] = os.path.join(os.path.dirname(__file__), "does-not-exist.env")
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL or "postgresql://nobody@127.0.0.1:1/none"
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["ADMIN_PASSWORD"] = "correct horse battery staple"
os.environ["API_TOKEN"] = "test-api-token"
os.environ["WORKER_HEARTBEAT_FILE"] = os.path.join(os.path.dirname(__file__), ".heartbeat-test")

from signalzero.config import reset_bootstrap_cache  # noqa: E402

reset_bootstrap_cache()

TABLES = ("signals", "citations", "works", "papers", "cross_field_baselines", "term_history", "http_cache",
          "settings", "job_runs", "llm_calls", "runtime_state")
DIMENSIONS = 384


def fake_embed(text: str) -> list[float]:
    """Deterministic bag-of-words vector: texts sharing words point the same way."""
    vec = [0.0] * DIMENSIONS
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        h = int(hashlib.md5(word.encode()).hexdigest(), 16)
        vec[h % DIMENSIONS] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec] if any(vec) else [1.0] + [0.0] * (DIMENSIONS - 1)


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    from signalzero import embeddings

    monkeypatch.setattr(embeddings, "embed", fake_embed)
    monkeypatch.setattr(embeddings, "get_model", lambda: None)


@pytest.fixture(scope="session")
def database():
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    from signalzero import db

    with db.connect(TEST_DATABASE_URL, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS signalzero CASCADE")
    db.close_pool()
    db.migrate()
    yield db
    db.close_pool()


@pytest.fixture
def clean_db(database):
    with database.conn() as c:
        c.execute("TRUNCATE " + ", ".join(f"signalzero.{t}" for t in TABLES) + " RESTART IDENTITY CASCADE")
    from signalzero.web import auth

    auth.login_limiter.reset()
    return database


class FakeLLM:
    """Stands in for LLMClient. `replies` maps a substring of the prompt to a reply dict."""

    configured = True

    def __init__(self, replies=None, default=None, fail=()):
        self.replies = replies or {}
        self.default = default or {"brief": "## Core Novelty\nA brief.", "assessment": "notable"}
        self.fail = fail
        self.prompts = []

    def chat_json(self, messages, temperature=0.2, purpose="chat"):
        text = messages[-1]["content"]
        self.prompts.append(text)
        for needle in self.fail:
            if needle in text:
                from signalzero.llm import LLMError

                raise LLMError("provider down")
        for needle, reply in self.replies.items():
            if needle in text:
                return reply
        return self.default


@pytest.fixture
def fake_llm():
    return FakeLLM
