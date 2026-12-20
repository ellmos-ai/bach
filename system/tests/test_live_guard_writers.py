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
from hub._services.chat import bach_tools, worker_write_guard as guard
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
    # Further subcommands that change the work tree, index, refs or worktrees.
    ("repo", "git reset --hard HEAD~1", None),
    ("repo", "git pull --ff-only", None),
    ("repo", "git switch -c other", None),
    ("repo", "git worktree add ../other", None),
    ("repo", "git clean -fdx", None),
    ("free", "git -C {repo} reset --hard", None),
    ("task", "git --work-tree={repo} clean -f", None),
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
    ("task", "git reset --hard HEAD"),
    ("repo", "git -C {task} pull --ff-only"),
    ("task", "git switch -c other"),
    ("repo", "git -C {task} clean -fd"),
    ("repo", "git worktree list"),  # read-only, as in run_bound_check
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


# (4) Bound workers mean task-tree paths (T-20261213-922813018).

def _refused(result) -> bool:
    return getattr(result, "_reason", None) in {"path_not_authorized", "write_path_denied"}


@pytest.fixture
def bound(live, monkeypatch):
    """A bound worker on live.task while the host process runs in the live folder.

    launchd starts the worker host with `cd ~/services/bach/system`
    (system/launchd/com.bach.telegram-bot.plist). worker_write_guard resolves a
    relative path in the task tree; its lease and lock seams are stubbed as in
    test_worker_write_guard.py.
    """
    monkeypatch.setattr(guard, "_fresh_lease", lambda *a, **k: None)
    monkeypatch.setattr(guard, "_paths", lambda *a, **k: (live.repo, live.task.parent))
    monkeypatch.setattr(guard, "_registered_tree", lambda *a, **k: live.task)
    monkeypatch.setattr(guard, "_fresh_locks", lambda *a, **k: None)
    host_cwd = live.repo / "system"
    host_cwd.mkdir()
    monkeypatch.chdir(host_cwd)
    binding = SimpleNamespace(task_id=1, assert_active=lambda: None)
    return lambda name, args: exec_tool(
        name, args, mode="full", worker_task_binding=binding, allowed_tools={name})


def test_bound_relative_paths_land_in_the_task_tree(live, bound):
    assert "Geschrieben:" in bound("write_file", {"path": "system/new.py", "content": "x = 1"})
    assert "Bearbeitet:" in bound("edit_file", {"path": "system/new.py", "old_text": "1", "new_text": "2"})
    assert "Ordner erstellt:" in bound("create_directory", {"path": "pkg"})
    assert "Kopiert:" in bound("copy_file", {"source": "system/new.py", "destination": "pkg/copy.py"})
    assert "Verschoben:" in bound("move_file", {"source": "pkg/copy.py", "destination": "pkg/moved.py"})
    assert (live.task / "system" / "new.py").read_text(encoding="utf-8") == "x = 2"
    assert (live.task / "pkg" / "moved.py").exists() and not (live.task / "pkg" / "copy.py").exists()
    assert not any((live.repo / "system").iterdir()) and not (live.repo / "pkg").exists()


@pytest.mark.parametrize("name,args", [
    ("write_file", {"path": "{repo}/evil.py", "content": "x"}),
    ("create_directory", {"path": "{repo}/evil"}),
    ("copy_file", {"source": "a.txt", "destination": "{repo}/evil"}),
])
def test_bound_absolute_live_path_stays_blocked(live, bound, name, args):
    (live.task / "a.txt").write_text("a", encoding="utf-8")
    args = {key: value.format(repo=live.repo) for key, value in args.items()}
    assert _refused(bound(name, args))
    assert not (live.repo / "evil.py").exists() and not (live.repo / "evil").exists()


def test_bound_task_tree_inside_the_live_folder_is_blocked(live, bound, monkeypatch):
    """The guard still checks the resolved task-tree path, not only the confinement."""
    tree = live.repo / "tree"
    tree.mkdir()
    (tree / "a.txt").write_text("a", encoding="utf-8")
    monkeypatch.setattr(guard, "_registered_tree", lambda *a, **k: tree)
    assert _refused(bound("write_file", {"path": "b.py", "content": "x"}))
    assert _refused(bound("edit_file", {"path": "a.txt", "old_text": "a", "new_text": "b"}))
    assert _refused(bound("create_directory", {"path": "d"}))
    assert _refused(bound("copy_file", {"source": "a.txt", "destination": "c.txt"}))
    assert _refused(bound("move_file", {"source": "a.txt", "destination": "c.txt"}))
    assert sorted(p.name for p in tree.iterdir()) == ["a.txt"]
    assert (tree / "a.txt").read_text(encoding="utf-8") == "a"


@pytest.mark.parametrize("name,args", [
    ("write_file", {"path": "evil.py", "content": "x"}),
    ("edit_file", {"path": "a.txt", "old_text": "a", "new_text": "b"}),
    ("create_directory", {"path": "evil"}),
])
def test_unbound_relative_path_in_the_live_cwd_stays_blocked(live, monkeypatch, name, args):
    monkeypatch.chdir(live.repo)
    (live.repo / "a.txt").write_text("a", encoding="utf-8")
    assert _refused(exec_tool(name, args, mode="full"))
    assert not (live.repo / "evil.py").exists() and not (live.repo / "evil").exists()
    assert (live.repo / "a.txt").read_text(encoding="utf-8") == "a"
