"""First-install agent targets are available to read-only GUI routes."""

import asyncio

import pytest

from core.app import App
from core.db import Database
from gui.api import core_system_agents, task_assignment, unified_api
from hub import bach_paths


def test_fresh_app_bootstrap_exposes_blueprints_to_read_only_route(tmp_path, monkeypatch):
    db_path = tmp_path / "fresh-bach.db"
    monkeypatch.setattr(bach_paths, "BACH_DB", db_path)
    monkeypatch.setattr(unified_api, "BACH_DB", db_path)
    assert not db_path.exists()

    app = App(unified_api._SYSTEM_ROOT)
    app.db  # complete the real App.db first-install path

    monkeypatch.setattr(core_system_agents, "_snapshot", lambda: {
        "configuration_version": "a" * 64, "agents": []
    })
    monkeypatch.setattr(task_assignment, "dynamic_worker_snapshot", lambda core: {
        "configuration_version": core["configuration_version"], "agents": []
    })
    result = asyncio.run(task_assignment.task_assignees())
    assert result["schema"] == "bach.task-assignees.v1"
    assert any(item["type"] == "blueprint" for item in result["targets"])
    assert db_path.exists()


def test_baselined_first_start_seed_failure_recovers_on_next_app_start(tmp_path, monkeypatch):
    system_root = tmp_path / "synthetic-system"
    schema_dir = system_root / "data" / "schema"
    migrations_dir = schema_dir / "migrations"
    migrations_dir.mkdir(parents=True)
    (schema_dir / "schema.sql").write_text(
        "CREATE TABLE marker (id INTEGER PRIMARY KEY);\n", encoding="utf-8"
    )
    migration_source = (
        unified_api._SYSTEM_ROOT / "data" / "schema" / "migrations"
        / "056_agent_blueprint_first_install.py"
    )
    (migrations_dir / migration_source.name).write_text(
        migration_source.read_text(encoding="utf-8"), encoding="utf-8"
    )

    db_path = tmp_path / "failed-first-start.db"
    monkeypatch.setattr(bach_paths, "BACH_DB", db_path)
    monkeypatch.setattr(unified_api, "BACH_DB", db_path)
    from hub._services import blueprint_service

    seed = blueprint_service.seed_default_blueprints

    def fail_seed(conn):
        raise RuntimeError("synthetic seed failure")

    monkeypatch.setattr(blueprint_service, "seed_default_blueprints", fail_seed)
    with pytest.raises(RuntimeError, match="synthetic seed failure"):
        App(system_root).db

    # The first launch baseline-booked migration 056 before the seed failed.
    db = Database(db_path, schema_dir)
    assert db.execute_scalar(
        "SELECT COUNT(*) FROM _migrations WHERE filename = ?",
        (migration_source.name,),
    ) == 1
    assert not db.table_exists("agent_blueprints")

    monkeypatch.setattr(blueprint_service, "seed_default_blueprints", seed)
    repaired = App(system_root).db
    assert repaired.table_exists("agent_blueprints")
    result = asyncio.run(unified_api.list_agent_blueprints())
    assert any(item["name"] == "buddha" for item in result["templates"])


def test_upgrade_migration_preserves_existing_user_blueprints(tmp_path):
    system_root = unified_api._SYSTEM_ROOT
    migration_source = (
        system_root / "data" / "schema" / "migrations"
        / "056_agent_blueprint_first_install.py"
    )
    schema_dir = tmp_path / "schema"
    migrations_dir = schema_dir / "migrations"
    migrations_dir.mkdir(parents=True)
    (schema_dir / "schema.sql").write_text(
        "CREATE TABLE marker (id INTEGER PRIMARY KEY);\n", encoding="utf-8"
    )
    (migrations_dir / migration_source.name).write_text(
        migration_source.read_text(encoding="utf-8"), encoding="utf-8"
    )

    db = Database(tmp_path / "legacy.db", schema_dir)
    db.init_schema()
    with db.connect() as conn:
        conn.execute("""
            CREATE TABLE agent_blueprints (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, title TEXT,
                persona_role TEXT, skills_json TEXT, contractus_json TEXT,
                governance_json TEXT, is_template INTEGER, is_materialized INTEGER,
                animus_type TEXT, modus TEXT
            )
        """)
        conn.execute(
            "INSERT INTO agent_blueprints VALUES "
            "(41, 'my_blueprint', 'Mein Entwurf', 'Nutzer', '[]', '{}', '{}', "
            "0, 0, 'cli', 'casualis')"
        )

    applied, error = db.run_migrations()
    assert error is None
    assert applied == [migration_source.name]
    assert db.execute_one(
        "SELECT id, name, title FROM agent_blueprints WHERE id = 41"
    ) == {"id": 41, "name": "my_blueprint", "title": "Mein Entwurf"}
    assert db.execute_scalar(
        "SELECT COUNT(*) FROM agent_blueprints WHERE name = 'buddha'"
    ) == 0
    assert db.table_exists("agent_blueprint_revisions")
