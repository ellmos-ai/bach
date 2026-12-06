# SPDX-License-Identifier: MIT
"""
Tests for Unified API Router (Tasks #1643 - #1648)
==================================================
Covers:
- Agent Studio: Blueprints, Materialization, Living & Running, Animus Matrix
- Capabilities Hub & Binding
- MarbleRun Chains, Execution, Agents-Map
- Governance: Locks, Decisions, Policies
- Deep Memory, KnowledgeDigest, Gardener Search, Compare-Race
- Domains & Software Discovery
- Artifacts: Listing, Safe Content View, Directory Traversal Protection
"""
import json
import sqlite3
from contextlib import closing
import pytest
from pathlib import Path
from fastapi.testclient import TestClient

from gui.server import app
from gui import device_auth
from gui.api import compare_race_adapter, unified_api
from hub._services.chat import slots_config
from hub._services import blueprint_service, skill_capabilities_service


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Exercise real authentication and schema reads against a private fixture DB.
    # GET routes must not create or seed production tables for these tests.
    db_path = tmp_path / "unified.db"
    token = "test-only-unified-api-token"

    def connection():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(device_auth, "GET_CONNECTION", connection)
    monkeypatch.setattr(unified_api, "BACH_DB", db_path)
    monkeypatch.setattr(unified_api, "_agent_studio_tables_ready", False)
    monkeypatch.setattr(unified_api, "_marblerun_tables_ready", False)
    slots_path = str(tmp_path / "slots.json")
    slots_config.initialize_slots_config(slots_path)
    monkeypatch.setattr(slots_config, "DEFAULT_SLOTS_FILE", slots_path)
    from hub._services import skill_source_service
    skill_root = tmp_path / "skills"
    user_skills = tmp_path / "local-skills"
    monkeypatch.setenv("BACH_USER_SKILLS_ROOT", str(user_skills))
    for skill_id in ("think", "decide"):
        skill_file = skill_root / skill_id / "SKILL.md"
        skill_file.parent.mkdir(parents=True)
        skill_file.write_text("# " + skill_id + "\nPrüfe den nächsten Schritt.\n", encoding="utf-8")
    monkeypatch.setattr(skill_source_service, "skill_roots", lambda: [user_skills, skill_root])
    from gui.api import core_system_agents
    monkeypatch.setattr(core_system_agents, "_snapshot", lambda: slots_config.core_system_agents_snapshot())
    for name in ("DOMAINS_ROOT", "TOOLS_ROOT", "MCP_ROOT", "CONTROL_ROOT",
                 "REPOS_ROOT", "SKILLS_ROOT"):
        monkeypatch.setattr(unified_api, name, None)
    monkeypatch.setenv("GARDENER_DATA", str(tmp_path / "gardener"))
    monkeypatch.setenv("USMC_DB_PATH", str(tmp_path / "usmc.db"))
    monkeypatch.setattr(compare_race_adapter, "_config_path", lambda: None)
    with closing(connection()) as conn:
        device_auth.init_devices_db(conn)
        conn.execute(
            "INSERT INTO devices (name, token_hash, status) VALUES (?, ?, 'active')",
            ("fixture", device_auth._hash_token(token)),
        )
        unified_api._ensure_agent_studio_tables(conn)
        unified_api._ensure_marblerun_tables(conn)
        conn.commit()
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def test_skill_editor_reads_current_source_and_saves_with_revision(client, monkeypatch):
    from hub._services import skill_source_service as source
    monkeypatch.setattr(source, "check_write_locks", lambda path: None)
    route = "/api/capabilities/skills/think/source"
    current = client.get(route)
    assert current.status_code == 200 and "Prüfe den nächsten Schritt." in current.json()["content"]
    payload = {"content": current.json()["content"] + "\nÄnderung prüfen.\n", "source_version": current.json()["source_version"]}
    saved = client.put(route, json=payload)
    assert saved.status_code == 200 and saved.json()["receipt"]["source_saved"] is True
    assert client.get(route).json()["content"] == payload["content"]
    assert client.put(route, json=payload).status_code == 409
    assert client.get("/api/capabilities/skills/absent/source").status_code == 404
    def blocked(path): raise PermissionError("Ungeprüft")
    monkeypatch.setattr(source, "check_write_locks", blocked)
    payload["source_version"] = saved.json()["source_version"]
    assert client.put(route, json=payload).status_code == 423
    unauthenticated = TestClient(app)
    assert unauthenticated.get(route).status_code in {401, 403}
    assert unauthenticated.put(route, json=payload).status_code in {401, 403}


def test_module_role_origin_is_catalog_validated_authenticated_and_preserved_after_catalog_removal(client, monkeypatch):
    from hub._services import ocean_stack_bridge

    origin = {"schema":"bach.module-role-origin.v1", "source":"module_manifest_role",
              "module_id":"synthetic-module", "role_id":"reviewer", "source_revision":None}
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates", lambda: {
        "templates":[{"source":"module_manifest_role", "module_id":"synthetic-module", "role_id":"reviewer"}]
    })
    saved = client.post("/api/agent-studio/blueprints", json={
        "name":"synthetic-role-origin", "title":"Synthetic reviewer", "kind":"role",
        "persona_role":"task_worker", "persona_prompt":"Edited synthetic prompt.",
        "expected_version":0, "is_template":0, "module_role_origin":origin,
    })
    assert saved.status_code == 200 and saved.json()["module_role_origin"] == origin

    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates", lambda: {
        "templates":[
            {"source":"module_manifest_role", "module_id":"synthetic-module", "role_id":"reviewer"},
            {"source":"module_manifest_role", "module_id":"other-module", "role_id":"writer"},
        ]
    })
    relabelled = client.post("/api/agent-studio/blueprints", json={
        "name":"synthetic-role-origin", "title":"Synthetic reviewer", "kind":"role",
        "persona_role":"task_worker", "persona_prompt":"Edited synthetic prompt.",
        "expected_version":1, "is_template":0,
        "module_role_origin":{**origin, "module_id":"other-module", "role_id":"writer"},
    })
    assert relabelled.status_code == 400

    # Ordinary editing does not resolve or overwrite origin, even after its source disappears.
    monkeypatch.setattr(ocean_stack_bridge, "discover_ocean_agent_library_templates", lambda: {"templates":[]})
    edited = client.post("/api/agent-studio/blueprints", json={
        "name":"synthetic-role-origin", "title":"Edited title", "kind":"role",
        "persona_role":"task_worker", "persona_prompt":"Further edited synthetic prompt.",
        "expected_version":1, "is_template":0,
    })
    assert edited.status_code == 200 and edited.json()["version"] == 2
    readback = client.get("/api/agent-studio/blueprints").json()["blueprints"]
    row = next(item for item in readback if item["name"] == "synthetic-role-origin")
    assert row["module_role_origin"] == origin
    assert row["derived_from"] is None

    unauthorized = TestClient(app)
    rejected = unauthorized.post("/api/agent-studio/blueprints", json={
        "name":"unauthorized-module-role", "title":"Synthetic", "kind":"role",
        "persona_role":"task_worker", "persona_prompt":"Synthetic prompt.",
        "expected_version":0, "module_role_origin":origin,
    })
    assert rejected.status_code in {401, 403}


def test_skill_library_and_reader_keep_locale_resolution_metadata(client, monkeypatch, tmp_path):
    from hub._services import skill_source_service as source
    root = tmp_path / "skills"
    for suffix, locale, text in (("de", "de", "Deutsche Quelle"), ("en", "en", "English source")):
        path = root / "guides" / ("locale-" + suffix) / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\nid: locale-skill\nname: Locale Skill\nlanguage: {locale}\nversion: 2.0\n---\n{text}\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(source, "skill_roots", lambda: [root])

    library = client.get("/api/capabilities/skills/library?locale=de-DE")
    assert library.status_code == 200
    item = next(row for row in library.json()["skills"] if row["id"] == "locale-skill")
    assert item["requested_locale"] == "de-de"
    assert item["resolved_locale"] == "de"
    assert item["fallback_used"] is True
    assert item["canonical_skill_id"] == "locale-skill"
    assert item["content_sha256"] == item["source_version"]

    current = client.get("/api/capabilities/skills/locale-skill/source?locale=en")
    assert current.status_code == 200
    assert current.json()["resolved_locale"] == "en"
    assert current.json()["content"].splitlines()[-1] == "English source"


def test_agent_studio_blueprints(client):
    # 1. List blueprints (should contain seeded templates)
    resp = client.get("/api/agent-studio/blueprints")
    assert resp.status_code == 200
    data = resp.json()
    assert "templates" in data
    assert "blueprints" in data
    assert data["total_templates"] >= 4
    template_names = [t["name"] for t in data["templates"]]
    assert "buddha" in template_names
    assert "wartungsagent" in template_names
    assert "claude_avatar" in template_names

    # 2. Create custom blueprint
    new_bp = {
        "name": "test_researcher",
        "title": "Test Researcher Agent",
        "description": "Custom agent for tests",
        "persona_role": "Lead Researcher",
        "persona_prompt": "Research carefully",
        "skills": ["think", "decide"],
        "animus_type": "api",
        "contractus": {"max_turns": 20},
        "modus": "casualis"
    }
    create_resp = client.post("/api/agent-studio/blueprints", json=new_bp)
    assert create_resp.status_code == 200
    assert create_resp.json()["success"] is True

    # 3. Read back
    resp2 = client.get("/api/agent-studio/blueprints")
    all_names = [b["name"] for b in resp2.json()["blueprints"] + resp2.json()["templates"]]
    assert "test_researcher" in all_names

    # 4. Materialize custom blueprint
    custom_item = next(b for b in resp2.json()["blueprints"] if b["name"] == "test_researcher")
    mat_resp = client.post(f"/api/agent-studio/blueprints/{custom_item['id']}/materialize", json={
        "expected_version": custom_item["version"],
        "configuration_version": slots_config.core_system_agents_snapshot()["configuration_version"],
        "execution": {"backend":"ollama", "model":"fixture-model"}})
    assert mat_resp.status_code == 200
    assert mat_resp.json()["success"] is True
    assert mat_resp.json()["status"] == "configured"

    # 5. Delete custom blueprint
    del_resp = client.delete(f"/api/agent-studio/blueprints/{custom_item['id']}?expected_version={custom_item['version']}")
    assert del_resp.status_code == 409
    slots_config.delete_system_slot(mat_resp.json()["slot_id"], slots_config.core_system_agents_snapshot()["configuration_version"])
    del_resp = client.delete(f"/api/agent-studio/blueprints/{custom_item['id']}?expected_version={custom_item['version']}")
    assert del_resp.status_code == 200

    # 6. Deleting a template must fail with 403
    template_item = resp2.json()["templates"][0]
    del_template_resp = client.delete(f"/api/agent-studio/blueprints/{template_item['id']}?expected_version={template_item['version']}")
    assert del_template_resp.status_code == 403


def test_living_agents(client):
    resp = client.get("/api/agent-studio/living")
    assert resp.status_code == 200
    data = resp.json()
    assert "living_agents" in data
    assert data["count"] > 0
    assert all(agent["status"] == "configured" and agent["is_running"] is False for agent in data["living_agents"])
    assert all(agent["execution"] is None and agent["last_heartbeat"] is None for agent in data["living_agents"])


def test_capabilities_hub(client):
    resp = client.get("/api/capabilities")
    assert resp.status_code == 200
    data = resp.json()
    assert "stats" in data
    assert "tools" in data
    assert "mcps" in data
    assert "skills_by_category" in data

    # Bind capability test
    bind_resp = client.post("/api/capabilities/bind", json={
        "agent_id": "buddha",
        "capabilities": ["think", "decide", "brainstorm"]
    })
    assert bind_resp.status_code == 409


def test_marblerun_chains_and_agents_map(client):
    # 1. Create a chain
    chain_data = {
        "name": "test_chain_workflow",
        "title": "Test Chain Pipeline",
        "description": "2-step pipeline test",
        "steps": [
            {"step_id": 1, "name": "Collect Input", "agent": "claude", "animus": "subscription"},
            {"step_id": 2, "name": "Summarize", "agent": "gemini", "animus": "subscription"}
        ]
    }
    create_resp = client.post("/api/marblerun/chains", json=chain_data)
    assert create_resp.status_code == 200
    assert create_resp.json()["steps_count"] == 2

    # 2. Get chains
    list_resp = client.get("/api/marblerun/chains")
    assert list_resp.status_code == 200
    chains = list_resp.json()["chains"]
    target = next((c for c in chains if c["name"] == "test_chain_workflow"), None)
    assert target is not None

    # 3. Execution remains unavailable until a real dispatcher is wired.
    run_resp = client.post(f"/api/marblerun/chains/{target['id']}/run", json={"input": "Hello Chain"})
    assert run_resp.status_code == 501
    with closing(sqlite3.connect(unified_api.BACH_DB)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM marblerun_runs").fetchone()[0] == 0

    # 4. Agents-Map graph
    map_resp = client.get("/api/marblerun/agents-map")
    assert map_resp.status_code == 200
    map_data = map_resp.json()
    assert "nodes" in map_data
    assert "links" in map_data
    assert map_data["stats"]["total_nodes"] > 0

    # 5. Clean up chain
    del_resp = client.delete(f"/api/marblerun/chains/{target['id']}")
    assert del_resp.status_code == 200


def test_governance_endpoints(client):
    # Status
    status_resp = client.get("/api/governance/status")
    assert status_resp.status_code == 200
    assert "policies" in status_resp.json()
    assert len(status_resp.json()["policies"]) >= 4

    # Locks
    locks_resp = client.get("/api/governance/locks")
    assert locks_resp.status_code == 200
    assert "locks" in locks_resp.json()

    # Decisions
    dec_resp = client.get("/api/governance/decisions")
    assert dec_resp.status_code == 200
    assert "decisions" in dec_resp.json()

    # Policies
    pol_resp = client.get("/api/governance/policies")
    assert pol_resp.status_code == 200
    assert pol_resp.json()["count"] == 7


def test_deep_memory_and_compare_race(client):
    # KnowledgeDigest
    kd_resp = client.get("/api/memory/knowledge-digest")
    assert kd_resp.status_code == 200
    assert "knowledge_folders" in kd_resp.json()

    # Gardener search
    gardener_resp = client.get("/api/gardener/search?q=architecture")
    assert gardener_resp.status_code == 200
    assert "results" in gardener_resp.json()

    # Compare-Race
    race_resp = client.post("/api/chat/compare-race", json={
        "prompt": "Explain quantum computing briefly",
        "models": ["claude", "gemini"]
    })
    assert race_resp.status_code == 501
    assert "candidates" not in race_resp.json()


def test_domains(client):
    resp = client.get("/api/domains")
    assert resp.status_code == 200
    data = resp.json()
    assert "domains" in data
    assert "software_count" in data


def test_artifacts_and_security(client, tmp_path, monkeypatch):
    from gui.api import artifact_catalog

    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "report.md").write_text("# Report", encoding="utf-8")
    (exports / "token.txt").write_text("secret", encoding="utf-8")
    monkeypatch.setattr(artifact_catalog, "ARTIFACT_ROOT", exports)

    resp = client.get("/api/artifacts")
    assert resp.status_code == 200
    listed = resp.json()["artifacts"]
    assert [a["name"] for a in listed] == ["report.md"]
    assert "path" not in listed[0]

    ok = client.get("/api/artifacts/content", params={"artifact_id": listed[0]["id"]})
    assert ok.status_code == 200 and ok.json()["content"] == "# Report"

    # Paths are not an addressing scheme: traversal and sensitive names are rejected.
    for bad in ("../../../../windows/system32/cmd.exe", "C:/Users/User/.bach/token.txt"):
        assert client.get("/api/artifacts/content", params={"artifact_id": bad}).status_code in (403, 404)
        assert client.get("/api/artifacts/content", params={"path": bad}).status_code in (403, 404, 422)


def test_unified_ocean_dashboard_pages(client):
    # Test /ocean route
    ocean_resp = client.get("/ocean")
    assert ocean_resp.status_code == 200
    assert "BACH / OCEAN Unified Workstation" in ocean_resp.text

    # Test /unified route
    unified_resp = client.get("/unified")
    assert unified_resp.status_code == 200
    assert "Live Cluster Taskboard" in unified_resp.text
