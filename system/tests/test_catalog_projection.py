"""bach.catalog.v1 projection (#2016): small fixture sources, no real host data."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from hub._services import catalog_projection as cp
from starlette.testclient import TestClient

FIXTURE = Path(__file__).parent / "fixtures" / "catalog_projection_v1.json"
NOW = datetime(2026, 10, 10, 12, 0, 0, tzinfo=timezone.utc)
BS = chr(92)
WIN_PATH = "C:" + BS + "private" + BS + "alpha-core"


def _write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def build_sources(root: Path) -> cp.CatalogConfig:
    ai, bot, sync = root / "ai", root / "bot", root / "sync"
    _write(ai / ".MODULES" / "modules.catalog.json", {
        "schema": "ellmos.modules-catalog.v1", "module_count": 2, "modules": [
            {"id": "alpha-core", "display_name": "Alpha Core", "category": "runtime", "status": "active",
             "visibility": "public", "version": "1.0.0", "commit_sha": "a" * 40,
             "provides": ["alpha.store"], "requires": ["beta.api"], "optional": ["gamma.hint"],
             "repo_aliases": ["alpha-old"],
             # embedded absolute paths in free text must be redacted, ordinary URLs and routes must not
             "description": "Synthetic module stored in " + WIN_PATH + " and /root/x or ~/notes/y, see /api/tasks and https://example.org/a/b",
             "description_i18n": {"de": "Synthetisches Alpha-Modul", "en": "Synthetic alpha module"},
             "source_of_truth": {"repository": "https://github.com/example-org/alpha-core", "type": "git-repository"},
             "runtime_source": WIN_PATH},
            {"id": "beta-tool", "display_name": "beta-tool", "category": "tools", "status": "development",
             "visibility": "private", "provides": [], "requires": [],
             "description_i18n": {"de": "nur deutsch"},
             "source_of_truth": {"repository": "https://github.com/example-org/beta-tool"}}]})
    _write(ai / ".BUNDLES" / "bundles.catalog.v1.json", {
        "schema": "ellmos.bundles.catalog.v1", "bundles": [
            {"id": "bundle-one", "status": "registered", "pillar": "control", "visibility": "private", "content_hash": "c" * 64},
            {"id": "bundle-lost", "status": "registered", "pillar": "control", "content_hash": "d" * 64},
            {"id": "../escape", "status": "registered", "pillar": "control", "content_hash": "e" * 64}]})
    _write(ai / ".BUNDLES" / "bundles" / "bundle-one" / "bundle.v1.json", {
        "schema": "ellmos.bundle.v1", "id": "bundle-one", "version": "1.0.0", "display_name": "Bundle One",
        "purpose": ["Synthetic bundle"], "components": [
            {"type": "module", "ref": {"ref": "module:alpha-core", "version": "v1"}, "requirement": "required"},
            {"type": "skill", "ref": "skill:assist:note", "requirement": "optional"},
            {"type": "module", "ref": {"ref": "module:beta-tool"}, "requirement": "bogus"}]})
    # a manifest OUTSIDE the bundles root that the traversal id would reach
    _write(ai / ".BUNDLES" / "escape" / "bundle.v1.json", {"version": "9.9.9", "display_name": "LEAKED"})
    _write(ai / ".SYSTEMS" / "stacks" / "sys-stack.v1.json", {
        "schema": "ellmos.stack.v2", "id": "homebase-stack", "version": "2.0.0", "purpose": "Synthetic deployment stack",
        "content_hash": "f" * 64, "bundle_refs": [{"ref": "bundle-one", "version": "1.0.0"}],
        "optional_bundle_refs": [{"ref": "bundle-lost"}]})
    _write(ai / ".SYSTEMS" / "stacks" / "broken.v1.json", "{not json")
    _write(ai / ".STACKS" / "mod-stack" / "stack.v2.json", {
        "schema": "ellmos.stack.v2", "id": "homebase-stack", "status": "active", "visibility": "public",
        "components": [{"id": "alpha-core"}], "bundle_refs": ["bundle-one"],
        "external_components": [{"id": "skills", "kind": "skill-library"}], "nested_stacks": ["other-stack"]})
    pair = lambda de, en=None: {"de": de, "en": en or de + " (en)"}  # noqa: E731
    _write(ai / "ELLMOS-SCHALTPLAN.authored.json", {
        "_meta": {"purpose": "synthetic"}, "skin": {"runtime": {"i": "R", "c1": "#fff"}, "tools": {"i": "T"}, "memory": {"i": "M"}, "ghost": {"i": "G"}},
        "ui": {"de": {"layersH": "Wo diese Karte liegt", "layersSub": "Schichten", "status": {"ok": "im Einsatz"}},
               "en": {"layersH": "Where this map sits", "layersSub": "Layers", "status": {"ok": "in use"}}},
        "areas": [
            {"id": "runtime", "dir": ".RUNTIME", "name": pair("Laufzeit"), "q": pair("Worin laeuft es?"), "desc": pair("Laufzeit in " + WIN_PATH)},
            {"id": "tools", "dir": ".TOOLS", "name": pair("Werkzeuge"), "q": pair("Womit?"), "desc": pair("Werkzeuge")},
            {"id": "memory", "dir": ".MEMORY", "name": pair("Gedaechtnis"), "q": pair("Was weiss ich?"), "desc": pair("Gedaechtnis"), "cross": True}],
        "edges": [
            {"from": "runtime", "to": "tools", "label": pair("hantiert"), "desc": pair("Runtime nutzt Tools")},
            {"from": "tools", "to": "memory", "label": pair("merkt"), "desc": pair("Tools merken"), "both": True}],
        "edges_note": "Kuratiert, keine Ableitung.",
        "layers": [{"id": "modules", "n": pair("Module"), "d": pair("Bausteine"), "s_tpl": pair("{n} Bausteine")}]})
    _write(root / "skills" / "components.json", {"components": [
        {"id": "skill:assist:note", "name": "note", "category": "assist", "version": "1.0.0", "status": "active",
         "description": "Synthetic skill", "languages": ["de", "en"], "path": "skills/assist/note/SKILL.md"},
        {"id": "tool:util:abs", "name": "abs", "category": "util", "path": WIN_PATH + BS + "SKILL.md"}]})
    _write(bot / "master_satellite_catalog.json", {
        "schema": "master-satellite-catalog-v1", "generated_at": "2026-10-10T08:00:00", "modules": [
            # dirty/branch/last_commit here are generator defaults and must NOT become git facts
            {"name": "sat-known", "org": "example-org", "category": "x", "dirty": False, "branch": "main",
             "last_commit": "2026-10-10T08:00:00", "provenance": "EIGENENTWICKLUNG", "upstream": "example-org/sat-known"},
            {"name": "sat-unknown", "org": "example-org", "category": "y", "dirty": False, "branch": "main",
             "last_commit": "2026-10-10T08:00:00"}]})
    # OneDrive conflict copy: different content, host-like suffix; must never be read
    _write(bot / "master_satellite_catalog-WORKSTATION-LG-2.json", {"modules": [{"name": "conflict-copy-sat", "org": "example-org"}]})
    _write(bot / "repo_registry.json", {
        "schema": "githubbot-repo-registry-v1", "generated_at": "2026-10-09T10:00:00+02:00", "generated_on_host": "REGISTRY-HOST",
        "repos": {"example-org/sat-known": {"hosts": {"TEST-HOST": {"clones": [
            {"path": WIN_PATH, "branch": "feature/x", "dirty": True,
             "last_commit": "2026-10-01T02:00:00+02:00", "added_at": "2026-10-09T09:00:00+02:00"}]}}}}})
    _write(sync / "slot-a" / "repos.json", {
        "schema": "repos-manifest-v1", "host": "MANIFEST-HOST", "generated_at": "2026-10-10T09:00:00+02:00",
        "repos": [{"name": "alpha-core", "path": WIN_PATH, "origin": "https://github.com/example-org/alpha-core.git",
                   "branch": "main", "dirty": False, "last_commit": "2026-09-01T00:00:00"}]})
    _write(sync / "slot-a" / "repos-WORKSTATION-LG.json", {"host": "SUFFIX-HOST", "repos": []})
    for file in root.rglob("*.json"):
        os.utime(file, (1760000000, 1760000000))  # file_mtime fallbacks must be reproducible
    return cp.CatalogConfig(ai_root=ai, skills_registry=root / "skills" / "components.json",
                            githubbot_config=bot, sync_root=sync)


def _write_ocean_install_workspace(root: Path, config: cp.CatalogConfig, *, host="TEST-HOST",
                                   receipt_pin=None, module_head=True, module_id="alpha-core", bound=True):
    workspace = root / "ocean-workspace"
    workspace.mkdir()
    commit = None
    if module_head:
        module = workspace / "modules" / module_id
        module.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=module, check=True)
        (module / "README.md").write_text("pinned module\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=module, check=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "install fixture"], cwd=module, check=True)
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=module, capture_output=True,
                                text=True, check=True).stdout.strip()
    receipt_pin = receipt_pin or commit or "b" * 40
    catalog_path = config.ai_root / ".MODULES" / "modules.catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog_modules = catalog["modules"]
    catalog_module = next(module for module in catalog["modules"] if module["id"] == "alpha-core")
    catalog_module.update(id=module_id, display_name=module_id, commit_sha=receipt_pin)
    catalog["modules"] = [catalog_module, *(module for module in catalog_modules if module is not catalog_module)]
    _write(catalog_path, catalog)
    ref = f"module:{module_id}"
    component_detail = {"catalog_id": module_id}
    if bound:
        component_detail["binding"] = {"placement_id": module_id, "commit": receipt_pin}
    receipt = {
        "schema": "ellmos.open-ocean-install-state.v1",
        "recorded_at": "2026-12-04T00:00:00Z",
        "workspace": str(workspace.resolve()),
        "binding": {
            "schema": "ellmos.open-ocean-install-binding.v1",
            "generation_id": str(uuid.uuid4()),
            "host_id": host,
            "host_id_source": "os_hostname",
        },
        "plan": {"transaction": {
            "components": [{"ref": ref, "kind": "module", "status": "resolved",
                            "detail": component_detail}],
            "fetch": [{"ref": ref, "action": "fetched",
                       "detail": {"sha": receipt_pin, "dest": str(workspace / "modules" / module_id)}}],
        }},
    }
    _write(workspace / "ocean.install.json", receipt)
    return workspace, receipt_pin


def _append_public_module(config: cp.CatalogConfig, module_id: str, *, pin="c" * 40):
    catalog_path = config.ai_root / ".MODULES" / "modules.catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"].append({
        "id": module_id,
        "display_name": module_id,
        "visibility": "public",
        "status": "active",
        "version": "1.0.0",
        "commit_sha": pin,
        "source_of_truth": {"repository": f"https://github.com/example-org/{module_id}",
                            "type": "git-repository"},
    })
    catalog["module_count"] = len(catalog["modules"])
    _write(catalog_path, catalog)


def _write_gui_kit(root: Path, pin: str, monkeypatch, *, dist_exists=True, manifest_commit=None):
    from hub._services import gui_contract_service as gui_contract

    gui_dir = root / "gui-kit"
    dist = root / "active-gui-dist"
    page = b"<!doctype html><title>fixture</title>"
    files = {"index.html": hashlib.sha256(page).hexdigest()}
    _write(gui_dir / "kit_manifest.json", {
        "schema": "ellmos-system-gui.kit-manifest.v1", "pinned_source_commit": pin,
        "version": "0.2.42", "dist_manifest_schema": "ellmos-system-gui.dist.v1",
        "expected_page_count": 1, "release_archive": "fixture.zip", "release_archive_sha256": "a" * 64,
        "files": files,
    })
    if dist_exists:
        _write(dist / "index.html", page.decode("utf-8"))
        _write(dist / "dist-manifest.json", {
            "schema": "ellmos-system-gui.dist.v1", "source_commit": manifest_commit or pin,
            "files": files,
        })
    monkeypatch.setattr(gui_contract, "KIT_MANIFEST_PATH", gui_dir / "kit_manifest.json")
    return dist


@pytest.fixture()
def projection(tmp_path):
    config = build_sources(tmp_path)
    return cp.observe(config=config, host="TEST-HOST", now=NOW), tmp_path


def by_id(result, item_id):
    return next(i for i in result["items"] if i["id"] == item_id)


def source(result, source_id):
    return next(s for s in result["sources"] if s["id"] == source_id)


# ---------------------------------------------------------------- counts, types, stacks

def test_ocean_receipt_enriches_only_matching_existing_catalog_module(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, commit = _write_ocean_install_workspace(tmp_path, config)
    rogue = tmp_path / "rogue-git"
    rogue.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=rogue, check=True)
    (rogue / "README.md").write_text("not the installed module\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=rogue, check=True)
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "-qm", "rogue repository"], cwd=rogue, check=True)
    monkeypatch.setenv("GIT_DIR", str(rogue / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(workspace / "modules" / "alpha-core"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.worktree")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(workspace / "modules" / "alpha-core"))
    config = cp.CatalogConfig(
        ai_root=config.ai_root, skills_registry=config.skills_registry, githubbot_config=config.githubbot_config,
        sync_root=config.sync_root, ocean_install_workspace=workspace,
    )

    result = cp.observe(config=config, now=NOW)
    alpha = by_id(result, "alpha-core")
    assert alpha["pin"]["commit"] == commit
    assert alpha["measured"]["installed"] is True
    assert alpha["measured"]["host"] == "TEST-HOST"
    assert alpha["measured"]["evidence"] == "ocean_install_receipt+host_generation+pinned_commit"
    assert "ocean_install_state" in alpha["source_ids"]
    assert source(result, "ocean_install_state")["availability"] == "available"
    assert result["count"] == 11 and str(tmp_path) not in json.dumps(result)


def test_ocean_unbound_git_fetch_requires_exact_action_and_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, commit = _write_ocean_install_workspace(tmp_path, config, bound=False)
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)
    receipt_path = workspace / "ocean.install.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    matching = by_id(cp.observe(config=config), "alpha-core")
    assert matching["measured"]["installed"] is True
    assert matching["measured"]["evidence"] == "ocean_install_receipt+host_generation+pinned_commit"

    fetch_rows = receipt["plan"]["transaction"]["fetch"]
    fetch_rows.append(dict(fetch_rows[0]))
    _write(receipt_path, receipt)
    duplicate_fetch = by_id(cp.observe(config=config), "alpha-core")
    assert duplicate_fetch["measured"]["installed"] is None
    fetch_rows.pop()

    receipt["plan"]["transaction"]["fetch"][0]["action"] = "skipped-present-in-workspace"
    _write(receipt_path, receipt)
    unknown_action = by_id(cp.observe(config=config), "alpha-core")
    assert unknown_action["measured"]["installed"] is None
    assert unknown_action["measured"]["evidence"] == "ocean_install_receipt+fetch_action_unverified"

    receipt["plan"]["transaction"]["fetch"][0]["action"] = "fetched"
    receipt["plan"]["transaction"]["fetch"][0]["detail"]["dest"] = str(tmp_path / "other")
    _write(receipt_path, receipt)
    unknown_destination = by_id(cp.observe(config=config), "alpha-core")
    assert unknown_destination["measured"]["installed"] is None
    assert unknown_destination["measured"]["evidence"] == "ocean_install_receipt+fetch_destination_unverified"
    assert commit == receipt["plan"]["transaction"]["fetch"][0]["detail"]["sha"]


def test_ocean_gui_stays_unknown_without_archive_verification(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(
        tmp_path, config, module_id="ellmos-system-gui",
    )
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)
    gui = by_id(cp.observe(config=config), "ellmos-system-gui")
    assert gui["measured"]["installed"] is None
    assert gui["measured"]["evidence"] == "ocean_install_receipt+gui_kit_pin_unverified"


def test_ocean_gui_true_requires_matching_catalog_kit_and_active_dist(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    gui_pin = "d" * 40
    _append_public_module(config, "ellmos-system-gui", pin=gui_pin)
    dist = _write_gui_kit(tmp_path, gui_pin, monkeypatch)
    monkeypatch.setenv("ELLMOS_SYSTEM_GUI_DIST", str(dist))
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    gui = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "ellmos-system-gui")
    assert gui["measured"]["installed"] is True
    assert gui["measured"]["evidence"] == "ocean_install_receipt+host_generation+verified_gui_release"
    assert gui["measured"]["host"] == "TEST-HOST"

    default_dist = tmp_path / "gui-kit" / "web" / "dist"
    shutil.copytree(dist, default_dist)
    monkeypatch.delenv("ELLMOS_SYSTEM_GUI_DIST")
    default_gui = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "ellmos-system-gui")
    assert default_gui["measured"]["installed"] is True
    assert default_gui["measured"]["evidence"] == "ocean_install_receipt+host_generation+verified_gui_release"


def test_ocean_gui_absent_and_stale_active_dist_are_distinguished(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    gui_pin = "e" * 40
    _append_public_module(config, "ellmos-system-gui", pin=gui_pin)
    absent_dist = _write_gui_kit(tmp_path / "absent", gui_pin, monkeypatch, dist_exists=False)
    monkeypatch.setenv("ELLMOS_SYSTEM_GUI_DIST", str(absent_dist))
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    absent = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "ellmos-system-gui")
    assert absent["measured"]["installed"] is False
    assert absent["measured"]["evidence"] == "ocean_install_receipt+gui_release_directory_absent"

    stale_dist = _write_gui_kit(tmp_path / "stale", gui_pin, monkeypatch, manifest_commit="f" * 40)
    monkeypatch.setenv("ELLMOS_SYSTEM_GUI_DIST", str(stale_dist))
    stale = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "ellmos-system-gui")
    assert stale["measured"]["installed"] is None
    assert stale["measured"]["evidence"] == "ocean_install_receipt+gui_release_unverified"


def test_ocean_gui_unsafe_active_dist_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    gui_pin = "1" * 40
    _append_public_module(config, "ellmos-system-gui", pin=gui_pin)
    _write_gui_kit(tmp_path, gui_pin, monkeypatch)
    non_directory = tmp_path / "not-a-directory"
    non_directory.write_text("file", encoding="utf-8")
    monkeypatch.setenv("ELLMOS_SYSTEM_GUI_DIST", str(non_directory / "dist"))
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    gui = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "ellmos-system-gui")
    assert gui["measured"]["installed"] is None
    assert gui["measured"]["evidence"] == "ocean_install_receipt+gui_dist_path_unsafe"


def test_ocean_receipt_missing_module_is_false_but_pin_mismatch_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    absent_root = tmp_path / "absent"
    absent_config = build_sources(absent_root)
    absent_workspace, _commit = _write_ocean_install_workspace(absent_root, absent_config, module_head=False)
    absent_config = cp.CatalogConfig(ai_root=absent_config.ai_root, skills_registry=absent_config.skills_registry,
                                     githubbot_config=absent_config.githubbot_config,
                                     sync_root=absent_config.sync_root, ocean_install_workspace=absent_workspace)
    absent = by_id(cp.observe(config=absent_config, host="TEST-HOST", now=NOW), "alpha-core")
    assert absent["measured"]["installed"] is False
    assert absent["measured"]["evidence"] == "ocean_install_receipt+directory_absent"

    mismatch_root = tmp_path / "mismatch"
    mismatch_config = build_sources(mismatch_root)
    mismatch_workspace, receipt_pin = _write_ocean_install_workspace(mismatch_root, mismatch_config)
    mismatch_config = cp.CatalogConfig(ai_root=mismatch_config.ai_root,
                                       skills_registry=mismatch_config.skills_registry,
                                       githubbot_config=mismatch_config.githubbot_config,
                                       sync_root=mismatch_config.sync_root,
                                       ocean_install_workspace=mismatch_workspace)
    catalog_path = mismatch_config.ai_root / ".MODULES" / "modules.catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    next(module for module in catalog["modules"] if module["id"] == "alpha-core")["commit_sha"] = "f" * 40
    _write(catalog_path, catalog)
    mismatch = by_id(cp.observe(config=mismatch_config, host="TEST-HOST", now=NOW), "alpha-core")
    assert receipt_pin != mismatch["pin"]["commit"]
    assert mismatch["measured"]["installed"] is None
    assert mismatch["measured"]["evidence"] == "ocean_install_receipt+pin_unverified"


def test_ocean_receipt_marks_absent_public_module_outside_composition_false(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    _append_public_module(config, "public-absent")
    _append_public_module(config, "ellmos-system-gui")
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    result = cp.observe(config=config, host="TEST-HOST", now=NOW)
    absent = by_id(result, "public-absent")
    private = by_id(result, "beta-tool")
    gui = by_id(result, "ellmos-system-gui")
    receipt_source = source(result, "ocean_install_state")

    assert absent["measured"]["installed"] is False
    assert absent["measured"]["evidence"] == "ocean_install_receipt+workspace_directory_absent"
    assert absent["measured"]["host"] == "TEST-HOST"
    assert absent["source_ids"].count("ocean_install_state") == 1
    assert receipt_source["scope"] == "ocean_workspace"
    assert private["measured"]["installed"] is None
    assert "ocean_install_state" not in private["source_ids"]
    assert gui["measured"]["installed"] is None
    assert gui["measured"]["evidence"] == "ocean_install_receipt+gui_kit_pin_unverified"
    assert "ocean_install_state" in gui["source_ids"]


def test_ocean_receipt_rejects_an_unsafe_module_id_without_modules_directory(tmp_path):
    assert cp._ocean_module_path(tmp_path, "../other") == (
        None, None, "ocean_install_receipt+module_path_unsafe",
    )


def test_ocean_receipt_keeps_present_unbound_public_module_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    _append_public_module(config, "public-unbound")
    (workspace / "modules" / "public-unbound").mkdir()
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    module = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "public-unbound")

    assert module["measured"]["installed"] is None
    assert module["measured"]["evidence"] == "ocean_install_receipt+workspace_module_unverified"
    assert module["measured"]["host"] == "TEST-HOST"


def test_ocean_receipt_keeps_outside_composition_module_unknown_when_receipt_is_ambiguous(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    _append_public_module(config, "public-ambiguous")
    receipt_path = workspace / "ocean.install.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    component = {"ref": "module:public-ambiguous", "kind": "module", "status": "resolved",
                 "detail": {"catalog_id": "public-ambiguous", "binding": {"placement_id": "public-ambiguous"}}}
    duplicate = {"ref": "module:public-ambiguous", "kind": "unknown", "status": "resolved",
                 "detail": {"catalog_id": "public-ambiguous"}}
    receipt["plan"]["transaction"]["components"].extend([component, duplicate])
    receipt["plan"]["transaction"]["fetch"].append(
        {"ref": "module:public-ambiguous", "dest": "modules/public-ambiguous", "status": "fetched"}
    )
    _write(receipt_path, receipt)
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    module = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "public-ambiguous")

    assert module["measured"]["installed"] is None
    assert module["measured"]["host"] is None
    assert "ocean_install_state" not in module["source_ids"]


def test_ocean_receipt_keeps_public_module_unknown_when_workspace_path_read_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    _append_public_module(config, "public-unreadable")
    original = cp._ocean_module_path

    def unreadable(root, module_id):
        if module_id == "public-unreadable":
            raise PermissionError("synthetic path read failure")
        return original(root, module_id)

    monkeypatch.setattr(cp, "_ocean_module_path", unreadable)
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    result = cp.observe(config=config, host="TEST-HOST", now=NOW)
    module = by_id(result, "public-unreadable")

    assert module["measured"]["installed"] is None
    assert module["measured"]["evidence"] == "ocean_install_receipt+module_path_unreadable"
    assert module["measured"]["host"] == "TEST-HOST"
    assert not any(error["source"] == "ocean_install_state" for error in result["errors"])


def test_ocean_receipt_absent_path_with_changed_component_pin_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, receipt_pin = _write_ocean_install_workspace(tmp_path, config, module_head=False)
    catalog_path = config.ai_root / ".MODULES" / "modules.catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    next(module for module in catalog["modules"] if module["id"] == "alpha-core")["commit_sha"] = "f" * 40
    _write(catalog_path, catalog)
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)

    module = by_id(cp.observe(config=config, host="TEST-HOST", now=NOW), "alpha-core")

    assert receipt_pin != module["pin"]["commit"]
    assert module["measured"]["installed"] is None
    assert module["measured"]["evidence"] == "ocean_install_receipt+pin_unverified"


def test_ocean_receipt_from_another_host_keeps_existing_catalog_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config, host="OTHER-HOST")
    config = cp.CatalogConfig(ai_root=config.ai_root, skills_registry=config.skills_registry,
                              githubbot_config=config.githubbot_config, sync_root=config.sync_root,
                              ocean_install_workspace=workspace)
    result = cp.observe(config=config, host="TEST-HOST", now=NOW)
    alpha = by_id(result, "alpha-core")
    assert alpha["measured"]["installed"] is None
    assert "ocean_install_state" not in alpha["source_ids"]
    assert source(result, "ocean_install_state")["availability"] == "error"


def test_ocean_install_workspace_has_no_default_auto_discovery(monkeypatch):
    monkeypatch.delenv("BACH_OCEAN_INSTALL_WORKSPACE", raising=False)
    assert cp.config_from_environment().ocean_install_workspace is None

def test_counts_are_derived_from_items_only(projection):
    result, _ = projection
    assert result["schema"] == "bach.catalog.v1"
    assert result["count"] == len(result["items"])
    for kind, n in result["counts"].items():
        assert n == sum(1 for i in result["items"] if i["type"] == kind)
    assert result["counts"] == {"module": 2, "bundle": 3, "stack": 2, "skill": 2, "satellite": 2}
    assert {i["type"] for i in result["items"]} == set(result["counts"])


def test_stacks_have_namespaced_stable_ids_and_declared_relations(projection):
    result, _ = projection
    deployment, module_stack = by_id(result, "systems/homebase-stack"), by_id(result, "stacks/homebase-stack")
    assert deployment["aliases"] == module_stack["aliases"] == ["homebase-stack"]
    assert deployment["category"] == "deployment-projection" and module_stack["category"] == "module-stack"
    assert deployment["pin"]["content_hash"] == "f" * 64
    assert [(r["target"], r["target_type"], r["requirement"]) for r in deployment["relations"]] == [
        ("bundle-one", "bundle", "required"), ("bundle-lost", "bundle", "optional")]
    assert [(r["target"], r["target_type"]) for r in module_stack["relations"]] == [
        ("bundle-one", "bundle"), ("alpha-core", "module"), ("skills", "skill-library"), ("other-stack", "stack")]
    assert all(r["basis"] == "declared" for r in deployment["relations"] + module_stack["relations"])
    assert source(result, "stacks_systems")["availability"] == "available"
    assert {"source": "stacks_systems", "reason": "JSONDecodeError", "item": "broken.v1.json"} in result["errors"]


def test_description_i18n_is_projected_only_as_a_complete_de_en_pair(projection):
    result, _ = projection
    assert by_id(result, "alpha-core")["description_i18n"] == {"de": "Synthetisches Alpha-Modul", "en": "Synthetic alpha module"}
    assert by_id(result, "beta-tool")["description_i18n"] is None, "one language alone is not a usable pair"
    assert by_id(result, "bundle-one")["description_i18n"] is None


# ---------------------------------------------------------------- path redaction

def test_no_absolute_path_or_private_value_leaks_and_embedded_paths_are_redacted(projection):
    result, tmp = projection
    text = json.dumps(result).replace('"visibility": "private"', "")
    for needle in (str(tmp), "private", "/root/x", "~/notes", "C:" + BS):
        assert needle not in text, needle
    description = by_id(result, "alpha-core")["description"]
    assert description.count("<pfad>") == 3
    assert "/api/tasks" in description and "https://example.org/a/b" in description
    assert result["redactions"] >= 3
    assert by_id(result, "tool:util:abs")["path_label"] is None
    assert by_id(result, "skill:assist:note")["path_label"] == "skills/assist/note/SKILL.md"


VECTORS = json.loads((Path(__file__).parent / "fixtures" / "catalog_redaction_vectors.json").read_text(encoding="utf-8"))["vectors"]


@pytest.mark.parametrize("vector", VECTORS, ids=[v["text"][:40] for v in VECTORS])
def test_redaction_follows_the_shared_vectors(vector):
    """Same list as the GUI test (byte-identical file): the client must flag exactly what the server redacts."""
    counter = [0]
    assert cp._redact(vector["text"], counter) == vector["redacted"]
    assert (counter[0] > 0) == (vector["redacted"] != vector["text"])
    assert cp._redact(vector["redacted"], [0]) == vector["redacted"]  # idempotent


def test_redaction_reaches_every_string_field_including_errors_item(tmp_path):
    config = build_sources(tmp_path)
    _write(tmp_path / "ai" / ".STACKS" / "p-stack" / "stack.v2.json", {"id": "p-stack", "purpose": "in /srv/data/x here"})
    result = cp.observe(config=config, now=NOW)
    assert "/srv/data/x" not in json.dumps(result)
    assert by_id(result, "stacks/p-stack")["description"] == "in <pfad> here"
    leaked = cp._redact({"errors": [{"item": "/var/lib/secret/file"}]}, [0])
    assert leaked["errors"][0]["item"] == "<pfad>"


# ---------------------------------------------------------------- path safety

@pytest.mark.parametrize("segment", ["..", ".", "../x", "a/b", "/abs", "C:" + BS + "x", "a" + BS + "b", "", "x" * 201, "a b", "a\x00b"])
def test_unsafe_segments_are_rejected(tmp_path, segment):
    assert cp._safe_child(tmp_path, segment) is None


def test_traversal_id_never_reads_outside_the_bundle_root(projection):
    result, _ = projection
    escaped = by_id(result, "../escape")
    assert escaped["version"] is None and escaped["relations"] == []
    assert "LEAKED" not in json.dumps(result)
    assert {"source": "bundles_catalog", "reason": "unsafe_id", "item": "../escape"} in result["errors"]


def test_absolute_bundle_id_is_not_followed(tmp_path):
    config = build_sources(tmp_path)
    outside = tmp_path / "outside"
    _write(outside / "bundle.v1.json", {"version": "9", "display_name": "LEAKED"})
    _write(tmp_path / "ai" / ".BUNDLES" / "bundles.catalog.v1.json", {"bundles": [{"id": str(outside), "status": "x"}, {"id": "/etc/passwd"}]})
    result = cp.observe(kind="bundle", config=config, now=NOW)
    assert "LEAKED" not in json.dumps(result)
    assert [e["reason"] for e in result["errors"]] == ["unsafe_id", "unsafe_id"]


def _make_link(link: Path, target: Path) -> bool:
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if sys.platform == "win32":  # junctions need no privilege
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        return done.returncode == 0
    return False


def test_link_in_a_parent_component_is_refused(tmp_path):
    config = build_sources(tmp_path)
    outside = tmp_path / "outside-bundle"
    _write(outside / "bundle.v1.json", {"version": "9.9.9", "display_name": "LEAKED"})
    link = tmp_path / "ai" / ".BUNDLES" / "bundles" / "linked"
    if not _make_link(link, outside):
        pytest.skip("neither symlink nor junction could be created on this host (no privilege)")
    _write(tmp_path / "ai" / ".BUNDLES" / "bundles.catalog.v1.json", {"bundles": [{"id": "linked", "status": "x"}]})
    result = cp.observe(kind="bundle", config=config, now=NOW)
    assert "LEAKED" not in json.dumps(result)
    assert result["errors"] == [{"source": "bundles_catalog", "reason": "unsafe_id", "item": "linked"}]
    assert cp._safe_child(tmp_path / "ai", ".BUNDLES", "bundles", "linked", "bundle.v1.json") is None


def test_linked_slot_directory_is_not_read(tmp_path):
    config = build_sources(tmp_path)
    outside = tmp_path / "outside-slot"
    _write(outside / "repos.json", {"host": "LEAKED-HOST", "repos": []})
    if not _make_link(tmp_path / "sync" / "slot-link", outside):
        pytest.skip("neither symlink nor junction could be created on this host (no privilege)")
    assert "LEAKED-HOST" not in json.dumps(cp.observe(config=config, now=NOW))


# ---------------------------------------------------------------- architecture, measurement, git

def test_architecture_is_declared_and_separate_from_measurement(projection):
    result, _ = projection
    module = by_id(result, "alpha-core")
    assert module["aliases"] == ["Alpha Core", "alpha-old"]
    assert module["pin"]["commit"] == "a" * 40
    assert {(r["target"], r["requirement"], r["basis"]) for r in module["relations"]} == {
        ("beta.api", "required", "declared"), ("gamma.hint", "optional", "declared")}
    assert module["measured"] == {"installed": None, "runtime_active": None, "connection_state": "unverified",
                                  "observed_at": None, "host": None, "evidence": None}
    bundle = by_id(result, "bundle-one")
    assert bundle["pin"]["content_hash"] == "c" * 64 and bundle["pin"]["source_version"]
    assert [(r["target"], r["target_type"], r["requirement"]) for r in bundle["relations"]] == [
        ("module:alpha-core", "module", "required"), ("skill:assist:note", "skill", "optional"),
        ("module:beta-tool", "module", None)]


def test_missing_bundle_manifest_is_reported_not_invented(projection):
    result, _ = projection
    assert by_id(result, "bundle-lost")["relations"] == []
    assert {"source": "bundles_catalog", "reason": "manifest_FileNotFoundError", "item": "bundle-lost"} in result["errors"]


def test_git_is_unknown_without_a_host_bound_record(projection):
    result, _ = projection
    unknown = by_id(result, "example-org/sat-unknown")
    assert unknown["git"]["state"] == "unknown"
    assert unknown["git"]["branch"] is None and unknown["git"]["last_commit"] is None and unknown["git_hosts"] == []


def test_git_comes_from_host_records_with_content_derived_host(projection):
    result, _ = projection
    known = by_id(result, "example-org/sat-known")
    assert known["git"]["state"] == "dirty" and known["git"]["branch"] == "feature/x" and known["git"]["host"] == "TEST-HOST"
    assert known["git"]["last_commit"] == "2026-10-01T00:00:00+00:00"  # +02:00 normalised to UTC
    module = by_id(result, "alpha-core")
    assert module["git"]["state"] == "unknown"  # record exists for MANIFEST-HOST only, local host is TEST-HOST
    assert [(g["host"], g["state"]) for g in module["git_hosts"]] == [("MANIFEST-HOST", "clean")]
    assert {s["host"] for s in result["sources"] if s["host"]} == {"REGISTRY-HOST", "MANIFEST-HOST"}


def test_conflict_copy_file_names_never_create_hosts_or_items(projection):
    result, _ = projection
    assert not any("conflict-copy-sat" in i["id"] for i in result["items"])
    text = json.dumps(result)
    assert "SUFFIX-HOST" not in text and "WORKSTATION-LG" not in text


def test_catalog_git_defaults_are_not_used_as_facts(projection):
    result, _ = projection
    assert by_id(result, "example-org/sat-unknown")["git"]["branch"] != "main"


def test_host_parameter_selects_the_git_record_and_never_filters_items(tmp_path):
    config = build_sources(tmp_path)
    a = cp.observe(config=config, host="TEST-HOST", now=NOW)
    b = cp.observe(config=config, host="MANIFEST-HOST", now=NOW)
    c = cp.observe(config=config, host="NO-SUCH-HOST", now=NOW)
    ids = lambda r: [i["id"] for i in r["items"]]
    assert ids(a) == ids(b) == ids(c) and a["counts"] == b["counts"] == c["counts"]
    assert by_id(a, "example-org/sat-known")["git"]["state"] == "dirty"
    assert by_id(b, "example-org/sat-known")["git"]["state"] == "unknown"
    assert by_id(b, "alpha-core")["git"]["state"] == "clean"
    assert by_id(c, "alpha-core")["git"]["state"] == "unknown"
    assert [g["host"] for g in by_id(c, "alpha-core")["git_hosts"]] == ["MANIFEST-HOST"]  # always listed
    assert c["host"] == {"id": "NO-SUCH-HOST", "source": "declared"}


# ---------------------------------------------------------------- time

def test_time_normalisation_never_presents_a_naive_value_as_utc():
    assert cp._time("2026-10-10T10:00:00+02:00") == ("2026-10-10T08:00:00+00:00", "declared", None)
    assert cp._time("2026-10-10T08:00:00Z") == ("2026-10-10T08:00:00+00:00", "declared", None)
    assert cp._time("2026-10-10T08:00:00") == (None, "no_timezone", "2026-10-10T08:00:00")
    assert cp._time("yesterday") == (None, "unparsable", "yesterday")
    assert cp._time(None) == (None, "absent", None)
    assert cp._time(12345) == (None, "unparsable", None)


def test_sources_expose_normalised_or_marked_generated_at(projection):
    result, _ = projection
    registry = source(result, "repo_registry")
    assert registry["generated_at"] == "2026-10-09T08:00:00+00:00" and registry["generated_at_basis"] == "declared"
    satellite = source(result, "satellite_catalog")
    assert satellite["generated_at"] is None and satellite["generated_at_basis"] == "no_timezone"
    assert satellite["generated_at_raw"] == "2026-10-10T08:00:00" and satellite["modified_at"].endswith("+00:00")
    modules = source(result, "modules_catalog")
    assert modules["generated_at_basis"] == "file_mtime" and modules["generated_at"] == modules["modified_at"]


def test_observed_at_is_only_a_real_observation_time(projection):
    result, _ = projection
    manifest_entry = by_id(result, "alpha-core")["git_hosts"][0]
    assert manifest_entry["observed_at"] == "2026-10-10T07:00:00+00:00" and manifest_entry["observed_at_basis"] == "declared"
    assert manifest_entry["last_commit"] is None and manifest_entry["last_commit_raw"] == "2026-09-01T00:00:00"
    registry_entry = by_id(result, "example-org/sat-known")["git"]
    assert registry_entry["observed_at"] is None and registry_entry["observed_at_basis"] == "absent"  # added_at is no observation


# ---------------------------------------------------------------- missing, broken, malformed sources

def test_missing_source_is_missing_with_empty_items_and_no_mock(tmp_path):
    config = build_sources(tmp_path)
    (tmp_path / "bot" / "master_satellite_catalog.json").unlink()
    result = cp.observe(config=config, now=NOW)
    entry = source(result, "satellite_catalog")
    assert entry["availability"] == "missing" and entry["error"] == "file_missing"
    assert result["counts"]["satellite"] == 0
    empty = cp.observe(config=cp.CatalogConfig(), now=NOW)
    assert empty["items"] == [] and empty["count"] == 0
    assert all(s["availability"] != "available" for s in empty["sources"])


def test_broken_json_is_an_error_not_a_crash(tmp_path):
    config = build_sources(tmp_path)
    (tmp_path / "skills" / "components.json").write_text("{not json", encoding="utf-8")
    result = cp.observe(config=config, now=NOW)
    assert source(result, "skills_registry")["availability"] == "error"
    assert result["counts"]["skill"] == 0 and result["counts"]["module"] == 2


MALFORMED = {
    "repo_registry": ("bot/repo_registry.json", {"repos": []}, "repo_registry"),
    "repo_registry_repo": ("bot/repo_registry.json", {"repos": {"o/r": []}}, "repo_registry"),
    "repo_registry_hosts": ("bot/repo_registry.json", {"repos": {"o/r": {"hosts": []}}}, "repo_registry"),
    "repo_registry_host": ("bot/repo_registry.json", {"repos": {"o/r": {"hosts": {"H": "x"}}}}, "repo_registry"),
    "repo_registry_clones": ("bot/repo_registry.json", {"repos": {"o/r": {"hosts": {"H": {"clones": "x"}}}}}, "repo_registry"),
    "repo_registry_clone_item": ("bot/repo_registry.json", {"repos": {"o/r": {"hosts": {"H": {"clones": ["x"]}}}}}, "repo_registry"),
    "repos_manifest": ("sync/slot-a/repos.json", {"host": "H", "repos": {}}, "repos_manifest:slot-a"),
    "modules_catalog": ("ai/.MODULES/modules.catalog.json", {"modules": {}}, "modules_catalog"),
    "bundles_catalog": ("ai/.BUNDLES/bundles.catalog.v1.json", {"bundles": "x"}, "bundles_catalog"),
    "skills_registry": ("skills/components.json", {"components": 5}, "skills_registry"),
    "satellite_catalog": ("bot/master_satellite_catalog.json", {"modules": "x"}, "satellite_catalog"),
}
KIND_SOURCE = {"module": "modules_catalog", "bundle": "bundles_catalog", "skill": "skills_registry",
               "satellite": "satellite_catalog"}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_valid_json_with_wrong_nested_types_marks_only_that_source(tmp_path, name):
    config = build_sources(tmp_path)
    relative, body, expected_error = MALFORMED[name]
    _write(tmp_path / relative, body)
    result = cp.observe(config=config, now=NOW)  # must not raise
    json.dumps(result)
    errored = {s["id"] for s in result["sources"] if s["availability"] == "error"}
    assert errored == ({expected_error} if expected_error else set())
    if expected_error:  # the failure is visible in errors[], not silently skipped
        assert {"source": expected_error, "reason": "invalid_structure", "item": None} in result["errors"] or \
            any(e["source"] == expected_error for e in result["errors"])
    for kind, source_id in KIND_SOURCE.items():
        if source_id not in errored:
            assert result["counts"][kind] > 0, kind  # the other sources keep projecting


def test_nested_item_shape_errors_in_one_source_do_not_stop_the_others(tmp_path):
    config = build_sources(tmp_path)
    _write(tmp_path / "ai" / ".MODULES" / "modules.catalog.json", {"modules": [
        {"id": "ok-mod", "provides": 5, "requires": "x", "source_of_truth": ["bad"], "repo_aliases": {"a": 1}}, "junk", None]})
    _write(tmp_path / "ai" / ".STACKS" / "weird" / "stack.v2.json", {
        "id": "weird", "components": 5, "bundle_refs": "x", "external_components": [1], "nested_stacks": {"a": 1}})
    result = cp.observe(config=config, now=NOW)
    assert by_id(result, "ok-mod")["provides"] == [] and by_id(result, "stacks/weird")["relations"] == []
    assert result["counts"]["skill"] == 2


def test_an_unexpected_exception_in_one_projection_is_isolated(tmp_path, monkeypatch):
    config = build_sources(tmp_path)

    def explode(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(cp, "_modules", explode)
    result = cp.observe(config=config, now=NOW)
    entry = source(result, "modules_catalog")
    assert entry["availability"] == "error" and entry["error"] == "invalid_structure"
    assert {"source": "modules_catalog", "reason": "invalid_structure", "item": None} in result["errors"]
    assert result["counts"]["skill"] == 2 and result["counts"]["module"] == 0


def test_kind_filter_and_unsupported_kind(tmp_path):
    config = build_sources(tmp_path)
    only = cp.observe(kind="stack", config=config, now=NOW)
    assert set(only["counts"]) == {"stack"} and {i["type"] for i in only["items"]} == {"stack"} and only["count"] == 2
    with pytest.raises(ValueError):
        cp.observe(kind="plugin", config=config)


# ---------------------------------------------------------------- open-then-verify, reparse points

def test_read_verifies_the_final_path_of_the_open_handle(tmp_path):
    root = tmp_path / "root"
    _write(root / "ok.json", {"a": 1})
    assert cp._read(root / "ok.json", root)[0] == {"a": 1}
    outside = tmp_path / "outside"
    _write(outside / "secret.json", {"leak": True})
    with pytest.raises(PermissionError):
        cp._read(outside / "secret.json", root)  # a file outside the root is refused even without any link


def test_swapped_parent_link_is_caught_at_open_time_even_if_the_prefilter_was_passed(tmp_path):
    """TOCTOU: the component check passed earlier; now a parent is a link to the outside. The handle check must refuse."""
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    _write(outside / "secret.json", {"leak": True})
    link = root / "swapped"
    if not _make_link(link, outside):
        pytest.skip("neither symlink nor junction could be created on this host (no privilege)")
    with pytest.raises(PermissionError):
        cp._read(link / "secret.json", root)  # bypasses _safe_child on purpose
    assert cp._safe_child(root, "swapped", "secret.json") is None  # and the pre-filter alone also refuses it


def test_platform_without_a_final_path_fails_closed(tmp_path, monkeypatch):
    config = build_sources(tmp_path)
    monkeypatch.setattr(cp, "_final_path", lambda _fd: None)
    result = cp.observe(config=config, now=NOW)
    assert result["items"] == []
    errored = {s["id"] for s in result["sources"] if s["availability"] == "error"}
    assert {"modules_catalog", "bundles_catalog", "skills_registry", "satellite_catalog", "repo_registry"} <= errored
    assert all(s["error"] == "PermissionError" for s in result["sources"] if s["availability"] == "error")
    assert any(e["source"].startswith("stacks_") and e["reason"] == "PermissionError" for e in result["errors"])


def test_final_path_of_a_real_handle_matches_the_file(tmp_path):
    target = tmp_path / "f.json"
    _write(target, {"a": 1})
    fd = os.open(target, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        final = cp._final_path(fd)
    finally:
        os.close(fd)
    if final is None:
        pytest.skip("no final-path support on this platform (the reader fails closed there)")
    assert os.path.normcase(os.path.realpath(final)) == os.path.normcase(os.path.realpath(target))


def test_reparse_points_are_refused_without_os_path_isjunction(tmp_path, monkeypatch):
    """Python 3.10/3.11 have no os.path.isjunction: detection must not depend on it."""
    monkeypatch.delattr(os.path, "isjunction", raising=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "link"
    if not _make_link(link, outside):
        pytest.skip("neither symlink nor junction could be created on this host (no privilege)")
    assert cp._is_link(link) is True
    assert cp._is_link(outside) is False
    assert cp._safe_child(tmp_path, "link", "x.json") is None


def test_cloud_placeholders_are_not_treated_as_links():
    assert cp._is_cloud_placeholder(0x9000001A) and cp._is_cloud_placeholder(0x9000F01A)
    assert not cp._is_cloud_placeholder(0xA0000003) and not cp._is_cloud_placeholder(0xA000000C)


def test_aliases_are_not_unique_keys(projection):
    result, _ = projection
    a, b = by_id(result, "systems/homebase-stack"), by_id(result, "stacks/homebase-stack")
    assert a["aliases"] == b["aliases"] == ["homebase-stack"] and a["id"] != b["id"]
    assert len({(i["type"], i["id"]) for i in result["items"]}) == len(result["items"])  # type + id is the key
    assert "are NOT unique keys" in cp.__doc__


# ---------------------------------------------------------------- architecture (declared, curated)

def test_architecture_is_projected_as_declared_curated_data(projection):
    result, _ = projection
    arch = result["architecture"]
    assert arch["basis"] == "declared"
    assert arch["available"] is True
    assert arch["source_id"] == "schaltplan_authored"
    assert [a["id"] for a in arch["areas"]] == ["runtime", "tools", "memory"]
    assert arch["areas"][2]["cross"] is True and arch["areas"][0]["cross"] is False
    assert [(e["from"], e["to"], e["both"]) for e in arch["edges"]] == [("runtime", "tools", False), ("tools", "memory", True)]
    assert arch["icons"] == {"runtime": "R", "tools": "T", "memory": "M"}  # colours dropped, unknown area "ghost" dropped
    assert arch["ui"]["de"]["layersH"] == "Wo diese Karte liegt"
    assert arch["layers"][0]["n"]["en"] == "Module (en)"
    assert arch["edges_note"] == "Kuratiert, keine Ableitung."
    record = source(result, "schaltplan_authored")
    assert record["availability"] == "available" and record["kind"] == "architecture"
    assert len(record["source_version"]) == 64  # content hash = pin of the curated file
    # architecture is not an item: counts and items are untouched by it
    assert sum(result["counts"].values()) == result["count"] == len(result["items"])


def test_architecture_text_is_redacted_like_everything_else(projection):
    result, _ = projection
    text = json.dumps(result["architecture"], ensure_ascii=False)
    assert WIN_PATH not in text and "C:\\" not in text
    assert cp.REDACTED in result["architecture"]["areas"][0]["desc"]["de"]


def test_missing_architecture_file_is_missing_and_empty_not_invented(tmp_path):
    config = build_sources(tmp_path)
    (tmp_path / "ai" / "ELLMOS-SCHALTPLAN.authored.json").unlink()
    result = cp.observe(config=config, host="TEST-HOST", now=NOW)
    assert result["architecture"] == {"basis": "declared", "source_id": "schaltplan_authored", "available": False, "areas": [],
                                      "edges": [], "layers": [], "icons": {}, "ui": {}, "edges_note": None}
    assert source(result, "schaltplan_authored")["availability"] == "missing"
    assert result["count"] == 11  # items unaffected


@pytest.mark.parametrize("mutate", [
    lambda d: d["edges"][0].update({"to": "nowhere"}),
    lambda d: d["areas"][1].update({"id": "runtime"}),
    lambda d: d["areas"][0].update({"name": {"de": "nur deutsch"}}),
    lambda d: d.update({"areas": []}),
    lambda d: d["areas"][0].update({"id": "../escape"}),
])
def test_malformed_architecture_marks_only_its_source_as_error(tmp_path, mutate):
    config = build_sources(tmp_path)
    path = tmp_path / "ai" / "ELLMOS-SCHALTPLAN.authored.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    result = cp.observe(config=config, host="TEST-HOST", now=NOW)
    assert result["architecture"]["available"] is False and result["architecture"]["areas"] == []
    assert source(result, "schaltplan_authored")["availability"] == "error"
    assert source(result, "modules_catalog")["availability"] == "available"
    assert result["count"] == 11
    assert any(e["source"] == "schaltplan_authored" for e in result["errors"])


def test_conflict_copy_of_the_architecture_file_is_never_read(tmp_path):
    config = build_sources(tmp_path)
    (tmp_path / "ai" / "ELLMOS-SCHALTPLAN.authored-WORKSTATION-LG.json").write_text(
        json.dumps({"areas": [{"id": "conflict"}]}), encoding="utf-8")
    result = cp.observe(config=config, host="TEST-HOST", now=NOW)
    assert [a["id"] for a in result["architecture"]["areas"]] == ["runtime", "tools", "memory"]


@pytest.mark.parametrize("mutate", [
    lambda d: d["areas"][0].update({"cross": "yes"}),
    lambda d: d["areas"][2].update({"cross": 1}),
    lambda d: d["areas"][0].update({"cross": None}),
    lambda d: d["edges"][0].update({"both": "true"}),
    lambda d: d["edges"][1].update({"both": 0}),
    lambda d: d["layers"][0].update({"id": ""}),
    lambda d: d["layers"][0].update({"id": "   "}),
    lambda d: d["layers"][0].update({"id": "../escape"}),
    lambda d: d["layers"][0].update({"id": "."}),
    lambda d: d["layers"][0].update({"id": ".."}),
    lambda d: d["areas"][0].update({"id": "."}),
    lambda d: d["areas"][0].update({"id": ".."}),
    lambda d: d["layers"][0].update({"id": 5}),
    lambda d: d["layers"][0].pop("id"),
    lambda d: d["layers"].append(dict(d["layers"][0])),  # duplicate layer id
])
def test_wrong_flag_types_and_bad_layer_ids_are_source_errors_not_silent_defaults(tmp_path, mutate):
    config = build_sources(tmp_path)
    path = tmp_path / "ai" / "ELLMOS-SCHALTPLAN.authored.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    result = cp.observe(config=config, host="TEST-HOST", now=NOW)
    assert result["architecture"]["available"] is False and result["architecture"]["areas"] == []
    record = source(result, "schaltplan_authored")
    assert record["availability"] == "error" and record["error"] == "invalid_structure"
    assert any(e["source"] == "schaltplan_authored" and e["reason"] == "invalid_structure" for e in result["errors"])
    assert source(result, "modules_catalog")["availability"] == "available" and result["count"] == 11


def test_omitted_optional_flags_default_to_false_and_real_booleans_are_kept(tmp_path):
    config = build_sources(tmp_path)
    path = tmp_path / "ai" / "ELLMOS-SCHALTPLAN.authored.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["areas"][2]["cross"]      # was True
    del data["edges"][1]["both"]       # was True
    data["areas"][0]["cross"] = True
    data["edges"][0]["both"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    arch = cp.observe(config=config, host="TEST-HOST", now=NOW)["architecture"]
    assert arch["available"] is True
    assert [a["cross"] for a in arch["areas"]] == [True, False, False]
    assert [e["both"] for e in arch["edges"]] == [False, False]


# ---------------------------------------------------------------- fixture and route

def test_fixture_matches_checked_in_copy(projection):
    result, _ = projection
    target = os.environ.get("BACH_WRITE_CATALOG_FIXTURE")
    if target:
        with open(target, "w", encoding="utf-8", newline="\n") as handle:  # LF: the GUI repo pins this file's SHA-256
            handle.write(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == json.loads(json.dumps(result))


def test_route_requires_device_token_and_serves_projection(tmp_path, monkeypatch):
    from gui import server
    config = build_sources(tmp_path)
    workspace, _commit = _write_ocean_install_workspace(tmp_path, config)
    monkeypatch.setattr(cp.platform, "node", lambda: "TEST-HOST")
    monkeypatch.setenv("BACH_CATALOG_AI_ROOT", str(tmp_path / "ai"))
    monkeypatch.setenv("BACH_CATALOG_SKILLS_REGISTRY", str(tmp_path / "skills" / "components.json"))
    monkeypatch.setenv("BACH_CATALOG_GITHUBBOT_CONFIG", str(tmp_path / "bot"))
    monkeypatch.setenv("BACH_CATALOG_SYNC_ROOT", str(tmp_path / "sync"))
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(workspace))
    assert "/api/capabilities/catalog" not in server.DeviceAuthMiddleware.EXEMPT_API_PATHS
    with TestClient(server.app, base_url="http://testserver") as client:
        assert client.get("/api/capabilities/catalog").status_code == 401
        monkeypatch.setattr(server, "validate_token", lambda token: {"name": "test"} if token == "good" else None)
        assert client.get("/api/capabilities/catalog", headers={"Authorization": "Bearer bad"}).status_code in (401, 403)
        good = {"Authorization": "Bearer good"}
        ok = client.get("/api/capabilities/catalog", headers=good)
        assert ok.status_code == 200 and ok.json()["schema"] == "bach.catalog.v1" and ok.json()["count"] == 11
        assert by_id(ok.json(), "alpha-core")["measured"]["installed"] is True
        assert any(s["id"] == "ocean_install_state" and s["availability"] == "available"
                   for s in ok.json()["sources"])
        assert str(tmp_path) not in ok.text
        assert client.get("/api/capabilities/catalog?kind=stack", headers=good).json()["counts"] == {"stack": 2}
        assert client.get("/api/capabilities/catalog?kind=nope", headers=good).status_code == 422
        # malformed sources must never become HTTP 500
        _write(tmp_path / "bot" / "repo_registry.json", {"repos": {"o/r": {"hosts": 7}}})
        _write(tmp_path / "ai" / ".MODULES" / "modules.catalog.json", {"modules": {}})
        broken = client.get("/api/capabilities/catalog", headers=good)
        assert broken.status_code == 200
        assert any(s["id"] == "modules_catalog" and s["availability"] == "error" for s in broken.json()["sources"])


@pytest.mark.parametrize("os_node, accepted", [
    ("Name.local", True),
    ("Name.LOCAL", True),
    ("Name", True),
    ("host.example.com", False),
    ("Name.example.local", False),
    (".local", False),
])
def test_ocean_receipt_host_binding_drops_only_mdns_local_suffix(tmp_path, monkeypatch, os_node, accepted):
    # Same rule as open-ocean install_binding.validated_host_id: the receipt records "Name".
    config = build_sources(tmp_path)
    workspace, _ = _write_ocean_install_workspace(tmp_path, config, host="Name")
    config = cp.CatalogConfig(
        ai_root=config.ai_root, skills_registry=config.skills_registry, githubbot_config=config.githubbot_config,
        sync_root=config.sync_root, ocean_install_workspace=workspace,
    )
    monkeypatch.setattr(cp.platform, "node", lambda: os_node)
    sources = []
    loaded = cp._ocean_receipt_workspace(config, sources)
    assert (loaded is not None) is accepted
    assert cp.os_host_id() == ("Name" if accepted else None)


def test_only_the_public_roshambo_archive_is_projected_as_a_separate_link(tmp_path):
    archive = "https://github.com/ellmos-ai/roshambo"
    primary = "https://github.com/example-fixture/private-continuation"
    path = tmp_path / "ai" / ".MODULES" / "modules.catalog.json"
    module = {"id": "roshambo", "visibility": "private", "source_of_truth": {"repository": primary}}
    config = cp.CatalogConfig(ai_root=tmp_path / "ai")

    def projected(*modules):
        _write(path, {"modules": modules})
        return cp.observe(kind="module", config=config, host="FIXTURE")["items"]

    baseline, = projected(module)
    accepted, other = projected(
        {**module, "public_archive_url": archive},
        {**module, "id": "other-fixture", "public_archive_url": archive},
    )
    assert accepted == {**baseline, "public_archive_url": archive}
    assert accepted["visibility"] == "private"
    assert accepted["repository"] == primary
    assert "public_archive_url" not in other
    rejected, = projected({**module, "public_archive_url": primary})
    assert rejected == baseline
