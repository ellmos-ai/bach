"""Synthetic module-role draft provenance stays separate from blueprint lineage."""
import json
import sqlite3

import pytest

from hub._services import blueprint_revisions, blueprint_service
from hub._services import ocean_stack_bridge


@pytest.fixture
def db(tmp_path):
    conn = sqlite3.connect(tmp_path / "blueprints.db")
    conn.row_factory = sqlite3.Row
    blueprint_service.ensure_blueprint_schema(conn)
    yield conn
    conn.close()


def catalog(items):
    return {"templates": items}


def module_template(module="synthetic-module", role="reviewer"):
    return {"source": "module_manifest_role", "module_id": module, "role_id": role}


def origin(module="synthetic-module", role="reviewer"):
    return {"schema": "bach.module-role-origin.v1", "source": "module_manifest_role",
            "module_id": module, "role_id": role, "source_revision": None}


def payload(**changes):
    return {"name": "synthetic-role-draft", "title": "Synthetic Reviewer", "kind": "role",
            "persona_role": "task_worker", "persona_prompt": "Edited synthetic role prompt.",
            "is_template": 0, "expected_version": 0, **changes}


def test_current_unique_public_module_role_saves_owned_draft_and_revision(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template()]))
    saved = blueprint_service.save_blueprint(db, payload(module_role_origin=origin()))
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert saved["status"] == "saved" and row["is_template"] == 0
    assert json.loads(row["module_role_origin_json"]) == origin()
    assert json.loads(row["derived_from_json"]) is None
    snapshot = blueprint_revisions.revision(db, saved["id"], 1)["snapshot"]
    assert json.loads(snapshot["module_role_origin_json"]) == origin()


def test_only_persisted_module_role_origin_allows_long_persona_prompt_on_create_edit_and_restore(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template()]))
    long_prompt = "ä" * 65536
    with pytest.raises(ValueError, match="Blueprint enthält ungültigen Text"):
        blueprint_service.save_blueprint(db, payload(persona_prompt="x" * 20001))
    assert db.execute("SELECT COUNT(*) FROM agent_blueprints").fetchone()[0] == 0

    saved = blueprint_service.save_blueprint(db, payload(
        persona_prompt=long_prompt, module_role_origin=origin()))
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert row["persona_prompt"] == long_prompt
    assert json.loads(row["module_role_origin_json"]) == origin()

    with pytest.raises(ValueError, match="Blueprint enthält ungültigen Text"):
        blueprint_service.save_blueprint(db, payload(
            persona_prompt="x" * 65537, expected_version=1))
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert row["version"] == 1 and row["persona_prompt"] == long_prompt

    edited_prompt = "ö" * 65536
    edited = blueprint_service.save_blueprint(db, payload(
        persona_prompt=edited_prompt, expected_version=1))
    assert edited["version"] == 2
    assert blueprint_revisions.read_blueprint(db, saved["id"])["persona_prompt"] == edited_prompt

    restored = blueprint_revisions.restore_revision(db, saved["id"], 1, expected_version=2)
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert restored["version"] == 3 and row["persona_prompt"] == long_prompt
    assert json.loads(row["module_role_origin_json"]) == origin()


def test_module_role_origin_does_not_raise_limits_for_other_text_fields_or_ordinary_blueprints(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template()]))
    with pytest.raises(ValueError, match="Blueprint enthält ungültigen Text"):
        blueprint_service.save_blueprint(db, payload(description="d" * 20001,
            module_role_origin=origin()))
    assert db.execute("SELECT COUNT(*) FROM agent_blueprints").fetchone()[0] == 0

    saved = blueprint_service.save_blueprint(db, payload(kind="agent"))
    with pytest.raises(ValueError, match="Blueprint enthält ungültigen Text"):
        blueprint_service.save_blueprint(db, payload(
            kind="agent", persona_prompt="x" * 20001, expected_version=1))
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert row["version"] == 1 and row["persona_prompt"] == payload()["persona_prompt"]


def test_normal_later_edit_preserves_module_origin_without_reselection(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template()]))
    saved = blueprint_service.save_blueprint(db, payload(module_role_origin=origin()))
    changed = blueprint_service.save_blueprint(db, payload(
        title="Edited title", persona_prompt="Further edited prompt.", expected_version=1))
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert changed["version"] == 2
    assert json.loads(row["module_role_origin_json"]) == origin()
    assert json.loads(row["derived_from_json"]) is None


def test_existing_draft_cannot_be_retagged_with_another_current_module_role(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template(), module_template("other-module", "writer")]))
    saved = blueprint_service.save_blueprint(db, payload(module_role_origin=origin()))
    with pytest.raises(ValueError, match="module_role_origin_create_only"):
        blueprint_service.save_blueprint(db, payload(expected_version=1,
            module_role_origin=origin("other-module", "writer")))
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert row["version"] == 1
    assert json.loads(row["module_role_origin_json"]) == origin()


def test_restore_preserves_historical_origin_after_catalog_entry_disappears(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template()]))
    saved = blueprint_service.save_blueprint(db, payload(module_role_origin=origin()))
    blueprint_service.save_blueprint(db, payload(expected_version=1,
        title="Edited title", persona_prompt="Further edited prompt."))
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates", lambda: {"templates":[]})
    restored = blueprint_revisions.restore_revision(db, saved["id"], 1, expected_version=2)
    row = blueprint_revisions.read_blueprint(db, saved["id"])
    assert restored["version"] == 3 and row["title"] == "Synthetic Reviewer"
    assert json.loads(row["module_role_origin_json"]) == origin()


@pytest.mark.parametrize("items", [[], [module_template(), module_template()]])
def test_missing_or_ambiguous_role_is_rejected_without_draft(db, monkeypatch, items):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog(items))
    with pytest.raises(ValueError, match="module_role_origin_not_unique_or_current"):
        blueprint_service.save_blueprint(db, payload(module_role_origin=origin()))
    assert db.execute("SELECT COUNT(*) FROM agent_blueprints").fetchone()[0] == 0


def test_revisionless_pin_is_required_and_no_fake_revision_is_accepted(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template()]))
    invalid = origin()
    invalid["source_revision"] = "deadbeef"
    with pytest.raises(ValueError, match="module_role_origin_invalid"):
        blueprint_service.save_blueprint(db, payload(module_role_origin=invalid))
    assert db.execute("SELECT COUNT(*) FROM agent_blueprints").fetchone()[0] == 0


def _clone(db, source_id, name="synthetic-role-copy"):
    from hub._services.governance_binding import blueprint_sha256
    source = blueprint_revisions.read_blueprint(db, source_id)
    return blueprint_revisions.clone_blueprint(
        db, source_id, name=name, expected_version=source["version"],
        source_sha256=blueprint_sha256(source))


def test_clone_of_long_module_role_draft_keeps_origin_without_catalog_lookup(db, monkeypatch):
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        lambda: catalog([module_template()]))
    long_prompt = "ä" * 65536
    saved = blueprint_service.save_blueprint(db, payload(
        persona_prompt=long_prompt, module_role_origin=origin()))

    def catalog_must_not_be_read():
        raise AssertionError("clone must not resolve the catalog again")
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates",
                        catalog_must_not_be_read)
    copied = _clone(db, saved["id"])
    row = blueprint_revisions.read_blueprint(db, copied["id"])
    assert copied["id"] != saved["id"] and row["persona_prompt"] == long_prompt
    assert copied["module_role_origin"] == origin()
    assert json.loads(row["module_role_origin_json"]) == origin()
    assert json.loads(row["derived_from_json"])["blueprint_id"] == saved["id"]

    # The copy is an owned draft: it stays editable at the long limit.
    edited = blueprint_service.save_blueprint(db, payload(
        name="synthetic-role-copy", persona_prompt="ö" * 65536, expected_version=1))
    assert edited["version"] == 2


def test_clone_of_plain_role_gets_no_origin_and_keeps_the_short_limit(db):
    saved = blueprint_service.save_blueprint(db, payload())
    copied = _clone(db, saved["id"])
    row = blueprint_revisions.read_blueprint(db, copied["id"])
    assert json.loads(row["module_role_origin_json"]) is None
    with pytest.raises(ValueError, match="Blueprint enthält ungültigen Text"):
        blueprint_service.save_blueprint(db, payload(
            name="synthetic-role-copy", persona_prompt="x" * 20001, expected_version=1))


def test_inherited_origin_cannot_be_supplied_through_the_payload(db):
    with pytest.raises(ValueError, match="Blueprint enthält ungültigen Text"):
        blueprint_service.save_blueprint(db, payload(
            persona_prompt="x" * 20001, _inherited_module_role_origin=origin()))
    assert db.execute("SELECT COUNT(*) FROM agent_blueprints").fetchone()[0] == 0
