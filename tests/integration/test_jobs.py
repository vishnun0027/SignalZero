import threading

import pytest

from signalzero import db, jobs, settings
from signalzero.pipeline import StageError

pytestmark = pytest.mark.usefixtures("clean_db")


@pytest.fixture
def fake_jobs(monkeypatch):
    calls = []

    def ok(ctx):
        calls.append("ok")
        ctx.stats["done"] = 1

    def boom(ctx):
        calls.append("boom")
        raise StageError("it broke")

    monkeypatch.setitem(jobs.JOBS, "ingest", jobs.JobDef("ingest", "c", "d", ok))
    monkeypatch.setitem(jobs.JOBS, "pipeline", jobs.JobDef("pipeline", "p", "d", ok, schedule="pipeline",
                                                            healthcheck="signalzero-daily"))
    monkeypatch.setitem(jobs.JOBS, "digest", jobs.JobDef("digest", "d", "d", boom))
    return calls


def run_row(run_id):
    return db.fetch_one("SELECT * FROM signalzero.job_runs WHERE id = %s", (run_id,))


def test_execute_records_success_and_failure(fake_jobs):
    ok = jobs.execute("ingest", "cli")
    assert ok["status"] == "succeeded"
    row = run_row(ok["id"])
    assert row["status"] == "succeeded" and row["stats"]["done"] == 1 and row["finished_at"]
    bad = jobs.execute("digest", "cli")
    assert bad["status"] == "failed" and run_row(bad["id"])["error"] == "it broke"


def test_unready_job_is_skipped_with_reason():
    result = jobs.execute("analyse", "manual")
    assert result["status"] == "skipped" and "AI provider" in result["error"]


def test_enqueue_does_not_duplicate_and_worker_claims(fake_jobs):
    first, created = jobs.enqueue("ingest")
    again, created_again = jobs.enqueue("ingest")
    assert created and not created_again and first == again
    w = jobs.Worker(poll=0)
    result = w.tick()
    assert result["status"] == "succeeded" and result["id"] == first
    assert run_row(first)["trigger"] == "manual"
    assert w.tick() is None  # nothing queued, nothing due


def test_only_one_job_at_a_time(fake_jobs):
    with db.job_lock() as got:
        assert got
        with pytest.raises(jobs.JobBusy):
            jobs.execute("ingest", "cli", wait_for_lock=False)
    assert jobs.execute("ingest", "cli", wait_for_lock=False)["status"] == "succeeded"


def test_crashed_runs_are_marked_interrupted():
    worker_run = jobs.create_run("pipeline", "schedule")
    cli_run = jobs.create_run("ingest", "cli")
    assert jobs.recover_interrupted() == 1
    assert run_row(worker_run)["status"] == "interrupted"
    assert run_row(cli_run)["status"] == "running"  # a CLI run may still be alive


def test_stop_flag_marks_run_interrupted(monkeypatch):
    stop = threading.Event()

    def slow(ctx):
        stop.set()

    monkeypatch.setitem(jobs.JOBS, "purge", jobs.JobDef("purge", "p", "d", slow))
    assert jobs.execute("purge", "manual", stop=stop)["status"] == "interrupted"


def test_scheduled_run_pings_healthchecks(fake_jobs, monkeypatch):
    pings = []
    monkeypatch.setattr(jobs, "ping_healthchecks", lambda cfg, slug, status: pings.append((slug, status)))
    jobs.execute("pipeline", "schedule")
    jobs.execute("pipeline", "manual")
    jobs.execute("digest", "schedule")
    assert pings == [("signalzero-daily", 0)]  # the fake digest job has no healthcheck


def test_ping_uses_key_and_status(monkeypatch):
    opened = []

    class Resp:
        def close(self):
            pass

    monkeypatch.setattr(jobs.urllib.request, "urlopen", lambda url, timeout: opened.append(url) or Resp())
    settings.save_group("monitoring", {"healthchecks_ping_key": "pk123", "healthchecks_url": "https://hc.example"})
    jobs.ping_healthchecks(settings.load(), "signalzero-pipeline", 1)
    assert opened == ["https://hc.example/pk123/signalzero-pipeline/1"]


def test_worker_runs_due_scheduled_job(fake_jobs, monkeypatch):
    from datetime import datetime, timedelta, timezone

    w = jobs.Worker(poll=0)
    settings.save_group("schedule", {"digest_enabled": False, "purge_enabled": False})
    assert w.tick() is None  # plans
    for name, (key, _when) in list(w.scheduler._plan.items()):
        w.scheduler._plan[name] = (key, datetime.now(timezone.utc) - timedelta(seconds=1))
    result = w.tick()
    assert result["job"] == "pipeline" and result["status"] == "succeeded"
    assert run_row(result["id"])["trigger"] == "schedule"
    assert w.scheduler._plan["pipeline"][1] > datetime.now(timezone.utc)


def test_heartbeat(tmp_path, monkeypatch):
    jobs.write_heartbeat("pipeline")
    assert jobs.heartbeat_age() < 5
    state = db.fetch_one("SELECT value FROM signalzero.runtime_state WHERE key = 'worker'")
    assert state["value"]["current_job"] == "pipeline"
