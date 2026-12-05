# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Legacy pickup `offene_tasks` must skip ticket-master lease markers.

A ticket-master lease marker (`source = 'ticket:<ID>:ticket-master'`) is a
cross-host claim lock, not work. Once returned to `pending`/`open` it must not
reach `worker.py --category tickets|all`. Only the exact marker form is
excluded (same as `TaskLeaseClient.task_candidates`, #817); other
`ticket:<ID>:<producer>` sources stay work (T-20261129-247807941, F3).
"""

import sqlite3

import pytest

from hub._services.chat.task_runner import offene_tasks

MARKER = "ticket:T-20261129-000000001:ticket-master"


def _make_db(path, *, with_source=True):
    source_col = ", source TEXT" if with_source else ""
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE tasks ("
            "id INTEGER PRIMARY KEY, "
            "title TEXT NOT NULL, "
            "description TEXT, "
            "status TEXT DEFAULT 'pending', "
            "priority TEXT DEFAULT 'P2', "
            "project TEXT DEFAULT 'bach', "
            "category TEXT DEFAULT 'tickets', "
            "depends_on TEXT"
            f"{source_col})"
        )
        # offene_tasks reads each task's worker policy; an empty store yields
        # the system defaults (a missing store would skip every task).
        conn.execute("CREATE TABLE system_config (key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()


@pytest.mark.parametrize("project", ["tickets", "all"])
def test_offene_tasks_skips_exact_ticket_master_marker(tmp_path, project):
    db_path = tmp_path / "markers.db"
    _make_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO tasks (id, title, description, status, source) VALUES (?, ?, ?, ?, ?)",
            [
                (1, "Lease marker pending", "d1", "pending", MARKER),
                (2, "Ticket work by codex", "d2", "pending",
                 "ticket:T-20261129-000000002:codex"),
                (3, "Task without source", "d3", "pending", None),
                (4, "Lease marker open", "d4", "open",
                 "ticket:T-20261129-000000004:ticket-master"),
                (5, "Near-miss producer suffix", "d5", "pending",
                 "ticket:T-20261129-000000005:ticket-master-shadow"),
            ],
        )
        conn.commit()

    ids = [t["id"] for t in offene_tasks(str(db_path), project)]
    assert ids == [2, 3, 5], (project, ids)


@pytest.mark.parametrize("project", ["tickets", "all"])
def test_offene_tasks_without_source_column_is_unchanged(tmp_path, project):
    db_path = tmp_path / "legacy.db"
    _make_db(db_path, with_source=False)
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO tasks (id, title, description, status) VALUES (?, ?, ?, ?)",
            [(1, "Legacy a", "d1", "pending"), (2, "Legacy b", "d2", "open")],
        )
        conn.commit()

    ids = [t["id"] for t in offene_tasks(str(db_path), project)]
    assert ids == [1, 2], (project, ids)
