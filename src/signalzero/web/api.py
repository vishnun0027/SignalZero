"""JSON API for the UI and scripts. Everything except the health endpoints needs a
session or the API token."""

from datetime import date, datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel, Field

from signalzero import __version__, db, graph, integrations, jobs, security
from signalzero import settings as settings_mod
from signalzero.config import get_bootstrap
from signalzero.settings.store import SettingsError, llm_ready, merged_group
from signalzero.signals import STATUSES, TYPES
from signalzero.web.auth import SESSION_COOKIE, client_ip, is_https, login_limiter, require_auth

public = APIRouter()
router = APIRouter(prefix="/api")
protected = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])

WORKER_STALE_SECONDS = 90


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, (datetime, date)) else value


def _row(row: dict | None) -> dict | None:
    return {k: _iso(v) for k, v in row.items()} if row else None


# ── Health ────────────────────────────────────────────────────────────────────


@public.get("/health")
def health() -> JSONResponse:
    state = db.health()
    body = {"status": "healthy" if state["ok"] else "unhealthy", "version": __version__, "database": state}
    return JSONResponse(status_code=200 if state["ok"] else 503, content=body)


@public.get("/api/health", include_in_schema=False)
def legacy_health() -> JSONResponse:
    """The 1.x health URL, kept for existing monitors."""
    return health()


# ── Auth ──────────────────────────────────────────────────────────────────────


class LoginBody(BaseModel):
    password: str = Field(max_length=500)


@router.get("/auth/state")
def auth_state(request: Request) -> dict:
    return {
        "authenticated": security.valid_session(request.cookies.get(SESSION_COOKIE)),
        "password_configured": bool(get_bootstrap().admin_password),
        "version": __version__,
    }


@router.post("/auth/login")
def login(body: LoginBody, request: Request, response: Response) -> dict:
    if not get_bootstrap().admin_password:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "ADMIN_PASSWORD is not set on the server, so sign-in is disabled.")
    if not login_limiter.hit(client_ip(request)):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again in 15 minutes.")
    if not security.check_password(body.password):
        logger.warning(f"Failed sign-in from {client_ip(request)}")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong password.")
    try:
        token = security.issue_session()
    except security.SecretKeyMissing:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "SECRET_KEY is not set on the server.")
    response.set_cookie(SESSION_COOKIE, token, max_age=security.SESSION_TTL_SECONDS,
                        httponly=True, samesite="strict", secure=is_https(request), path="/")
    return {"authenticated": True}


@router.post("/auth/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"authenticated": False}


# ── Status ────────────────────────────────────────────────────────────────────


def _jobs_overview(cfg: Any) -> list[dict]:
    upcoming = jobs.upcoming(cfg)
    last = {r["job"]: r for r in db.fetch_all(
        """SELECT DISTINCT ON (job) id, job, trigger, status, queued_at, started_at, finished_at, error
             FROM signalzero.job_runs WHERE status NOT IN ('queued', 'running')
            ORDER BY job, id DESC""")}
    active = {r["job"]: r for r in db.fetch_all(
        "SELECT id, job, status, started_at FROM signalzero.job_runs WHERE status IN ('queued', 'running') "
        "ORDER BY id")}
    return [{
        "name": job.name,
        "label": job.label,
        "description": job.description,
        "scheduled": bool(job.schedule),
        "next_run": _iso(upcoming.get(job.name)),
        "blocked_reason": job.requirement(cfg),
        "last_run": _row(last.get(job.name)),
        "active_run": _row(active.get(job.name)),
    } for job in jobs.JOBS.values()]


def _worker_info() -> dict:
    worker = db.fetch_one(
        "SELECT value, extract(epoch FROM now() - updated_at) AS age FROM signalzero.runtime_state "
        "WHERE key = 'worker'")
    if not worker:
        return {"seen": False, "ok": False, "age_seconds": None, "current_job": None}
    age = float(worker["age"])
    return {"seen": True, "ok": age < WORKER_STALE_SECONDS, "age_seconds": round(age),
            "current_job": (worker["value"] or {}).get("current_job")}


@protected.get("/status")
def get_status() -> dict:
    cfg = settings_mod.load()
    by_status = {s: 0 for s in STATUSES}
    by_type = {t: 0 for t in TYPES}
    for r in db.fetch_all("SELECT status, type, count(*) AS n FROM signalzero.signals GROUP BY status, type"):
        by_status[r["status"]] += r["n"]
        by_type[r["type"]] += r["n"]
    signals = db.fetch_one(
        """SELECT count(*) FILTER (WHERE created_at > now() - interval '7 days') AS new_7d,
                  count(*) FILTER (WHERE brief IS NULL AND status = 'emerging' AND attempts < 3) AS waiting,
                  count(*) FILTER (WHERE notified_at > now() - interval '7 days') AS alerted_7d
             FROM signalzero.signals""")
    papers = db.fetch_one(
        """SELECT count(*) AS total, count(*) FILTER (WHERE created_at > now() - interval '24 hours') AS new_24h,
                  count(*) FILTER (WHERE s2_checked_at IS NOT NULL) AS with_citations,
                  max(published_date) AS newest
             FROM signalzero.papers""")
    graph_size = db.fetch_one("SELECT (SELECT count(*) FROM signalzero.works) AS works, "
                              "(SELECT count(*) FROM signalzero.citations) AS citations")
    llm = db.fetch_one(
        "SELECT count(*) AS calls, count(*) FILTER (WHERE NOT ok) AS failures, "
        "coalesce(sum(prompt_tokens + completion_tokens), 0) AS tokens "
        "FROM signalzero.llm_calls WHERE created_at > now() - interval '24 hours'")
    worker = _worker_info()
    issues = settings_mod.config_issues(cfg)
    if not worker["ok"]:
        issues.insert(0, {"level": "error", "area": "worker",
                          "message": "The worker is not running, so nothing is read, detected or sent."})
    return {
        "version": __version__,
        "now": datetime.now(timezone.utc).isoformat(),
        "database": db.health(),
        "worker": worker,
        "ai_configured": llm_ready(cfg),
        "delivery_channels": [n for n, v in (("Slack", cfg.delivery.slack_webhook_url),
                                             ("Discord", cfg.delivery.discord_webhook_url)) if v],
        "issues": issues,
        "signals": {"by_status": by_status, "by_type": by_type, **signals},
        "papers": _row(papers),
        "graph": graph_size,
        "llm_24h": llm,
        "jobs": _jobs_overview(cfg),
    }


@protected.get("/stats")
def get_stats() -> dict:
    """The 1.x dashboard numbers."""
    by_status = {s: 0 for s in STATUSES}
    by_type = {t: 0 for t in TYPES}
    for r in db.fetch_all("SELECT status, type, count(*) AS n FROM signalzero.signals GROUP BY status, type"):
        by_status[r["status"]] += r["n"]
        by_type[r["type"]] += r["n"]
    total_papers = db.fetch_one("SELECT count(*) AS n FROM signalzero.papers")["n"]
    return {"total_papers": total_papers, "total_signals": sum(by_status.values()),
            "by_status": by_status, "by_type": by_type}


# ── Settings ──────────────────────────────────────────────────────────────────


class SettingsBody(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


def _group_or_404(key: str) -> None:
    if key not in settings_mod.GROUP_MAP:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown settings group.")


@protected.get("/settings")
def get_settings() -> dict:
    return {"groups": settings_mod.describe()}


@protected.put("/settings/{group}")
def put_settings(group: str, body: SettingsBody) -> Any:
    _group_or_404(group)
    try:
        settings_mod.save_group(group, body.values)
    except SettingsError as e:
        return JSONResponse(status_code=422, content={"detail": "Some values are invalid.", "errors": e.errors})
    except security.SecretKeyMissing:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "SECRET_KEY is not set on the server.")
    return {"group": next(g for g in settings_mod.describe() if g["key"] == group)}


@protected.post("/settings/{group}/test")
def test_settings(group: str, body: SettingsBody) -> Any:
    _group_or_404(group)
    target = settings_mod.GROUP_MAP[group].test
    if not target:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This group has nothing to test.")
    try:
        values = merged_group(settings_mod.load(), group, body.values)
    except SettingsError as e:
        return JSONResponse(status_code=422, content={"detail": "Some values are invalid.", "errors": e.errors})
    return integrations.run_test(target, values)


# ── Jobs ──────────────────────────────────────────────────────────────────────


@protected.get("/jobs")
def list_jobs() -> dict:
    return {"jobs": _jobs_overview(settings_mod.load())}


def _queue(job: str) -> dict:
    run_id, created = jobs.enqueue(job)
    return {"run_id": run_id, "created": created,
            "message": "Queued; the worker starts it within a few seconds." if created
            else "This job is already queued or running."}


@protected.post("/jobs/{job}/run", status_code=202)
def run_job(job: str) -> dict:
    if job not in jobs.JOBS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown job.")
    return _queue(job)


# 1.x trigger endpoints. They ran the work inside the request; now they queue a job.
@protected.post("/ingest", status_code=202, include_in_schema=False)
def legacy_ingest() -> dict:
    return _queue("ingest")


@protected.post("/detect", status_code=202, include_in_schema=False)
def legacy_detect() -> dict:
    # 1.x ran the detectors and then the analysis; the worker runs queued jobs in order.
    result = _queue("detect")
    _queue("analyse")
    return result


@protected.post("/digest", status_code=202, include_in_schema=False)
def legacy_digest() -> dict:
    return _queue("digest")


@protected.get("/runs")
def list_runs(job: str | None = None, limit: int = Query(50, ge=1, le=200)) -> dict:
    rows = db.fetch_all(
        """SELECT id, job, trigger, status, queued_at, started_at, finished_at, stats, error
             FROM signalzero.job_runs WHERE %(job)s::text IS NULL OR job = %(job)s
            ORDER BY id DESC LIMIT %(limit)s""",
        {"job": job, "limit": limit},
    )
    return {"runs": [_row(r) for r in rows]}


@protected.get("/runs/{run_id}")
def get_run(run_id: int) -> dict:
    row = db.fetch_one("SELECT * FROM signalzero.job_runs WHERE id = %s", (run_id,))
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found.")
    return {"run": _row(row)}


# ── Signals ───────────────────────────────────────────────────────────────────


_SIGNAL_COLUMNS = """id, type, subject, paper_ids, confidence, details AS trigger_details, brief, assessment, status,
    attempts, last_error, analysed_at, notified_at, created_at, updated_at"""


class SignalUpdate(BaseModel):
    status: Literal["emerging", "growing", "mainstream", "false_positive"]


@protected.get("/signals")
def list_signals(
    response: Response,
    status_filter: str | None = Query(None, alias="status"),
    type_filter: str | None = Query(None, alias="type"),
    q: str | None = Query(None, max_length=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[dict]:
    """Signals, newest first. A plain list as in 1.x; the total is in X-Total-Count."""
    if status_filter and status_filter not in STATUSES:
        raise HTTPException(422, "Unknown status.")
    if type_filter and type_filter not in TYPES:
        raise HTTPException(422, "Unknown type.")
    params = {"status": status_filter, "type": type_filter, "limit": limit, "offset": offset,
              "q": f"%{q.strip()}%" if q and q.strip() else None}
    where = """(%(status)s::text IS NULL OR status = %(status)s) AND (%(type)s::text IS NULL OR type = %(type)s)
           AND (%(q)s::text IS NULL OR subject ILIKE %(q)s OR details::text ILIKE %(q)s
                OR coalesce(brief, '') ILIKE %(q)s)"""
    rows = db.fetch_all(f"SELECT {_SIGNAL_COLUMNS} FROM signalzero.signals WHERE {where} "
                        "ORDER BY created_at DESC, id DESC LIMIT %(limit)s OFFSET %(offset)s", params)
    total = db.fetch_one(f"SELECT count(*) AS n FROM signalzero.signals WHERE {where}", params)["n"]
    response.headers["X-Total-Count"] = str(total)
    return [_row(r) for r in rows]


def _signal_or_404(signal_id: int) -> dict:
    row = db.fetch_one(f"SELECT {_SIGNAL_COLUMNS} FROM signalzero.signals WHERE id = %s", (signal_id,))
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Signal not found.")
    return row


@protected.get("/signals/{signal_id}")
def get_signal(signal_id: int) -> dict:
    return _row(_signal_or_404(signal_id))


@protected.patch("/signals/{signal_id}")
def update_signal(signal_id: int, body: SignalUpdate) -> dict:
    _signal_or_404(signal_id)
    db.execute("UPDATE signalzero.signals SET status = %s WHERE id = %s", (body.status, signal_id))
    return _row(_signal_or_404(signal_id))


@protected.post("/signals/{signal_id}/reanalyse")
def reanalyse_signal(signal_id: int) -> dict:
    """Queues the signal for a new brief on the next analysis run."""
    _signal_or_404(signal_id)
    db.execute("""UPDATE signalzero.signals SET brief = NULL, assessment = NULL, status = 'emerging', attempts = 0,
                         last_error = NULL, analysed_at = NULL WHERE id = %s""", (signal_id,))
    return _row(_signal_or_404(signal_id))


# ── Papers and citation graph ─────────────────────────────────────────────────


@protected.get("/papers")
def list_papers(q: str | None = Query(None, max_length=200), limit: int = Query(50, ge=1, le=200),
                offset: int = Query(0, ge=0)) -> dict:
    params = {"q": f"%{q.strip()}%" if q and q.strip() else None, "limit": limit, "offset": offset}
    where = "(%(q)s::text IS NULL OR p.title ILIKE %(q)s OR p.arxiv_id ILIKE %(q)s OR p.abstract ILIKE %(q)s)"
    rows = db.fetch_all(
        f"""SELECT p.arxiv_id, p.title, p.authors, p.published_date, p.primary_category, p.categories,
                   p.citation_count, p.influential_citation_count, p.s2_checked_at, p.created_at,
                   p.embedding IS NOT NULL AS embedded,
                   (SELECT count(*) FROM signalzero.signals s WHERE p.arxiv_id = ANY(s.paper_ids)) AS signals
              FROM signalzero.papers p WHERE {where}
             ORDER BY p.published_date DESC, p.id DESC LIMIT %(limit)s OFFSET %(offset)s""", params)
    total = db.fetch_one(f"SELECT count(*) AS n FROM signalzero.papers p WHERE {where}", params)["n"]
    return {"papers": [_row(r) for r in rows], "total": total}


@protected.get("/graph/{arxiv_id}")
def citation_graph(arxiv_id: str) -> dict:
    """Papers citing and cited by one paper, as nodes and links."""
    with db.conn() as c:
        return graph.neighbourhood(c, arxiv_id)
