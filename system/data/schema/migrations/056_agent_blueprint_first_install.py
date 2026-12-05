# SPDX-License-Identifier: MIT
"""Provision agent-blueprint schema when an existing installation missed it."""

from __future__ import annotations

import sqlite3

from hub._services.blueprint_service import (
    ensure_blueprint_schema,
    seed_default_blueprints,
)


def run_migration(conn: sqlite3.Connection | None = None) -> None:
    owns_connection = conn is None
    if owns_connection:
        from hub.bach_paths import BACH_DB

        conn = sqlite3.connect(str(BACH_DB))

    try:
        existing = conn.execute(
            "SELECT type FROM sqlite_master WHERE name = 'agent_blueprints'"
        ).fetchone()
        if existing is not None and existing[0] != "table":
            raise RuntimeError("agent_blueprints has an unknown legacy layout")
        if existing is None:
            # There are no user-owned blueprint rows to preserve. Seed the
            # supported targets so task-assignee reads work after recovery.
            seed_default_blueprints(conn)
        else:
            # Keep rows on an existing installation untouched. This helper is
            # additive and only repairs the schema/indexes required by readers.
            ensure_blueprint_schema(conn)
            has_rows = conn.execute(
                "SELECT 1 FROM agent_blueprints LIMIT 1"
            ).fetchone()
            if has_rows is None:
                # This also handles upgrades where historical migration 052
                # created the empty table before this repair ran.
                seed_default_blueprints(conn)
        if owns_connection:
            conn.commit()
    finally:
        if owns_connection:
            conn.close()
