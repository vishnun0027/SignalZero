"""The `signalzero` commands used for scripting and operations, against a real database."""

import pytest
from tests_support import add_paper, add_signal
from typer.testing import CliRunner

from signalzero import db, settings
from signalzero.cli import app

pytestmark = pytest.mark.usefixtures("clean_db")

runner = CliRunner()


def signalzero(*args: str):
    return runner.invoke(app, list(args), env={"COLUMNS": "200"})


def test_run_records_cli_trigger_and_reports_busy():
    assert signalzero("run", "nonsense").exit_code == 2

    result = signalzero("run", "purge")
    assert result.exit_code == 0, result.output
    row = db.fetch_one("SELECT job, trigger, status FROM signalzero.job_runs ORDER BY id DESC LIMIT 1")
    assert dict(row) == {"job": "purge", "trigger": "cli", "status": "succeeded"}

    with db.job_lock() as got:
        assert got
        assert signalzero("run", "purge").exit_code == 75


def test_reset_requires_confirm_and_keeps_settings():
    settings.save_group("sources", {"papers_per_run": 25})
    add_paper("2401.00001")
    add_signal()
    assert signalzero("reset").exit_code == 1
    assert db.fetch_one("SELECT count(*) AS n FROM signalzero.papers")["n"] == 1

    assert signalzero("reset", "--confirm").exit_code == 0
    for table in ("papers", "signals", "works"):
        assert db.fetch_one(f"SELECT count(*) AS n FROM signalzero.{table}")["n"] == 0
    assert settings.load().sources.papers_per_run == 25


def test_status_and_signals():
    add_signal(brief="A brief about it.")
    out = signalzero("status").output
    assert "cross_field" in out and "Papers: 0" in out
    out = signalzero("signals").output
    assert "A brief about it." in out


def test_import_legacy_needs_a_source():
    result = signalzero("import-legacy")
    assert result.exit_code == 2 and "LEGACY_DATABASE_URL" in result.output
