"""An installation that once ran an earlier revisions layout (definition_* columns) must still save blueprints."""
import sqlite3

import pytest
from hub._services import blueprint_service as service
from hub._services.blueprint_revisions import LEGACY_TABLE

LEGACY = """
CREATE TABLE agent_blueprint_revisions (
    blueprint_id INTEGER NOT NULL, blueprint_name TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version > 0),
    definition_sha256 TEXT NOT NULL CHECK(length(definition_sha256) = 64),
    definition_json TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (blueprint_id, version));
CREATE TRIGGER agent_blueprint_revisions_immutable_update BEFORE UPDATE ON agent_blueprint_revisions
    BEGIN SELECT RAISE(ABORT, 'blueprint revisions are immutable'); END;
CREATE TRIGGER blueprint_revisions_no_replace BEFORE INSERT ON agent_blueprint_revisions
    WHEN EXISTS (SELECT 1 FROM agent_blueprint_revisions WHERE blueprint_id=NEW.blueprint_id AND version=NEW.version)
    BEGIN SELECT RAISE(ABORT, 'blueprint_revision_immutable'); END;
CREATE TRIGGER blueprint_revisions_no_update BEFORE UPDATE ON agent_blueprint_revisions
    BEGIN SELECT RAISE(ABORT, 'blueprint_revision_immutable'); END;
CREATE TRIGGER blueprint_revisions_no_delete BEFORE DELETE ON agent_blueprint_revisions
    BEGIN SELECT RAISE(ABORT, 'blueprint_revision_immutable'); END;
INSERT INTO agent_blueprint_revisions VALUES (7, 'old', 1, '%s', '{}', '2026-10-18T00:00:00Z');
""" % ("a" * 64)


def test_legacy_layout_is_kept_aside_and_save_works(tmp_path):
    conn = sqlite3.connect(tmp_path / "bach.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(LEGACY)

    bp = service.save_blueprint(conn, {"name": "after-legacy", "title": "Nach Altlayout",
                                       "persona_prompt": "Prüfe den synthetischen Auftrag."})

    assert [tuple(r) for r in conn.execute(f"SELECT blueprint_id, blueprint_name FROM {LEGACY_TABLE}")] == [(7, "old")]
    with pytest.raises(sqlite3.DatabaseError):  # the kept rows stay immutable against updates, deletes and replace
        conn.execute(f"UPDATE {LEGACY_TABLE} SET blueprint_name='x'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"DELETE FROM {LEGACY_TABLE}")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(
            f"INSERT OR REPLACE INTO {LEGACY_TABLE} VALUES (7, 'replaced', 1, ?, '{{}}', '2026-12-06T00:00:00Z')",
            ("b" * 64,),
        )
    assert [tuple(r) for r in conn.execute(f"SELECT blueprint_id, blueprint_name FROM {LEGACY_TABLE}")] == [(7, "old")]
    assert conn.execute("SELECT COUNT(*) FROM agent_blueprint_revisions WHERE blueprint_id=?",
                        (bp["id"],)).fetchone()[0] == 1
    with pytest.raises(sqlite3.DatabaseError):  # the new table got its own triggers
        conn.execute("DELETE FROM agent_blueprint_revisions")
    service.ensure_blueprint_schema(conn)  # idempotent on the current layout
    conn.close()


def test_legacy_table_without_custom_triggers_and_pre_renamed_archive_both_get_update_delete_guards(tmp_path):
    from hub._services import blueprint_revisions as revisions

    # Legacy table guarded only by the three blueprint_revisions_no_* triggers (which rename drops/reclaims).
    conn = sqlite3.connect(tmp_path / "bach_no_custom.db")
    conn.row_factory = sqlite3.Row
    legacy_only_shared_triggers = LEGACY.replace(
        "CREATE TRIGGER agent_blueprint_revisions_immutable_update BEFORE UPDATE ON agent_blueprint_revisions\n"
        "    BEGIN SELECT RAISE(ABORT, 'blueprint revisions are immutable'); END;\n",
        "",
    )
    conn.executescript(legacy_only_shared_triggers)

    service.save_blueprint(conn, {"name": "after-legacy-shared", "title": "Nach Altlayout",
                                  "persona_prompt": "Prüfe den synthetischen Auftrag."})

    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"UPDATE {LEGACY_TABLE} SET blueprint_name='x'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"DELETE FROM {LEGACY_TABLE}")
    assert [tuple(r) for r in conn.execute(f"SELECT blueprint_id, blueprint_name FROM {LEGACY_TABLE}")] == [(7, "old")]
    conn.close()

    # Archive already renamed by an earlier migration run without delete/update guards on LEGACY_TABLE.
    upgraded = sqlite3.connect(tmp_path / "bach_already_renamed.db")
    upgraded.executescript(legacy_only_shared_triggers)
    revisions._move_legacy_layout(upgraded)
    upgraded.execute("""CREATE TABLE agent_blueprint_revisions (
        blueprint_id INTEGER NOT NULL, version INTEGER NOT NULL,
        snapshot_json TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL,
        recorded_at TEXT NOT NULL, restored_from_version INTEGER,
        PRIMARY KEY (blueprint_id, version))""")
    upgraded.commit()

    revisions.ensure_revision_schema(upgraded)
    with pytest.raises(sqlite3.DatabaseError):
        upgraded.execute(f"UPDATE {LEGACY_TABLE} SET blueprint_name='x'")
    with pytest.raises(sqlite3.DatabaseError):
        upgraded.execute(f"DELETE FROM {LEGACY_TABLE}")
    with pytest.raises(sqlite3.DatabaseError):
        upgraded.execute(
            f"INSERT OR REPLACE INTO {LEGACY_TABLE} VALUES (7, 'replaced', 1, ?, '{{}}', '2026-12-06T00:00:00Z')",
            ("b" * 64,),
        )
    upgraded.close()


def test_stop_between_the_two_steps_still_guards_the_new_table(tmp_path):
    """The trigger names are freed before the rename, so a stop in between cannot leave them on the kept table."""
    from hub._services import blueprint_revisions as revisions

    conn = sqlite3.connect(tmp_path / "bach.db")
    conn.executescript(LEGACY)

    class StopAfterFirstChange:
        def __init__(self, inner):
            self.inner = inner

        def execute(self, sql, *args):
            result = self.inner.execute(sql, *args)
            if sql.startswith(("ALTER TABLE", "DROP TRIGGER")):
                raise KeyboardInterrupt
            return result

    with pytest.raises(KeyboardInterrupt):
        revisions._move_legacy_layout(StopAfterFirstChange(conn))

    revisions.ensure_revision_schema(conn)

    owners = dict(conn.execute("SELECT name, tbl_name FROM sqlite_master WHERE type='trigger'"))
    for name in ("blueprint_revisions_no_replace", "blueprint_revisions_no_update", "blueprint_revisions_no_delete"):
        assert owners[name] == "agent_blueprint_revisions"
    for name in (
        "blueprint_revisions_legacy_no_replace",
        "blueprint_revisions_legacy_no_update",
        "blueprint_revisions_legacy_no_delete",
    ):
        assert owners[name] == LEGACY_TABLE
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"DELETE FROM {LEGACY_TABLE}")
    assert conn.execute(f"SELECT COUNT(*) FROM {LEGACY_TABLE}").fetchone()[0] == 1
    conn.close()


@pytest.mark.parametrize("outer_transaction", [False, True])
def test_ensure_revision_schema_rolls_back_atomically_on_failure(tmp_path, monkeypatch, outer_transaction):
    from hub._services import blueprint_revisions as revisions

    conn = sqlite3.connect(tmp_path / f"atomic_{outer_transaction}.db")
    conn.executescript(LEGACY)
    conn.execute("CREATE TABLE outer_note (body TEXT NOT NULL)")
    conn.commit()
    if outer_transaction:
        conn.execute("INSERT INTO outer_note VALUES ('keep-me')")
        assert conn.in_transaction is True
    else:
        assert conn.in_transaction is False

    def fail_during_guard(*_args, **_kwargs):
        raise RuntimeError("mid-migration-failure")

    monkeypatch.setattr(revisions, "_guard_table_mutations", fail_during_guard)
    with pytest.raises(RuntimeError, match="mid-migration-failure"):
        revisions.ensure_revision_schema(conn)

    # Neither the rename nor the trigger drops survived the rollback.
    assert conn.in_transaction is outer_transaction
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "agent_blueprint_revisions" in tables
    assert LEGACY_TABLE not in tables
    legacy_cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_blueprint_revisions)")}
    assert "definition_sha256" in legacy_cols and "snapshot_sha256" not in legacy_cols
    owners = dict(conn.execute("SELECT name, tbl_name FROM sqlite_master WHERE type='trigger'"))
    assert owners["blueprint_revisions_no_delete"] == "agent_blueprint_revisions"
    if outer_transaction:
        assert conn.execute("SELECT body FROM outer_note").fetchall() == [("keep-me",)]

    monkeypatch.undo()
    revisions.ensure_revision_schema(conn)
    assert conn.in_transaction is outer_transaction
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"DELETE FROM {LEGACY_TABLE}")
    conn.close()


@pytest.mark.parametrize("outer_transaction", [False, True])
def test_ensure_revision_schema_rolls_back_when_commit_or_release_fails(tmp_path, outer_transaction):
    from hub._services import blueprint_revisions as revisions

    conn = sqlite3.connect(tmp_path / f"commit_fail_{outer_transaction}.db")
    conn.executescript(LEGACY)
    conn.execute("CREATE TABLE outer_note (body TEXT NOT NULL)")
    conn.commit()
    if outer_transaction:
        conn.execute("INSERT INTO outer_note VALUES ('keep-me')")
        assert conn.in_transaction is True
    else:
        assert conn.in_transaction is False

    class FailFirstFinish:
        def __init__(self, inner):
            self.inner = inner
            self.failed_once = False

        @property
        def in_transaction(self):
            return self.inner.in_transaction

        def execute(self, sql, *args):
            upper = sql.strip().upper()
            if not self.failed_once and upper in ("COMMIT", "RELEASE SAVEPOINT ENSURE_BLUEPRINT_REVISION_SCHEMA"):
                self.failed_once = True
                raise sqlite3.OperationalError("simulated-commit-failure")
            return self.inner.execute(sql, *args)

    with pytest.raises(sqlite3.OperationalError, match="simulated-commit-failure"):
        revisions.ensure_revision_schema(FailFirstFinish(conn))

    assert conn.in_transaction is outer_transaction
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "agent_blueprint_revisions" in tables
    assert LEGACY_TABLE not in tables
    legacy_cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_blueprint_revisions)")}
    assert "definition_sha256" in legacy_cols and "snapshot_sha256" not in legacy_cols
    owners = dict(conn.execute("SELECT name, tbl_name FROM sqlite_master WHERE type='trigger'"))
    assert owners["blueprint_revisions_no_delete"] == "agent_blueprint_revisions"
    if outer_transaction:
        assert conn.execute("SELECT body FROM outer_note").fetchall() == [("keep-me",)]

    revisions.ensure_revision_schema(conn)
    assert conn.in_transaction is outer_transaction
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"DELETE FROM {LEGACY_TABLE}")
    conn.close()
