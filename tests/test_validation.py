"""Targeted validation of every security fix and roadmap change.

Run with: .venv\Scripts\python.exe -m pytest tests/test_validation.py -q -s
"""

import time
from fastapi.testclient import TestClient


def _make_client(tmp_path, monkeypatch, **api_overrides):
    """Build a client with the app lifespan started (required for state.ctx)."""
    monkeypatch.setenv("SQLDIAGNOSE_CLIENT_SECRET", "validation-secret")
    from deployment.api.main import create_app, load_config

    examples = tmp_path / "examples"
    (examples / "concert_singer").mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    cfg["api"].update(
        generator="",
        load_generator_on_startup=False,
        workspace_dir=str(tmp_path / "ws"),
        frontend_dist=str(tmp_path / "dist"),
        example_db_dir=str(examples),
        **api_overrides,
    )
    app = create_app(cfg, load_models=False)
    return TestClient(app)  # caller must use `with` to start lifespan


# ---------------------------------------------------------------- 1. Rate limiter class
def test_rate_limiter_direct():
    from deployment.api.main import RateLimiter

    limiter = RateLimiter(requests_per_window=2, window_s=60)
    assert limiter.allow("k") is True
    assert limiter.allow("k") is True
    assert limiter.allow("k") is False
    assert limiter.allow("other") is True
    print("[OK] RateLimiter: 3rd request blocked, other key unaffected")


# ---------------------------------------------------------------- 1b. Rate limit middleware
def test_rate_limit_middleware(tmp_path, monkeypatch):
    from deployment.api import main as m

    monkeypatch.setattr(m, "_API_RATE_LIMITER", m.RateLimiter(requests_per_window=2, window_s=60))
    with _make_client(tmp_path, monkeypatch) as c:
        q = '{"query": "SELECT 1", "db_id": "concert_singer"}'
        h = {"content-type": "application/json"}
        codes = [c.post("/api/v1/diagnose", content=q, headers=h).status_code for _ in range(3)]
        assert codes == [200, 200, 429], codes
        assert c.get("/api/v1/health").status_code == 200  # exempt
    print("[OK] rate limit middleware: 3rd request -> 429, health exempt")


# ---------------------------------------------------------------- 2. CORS fail-closed
def test_cors_fail_closed(tmp_path, monkeypatch):
    with _make_client(tmp_path, monkeypatch) as c:
        r = c.get("/api/v1/health", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in r.headers, dict(r.headers)
    print("[OK] CORS: no Access-Control-Allow-Origin for cross-origin request")


# ---------------------------------------------------------------- 3. Session TTL
def test_session_ttl_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLDIAGNOSE_SESSION_TTL_S", "1")
    with _make_client(tmp_path, monkeypatch) as c:
        sess = c.get("/api/v1/session").json()
        cid, token = sess["client_id"], sess["token"]
        h = {"X-Client-Id": cid, "X-Client-Token": token}
        assert c.get("/api/v1/workspace/history", headers=h).status_code == 200
        time.sleep(1.2)
        r = c.get("/api/v1/workspace/history", headers=h)
        assert r.headers.get("x-client-token-invalid") == "1", dict(r.headers)
    print("[OK] session TTL: token invalid after expiry, X-Client-Token-Invalid set")


# ---------------------------------------------------------------- 4. Inline schema cap
def test_inline_schema_cap(tmp_path, monkeypatch):
    from tests.conftest import sign_client_id

    with _make_client(tmp_path, monkeypatch) as c:
        h = {"X-Client-Id": "v-client", "X-Client-Token": sign_client_id("v-client", "validation-secret")}
        big = {f"t{i}": {"columns": {"c": "INTEGER"}, "primary_keys": []} for i in range(201)}
        r = c.post("/api/v1/diagnose", headers=h, json={"query": "SELECT 1", "database_schema": big})
        assert r.status_code == 413, f"expected 413, got {r.status_code}: {r.text}"
    print("[OK] inline schema cap: 201 tables -> 413")


# ---------------------------------------------------------------- 5. Batch ownership
def test_batch_events_ownership(tmp_path, monkeypatch):
    from tests.conftest import sign_client_id
    from deployment.api import main as m

    # The middleware limiter is module-level and shared by every test in the suite, and all
    # TestClient traffic shares one key, so an unrelated test can exhaust the budget and turn
    # this request into a 429. Give this test its own budget so the ownership check is what
    # the assertion actually exercises.
    monkeypatch.setattr(m, "_API_RATE_LIMITER", m.RateLimiter(requests_per_window=50, window_s=60))
    with _make_client(tmp_path, monkeypatch) as c:
        h1 = {
            "X-Client-Id": "owner-client-01",
            "X-Client-Token": sign_client_id("owner-client-01", "validation-secret"),
        }
        h2 = {
            "X-Client-Id": "attacker-client",
            "X-Client-Token": sign_client_id("attacker-client", "validation-secret"),
        }
        r = c.post("/api/v1/batch/async", headers=h1, json={"queries": ["SELECT 1"], "db_id": "concert_singer"})
        assert r.status_code == 200, r.text
        bid = r.json()["batch_id"]
        r2 = c.get(f"/api/v1/batch/{bid}/events", headers=h2)
        assert r2.status_code == 403, f"expected 403, got {r2.status_code}: {r2.text}"
    print("[OK] batch ownership: cross-client SSE -> 403")


# ---------------------------------------------------------------- 6. Upload disk quota
def test_upload_quota(tmp_path, monkeypatch):
    from deployment.api import routes

    monkeypatch.setattr(routes, "MAX_WORKSPACE_BYTES", 10)  # imported by value into routes
    from tests.conftest import sign_client_id

    with _make_client(tmp_path, monkeypatch) as c:
        # build a real SQLite file so the upload passes format validation and reaches the quota check
        import sqlite3

        dbfile = tmp_path / "real.sqlite"
        conn = sqlite3.connect(dbfile)
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
        conn.commit()
        conn.close()
        data = dbfile.read_bytes()
        h = {"X-Client-Id": "quota-client", "X-Client-Token": sign_client_id("quota-client", "validation-secret")}
        r = c.post(
            "/api/v1/workspace/schemas/sqlite",
            headers=h,
            files={"file": ("x.sqlite", data, "application/octet-stream")},
            data={"name": "x", "keep_database": "true"},
        )
        assert r.status_code == 413, f"expected 413, got {r.status_code}: {r.text}"
    print("[OK] upload quota: over-limit upload -> 413")


# ---------------------------------------------------------------- 7. Persistent job queue
def test_job_queue_restart_resilience(tmp_path):
    from services.jobs import JobQueue

    db = tmp_path / "jobs.sqlite"
    q1 = JobQueue(db_path=db, handlers={"echo": lambda meta, owner: (lambda job: "done")})
    j = q1.submit("echo", lambda job: "done", owner="u", question="test")
    for _ in range(100):
        if j.finished:
            break
        time.sleep(0.05)
    assert j.status == "done"
    import sqlite3

    rows = sqlite3.connect(db).execute("SELECT id, status FROM jobs WHERE id=?", (j.id,)).fetchall()
    assert rows == [(j.id, "done")], rows
    q2 = JobQueue(db_path=db, handlers={"echo": lambda meta, owner: (lambda job: "resumed")})
    assert q2.get(j.id) is None  # finished jobs are not re-queued
    print("[OK] job queue: completed job persisted to SQLite across restart")


# ---------------------------------------------------------------- 8. Readiness/liveness
def test_liveness_readiness(tmp_path, monkeypatch):
    with _make_client(tmp_path, monkeypatch) as c:
        assert c.get("/api/v1/live").json() == {"status": "ok"}
        r = c.get("/api/v1/ready")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "ok", body
        assert all(body["checks"].values()), body
    print("[OK] /live and /ready: both healthy")
