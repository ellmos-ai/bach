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
    with pytest.raises(sqlite3.DatabaseError):  # the kept rows stay immutable
        conn.execute(f"UPDATE {LEGACY_TABLE} SET blueprint_name='x'")
    assert conn.execute("SELECT COUNT(*) FROM agent_blueprint_revisions WHERE blueprint_id=?",
                        (bp["id"],)).fetchone()[0] == 1
    with pytest.raises(sqlite3.DatabaseError):  # the new table got its own triggers
        conn.execute("DELETE FROM agent_blueprint_revisions")
    service.ensure_blueprint_schema(conn)  # idempotent on the current layout
    conn.close()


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
    assert conn.execute(f"SELECT COUNT(*) FROM {LEGACY_TABLE}").fetchone()[0] == 1
    conn.close()
