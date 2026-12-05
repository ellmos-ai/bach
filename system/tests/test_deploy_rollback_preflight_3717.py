# SPDX-License-Identifier: MIT
"""Contract tests for the Deployment Preflight & Rollback Boundary Tool (#3717)."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from hub._services import gui_contract_service
from tools.deploy_rollback_preflight import (
    PREFLIGHT_SCHEMA,
    main,
    run_deploy_preflight,
    validate_rollback_paths,
)


def test_rollback_boundary_blocks_taskdb_and_userdata():
    check = validate_rollback_paths(
        [
            "~/.bach/bach.db",
            "data/skill_sources.json",
            "user/profile.json",
            "../outside.txt",
            "system/gui/kit_manifest.json",
        ]
    )
    assert check["ok"] is False
    assert check["allowed_paths"] == ["system/gui/kit_manifest.json"]
    reasons = {item["path"]: item["reason"] for item in check["rejected_paths"]}
    assert reasons["~/.bach/bach.db"] == "protected_taskdb_or_user_data"
    assert reasons["data/skill_sources.json"] == "protected_taskdb_or_user_data"
    assert reasons["user/profile.json"] == "protected_taskdb_or_user_data"
    assert reasons["../outside.txt"] == "path_traversal_or_empty"


def test_deploy_preflight_receipt_and_artifact(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ELLMOS_SYSTEM_GUI_DIST", raising=False)
    out_file = tmp_path / "preflight_receipt.json"
    receipt = run_deploy_preflight(require_clean_git=False, artifact_output=out_file)
    assert receipt["schema"] == PREFLIGHT_SCHEMA
    assert receipt["preflight_ok"] is True
    assert receipt["gui_dist_required"] is False
    assert receipt["installed_dist"]["reason_code"] == "source_only"
    assert receipt["pin_parity"]["pins_identical"] is True
    assert receipt["rollback_boundary"]["taskdb_and_userdata_excluded"] is True
    assert receipt["scope_boundary"]["preflight_replaces_worker_acceptance"] is False
    assert receipt["scope_boundary"]["preflight_replaces_browser_acceptance"] is False
    assert receipt["scope_boundary"]["preflight_replaces_tray_acceptance"] is False
    assert out_file.is_file()


@pytest.mark.parametrize("failed_step", ["rev-parse", "status"])
def test_preflight_rejects_failed_git_commands(monkeypatch, failed_step):
    def run_git(args, *, check=False, **kwargs):
        stdout = "a" * 40 + "\n" if args[1] == "rev-parse" else ""
        result = subprocess.CompletedProcess(args, 1 if args[1] == failed_step else 0, stdout)
        if check:
            result.check_returncode()
        return result

    monkeypatch.delenv("ELLMOS_SYSTEM_GUI_DIST", raising=False)
    monkeypatch.setattr(subprocess, "run", run_git)

    for require_clean in (False, True):
        receipt = run_deploy_preflight(require_clean_git=require_clean)
        assert receipt["git_state"]["clean_worktree"] is False
        assert receipt["preflight_ok"] is False


def test_installed_gui_missing_and_wrong_commit_fail_preflight(tmp_path, monkeypatch):
    monkeypatch.delenv('ELLMOS_SYSTEM_GUI_DIST', raising=False)
    missing = run_deploy_preflight(gui_dist=tmp_path / 'missing')
    assert missing['preflight_ok'] is False
    assert missing['installed_dist']['reason_code'] == 'dist_directory_missing'
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'dist-manifest.json').write_text(json.dumps({
        'schema': 'ellmos-system-gui.dist.v1',
        'source_commit': '0' * 40,
        'files': {'index.html': '0' * 64},
    }), encoding='utf-8')
    mismatch = run_deploy_preflight(gui_dist=dist)
    assert mismatch['preflight_ok'] is False
    assert mismatch['installed_dist']['reason_code'] == 'commit_mismatch'
    monkeypatch.setenv('ELLMOS_SYSTEM_GUI_DIST', str(dist))
    assert run_deploy_preflight()['preflight_ok'] is False


def test_preflight_cli_distinguishes_source_only_from_required_check(monkeypatch, capsys):
    monkeypatch.delenv("ELLMOS_SYSTEM_GUI_DIST", raising=False)

    assert main([]) == 0
    assert "ok=True | gui_dist=source_only" in capsys.readouterr().out

    assert main(["--require-gui-dist", "--json"]) == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["preflight_ok"] is False
    assert receipt["gui_dist_required"] is True
    assert receipt["installed_dist"]["checked"] is False
    assert receipt["installed_dist"]["reason_code"] == "source_only"


def test_required_preflight_checks_configured_gui_bytes(tmp_path, monkeypatch):
    page = tmp_path / "index.html"
    content = b"<!doctype html><title>Preflight test</title>"
    page.write_bytes(content)
    monkeypatch.delenv("ELLMOS_SYSTEM_GUI_DIST", raising=False)
    kit = gui_contract_service.get_pinned_kit_manifest()
    trusted_files = {"index.html": hashlib.sha256(content).hexdigest()}
    kit["files"] = trusted_files
    monkeypatch.setattr(gui_contract_service, "get_pinned_kit_manifest", lambda _: kit)
    (tmp_path / "dist-manifest.json").write_text(json.dumps({
        "schema": "ellmos-system-gui.dist.v1",
        "source_commit": kit["pinned_source_commit"],
        "files": trusted_files,
    }), encoding="utf-8")
    monkeypatch.setenv("ELLMOS_SYSTEM_GUI_DIST", str(tmp_path))

    receipt = run_deploy_preflight(require_gui_dist=True)
    assert receipt["preflight_ok"] is True
    assert receipt["installed_dist"]["verified"] is True

    kit["files"] = {"index.html": "0" * 64}
    receipt = run_deploy_preflight(require_gui_dist=True)
    assert receipt["preflight_ok"] is False
    assert receipt["installed_dist"]["reason_code"] == "pinned_file_map_mismatch"

    kit["files"] = {}
    receipt = run_deploy_preflight(require_gui_dist=True)
    assert receipt["preflight_ok"] is False
    assert receipt["installed_dist"]["reason_code"] == "pinned_file_map_unavailable"

    kit["files"] = trusted_files
    page.write_bytes(b"Changed after manifest generation")
    receipt = run_deploy_preflight(require_gui_dist=True)
    assert receipt["preflight_ok"] is False
    assert receipt["installed_dist"]["reason_code"] == "integrity_mismatch"
