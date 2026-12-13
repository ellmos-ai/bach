"""Live guard on every worker write path (T-20261213-958718200).

Extends bach#925: move_file, copy_file, create_directory, recycle and the Git
check of execute_command ask ``hub.worker_git.is_live_path_blocked`` like
write_file/edit_file; ``bach_tools._is_under`` (read allowlist, secret checks)
uses the same folder identity. Runs on Linux and macOS in the Bound worker Git
job; no case is skipped there.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from hub import bach_paths, worker_git
from hub._services.chat import bach_tools
from hub._services.chat.bach_tools import exec_tool
from system.tests.test_worker_repo_root_switch import (  # noqa: F401 - fixture
    SWITCH, _link, _other_spelling, _same_folder, pinned_export,
)


def _denied(result) -> bool:
    return getattr(result, "_reason", None) == "path_not_authorized"


@pytest.fixture
def live(pinned_export, monkeypatch):
    """`repo` is live, `free` is not; both lie in the BACH_ROOT of the unbound file tools."""
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    root = pinned_export.repo.parent
    monkeypatch.setattr(bach_paths, "BACH_ROOT", root)
    free = root / "free"
    free.mkdir()
    task = pinned_export.worktrees / "task-1"
    task.mkdir()
    return SimpleNamespace(repo=pinned_export.repo, free=free, task=task, root=root)


# (1) File tools: the folder that changes is checked.

def test_move_checks_source_and_destination(live):
    inside = live.repo / "a.txt"
    inside.write_text("live", encoding="utf-8")
    outside = live.free / "b.txt"
    outside.write_text("free", encoding="utf-8")
    assert _denied(exec_tool("move_file", {
        "source": str(inside), "destination": str(live.free / "out.txt")}, mode="full"))
    assert _denied(exec_tool("move_file", {
        "source": str(outside), "destination": str(live.repo / "in.txt")}, mode="full"))
    assert inside.exists() and outside.exists() and not (live.repo / "in.txt").exists()
    assert "Verschoben:" in exec_tool("move_file", {
        "source": str(outside), "destination": str(live.free / "c.txt")}, mode="full")


def test_copy_checks_only_the_destination(live):
    inside = live.repo / "a.txt"
    inside.write_text("live", encoding="utf-8")
    assert "Kopiert:" in exec_tool("copy_file", {
        "source": str(inside), "destination": str(live.free / "copy.txt")}, mode="full")
    assert _denied(exec_tool("copy_file", {
        "source": str(live.free / "copy.txt"), "destination": str(live.repo / "back.txt")}, mode="full"))
    assert not (live.repo / "back.txt").exists()


def test_create_directory_in_the_live_folder_is_blocked(live):
    assert _denied(exec_tool("create_directory", {"path": str(live.repo / "new")}, mode="full"))
    assert not (live.repo / "new").exists()
    assert "Ordner erstellt:" in exec_tool("create_directory", {"path": str(live.free / "new")}, mode="full")


def test_recycle_from_the_live_folder_is_blocked(live, monkeypatch):
    home = live.root / "home"
    (home / ".Trash").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    inside = live.repo / "a.txt"
    inside.write_text("live", encoding="utf-8")
    assert _denied(exec_tool("recycle", {"path": str(inside)}, mode="full"))
    assert inside.exists()
    outside = live.free / "b.txt"
    outside.write_text("free", encoding="utf-8")
    assert "In Papierkorb verschoben:" in exec_tool("recycle", {"path": str(outside)}, mode="full")


def test_unbound_copy_and_move_need_the_override_when_bach_root_is_live(live, monkeypatch):
    """Production shape: the unbound BACH_ROOT is the live folder itself."""
    monkeypatch.setattr(bach_paths, "BACH_ROOT", live.repo)
    source = live.repo / "user" / "a.txt"
    source.parent.mkdir()
    source.write_text("x", encoding="utf-8")
    copy = {"source": str(source), "destination": str(live.repo / "user" / "b.txt")}
    assert _denied(exec_tool("copy_file", copy, mode="full"))
    assert _denied(exec_tool("move_file", copy, mode="full"))
    monkeypatch.setenv("BACH_ALLOW_LIVE_WRITE", "1")
    assert "Kopiert:" in exec_tool("copy_file", copy, mode="full")


# (2) execute_command: the folder Git writes to, not words in the command.

@pytest.fixture
def ran(monkeypatch):
    calls = []
    monkeypatch.setattr(bach_tools, "run_shell_restricted", lambda cmd, *a, **k: calls.append(cmd) or "ok")
    return calls


@pytest.mark.parametrize("where,command,cwd", [
    ("repo", "git commit -m task-1", None),  # the old "task-" exemption
    ("repo", "git commit -m bach-worktrees", None),  # the old "bach-worktrees" exemption
    ("free", "git -C {repo} commit -m x", None),  # -C hid the subcommand from the text check
    ("repo", "git commit -m x", "{task}"),  # unbound commands run in the process cwd
    ("task", "git --git-dir={repo}/.git commit -m x", None),
])
def test_git_mutation_in_the_live_folder_is_blocked(live, ran, monkeypatch, where, command, cwd):
    monkeypatch.chdir(getattr(live, where))
    args = {"command": command.format(repo=live.repo, task=live.task)}
    if cwd:
        args["cwd"] = cwd.format(task=live.task)
    assert _denied(exec_tool("execute_command", args, mode="full"))
    assert ran == []


@pytest.mark.parametrize("where,command", [
    ("repo", "git -C {task} commit -m task-1"),  # what the exemption was for
    ("repo", "git -C {task} push origin HEAD"),
    ("task", "git commit -m x"),
    ("repo", "git status"),
])
def test_git_in_the_task_tree_still_runs(live, ran, monkeypatch, where, command):
    monkeypatch.chdir(getattr(live, where))
    command = command.format(task=live.task)
    assert exec_tool("execute_command", {"command": command}, mode="full") == "ok"
    assert ran == [command]


# (3) bach_tools._is_under follows folders, not spellings.

@pytest.fixture
def home(tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    (home / ".config" / "bach").mkdir(parents=True)
    (home / ".config" / "bach" / "bot.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.delenv("BACH_SECRETS_FILE", raising=False)
    return home


def test_secret_folder_in_other_spelling(home):
    config = home / ".config"
    secret = config / "bach"
    variant = _other_spelling(secret)
    variant.mkdir(exist_ok=True)  # case-sensitive (Linux): an unrelated folder
    folded = _same_folder(secret, variant)  # APFS, NTFS: the secret folder itself
    assert bach_tools._is_secret_path(variant / "bot.json") is folded
    config_variant = _other_spelling(config)
    config_variant.mkdir(exist_ok=True)
    assert bach_tools._contains_secret_location(config_variant) is _same_folder(config, config_variant)


def test_secret_folder_alias_that_resolve_keeps(home):
    """macOS firmlink /System/Volumes/Data/<path>; elsewhere a link."""
    secret = home / ".config" / "bach"
    alias = Path("/System/Volumes/Data" + secret.as_posix())
    if not (alias.is_dir() and _same_folder(secret, alias)):
        alias = home.parent / "alias"
        _link(alias, secret)
    assert bach_tools._is_secret_path(alias / "bot.json")


def test_unclear_identity_is_a_secret_and_not_readable(home, monkeypatch):
    other = home.parent / "elsewhere"
    other.mkdir()
    target = other / "x.txt"
    assert not bach_tools._is_secret_path(target)
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if os.fspath(path).startswith(str(other)):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    assert bach_tools._is_secret_path(target)
    assert bach_tools._is_under(target, home)  # secret checks: unclear counts as inside
    assert not bach_tools._is_under(target, home, unclear=False)  # read allowlist: not allowed


def test_patterns_stay_usable_in_safe_shell(home, monkeypatch):
    """Windows rejects `*` and `?` in names (WinError 123); such a path cannot exist."""
    monkeypatch.chdir(home.parent)
    assert not bach_tools._is_secret_path(Path("*.py"))
    assert bach_tools.check_safe_shell_args(["grep", "-r", "a?b", "."]) is None


# Inode 0 (review of bach#925): a live folder without a file id blocks everything.

def test_live_guard_blocks_when_the_live_folder_has_no_inode(pinned_export, monkeypatch):
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    elsewhere = pinned_export.tmp / "elsewhere" / "x.py"
    assert worker_git.is_live_path_blocked(elsewhere) is None
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if os.fspath(path) == str(pinned_export.repo):
            return os.stat_result((info.st_mode, 0, *info[2:]))
        return info

    monkeypatch.setattr(os, "stat", stat)
    assert worker_git.is_live_path_blocked(elsewhere)
