"""Read-only worker queue inventory uses the native selector's exact scope."""

import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from hub._services import task_lease_client
from hub._services.task_lease_client import LeaseProtocolError, TaskLeaseClient


def _queue_db(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, status TEXT, source TEXT, title TEXT, description TEXT)")
    conn.execute("CREATE TABLE worker_result_review_intents (review_task_id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()


def _insert(conn, status, source=None):
    cur = conn.execute(
        "INSERT INTO tasks(status, source, title, description) VALUES (?, ?, ?, ?)",
        (status, source, "private title", "private body"),
    )
    return cur.lastrowid


def test_summary_uses_selector_scope_aliases_and_marker_precedence(tmp_path, monkeypatch):
    db_path = tmp_path / "tasks.db"
    _queue_db(db_path)
    conn = sqlite3.connect(db_path)
    for _ in range(110):
        _insert(conn, "pending")
    _insert(conn, " open ")
    _insert(conn, "in_progress")
    _insert(conn, "progress")
    _insert(conn, "pending", "ticket:123:ticket-master")
    _insert(conn, "open", "worker-result-review:v1:source")
    overlap = _insert(conn, "pending", "ticket:456:ticket-master")
    conn.execute("INSERT INTO worker_result_review_intents(review_task_id) VALUES (?)", (overlap,))
    intent_only = _insert(conn, "open", "ordinary-source")
    conn.execute("INSERT INTO worker_result_review_intents(review_task_id) VALUES (?)", (intent_only,))
    _insert(conn, "blocked", "ticket:789:ticket-master")
    conn.commit()
    conn.close()

    monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "isolated"})
    summary = TaskLeaseClient(db_path=db_path).task_inventory_summary()

    assert set(summary) == {
        "schema", "observed_at", "open_total", "selector_candidates",
        "selector_pending", "selector_in_progress", "ticket_lease_markers", "review_entries",
    }
    assert summary["schema"] == "bach.worker-task-inventory.v1"
    assert datetime.fromisoformat(summary["observed_at"].replace("Z", "+00:00")).utcoffset().total_seconds() == 0
    assert {key: summary[key] for key in summary if key != "observed_at"} == {
        "schema": "bach.worker-task-inventory.v1",
        "open_total": 117,
        "selector_candidates": 113,
        "selector_pending": 111,
        "selector_in_progress": 2,
        "ticket_lease_markers": 1,
        "review_entries": 3,
    }
    assert not ({"title", "description", "id", "source"} & set(summary))

    # The worker page stays paginated but reports the same selector total.
    first_page = TaskLeaseClient(db_path=db_path).task_candidates(limit=100, offset=0, _read_only=True)
    assert first_page["total"] == summary["selector_candidates"]
    assert first_page["has_more"] is True


def test_summary_handles_legacy_schema_without_marker_columns(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, status TEXT)")
    conn.executemany("INSERT INTO tasks(status) VALUES (?)", [("pending",), ("open",), ("in_progress",), ("done",)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "lead"})

    summary = TaskLeaseClient(db_path=db_path).task_inventory_summary()
    assert summary["open_total"] == 3
    assert summary["selector_candidates"] == 3
    assert summary["selector_pending"] == 2
    assert summary["selector_in_progress"] == 1
    assert summary["ticket_lease_markers"] == 0
    assert summary["review_entries"] == 0


def test_summary_rejects_remote_or_caller_owned_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "worker", "lead_url": "http://lead.invalid"})
    with pytest.raises(LeaseProtocolError):
        TaskLeaseClient().task_inventory_summary()

    monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "isolated"})
    conn = sqlite3.connect(tmp_path / "owned.db")
    try:
        with pytest.raises(LeaseProtocolError):
            TaskLeaseClient(conn=conn).task_inventory_summary()
    finally:
        conn.close()


@pytest.mark.parametrize("failure", ["missing-store", "remote-lead"])
def test_authenticated_route_fails_closed_without_authoritative_local_store(tmp_path, monkeypatch, failure):
    from gui import server

    if failure == "missing-store":
        db_path = tmp_path / "absent.db"
        monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "isolated"})
    else:
        db_path = tmp_path / "unused.db"
        monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "worker", "lead_url": "http://lead.invalid"})
    monkeypatch.setattr(server, "BACH_DB", db_path)
    monkeypatch.setattr(server, "validate_token", lambda token: {"id": 7} if token == "queue-fixture" else None)

    client = TestClient(server.app)
    assert client.get("/api/system/worker-queue").status_code == 401
    response = client.get(
        "/api/system/worker-queue",
        headers={"Authorization": "Bearer queue-fixture"},
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "Der lokale Aufgabenbestand kann derzeit nicht verlässlich gelesen werden."}
    assert str(db_path) not in response.text


def test_authenticated_route_returns_exact_body_free_contract(tmp_path, monkeypatch):
    from gui import server

    db_path = tmp_path / "route.db"
    _queue_db(db_path)
    conn = sqlite3.connect(db_path)
    _insert(conn, "pending")
    _insert(conn, "in_progress")
    conn.commit()
    conn.close()
    monkeypatch.setattr(server, "BACH_DB", db_path)
    monkeypatch.setattr(server, "validate_token", lambda token: {"id": 7} if token == "queue-fixture" else None)
    monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "isolated"})

    client = TestClient(server.app)
    response = client.get("/api/system/worker-queue", headers={"Authorization": "Bearer queue-fixture"})
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {
        "schema", "observed_at", "open_total", "selector_candidates",
        "selector_pending", "selector_in_progress", "ticket_lease_markers", "review_entries",
    }
    assert payload["open_total"] == 2
    assert payload["selector_candidates"] == 2
    assert payload["selector_pending"] == 1
    assert payload["selector_in_progress"] == 1
    assert not ({"id", "title", "description", "source", "tasks"} & set(payload))
