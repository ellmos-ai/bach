# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Untrusted module names must never resolve outside .MODULES (install and rollback)."""

import json
import zipfile
from pathlib import Path

import pytest

from hub.modules import ModulesHandler, _safe_module_dir


def _handler(tmp_path: Path) -> ModulesHandler:
    handler = ModulesHandler(Path(__file__).parent.parent)
    modules_dir = tmp_path / ".MODULES"
    modules_dir.mkdir()
    handler.modules_dir = modules_dir
    return handler


def _module_zip(tmp_path: Path, name: str) -> Path:
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("mod/manifest.json", json.dumps({"name": name, "version": "1.0.0"}))
    return archive


@pytest.mark.parametrize("name", ["cache", "db_sync_adapter", "my-mod.v2"])
def test_plain_names_are_accepted(tmp_path: Path, name: str):
    assert _safe_module_dir(tmp_path, name) == tmp_path / name


@pytest.mark.parametrize("name", ["..", "../victim", "a/b", "a\\b", "", ".hidden", None, 7])
def test_unsafe_names_are_rejected(tmp_path: Path, name):
    assert _safe_module_dir(tmp_path, name) is None


def test_install_refuses_absolute_manifest_name(tmp_path: Path):
    handler = _handler(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("x", encoding="utf-8")

    ok, msg = handler._install_module(str(_module_zip(tmp_path, str(victim))), skip_tests=True)

    assert not ok
    assert "Ungültiger Modulname" in msg
    assert (victim / "keep.txt").is_file()


def test_install_refuses_traversal_manifest_name(tmp_path: Path):
    handler = _handler(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("x", encoding="utf-8")

    ok, msg = handler._install_module(str(_module_zip(tmp_path, "../victim")), skip_tests=True)

    assert not ok
    assert "Ungültiger Modulname" in msg
    assert (victim / "keep.txt").is_file()


def test_rollback_refuses_traversal_name(tmp_path: Path):
    handler = _handler(tmp_path)
    backup = handler.modules_dir / ".backup" / ".._1"
    backup.mkdir(parents=True)

    ok, msg = handler._rollback_module("..")

    assert not ok
    assert "Ungültiger Modulname" in msg
    assert (tmp_path / ".MODULES").is_dir()
