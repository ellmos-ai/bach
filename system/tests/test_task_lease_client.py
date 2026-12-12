# SPDX-License-Identifier: MIT
"""Tests für TaskLeaseClient (BACH #1722, T793 LEASE 3/4)."""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from hub._services.task_lease import ensure_task_lease_schema, LeaseConfig
from hub._services.task_lease_client import (
    TaskLeaseClient,
    LeaseAck,
    LeaseHolderView,
    LeaseReleaseAck,
    LeaseDeniedError,
    LeaseStaleFenceError,
    LeaseExpiredError,
    LeaseOfflineDeadlineExceeded,
)


def _init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            priority TEXT NOT NULL DEFAULT 'M',
            category TEXT,
            assigned_to TEXT,
            created_by TEXT,
            depends_on TEXT,
            estimated_minutes INTEGER,
            actual_minutes INTEGER,
            started_at TEXT,
            completed_at TEXT,
            updated_at TEXT,
            due_date TEXT,
            source TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE task_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            field_changed TEXT,
            old_value TEXT,
            new_value TEXT,
            changed_by TEXT,
            changed_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS system_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )"""
    )
    ensure_task_lease_schema(conn)


@pytest.fixture
def mem_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _init_db(conn)
    yield conn
    conn.close()


def _insert_task(conn: sqlite3.Connection, title: str = "T1", status: str = "open") -> int:
    cur = conn.execute("INSERT INTO tasks (title, status) VALUES (?, ?)", (title, status))
    conn.commit()
    return cur.lastrowid


def test_client_acquire_and_read(mem_db):
    tid = _insert_task(mem_db)
    client = TaskLeaseClient(conn=mem_db)

    ack = client.acquire(
        tid,
        worker_id="gemini@ASUS-GEI",
        host="ASUS-GEI",
        ttl_profile="M",
        intent="Client-Test",
    )

    assert isinstance(ack, LeaseAck)
    assert ack.task_id == tid
    assert ack.worker_id == "gemini@ASUS-GEI"
    assert ack.host == "ASUS-GEI"
    assert ack.fence == 1
    assert ack.ttl_profile == "M"
    assert ack.is_locally_valid
    ack.assert_locally_valid()

    # Read ohne lease_id
    view = client.read(tid)
    assert isinstance(view, LeaseHolderView)
    assert view.leased is True
    assert view.fence == 1
    assert view.holder["worker_id"] == "gemini@ASUS-GEI"
    assert view.own is False

    # Read mit passender lease_id
    own_view = client.read(tid, lease_id=ack.lease_id)
    assert own_view.own is True


def test_client_conflict_denied(mem_db):
    tid = _insert_task(mem_db)
    client = TaskLeaseClient(conn=mem_db)

    ack = client.acquire(tid, worker_id="gemini@ASUS-GEI", host="ASUS-GEI")
    assert ack.fence == 1

    # Zweiter Worker -> LeaseDeniedError (held)
    with pytest.raises(LeaseDeniedError) as exc_info:
        client.acquire(tid, worker_id="codex@WORKSTATION-LG", host="WORKSTATION-LG")
    assert exc_info.value.reason == "held"


def test_client_renew_success(mem_db):
    tid = _insert_task(mem_db)
    client = TaskLeaseClient(conn=mem_db)

    ack = client.acquire(tid, worker_id="gemini@ASUS-GEI", host="ASUS-GEI")
    renewed = client.renew(tid, lease_id=ack.lease_id, fence=ack.fence)

    assert renewed.fence == ack.fence
    assert renewed.lease_id == ack.lease_id


def test_client_release_success(mem_db):
    tid = _insert_task(mem_db)
    client = TaskLeaseClient(conn=mem_db)

    ack = client.acquire(tid, worker_id="gemini@ASUS-GEI", host="ASUS-GEI")
    rel = client.release(tid, lease_id=ack.lease_id, fence=ack.fence, outcome="done", note="erledigt")

    assert isinstance(rel, LeaseReleaseAck)
    assert rel.released is True
    assert rel.status == "done"
    assert rel.fence == 1

    # Task ist nun fertig
    view = client.read(tid)
    assert view.status == "done"
    assert view.leased is False


def test_client_stale_fence_fails(mem_db):
    tid = _insert_task(mem_db)
    client = TaskLeaseClient(conn=mem_db)

    ack = client.acquire(tid, worker_id="gemini@ASUS-GEI", host="ASUS-GEI")

    with pytest.raises(LeaseStaleFenceError):
        client.release(tid, lease_id=ack.lease_id, fence=ack.fence + 99, outcome="done")


def test_client_expired_fails(mem_db):
    tid = _insert_task(mem_db)
    client = TaskLeaseClient(conn=mem_db)

    # Acquire zu t0
    t0 = datetime(2026, 10, 5, 10, 0, 0, tzinfo=timezone.utc)
    ack = client.acquire(tid, worker_id="gemini@ASUS-GEI", host="ASUS-GEI", now=t0)

    # Release zu t0 + 2h (nach M-TTL von 30m)
    t_late = t0 + timedelta(hours=2)
    with pytest.raises(LeaseExpiredError):
        client.release(tid, lease_id=ack.lease_id, fence=ack.fence, outcome="done", now=t_late)


def test_client_local_deadline_guard():
    # Ablauf liegt 120 Sekunden nach server_now. Mit 60s Sicherheitsmarge ist
    # local_deadline 60 Sekunden nach local_receive_time.
    t_recv = datetime(2026, 10, 5, 12, 0, 0, tzinfo=timezone.utc)
    ack = LeaseAck(
        task_id=1,
        lease_id="00000000-0000-4000-8000-000000000001",
        fence=1,
        worker_id="gemini@ASUS-GEI",
        host="ASUS-GEI",
        issued_at="2026-10-05T12:00:00.000000Z",
        expires_at="2026-10-05T12:02:00.000000Z",
        ttl_profile="S",
        server_now="2026-10-05T12:00:00.000000Z",
        local_receive_time=t_recv,
    )
    assert ack.local_deadline == t_recv + timedelta(seconds=60)


def test_remote_422_self_check_and_validation_raise_symmetric_errors(monkeypatch):
    from hub._services.task_lease_client import (
        LeaseRequestRejectedError,
        LeaseSelfCheckRequiredError,
        TaskLeaseClient,
    )

    client = TaskLeaseClient(lead_url="http://127.0.0.1:8000", device_token="t")
    monkeypatch.setattr(
        client,
        "_http_request",
        lambda method, path, payload=None, headers=None: (
            422,
            {"detail": {"code": "self_check_required", "message": "Vollständiger Selbstcheck erforderlich"}},
        ),
    )
    with pytest.raises(LeaseSelfCheckRequiredError):
        client._call("release", 7, {"outcome": "done"})

    monkeypatch.setattr(
        client,
        "_http_request",
        lambda method, path, payload=None, headers=None: (
            422,
            {"detail": "Ungültige Eingabe"},
        ),
    )
    with pytest.raises(LeaseRequestRejectedError):
        client._call("update", 7, {"changes": {"tags": "bad"}})


@pytest.mark.parametrize(
    "schema",
    [
        "bach.worker-result-review-intent.v1",
        "bach.worker-result-review-intent.external-attested.v1",
        "bach.worker-result-review-intent.submission-bound.v1",
        "bach.worker-result-review-intent.hash-bound.v1",
    ],
)
def test_review_candidates_accepts_all_canonical_review_intent_schemas(
    mem_db, monkeypatch, schema
):
    from hub._services import worker_result_review
    from hub._services.task_lease import task_content_version
    from hub._services.task_lease_client import TaskLeaseClient

    tid = _insert_task(mem_db, title="Review-Kandidat", status="pending")
    row = dict(mem_db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())
    version = task_content_version(row)
    intent = {
        "schema": schema,
        "review_task_id": tid,
        "task_version": version,
        "status": "pending",
    }
    monkeypatch.setattr(
        worker_result_review,
        "list_review_candidates",
        lambda conn, limit=100, offset=0: [{**row, "task_version": version, "review_intent": intent}],
    )
    client = TaskLeaseClient(conn=mem_db)
    page = client._review_candidates(limit=10, offset=0)
    assert [item["id"] for item in page["tasks"]] == [tid]
    assert page["tasks"][0]["review_intent"]["schema"] == schema


@pytest.mark.parametrize(
    "bad_intent",
    [
        {"schema": "bach.worker-result-review-intent.unknown.v99"},
        {"status": "done"},
        {"review_task_id": 999999},
        {"task_version": "0" * 64},
    ],
)
def test_review_candidates_rejects_unknown_schema_or_mismatched_intent(
    mem_db, monkeypatch, bad_intent
):
    from hub._services import worker_result_review
    from hub._services.task_lease import task_content_version
    from hub._services.task_lease_client import TaskLeaseClient

    tid = _insert_task(mem_db, title="Ungueltiger Review-Kandidat", status="pending")
    row = dict(mem_db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())
    version = task_content_version(row)
    intent = {
        "schema": "bach.worker-result-review-intent.submission-bound.v1",
        "review_task_id": tid,
        "task_version": version,
        "status": "pending",
        **bad_intent,
    }
    monkeypatch.setattr(
        worker_result_review,
        "list_review_candidates",
        lambda conn, limit=100, offset=0: [{**row, "task_version": version, "review_intent": intent}],
    )
    client = TaskLeaseClient(conn=mem_db)
    page = client._review_candidates(limit=10, offset=0)
    assert page["tasks"] == []


def test_record_result_review_logs_failed_reconcile(mem_db, monkeypatch, caplog):
    import logging
    from types import SimpleNamespace

    from hub._services import worker_result_review

    class FakeConn:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    fake_conn = FakeConn()

    def fake_record_review(conn, binding):
        assert conn is fake_conn
        return {"availability": "recorded", "task_id": 4599}

    monkeypatch.setattr(worker_result_review, "record_review", fake_record_review)
    client = TaskLeaseClient(conn=mem_db)
    monkeypatch.setattr(client, "_get_local_connection", lambda: fake_conn)
    client._conn = None

    def boom(task_id):
        raise RuntimeError("reconcile boom")

    monkeypatch.setattr(client, "_reconcile_task_completion", boom)
    binding = SimpleNamespace(_client=client, task_id=4599)

    with caplog.at_level(logging.WARNING, logger="hub._services.task_lease_client"):
        evidence = client._record_result_review(binding)

    assert evidence == {"availability": "recorded", "task_id": 4599}
    assert fake_conn.closed
    assert any(
        "4599" in rec.getMessage() and "Reconcile" in rec.getMessage()
        for rec in caplog.records
    )


def test_record_result_review_reconciles_recorded_task(mem_db, monkeypatch):
    from types import SimpleNamespace

    from hub._services import worker_result_review

    class FakeConn:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    fake_conn = FakeConn()
    calls = []

    def fake_record_review(conn, binding):
        return {"availability": "recorded", "task_id": 4599}

    monkeypatch.setattr(worker_result_review, "record_review", fake_record_review)
    client = TaskLeaseClient(conn=mem_db)
    monkeypatch.setattr(client, "_get_local_connection", lambda: fake_conn)
    client._conn = None
    monkeypatch.setattr(
        client, "_reconcile_task_completion", lambda task_id: calls.append(task_id)
    )
    binding = SimpleNamespace(_client=client, task_id=4599)

    evidence = client._record_result_review(binding)

    assert evidence == {"availability": "recorded", "task_id": 4599}
    assert calls == [4599]
    assert fake_conn.closed
