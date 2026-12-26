"""signalzero: command line for running and inspecting SignalZero."""

import sys

import typer
from rich.console import Console
from rich.table import Table

from signalzero import __version__, db

# Tracebacks never show local variables: they can hold connection strings and keys, and deploy
# output ends up in CI logs.
app = typer.Typer(name="signalzero", help="SignalZero: early signals in research papers.", no_args_is_help=True,
                  pretty_exceptions_show_locals=False)
console = Console()


def _ready() -> None:
    from signalzero.logging import setup_logging

    setup_logging()
    try:
        db.migrate()
    except db.DatabaseNotConfigured:
        console.print("[red]DATABASE_URL is not set.[/red]")
        raise typer.Exit(1)


def _version(value: bool) -> None:
    if value:
        console.print(f"SignalZero {__version__}")
        raise typer.Exit()


@app.callback()
def main(version: bool = typer.Option(False, "--version", callback=_version, is_eager=True)) -> None:
    """Run `signalzero serve` for the web UI and `signalzero worker` for scheduled jobs."""


# ── Processes ─────────────────────────────────────────────────────────────────


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8088, reload: bool = False) -> None:
    """Start the web app and API."""
    import uvicorn

    uvicorn.run("signalzero.web.app:app", host=host, port=port, reload=reload, proxy_headers=True,
                forwarded_allow_ips="127.0.0.1", log_config=None)


@app.command()
def worker() -> None:
    """Start the scheduler and job runner."""
    from signalzero.jobs import Worker

    _ready()
    w = Worker()
    w.install_signal_handlers()
    w.run_forever()


@app.command("worker-health")
def worker_health(max_age: int = 120) -> None:
    """Exit 0 if the worker wrote a heartbeat recently (container health check)."""
    from signalzero.jobs import heartbeat_age

    age = heartbeat_age()
    if age is None or age > max_age:
        console.print(f"unhealthy (heartbeat age: {age})")
        raise typer.Exit(1)
    console.print(f"healthy ({age:.0f}s)")


@app.command()
def migrate() -> None:
    """Apply database migrations."""
    _ready()
    console.print(f"Schema version: {db.schema_version()}")


@app.command()
def run(job: str = typer.Argument(..., help="pipeline, ingest, detect, analyse, digest or purge")) -> None:
    """Run a job now, in this process."""
    from signalzero.jobs import JOBS, JobBusy, execute

    if job not in JOBS:
        console.print(f"[red]Unknown job {job}.[/red] Choose from: {', '.join(JOBS)}")
        raise typer.Exit(2)
    _ready()
    try:
        result = execute(job, "cli", wait_for_lock=False)
    except JobBusy:
        console.print("[yellow]Another job is running. Try again when it has finished.[/yellow]")
        raise typer.Exit(75)
    colour = {"succeeded": "green", "skipped": "yellow"}.get(result["status"], "red")
    console.print(f"[{colour}]{job} {result['status']}[/{colour}]" + (f": {result['error']}" if result["error"] else ""))
    if result["status"] not in ("succeeded", "skipped"):
        raise typer.Exit(1)


@app.command()
def status() -> None:
    """Show signal and paper counts, configuration problems and recent runs."""
    from signalzero import settings

    _ready()
    counts = {(r["type"], r["status"]): r["n"] for r in db.fetch_all(
        "SELECT type, status, count(*) AS n FROM signalzero.signals GROUP BY type, status")}
    statuses = ("emerging", "growing", "mainstream", "false_positive")
    table = Table(title="Signals", box=None)
    table.add_column("Detector")
    for s in statuses:
        table.add_column(s.replace("_", " "), justify="right")
    for t in ("cross_field", "vocab_drift", "convergent", "hn_community"):
        table.add_row(t, *(str(counts.get((t, s), 0)) for s in statuses))
    console.print(table)
    papers = db.fetch_one("SELECT count(*) AS n, max(published_date) AS newest FROM signalzero.papers")
    console.print(f"Papers: {papers['n']}" + (f" (newest {papers['newest']})" if papers["newest"] else ""))
    for issue in settings.config_issues(settings.load()):
        console.print(f"[{'red' if issue['level'] == 'error' else 'yellow'}]{issue['level']}[/]: {issue['message']}")
    runs = db.fetch_all("SELECT id, job, trigger, status, finished_at, error FROM signalzero.job_runs "
                        "ORDER BY id DESC LIMIT 8")
    if runs:
        rt = Table(title="Recent runs", box=None)
        for col in ("ID", "Job", "Trigger", "Status", "Finished", "Error"):
            rt.add_column(col)
        for r in runs:
            rt.add_row(str(r["id"]), r["job"], r["trigger"], r["status"],
                       r["finished_at"].strftime("%Y-%m-%d %H:%M") if r["finished_at"] else "",
                       (r["error"] or "")[:60])
        console.print(rt)


@app.command()
def signals(limit: int = 10, status_filter: str = typer.Option("", "--status", help="emerging, growing, ...")) -> None:
    """Print the newest signals with their briefs."""
    _ready()
    rows = db.fetch_all(
        "SELECT id, type, subject, confidence, status, brief, created_at FROM signalzero.signals "
        "WHERE %(s)s = '' OR status = %(s)s ORDER BY created_at DESC LIMIT %(n)s", {"s": status_filter, "n": limit})
    if not rows:
        console.print("No signals yet.")
    for r in rows:
        console.print(f"\n[bold cyan]#{r['id']} {r['type']}: {r['subject'][:100]}[/bold cyan] "
                      f"[dim]({r['confidence']:.2f}, {r['status']}, {r['created_at']:%Y-%m-%d})[/dim]")
        console.print(r["brief"] or "[dim]No brief yet.[/dim]")


@app.command("import-legacy")
def import_legacy(
    source: str = typer.Option("", "--from", help="Old Supabase database URL (default: LEGACY_DATABASE_URL)"),
    once: bool = typer.Option(False, "--once", help="Do nothing if an import has already succeeded (for deploy scripts)"),
) -> None:
    """Copy papers, embeddings, signals, the citation graph and term history from SignalZero 1.x."""
    from signalzero import legacy_import
    from signalzero.config import get_bootstrap

    _ready()
    if once and (previous := legacy_import.last_import()):
        console.print(f"Already imported on {previous['at']:%Y-%m-%d}; nothing to do.")
        return
    cfg = get_bootstrap()
    url = source or cfg.legacy_database_url
    if not url:
        console.print("[red]Pass --from or set LEGACY_DATABASE_URL.[/red]")
        raise typer.Exit(2)
    try:
        counts = legacy_import.run(url, cfg.neo4j_uri, cfg.neo4j_username, cfg.neo4j_password, cfg.redis_url)
    except legacy_import.ImportErrorWithHint as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)
    console.print("[green]Imported[/green] " + ", ".join(f"{k}: {v}" for k, v in counts.items()))


@app.command()
def reset(confirm: bool = typer.Option(False, "--confirm", help="Required")) -> None:
    """Delete all papers, signals, the citation graph and job history. Settings are kept."""
    if not confirm:
        console.print("[red]This deletes every paper, signal, citation and run. Pass --confirm.[/red]")
        raise typer.Exit(1)
    _ready()
    with db.conn() as c:
        for table in ("signals", "citations", "works", "papers", "term_history", "cross_field_baselines",
                      "http_cache", "llm_calls"):
            c.execute(f"DELETE FROM signalzero.{table}")
        c.execute("DELETE FROM signalzero.job_runs WHERE status NOT IN ('queued', 'running')")
    console.print("All papers, signals and history deleted.")


if __name__ == "__main__":
    sys.exit(app())
