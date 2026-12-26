import pytest

from signalzero import security
from signalzero.settings import GROUP_MAP, GROUPS, describe, resolve
from signalzero.settings import store
from signalzero.settings.schema import Field, validate


@pytest.fixture
def env(monkeypatch):
    values: dict[str, str] = {}
    monkeypatch.setattr(store, "_environment", lambda: values)
    return values


@pytest.mark.parametrize("field,value,expected", [
    (Field("n", "n", "int", min=1, max=10), "5", 5),
    (Field("n", "n", "float", min=0.5, max=1), 0.78, 0.78),
    (Field("b", "b", "bool"), True, True),
    (Field("u", "u", "url"), " https://hooks.slack.com/x ", "https://hooks.slack.com/x"),
    (Field("c", "c", "cron"), "0 8 * * *", "0 8 * * *"),
    (Field("t", "t", "timezone"), "Asia/Kolkata", "Asia/Kolkata"),
])
def test_valid_values(field, value, expected):
    assert validate(field, value) == expected


@pytest.mark.parametrize("field,value", [
    (Field("n", "n", "int", min=1, max=10), 0),
    (Field("n", "n", "int"), 2.5),
    (Field("b", "b", "bool"), "yes"),
    (Field("u", "u", "url"), "hooks.slack.com/x"),
    (Field("c", "c", "cron"), "daily"),
    (Field("t", "t", "timezone"), "Mars/Olympus"),
])
def test_invalid_values(field, value):
    with pytest.raises(ValueError):
        validate(field, value)


def test_1x_environment_names_still_work(env):
    env.update({"GROQ_API_KEY": "gsk_test", "GROQ_MODEL": "some/model", "ARXIV_QUERY": '"cat:cs.CR"',
                "MAX_AGENT_ANALYSIS_PER_RUN": "7", "DATA_RETENTION_DAYS": "180",
                "CONVERGENT_SIMILARITY_THRESHOLD": "0.8"})
    cfg = resolve({})
    assert cfg.llm_primary.api_key == "gsk_test" and cfg.llm_primary.model == "some/model"
    assert cfg.sources.arxiv_query == "cat:cs.CR"
    assert cfg.detection.max_analysis_per_run == 7
    assert cfg.detection.convergent_similarity_threshold == 0.8
    assert cfg.retention.retention_days == 180


def test_saved_value_beats_environment_which_beats_default(env):
    env["DATA_RETENTION_DAYS"] = "200"
    assert resolve({}).retention.retention_days == 200
    assert resolve({"retention": {"retention_days": 90}}).retention.retention_days == 90
    env.clear()
    assert resolve({}).retention.retention_days == 365


def test_invalid_environment_value_falls_back_to_default(env):
    env["CROSS_FIELD_MIN_FIELDS"] = "many"
    assert resolve({}).detection.cross_field_min_fields == 3


def test_schedule_defaults_match_the_1x_crontab(env):
    s = resolve({}).schedule
    assert (s.pipeline_cron, s.digest_cron, s.timezone) == ("0 8 * * *", "0 17 * * 5", "UTC")


def test_secrets_are_decrypted_on_resolve_and_masked_on_describe(env):
    raw = {"delivery": {"slack_webhook_url": {"$enc": security.encrypt("https://hooks.slack.com/services/T/B/x1234")}}}
    assert resolve(raw).delivery.slack_webhook_url.endswith("x1234")
    group = next(g for g in describe(raw) if g["key"] == "delivery")
    field = next(f for f in group["fields"] if f["key"] == "slack_webhook_url")
    assert field["value"] is None and field["is_set"] and field["hint"] == "ends in 1234"


def test_every_tested_group_has_a_test_target():
    from signalzero import integrations

    for g in GROUPS:
        if g.test:
            assert g.test in ("delivery", "sources", "monitoring") or g.test.startswith("llm_")
    assert GROUP_MAP["llm_primary"].test == "llm_primary"
    assert integrations.run_test("nothing", None)["ok"] is False


def test_config_issues(env):
    issues = store.config_issues(resolve({}))
    levels = {i["area"]: i["level"] for i in issues}
    assert levels["ai"] == "error" and levels["delivery"] == "warning"
    env.update({"GROQ_API_KEY": "k", "SLACK_WEBHOOK_URL": "https://hooks.slack.com/x",
                "SEMANTIC_SCHOLAR_API_KEY": "s"})
    assert store.config_issues(resolve({})) == []
