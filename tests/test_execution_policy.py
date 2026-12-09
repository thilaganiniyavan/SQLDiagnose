"""The access policy must be enforced when a query runs, not only when it is diagnosed."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from services.executor import ExecutionError, execute_readonly
from .conftest import MUSIC, sign_client_id

HEADERS = {"X-Client-Id": "policy-client-01", "X-Client-Token": sign_client_id("policy-client-01")}


def _make_db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE singer (singer_id INTEGER PRIMARY KEY, name TEXT, country TEXT, age INTEGER);
        INSERT INTO singer VALUES (1, 'Joe', 'France', 52), (2, 'Ann', 'Spain', 29);
        CREATE TABLE concert (concert_id INTEGER PRIMARY KEY, concert_name TEXT, year INTEGER);
        INSERT INTO concert VALUES (1, 'Big Night', 2024);
    """)
    conn.commit()
    conn.close()
    return path


@pytest.fixture()
def db(tmp_path):
    return _make_db(tmp_path / "music.sqlite")


# ---------------------------------------------------------------------- the executor
def test_executor_without_policy_reads_everything(db):
    res = execute_readonly(db, "SELECT name FROM singer")
    assert res["rows"] == [["Joe"], ["Ann"]]


def test_executor_denies_a_restricted_table(db):
    with pytest.raises(ExecutionError, match="table 'singer' is denied"):
        execute_readonly(db, "SELECT name FROM singer", access_policy={"restricted_tables": ["singer"]})


def test_executor_denies_a_restricted_column(db):
    policy = {"restricted_columns": ["singer.name"]}
    with pytest.raises(ExecutionError, match="column 'singer.name' is denied"):
        execute_readonly(db, "SELECT name FROM singer", access_policy=policy)
    # other columns of the same table stay readable
    assert execute_readonly(db, "SELECT country FROM singer", access_policy=policy)["rows"] == [["France"], ["Spain"]]


def test_executor_denies_select_star_when_one_column_is_restricted(db):
    policy = {"restricted_columns": ["singer.name"]}
    with pytest.raises(ExecutionError, match="denied by the access policy"):
        execute_readonly(db, "SELECT * FROM singer", access_policy=policy)


def test_executor_policy_is_case_insensitive_and_fails_closed(db):
    with pytest.raises(ExecutionError, match="denied"):
        execute_readonly(db, "SELECT name FROM singer", access_policy={"restricted_tables": ["SINGER"]})
    with pytest.raises(ExecutionError, match="denied"):
        execute_readonly(db, "SELECT name FROM singer", access_policy={"restricted_columns": ["SINGER.NAME"]})


def test_executor_policy_covers_joins_and_aliases(db):
    policy = {"restricted_tables": ["concert"]}
    with pytest.raises(ExecutionError, match="denied"):
        execute_readonly(
            db, "SELECT s.name FROM singer s JOIN concert c ON c.concert_id = s.singer_id", access_policy=policy
        )


def test_executor_without_policy_still_rejects_writes(db):
    with pytest.raises(ExecutionError, match="read-only"):
        execute_readonly(db, "DELETE FROM singer")


# ---------------------------------------------------------------------- the API
@pytest.fixture()
def client(tmp_path):
    from deployment.api.main import create_app, load_config

    examples = tmp_path / "examples"
    (examples / "concert_singer").mkdir(parents=True)
    _make_db(examples / "concert_singer" / "concert_singer.sqlite")

    cfg = load_config()
    cfg["api"].update(
        generator="",
        load_generator_on_startup=False,
        workspace_dir=str(tmp_path / "ws"),
        frontend_dist=str(tmp_path / "dist"),
        example_db_dir=str(examples),
    )
    app = create_app(cfg, load_models=False)
    with TestClient(app) as c:
        yield c


def test_execute_applies_the_policy_of_a_saved_schema(client):
    saved = client.post(
        "/api/v1/workspace/schemas/sqlite",
        headers=HEADERS,
        files={
            "file": (
                "music.sqlite",
                client.app.state.ctx.example_db_path("concert_singer").read_bytes(),
                "application/octet-stream",
            )
        },
        data={"name": "music", "keep_database": "true"},
    ).json()
    assert saved["executable"]
    # store a policy on the saved schema
    client.patch(
        f"/api/v1/workspace/schemas/{saved['id']}",
        headers=HEADERS,
        json={"access_policy": {"restricted_tables": ["singer"]}},
    )

    ok = client.post(
        "/api/v1/execute", headers=HEADERS, json={"query": "SELECT concert_name FROM concert", "schema_id": saved["id"]}
    )
    assert ok.status_code == 200 and ok.json()["rows"] == [["Big Night"]]

    denied = client.post(
        "/api/v1/execute", headers=HEADERS, json={"query": "SELECT name FROM singer", "schema_id": saved["id"]}
    )
    assert denied.status_code == 422 and "denied by the access policy" in denied.json()["detail"]


def test_execute_applies_a_request_policy(client):
    denied = client.post(
        "/api/v1/execute",
        json={
            "query": "SELECT name FROM singer",
            "db_id": "concert_singer",
            "access_policy": {"restricted_tables": ["singer"]},
        },
    )
    assert denied.status_code == 422 and "denied by the access policy" in denied.json()["detail"]
    ok = client.post("/api/v1/execute", json={"query": "SELECT name FROM singer", "db_id": "concert_singer"})
    assert ok.status_code == 200 and ok.json()["row_count"] == 2


def test_diagnosis_and_execution_agree_on_a_restricted_table(client):
    """What the analyzer calls PERMISSION_DENIED must not be readable either."""
    diagnosis = client.post(
        "/api/v1/diagnose",
        json={
            "query": "SELECT name FROM singer",
            "db_id": "concert_singer",
            "access_policy": {"restricted_tables": ["singer"]},
        },
    ).json()
    assert diagnosis["error_class"] == "PERMISSION_DENIED"
    execution = client.post(
        "/api/v1/execute",
        json={
            "query": "SELECT name FROM singer",
            "db_id": "concert_singer",
            "access_policy": {"restricted_tables": ["singer"]},
        },
    )
    assert execution.status_code == 422


def test_saved_schema_policy_is_applied_even_without_a_request_policy(client):
    """The policy stored on the server cannot be bypassed by omitting it from the request."""
    saved = client.post(
        "/api/v1/workspace/schemas/sqlite",
        headers=HEADERS,
        files={
            "file": (
                "music.sqlite",
                client.app.state.ctx.example_db_path("concert_singer").read_bytes(),
                "application/octet-stream",
            )
        },
        data={"name": "music", "keep_database": "true"},
    ).json()
    client.patch(
        f"/api/v1/workspace/schemas/{saved['id']}",
        headers=HEADERS,
        json={"access_policy": {"restricted_columns": ["singer.name"]}},
    )
    denied = client.post(
        "/api/v1/execute", headers=HEADERS, json={"query": "SELECT name FROM singer", "schema_id": saved["id"]}
    )
    assert denied.status_code == 422 and "singer.name" in denied.json()["detail"]
    allowed = client.post(
        "/api/v1/execute", headers=HEADERS, json={"query": "SELECT country FROM singer", "schema_id": saved["id"]}
    )
    assert allowed.status_code == 200


def test_music_schema_is_still_usable_for_diagnosis():
    """The fixture schema stays valid for the other tests."""
    assert "singer" in MUSIC
