"""Actual host inventories, current source history and authenticated boards."""
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from gui import server
from hub._services import capability_inventory_service as inventory
from hub._services import skill_source_service as sources


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_plugins_are_actual_files_without_default_seeds(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".claude/plugins"
    write_json(root / "installed_plugins.json", {"plugins": {"real@test": [
        {"installPath": str(root / "cache/real/1")},
        {"installPath": str(root / "cache/real/2")}]}})
    for version in ("1", "2"):
        write_json(root / "cache/real" / version / ".claude-plugin/plugin.json", {"name":"Real", "version":version})
    write_json(tmp_path / ".claude/settings.json", {"enabledPlugins":{"real@test":False}})
    result = inventory.plugin_inventory([root])
    assert result["count"] == 2
    assert len({item["id"] for item in result["items"]}) == 2
    assert {item["version"] for item in result["items"]} == {"1", "2"}
    assert all(item["code_present"] is True and item["enabled_in_client"] is False and item["runtime_active"] is None for item in result["items"])
    assert inventory.plugin_inventory([tmp_path / "missing"])["count"] == 0


def test_mcp_projection_excludes_credentials_and_process_claims(tmp_path):
    config = tmp_path / ".codex/config.toml"
    config.parent.mkdir()
    config.write_text('[mcp_servers.safe]\ncommand="/opt/bin/node"\nargs=["--token","FAKE_ARG_SECRET"]\nenabled=false\n[mcp_servers.safe.env]\nTOKEN="FAKE_ENV_SECRET"\n[mcp_servers.remote]\nurl="https://fakeuser:FAKE_URL_SECRET@example.org/path?token=FAKE_QUERY_SECRET"\n[mcp_servers.unsafe]\ncommand="node --token FAKE_COMMAND_SECRET"\n[mcp_servers.slash]\ncommand="node --token=/private/FAKE_COMMAND_SECRET"\n', encoding="utf-8")
    result = inventory.mcp_inventory([config])
    rows = {item["name"]:item for item in result["items"]}
    assert rows["safe"]["command_name"] == "node"
    assert rows["safe"]["enabled_in_client"] is False
    assert rows["remote"]["hostname"] == "example.org"
    assert rows["unsafe"]["command_name"] is None
    assert rows["slash"]["command_name"] is None
    assert result["active_connection_count"] is None
    assert all(row["runtime_connected"] is None for row in rows.values())
    text = json.dumps(result)
    for forbidden in ("FAKE_ARG_SECRET", "FAKE_ENV_SECRET", "FAKE_URL_SECRET", "FAKE_QUERY_SECRET", "FAKE_COMMAND_SECRET", "fakeuser"):
        assert forbidden not in text


def test_codex_version_caches_are_discovered_without_runtime_claims(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".codex/plugins"
    for version in ("1.0", "2.0"):
        write_json(root / "cache/marketplace/example" / version / ".codex-plugin/plugin.json", {"name":"Example", "version":version})
    (tmp_path / ".codex/config.toml").write_text('[plugins."example@marketplace"]\nenabled=false\n', encoding="utf-8")
    result = inventory.plugin_inventory([root])
    assert result["count"] == 2
    assert all(row["consumer"] == "Codex" and row["runtime_active"] is None and row["enabled_in_client"] is False for row in result["items"])
    assert {row["version"] for row in result["items"]} == {"1.0", "2.0"}
    assert all(row["evidence"] == "cached_plugin_manifest" for row in result["items"])


def test_mcp_project_scopes_are_distinct(tmp_path):
    config = tmp_path / ".claude.json"
    write_json(config, {"mcpServers":{"same":{"command":"node"}}, "projects":{"/workspace":{"mcpServers":{"same":{"command":"python"}}}}})
    result = inventory.mcp_inventory([config])
    assert result["count"] == 2
    assert len({item["id"] for item in result["items"]}) == 2
    assert {item["scope"] for item in result["items"]} == {"global", "/workspace"}


@pytest.mark.parametrize("variable,runner", [("BACH_PLUGIN_ROOTS",inventory.plugin_inventory), ("BACH_MCP_CONFIGS",inventory.mcp_inventory), ("BACH_OCEAN_ROOTS",inventory.ocean_inventory), ("BACH_APPLICATION_ROOTS",inventory.software_inventory)])
def test_explicit_inventory_configuration_is_authoritative(monkeypatch, variable, runner):
    monkeypatch.setenv(variable, "[]")
    assert runner()["count"] == 0
    for value in ("", '["relative/path"]', '"wrong"'):
        monkeypatch.setenv(variable, value)
        with pytest.raises(ValueError): runner()


def test_software_files_do_not_claim_installed_runtime(tmp_path):
    root = tmp_path / "repos"
    write_json(root / "actual/package.json", {"name":"Actual", "version":"2.1.0"})
    (root / "empty").mkdir()
    result = inventory.ocean_inventory([root])
    assert result["count"] == 1
    item = result["items"][0]
    assert item["version"] == "2.1.0"
    assert item["installed"] is None and item["runtime_active"] is None


def test_ocean_inventory_binds_declared_ui_to_manifest_identity(tmp_path):
    for folder, module_id in (("ellmos-talk", "ellmos-talk"), ("renamed", "ellmos-talk")):
        write_json(tmp_path / folder / "ellmos-module.v2.json", {
            "schema": "ellmos.module.v2",
            "id": module_id,
            "ui": {"agent_only": False, "surfaces": ["/chat"]},
        })
    rows = {item["id"]: item for item in inventory.ocean_inventory([tmp_path])["items"]}
    assert rows["ellmos-talk"]["declared_ui"] == {"agent_only": False, "surfaces": ["/chat"]}
    assert "declared_ui" not in rows["renamed"]


def test_inventory_symlinks_and_invalid_sources_are_not_followed(tmp_path):
    write_json(tmp_path / "outside/package.json", {"name":"Outside"})
    root = tmp_path / "repos"; root.mkdir()
    (root / "escape").symlink_to(tmp_path / "outside", target_is_directory=True)
    assert inventory.ocean_inventory([root])["count"] == 0
    bad = tmp_path / "bad.json"; bad.write_text("not json", encoding="utf-8")
    assert inventory.mcp_inventory([bad])["errors"]


def test_current_skill_library_and_immutable_history(tmp_path, monkeypatch):
    local = tmp_path / "local"
    monkeypatch.setenv("BACH_USER_SKILLS_ROOT", str(local))
    monkeypatch.setenv("BACH_SKILLS_ROOTS", "[]")
    monkeypatch.setattr(sources, "check_write_locks", lambda _:None)
    first = "---\nname: Beispiel\ndescription: Aktuelle Anleitung\nversion: 1.0.0\n---\n\n# Grüße\n"
    second = first.replace("1.0.0", "1.1.0")
    saved = sources.save_skill("example", first, "0")
    sources.save_skill("example", second, saved["source_version"])
    library = sources.skill_library()
    assert library["count"] == 1 and library["skills"][0]["version"] == "1.1.0"
    assert library["skills"][0]["description"] == "Aktuelle Anleitung"
    history = sources.list_skill_history("example")
    revision = hashlib.sha256(first.encode()).hexdigest()
    assert history["versions"][0]["source_version"] == revision
    assert sources.read_skill_history("example", revision)["content"] == first
    assert sources.read_skill("example")["content"] == second
    (local / ".history/example" / (revision + ".md")).write_text("corrupt", encoding="utf-8")
    with pytest.raises(ValueError): sources.read_skill_history("example", revision)
    with pytest.raises(ValueError): sources.list_skill_history("../escape")


def test_board_shells_and_host_inventory_perimeter(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ASTRO_DIST_DIR", tmp_path)
    (tmp_path / "skills").mkdir()
    for name in ("plugins", "mcp", "software", "ocean"):
        (tmp_path / "skills" / (name + ".html")).write_text('<h1>Board</h1>', encoding="utf-8")
    client = TestClient(server.app)
    for name in ("plugins", "mcp", "software", "ocean"):
        assert client.get("/skills/" + name).status_code == 200
    for path in ("/api/capabilities/skills/library", "/api/capabilities/plugins/inventory", "/api/capabilities/mcp/connections", "/api/capabilities/software", "/api/capabilities/ocean", "/api/capabilities/skills/example/history"):
        assert client.get(path).status_code == 401
    monkeypatch.setattr(server, "validate_token", lambda token:{"id":1} if token == "board-test" else None)
    monkeypatch.setenv("BACH_MCP_CONFIGS", "[]")
    observed = client.get("/api/capabilities/mcp/connections", headers={"Authorization":"Bearer board-test"})
    assert observed.status_code == 200 and observed.json()["count"] == 0
    monkeypatch.setenv("BACH_APPLICATION_ROOTS", "[]")
    monkeypatch.setenv("BACH_OCEAN_ROOTS", "[]")
    for kind, catalog in (("software", "software-applications"), ("ocean", "ocean-host-sources")):
        reply = client.get("/api/capabilities/" + kind, headers={"Authorization": "Bearer board-test"})
        assert reply.status_code == 200 and reply.json()["catalog"] == catalog
        assert reply.json()["kind"] == kind and reply.json()["count"] == 0
    monkeypatch.setenv("BACH_MCP_CONFIGS", "bad")
    assert client.get("/api/capabilities/mcp/connections", headers={"Authorization":"Bearer board-test"}).status_code == 503


def test_application_catalog_is_separate_from_ocean_sources(tmp_path):
    root = tmp_path / ".SOFTWARE"
    write_json(root / "releases.json", {"projects": [
        {"name": "Routinika", "path": "ASSISTENT/Routinika", "version": "2.2",
         "lifecycle": "RDY", "notes": "PRIVATE_FAKE_NOTE",
         "targets": [{"type": "windows_store", "platform": "windows",
                      "status": "live", "url": "https://example.org/app"}]}]})
    (root / "ASSISTENT/Routinika").mkdir(parents=True)
    result = inventory.software_inventory([root])
    assert result["kind"] == "software" and result["catalog"] == "software-applications"
    assert result["count"] == 1
    item = result["items"][0]
    assert item["name"] == "Routinika" and item["version"] == "2.2"
    assert item["category"] == "ASSISTENT" and item["code_present"] is True
    assert item["installed"] is None and item["runtime_active"] is None
    assert item["publications"][0]["declared_status"] == "live"
    assert item["publications"][0]["live_verified"] is False
    assert "PRIVATE_FAKE_NOTE" not in json.dumps(result)
    assert result["sources"][0]["source_version"] == hashlib.sha256(
        (root / "releases.json").read_bytes()).hexdigest()
    assert inventory.ocean_inventory([root])["catalog"] == "ocean-host-sources"


@pytest.mark.parametrize("url", [
    "file:///private/app", "javascript:alert(1)", "https://user:FAKE_SECRET@example.org",
    "https://example.org/?token=FAKE_SECRET", "https://example.org/#FAKE_SECRET"])
def test_application_catalog_excludes_unsafe_links(tmp_path, url):
    root = tmp_path / "apps"
    write_json(root / "releases.json", {"projects": [
        {"name": "App", "path": "DATA/App", "targets": [{"url": url}]}]})
    result = inventory.software_inventory([root])
    assert result["items"][0]["publications"][0]["url"] is None
    assert "FAKE_SECRET" not in json.dumps(result)


@pytest.mark.parametrize("relative", ["../outside", "/outside", "C:/outside", "DATA\\outside"])
def test_application_catalog_rejects_path_escape(tmp_path, relative):
    root = tmp_path / "apps"
    write_json(root / "releases.json", {"projects": [{"name": "App", "path": relative}]})
    result = inventory.software_inventory([root])
    assert result["count"] == 0 and result["errors"]


def test_application_catalog_missing_registry_does_not_fall_back_to_repositories(tmp_path):
    root = tmp_path / "repos"
    write_json(root / "module/package.json", {"name": "Module"})
    result = inventory.software_inventory([root])
    assert result["count"] == 0 and result["errors"]
    assert result["sources"][0]["available"] is False
    assert inventory.ocean_inventory([root])["count"] == 1


def test_daemon_tab_chains_serves_the_built_page_and_everything_else_stays_classic(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ASTRO_DIST_DIR", tmp_path)
    client = TestClient(server.app)
    classic = client.get("/daemon")
    assert classic.status_code == 200 and "tab-chains" in classic.text                       # classic template
    assert "tab-chains" in client.get("/daemon?tab=chains").text                            # not built yet: unchanged fallback
    (tmp_path / "daemon.html").write_text("<h1>Astro Daemon Chains</h1>", encoding="utf-8")
    assert "Astro Daemon Chains" in client.get("/daemon?tab=chains").text                   # built page for the chains tab only
    assert "Astro Daemon Chains" not in client.get("/daemon").text                          # jobs/scheduler stay classic
    assert "Astro Daemon Chains" not in client.get("/daemon?tab=jobs").text
    assert "Astro Daemon Chains" not in client.get("/daemon?tab=chains%2F..").text          # exact match only
    assert "Astro Daemon Chains" in client.get("/daemon?tab=Chains").text                   # case-insensitive
    assert "Astro Daemon Chains" in client.get("/daemon?tab=CHAINS").text
    assert "Astro Daemon Chains" not in client.get("/daemon?tab=chains&tab=jobs").text      # repeated tab: ambiguous, stays classic
    assert "Astro Daemon Chains" not in client.get("/daemon?tab=chains&tab=chains").text
    (tmp_path / "daemon.html").unlink()
    assert "tab-chains" in client.get("/daemon?tab=chains").text                            # rollback: remove the built page


def test_system_tab_ocean_serves_the_built_page_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ASTRO_DIST_DIR", tmp_path)
    (tmp_path / "settings.html").write_text("<h1>Settings</h1>", encoding="utf-8")
    client = TestClient(server.app)
    assert "Settings" in client.get("/system?tab=ocean").text  # dist page not built: unchanged fallback
    (tmp_path / "system").mkdir()
    (tmp_path / "system" / "ocean.html").write_text("<h1>Ocean</h1>", encoding="utf-8")
    assert "Ocean" in client.get("/system?tab=ocean").text
    assert "Ocean" in client.get("/system?tab=ocean&view=satelliten").text
    assert "Settings" in client.get("/system").text
    assert "Settings" in client.get("/system?tab=other").text


def test_prompt_library_serves_the_built_page_first_and_keeps_the_legacy_template_as_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ASTRO_DIST_DIR", tmp_path)
    client = TestClient(server.app)
    legacy = client.get("/prompt-library")
    assert legacy.status_code == 200 and "Prompt-Bibliothek" in legacy.text and "pl-detail" in legacy.text  # legacy template
    (tmp_path / "prompt-library.html").write_text("<h1>Astro Prompt Library</h1>", encoding="utf-8")
    built = client.get("/prompt-library")
    assert built.status_code == 200 and "Astro Prompt Library" in built.text and "pl-detail" not in built.text
    (tmp_path / "prompt-library.html").unlink()
    assert "pl-detail" in client.get("/prompt-library").text  # rollback path: remove the built page
    assert client.get("/prompt-generator", follow_redirects=False).headers["location"] == "/prompt-library"
