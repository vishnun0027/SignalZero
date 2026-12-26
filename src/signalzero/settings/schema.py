"""Declarative settings schema.

Every runtime setting is declared once here with its type, default, bounds and
help text. The API serves this schema, the UI renders forms from it, and the
store validates saves against it.
"""

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

FIELD_TYPES = {"text", "int", "float", "bool", "url", "cron", "timezone", "list"}

DEFAULT_ARXIV_QUERY = (
    "cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV OR "
    "cat:cs.NE OR cat:cs.MA OR cat:cs.RO OR cat:cs.CR OR cat:cs.CY"
)


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    type: str
    default: Any = None
    help: str = ""
    env: tuple[str, ...] = ()
    secret: bool = False
    min: float | None = None
    max: float | None = None
    placeholder: str = ""
    max_length: int = 500
    pattern: str | None = None
    pattern_hint: str = ""

    def __post_init__(self) -> None:
        assert self.type in FIELD_TYPES, self.type


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    description: str
    fields: tuple[Field, ...]
    test: str | None = None
    page: str = "settings"
    field_map: dict[str, Field] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        self.field_map.update({f.key: f for f in self.fields})


LLM_SLOTS = ("llm_primary", "llm_fallback", "llm_backup")


def _llm_group(key: str, label: str, description: str, base_url: str, key_env: str, model: str,
               model_env: str) -> Group:
    return Group(
        key=key,
        label=label,
        description=description,
        test=key,
        fields=(
            Field("enabled", "Use this provider", "bool", True),
            Field(
                "base_url", "API base URL", "url", base_url,
                help="Any OpenAI-compatible endpoint, for example https://api.groq.com/openai/v1, "
                     "https://integrate.api.nvidia.com/v1, https://api.openai.com/v1 or "
                     "http://host.docker.internal:11434/v1 for a local Ollama.",
            ),
            Field("api_key", "API key", "text", "", env=(key_env,), secret=True,
                  help="Leave empty to skip this provider. For keyless local servers such as Ollama, "
                       "enter any placeholder value."),
            Field("model", "Model", "text", model, env=(model_env,),
                  help="Writes the brief for each signal. Reasoning models work; their thinking is removed."),
        ),
    )


GROUPS: tuple[Group, ...] = (
    _llm_group("llm_primary", "AI provider (primary)", "Tried first for every brief.",
               "https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b", "GROQ_MODEL"),
    _llm_group("llm_fallback", "AI provider (fallback)", "Used when the primary provider is not set up or fails.",
               "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY", "nvidia/nemotron-3.5-super-vl-120b-a12b",
               "NVIDIA_MODEL"),
    _llm_group("llm_backup", "AI provider (last resort)", "Used when both other providers fail.",
               "https://api.openai.com/v1", "OPENAI_API_KEY", "gpt-4o-mini", "OPENAI_MODEL"),
    Group(
        "delivery", "Delivery", "Where alerts and the weekly digest are sent. Set at least one channel.",
        test="delivery",
        fields=(
            Field("slack_webhook_url", "Slack incoming webhook", "url", "", env=("SLACK_WEBHOOK_URL",),
                  secret=True, placeholder="https://hooks.slack.com/services/...",
                  help="Anyone with this URL can post to the channel, so it is stored encrypted."),
            Field("discord_webhook_url", "Discord webhook", "url", "", env=("DISCORD_WEBHOOK_URL",),
                  secret=True, placeholder="https://discord.com/api/webhooks/..."),
            Field("alerts_enabled", "Send an alert for each new signal", "bool", True,
                  help="Sent after the AI has written the brief, for emerging and growing signals only."),
            Field("digest_size", "Signals per weekly digest", "int", 5, min=1, max=20),
        ),
    ),
    Group(
        "sources", "Sources", "What is read on each pipeline run.",
        test="sources",
        fields=(
            Field("arxiv_query", "arXiv query", "text", DEFAULT_ARXIV_QUERY, env=("ARXIV_QUERY",),
                  help="arXiv API search syntax. The newest matching papers are read first. "
                       "For all of computer science add categories such as cat:cs.SE OR cat:cs.DC."),
            Field("papers_per_run", "Papers read per run", "int", 10, min=1, max=500,
                  help="Each new paper costs one Semantic Scholar request, about 3 seconds without an API key."),
            Field("citation_refresh_per_run", "Older papers re-checked per run", "int", 20, min=0, max=500,
                  help="Citations arrive weeks after publication, so stored papers are asked for new citations "
                       "again, oldest check first, at most every 14 days. Each costs two Semantic Scholar requests."),
            Field("semantic_scholar_api_key", "Semantic Scholar API key", "text", "",
                  env=("SEMANTIC_SCHOLAR_API_KEY",), secret=True,
                  help="Optional. Without a key requests are slowed to stay under the public rate limit."),
            Field("hackernews_enabled", "Look for papers discussed on HackerNews", "bool", True),
        ),
    ),
    Group(
        "detection", "Detection", "Thresholds of the four detectors and the analysis budget.",
        fields=(
            Field("cross_field_min_fields", "Cross-field: minimum citing fields", "int", 3,
                  env=("CROSS_FIELD_MIN_FIELDS",), min=2, max=20,
                  help="A paper is a candidate when papers from at least this many fields cite it."),
            Field("vocab_drift_min_count", "Vocabulary: minimum mentions", "int", 2,
                  env=("VOCAB_DRIFT_MIN_COUNT",), min=1, max=100,
                  help="A term must appear this often in recent abstracts to be tracked."),
            Field("convergent_min_cluster_size", "Convergent: minimum papers", "int", 3,
                  env=("CONVERGENT_MIN_CLUSTER_SIZE",), min=2, max=50,
                  help="Independent groups needed for a convergent discovery."),
            Field("convergent_lookback_days", "Convergent: look back (days)", "int", 90,
                  env=("CONVERGENT_LOOKBACK_DAYS",), min=7, max=365),
            Field("convergent_similarity_threshold", "Convergent: similarity (0.5 to 1)", "float", 0.78,
                  env=("CONVERGENT_SIMILARITY_THRESHOLD",), min=0.5, max=1.0,
                  help="Abstracts at least this similar count as the same idea."),
            Field("max_analysis_per_run", "Signals analysed per run", "int", 5,
                  env=("MAX_AGENT_ANALYSIS_PER_RUN",), min=1, max=100,
                  help="Each costs one AI call. The highest-confidence signals go first; the rest wait."),
        ),
    ),
    Group(
        "schedule", "Schedule", "When jobs run, as cron expressions (minute hour day month weekday).",
        fields=(
            Field("timezone", "Time zone", "timezone", "UTC", env=("SIGNALZERO_TIMEZONE",),
                  help="IANA name such as Europe/Berlin or Asia/Kolkata."),
            Field("pipeline_enabled", "Run the daily pipeline", "bool", True),
            Field("pipeline_cron", "Pipeline schedule", "cron", "0 8 * * *",
                  help="Reads new papers, runs the detectors and writes briefs."),
            Field("digest_enabled", "Send the weekly digest", "bool", True),
            Field("digest_cron", "Digest schedule", "cron", "0 17 * * 5"),
            Field("purge_enabled", "Delete old data", "bool", True),
            Field("purge_cron", "Clean-up schedule", "cron", "0 1 * * 0"),
        ),
    ),
    Group(
        "retention", "Retention", "How long papers, citations and history are kept.",
        fields=(
            Field("retention_days", "Keep papers for (days)", "int", 365, env=("DATA_RETENTION_DAYS",),
                  min=30, max=3650,
                  help="Older papers, their citations, term history, job runs and AI call logs are deleted "
                       "by the clean-up job. Signals are kept."),
        ),
    ),
    Group(
        "monitoring", "Monitoring", "Report scheduled job results to Healthchecks.io.",
        test="monitoring",
        fields=(
            Field("healthchecks_ping_key", "Healthchecks ping key", "text", "", env=("HC_PING_KEY",),
                  secret=True,
                  help="The pipeline reports to the check signalzero-daily, the digest to "
                       "signalzero-weekly-digest."),
            Field("healthchecks_url", "Healthchecks ping URL", "url", "https://hc-ping.com", env=("HC_PING_URL",)),
        ),
    ),
)

GROUP_MAP: dict[str, Group] = {g.key: g for g in GROUPS}

_URL_SCHEMES = {"http", "https"}


def validate(f: Field, value: Any) -> Any:
    """Returns the normalised value or raises ValueError with a user-facing message."""
    t = f.type
    if t == "bool":
        if isinstance(value, bool):
            return value
        raise ValueError("Must be on or off.")
    if t in ("int", "float"):
        if isinstance(value, bool):
            raise ValueError("Must be a number.")
        try:
            num = int(value) if t == "int" else float(value)
        except (TypeError, ValueError):
            raise ValueError("Must be a whole number." if t == "int" else "Must be a number.") from None
        if t == "int" and isinstance(value, float) and not value.is_integer():
            raise ValueError("Must be a whole number.")
        if f.min is not None and num < f.min:
            raise ValueError(f"Must be at least {f.min:g}.")
        if f.max is not None and num > f.max:
            raise ValueError(f"Must be at most {f.max:g}.")
        return num
    if t == "list":
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, list):
            raise ValueError("Must be a list of words or phrases.")
        out: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                raise ValueError("Every entry must be text.")
            item = item.strip().strip("\"'").strip()
            if item and item.lower() not in seen:
                seen.add(item.lower())
                out.append(item)
        return out
    if not isinstance(value, str):
        raise ValueError("Must be text.")
    value = value.strip()
    if len(value) > f.max_length:
        raise ValueError(f"Must be at most {f.max_length} characters.")
    if value == "":
        return ""
    if t == "url":
        parsed = urlparse(value)
        if parsed.scheme not in _URL_SCHEMES or not parsed.netloc:
            raise ValueError("Must be a full http:// or https:// URL.")
        return value.rstrip("/") if f.key in ("base_url", "healthchecks_url") else value
    if t == "cron":
        if not croniter.is_valid(value) or len(value.split()) != 5:
            raise ValueError("Must be a 5-field cron expression, for example 0 8 * * *.")
        return value
    if t == "timezone":
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown time zone. Use an IANA name such as Europe/London.") from None
        return value
    if f.pattern and not re.match(f.pattern, value):
        raise ValueError(f.pattern_hint or "Invalid format.")
    return value


def parse_env(f: Field, raw: str) -> Any:
    """Converts an environment string to the field's type, or raises ValueError."""
    raw = raw.strip().strip("\"'")
    if f.type == "bool":
        low = raw.lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        raise ValueError("not a boolean")
    if f.type == "list":
        return validate(f, raw.split(","))
    return validate(f, raw)
