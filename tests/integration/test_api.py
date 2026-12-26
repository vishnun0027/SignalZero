import pytest
from fastapi.testclient import TestClient
from tests_support import add_paper, add_signal

from signalzero import db, graph
from signalzero.web.app import create_app

pytestmark = pytest.mark.usefixtures("clean_db")
PASSWORD = "correct horse battery staple"
JSON = {"content-type": "application/json"}


@pytest.fixture
def anon():
    return TestClient(create_app(run_lifespan=False), base_url="https://testserver")


@pytest.fixture
def client(anon):
    r = anon.post("/api/auth/login", json={"password": PASSWORD})
    assert r.status_code == 200
    return anon


# ── Auth ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("get", "/api/status"), ("get", "/api/stats"), ("get", "/api/settings"), ("put", "/api/settings/delivery"),
    ("post", "/api/jobs/pipeline/run"), ("get", "/api/runs"), ("get", "/api/signals"), ("get", "/api/signals/1"),
    ("patch", "/api/signals/1"), ("get", "/api/papers"), ("get", "/api/graph/2401.00001"), ("post", "/api/detect"),
    ("post", "/api/ingest"), ("post", "/api/digest"), ("post", "/api/settings/delivery/test"),
])
def test_api_requires_sign_in(anon, method, path):
    r = getattr(anon, method)(path) if method in ("get", "delete") else getattr(anon, method)(path, json={})
    assert r.status_code == 401


def test_login_logout_and_rate_limit(anon):
    assert anon.get("/api/auth/state").json()["authenticated"] is False
    assert anon.post("/api/auth/login", json={"password": "nope"}).status_code == 401
    r = anon.post("/api/auth/login", json={"password": PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    assert anon.get("/api/auth/state").json()["authenticated"] is True
    anon.post("/api/auth/logout", headers=JSON, json={})
    assert anon.get("/api/status").status_code == 401
    for _ in range(9):
        anon.post("/api/auth/login", json={"password": "nope"})
    assert anon.post("/api/auth/login", json={"password": PASSWORD}).status_code == 429


def test_api_token_and_the_1x_header(anon):
    assert anon.get("/api/stats", headers={"Authorization": "Bearer test-api-token"}).status_code == 200
    assert anon.get("/api/stats", headers={"X-API-Key": "test-api-token"}).status_code == 200
    assert anon.get("/api/stats", headers={"X-API-Key": "wrong"}).status_code == 401
    assert anon.get("/api/stats", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_cross_origin_writes_are_refused(client):
    r = client.post("/api/jobs/ingest/run", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/jobs/ingest/run", content="x", headers={"content-type": "text/plain"})
    assert r.status_code == 415
    assert client.post("/api/jobs/ingest/run", json={}, headers={"Origin": "https://testserver"}).status_code == 202


# ── Status and settings ───────────────────────────────────────────────────────

def test_status_reports_issues_and_jobs(client):
    add_paper("2401.00001")
    add_signal(brief="b")
    body = client.get("/api/status").json()
    assert body["database"]["ok"] and body["worker"]["ok"] is False
    assert {"worker", "ai"} <= {i["area"] for i in body["issues"]}
    assert {j["name"] for j in body["jobs"]} == {"pipeline", "ingest", "detect", "analyse", "digest", "purge"}
    assert body["papers"]["total"] == 1 and body["signals"]["by_type"]["cross_field"] == 1


def test_stats_counts_every_detector(client):
    # 1.x left HackerNews signals out of /api/stats.
    add_signal("hn_community", "2401.00002")
    stats = client.get("/api/stats").json()
    assert stats["by_type"]["hn_community"] == 1 and stats["total_signals"] == 1


def test_settings_validation_errors_are_per_field(client):
    r = client.put("/api/settings/detection", json={"values": {"cross_field_min_fields": 0,
                                                              "convergent_similarity_threshold": "x"}})
    assert r.status_code == 422
    assert set(r.json()["errors"]) == {"cross_field_min_fields", "convergent_similarity_threshold"}
    assert client.put("/api/settings/nope", json={"values": {}}).status_code == 404


def test_secrets_are_write_only(client):
    hook = "https://discord.com/api/webhooks/1/topsecretvalue"
    r = client.put("/api/settings/delivery", json={"values": {"discord_webhook_url": hook, "digest_size": 8}})
    assert r.status_code == 200
    assert "topsecretvalue" not in r.text and "topsecretvalue" not in client.get("/api/settings").text
    field = {f["key"]: f for f in r.json()["group"]["fields"]}
    assert field["discord_webhook_url"]["is_set"] and field["discord_webhook_url"]["source"] == "saved"
    client.put("/api/settings/delivery", json={"values": {"digest_size": None}})
    from signalzero import settings
    cfg = settings.load()
    assert cfg.delivery.discord_webhook_url == hook and cfg.delivery.digest_size == 5
    stored = db.fetch_one("SELECT value FROM signalzero.settings WHERE key = 'delivery'")["value"]
    assert "topsecretvalue" not in str(stored)


def test_settings_test_endpoint_uses_unsaved_values(client, monkeypatch):
    from signalzero import integrations
    seen = {}
    monkeypatch.setattr(integrations, "test_delivery",
                        lambda values: seen.update(vars(values)) or {"ok": True, "message": "sent", "details": []})
    r = client.post("/api/settings/delivery/test",
                    json={"values": {"slack_webhook_url": "https://hooks.slack.com/services/x"}})
    assert r.json()["ok"] and seen["slack_webhook_url"] == "https://hooks.slack.com/services/x"
    assert client.post("/api/settings/detection/test", json={"values": {}}).status_code == 404


# ── Jobs ──────────────────────────────────────────────────────────────────────

def test_run_job_queues_once(client):
    first = client.post("/api/jobs/pipeline/run", json={}).json()
    second = client.post("/api/jobs/pipeline/run", json={}).json()
    assert first["created"] and not second["created"] and first["run_id"] == second["run_id"]
    assert client.post("/api/jobs/nope/run", json={}).status_code == 404
    runs = client.get("/api/runs").json()["runs"]
    assert runs[0]["status"] == "queued" and runs[0]["job"] == "pipeline"


def test_1x_trigger_endpoints_queue_jobs(client):
    assert client.post("/api/detect", json={}).status_code == 202
    assert client.post("/api/ingest", json={}).status_code == 202
    assert client.post("/api/digest", json={}).status_code == 202
    queued = [r["job"] for r in client.get("/api/runs").json()["runs"]]
    assert sorted(queued) == ["analyse", "detect", "digest", "ingest"]


# ── Signals, papers, graph ────────────────────────────────────────────────────

def test_signals_list_filter_and_update(client):
    a = add_signal("cross_field", "2401.00001", details={"title": "Graph nets for proteins"})
    b = add_signal("vocab_drift", "state space", details={"term": "state space"}, brief="About SSMs.")
    r = client.get("/api/signals")
    assert r.status_code == 200 and r.headers["x-total-count"] == "2"
    assert [s["id"] for s in r.json()] == [b, a]  # newest first, a plain list as in 1.x
    assert r.json()[0]["trigger_details"] == {"term": "state space"}
    assert [s["id"] for s in client.get("/api/signals", params={"type": "cross_field"}).json()] == [a]
    assert [s["id"] for s in client.get("/api/signals", params={"q": "proteins"}).json()] == [a]
    assert client.get("/api/signals", params={"status": "bogus"}).status_code == 422

    assert client.patch(f"/api/signals/{a}", json={"status": "false_positive"}).json()["status"] == "false_positive"
    assert client.patch(f"/api/signals/{a}", json={"status": "nonsense"}).status_code == 422
    assert client.get("/api/signals/999").status_code == 404

    again = client.post(f"/api/signals/{b}/reanalyse", json={}).json()
    assert again["brief"] is None and again["attempts"] == 0 and again["status"] == "emerging"


def test_papers_and_graph(client):
    add_paper("2401.00001", title="Sparse routing")
    with db.conn() as c:
        graph.add_citations(c, "arxiv:2401.00001", {"citations": [
            {"paperId": "s2a", "title": "Biology use", "fieldsOfStudy": ["Biology"], "isInfluential": True,
             "contexts": ["We build on this."]}]})
    body = client.get("/api/papers", params={"q": "sparse"}).json()
    assert body["total"] == 1 and body["papers"][0]["arxiv_id"] == "2401.00001"
    g = client.get("/api/graph/2401.00001v2").json()
    assert {n["id"] for n in g["nodes"]} == {"arxiv:2401.00001", "s2:s2a"}
    assert g["links"] == [{"source": "s2:s2a", "target": "arxiv:2401.00001", "type": "CITES"}]
    assert client.get("/api/graph/9999.99999").json() == {"nodes": [], "links": []}


# ── Public endpoints ──────────────────────────────────────────────────────────

def test_health_and_headers(anon):
    for path in ("/health", "/api/health"):
        r = anon.get(path)
        assert r.status_code == 200 and r.json()["status"] == "healthy"
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    index = anon.get("/")
    assert index.status_code == 200 and "app.js" in index.text
    assert anon.get("/static/app.js").status_code == 200
    assert anon.get("/api/docs").status_code == 404


@pytest.mark.parametrize("headers, secure", [
    ({}, False),
    ({"X-Forwarded-Proto": "https"}, True),
    ({"CF-Visitor": '{"scheme":"https"}'}, True),
])
def test_session_cookie_secure_behind_proxies(headers, secure):
    plain = TestClient(create_app(run_lifespan=False), base_url="http://testserver")
    r = plain.post("/api/auth/login", json={"password": PASSWORD}, headers=headers)
    assert r.status_code == 200
    assert ("secure" in r.headers["set-cookie"].lower()) is secure
