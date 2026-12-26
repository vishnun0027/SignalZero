from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from signalzero import jobs


def config(**kw):
    base = dict(timezone="UTC", pipeline_enabled=True, pipeline_cron="0 8 * * *", digest_enabled=True,
                digest_cron="0 17 * * 5", purge_enabled=True, purge_cron="0 1 * * 0")
    base.update(kw)
    slot = NS(enabled=True, base_url="u", api_key="k", model="m")
    return NS(schedule=NS(**base), llm_primary=slot, llm_fallback=NS(enabled=False, base_url="", api_key=""),
              llm_backup=NS(enabled=False, base_url="", api_key=""))


def test_healthchecks_slugs_are_the_1x_ones():
    assert jobs.JOBS["pipeline"].healthcheck == "signalzero-daily"
    assert jobs.JOBS["digest"].healthcheck == "signalzero-weekly-digest"


def test_next_time_respects_time_zone():
    after = datetime(2026, 12, 22, 10, 30, tzinfo=timezone.utc)
    assert jobs.next_time("0 12 * * *", "UTC", after) == datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    assert jobs.next_time("0 12 * * *", "Asia/Kolkata", after) == datetime(2026, 12, 23, 6, 30, tzinfo=timezone.utc)


def test_scheduler_plans_first_then_fires_once():
    s = jobs.Scheduler()
    cfg = config()
    t0 = datetime(2026, 12, 25, 7, 0, tzinfo=timezone.utc)  # a Friday
    assert s.due(cfg, t0) is None
    t1 = datetime(2026, 12, 25, 8, 0, 1, tzinfo=timezone.utc)
    assert s.due(cfg, t1) == "pipeline"
    s.done("pipeline", cfg, t1)
    assert s.due(cfg, t1) is None
    t2 = datetime(2026, 12, 25, 17, 0, 1, tzinfo=timezone.utc)
    assert s.due(cfg, t2) == "digest"


def test_disabled_schedule_never_fires():
    s = jobs.Scheduler()
    cfg = config(pipeline_enabled=False)
    t0 = datetime(2026, 12, 25, 7, 0, tzinfo=timezone.utc)
    s.due(cfg, t0)
    assert s.due(cfg, t0 + timedelta(hours=2)) is None
    assert jobs.upcoming(cfg, t0)["pipeline"] is None


def test_analyse_needs_an_llm():
    cfg = config()
    assert jobs.JOBS["analyse"].requirement(cfg) is None
    cfg.llm_primary = NS(enabled=True, base_url="u", api_key="", model="m")
    assert jobs.JOBS["analyse"].requirement(cfg)
