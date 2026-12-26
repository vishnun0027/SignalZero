"""Settings storage and resolution.

A field's effective value is the saved value if there is one, else the first
non-empty environment variable listed for it, else the built-in default.
Secrets are stored encrypted and never leave this module in plain text except
through `resolve`, which the jobs use.
"""

import os
from types import SimpleNamespace
from typing import Any

from dotenv import dotenv_values
from loguru import logger
from psycopg.types.json import Jsonb

from signalzero import db, security
from signalzero.config import env_file
from signalzero.settings.schema import GROUP_MAP, GROUPS, LLM_SLOTS, Field, parse_env, validate

_ENC = "$enc"


class SettingsError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


class Config(SimpleNamespace):
    """Resolved settings: cfg.detection.cross_field_min_fields, cfg.delivery.slack_webhook_url, ..."""

    def group(self, key: str) -> SimpleNamespace:
        return getattr(self, key)


def _environment() -> dict[str, str]:
    path = env_file()
    env = {k: v for k, v in dotenv_values(path).items() if v is not None} if os.path.exists(path) else {}
    env.update(os.environ)
    return env


def load_raw() -> dict[str, dict[str, Any]]:
    rows = db.fetch_all("SELECT key, value FROM signalzero.settings")
    return {r["key"]: dict(r["value"] or {}) for r in rows}


def _decode(f: Field, stored: Any) -> Any:
    if f.secret and isinstance(stored, dict) and _ENC in stored:
        return security.decrypt(stored[_ENC])
    return stored


def _field_value(f: Field, saved: dict[str, Any], env: dict[str, str]) -> tuple[Any, str]:
    if f.key in saved:
        try:
            return _decode(f, saved[f.key]), "saved"
        except (ValueError, security.SecretKeyMissing) as e:
            logger.error(f"Setting {f.key}: {e}")
            return ("" if f.secret else f.default), "error"
    for name in f.env:
        raw = env.get(name, "")
        if raw is not None and str(raw).strip() != "":
            try:
                return parse_env(f, str(raw)), "env"
            except ValueError:
                logger.warning(f"Ignoring invalid environment value for {name}")
    default = list(f.default) if isinstance(f.default, list) else f.default
    return default, "default"


def resolve(raw: dict[str, dict[str, Any]] | None = None) -> Config:
    raw = load_raw() if raw is None else raw
    env = _environment()
    groups = {}
    for g in GROUPS:
        saved = raw.get(g.key, {})
        groups[g.key] = SimpleNamespace(**{f.key: _field_value(f, saved, env)[0] for f in g.fields})
    return Config(**groups)


def load() -> Config:
    return resolve(load_raw())


def describe(raw: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Schema plus current values for the UI. Secret values are never included."""
    raw = load_raw() if raw is None else raw
    env = _environment()
    out = []
    for g in GROUPS:
        saved = raw.get(g.key, {})
        fields = []
        for f in g.fields:
            value, source = _field_value(f, saved, env)
            item: dict[str, Any] = {
                "key": f.key,
                "label": f.label,
                "type": f.type,
                "secret": f.secret,
                "help": f.help,
                "placeholder": f.placeholder,
                "min": f.min,
                "max": f.max,
                "default": None if f.secret else f.default,
                "source": source,
            }
            if f.secret:
                item["value"] = None
                item["is_set"] = bool(value)
                item["hint"] = security.mask(value) if value else ""
            else:
                item["value"] = value
            fields.append(item)
        out.append({
            "key": g.key,
            "label": g.label,
            "description": g.description,
            "page": g.page,
            "test": g.test,
            "fields": fields,
        })
    return out


def validate_changes(group_key: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Validates a partial update. None means "reset to environment or default"."""
    group = GROUP_MAP.get(group_key)
    if group is None:
        raise SettingsError({"_": f"Unknown settings group {group_key}"})
    errors: dict[str, str] = {}
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        f = group.field_map.get(key)
        if f is None:
            errors[key] = "Unknown setting."
            continue
        if value is None:
            clean[key] = None
            continue
        try:
            clean[key] = validate(f, value)
        except ValueError as e:
            errors[key] = str(e)
    if errors:
        raise SettingsError(errors)
    return clean


def save_group(group_key: str, changes: dict[str, Any]) -> None:
    clean = validate_changes(group_key, changes)
    group = GROUP_MAP[group_key]
    with db.conn() as c:
        row = c.execute(
            "SELECT value FROM signalzero.settings WHERE key = %s FOR UPDATE", (group_key,)
        ).fetchone()
        stored = dict(row["value"]) if row else {}
        for key, value in clean.items():
            if value is None:
                stored.pop(key, None)
            elif group.field_map[key].secret and value != "":
                stored[key] = {_ENC: security.encrypt(value)}
            else:
                stored[key] = value
        c.execute(
            "INSERT INTO signalzero.settings (key, value) VALUES (%s, %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (group_key, Jsonb(stored)),
        )
    logger.info(f"Settings saved: {group_key} ({', '.join(sorted(clean))})")


def merged_group(cfg: Config, group_key: str, overrides: dict[str, Any] | None) -> SimpleNamespace:
    """The resolved group with unsaved form values applied, for "Test connection".
    Secret fields left out of the overrides keep their resolved value."""
    base = dict(vars(cfg.group(group_key)))
    if overrides:
        clean = validate_changes(group_key, {k: v for k, v in overrides.items() if v is not None})
        base.update(clean)
    return SimpleNamespace(**base)


def llm_ready(cfg: Config) -> bool:
    return any(p.enabled and p.base_url and p.api_key for p in (getattr(cfg, s) for s in LLM_SLOTS))


def delivery_ready(cfg: Config) -> bool:
    return bool(cfg.delivery.slack_webhook_url or cfg.delivery.discord_webhook_url)


def config_issues(cfg: Config) -> list[dict[str, str]]:
    """Problems that stop the pipeline (error) or degrade it (warning, info)."""
    issues: list[dict[str, str]] = []

    def add(level: str, area: str, message: str) -> None:
        issues.append({"level": level, "area": area, "message": message})

    from signalzero.config import get_bootstrap

    if not get_bootstrap().secret_key:
        add("error", "security", "SECRET_KEY is not set, so secrets cannot be saved and sign-in does not work.")
    if not cfg.sources.arxiv_query:
        add("error", "sources", "The arXiv query is empty, so no papers are read.")
    if not llm_ready(cfg):
        add("error", "ai", "No AI provider has an API key. Signals are detected but get no brief and no alert.")
    if not delivery_ready(cfg):
        add("warning", "delivery", "No Slack or Discord webhook. Alerts and digests are not sent.")
    if not cfg.sources.semantic_scholar_api_key:
        add("info", "sources", "No Semantic Scholar API key. Ingestion waits about 3 seconds per paper.")
    return issues
