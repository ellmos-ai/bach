"""BACH_WORKER_REPO_ROOT: which Git repository is the workers' canonical repo.

Production shape under test: the control service runs from a pinned source
export (no ``.git``), while the workers' canonical repository is a separate
real clone. Without the switch the export itself is taken as the canonical
repository and every write order is refused by the physical twin check.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from hub import worker_git
from hub._services.chat import worker_write_guard as guard

SWITCH = "BACH_WORKER_REPO_ROOT"
_GIT = subprocess.run  # real Git; other tests patch worker_git.subprocess.run only


def _git(repo: Path, *args: str) -> None:
    _GIT(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


@pytest.fixture
def pinned_export(tmp_path, monkeypatch):
    export = (tmp_path / "export").resolve()
    code_file = export / "system" / "hub" / "worker_git.py"
    code_file.parent.mkdir(parents=True)
    code_file.write_text("", encoding="utf-8")
    repo = (tmp_path / "canonical").resolve()
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Test Author")
    _git(repo, "config", "user.email", "author@example.com")
    _git(repo, "remote", "add", "origin", "https://github.com/ellmos-ai/bach.git")
    worktrees = (tmp_path / "worktrees").resolve()
    worktrees.mkdir()
    monkeypatch.setattr(worker_git, "__file__", str(code_file))
    monkeypatch.delenv("BACH_ROOT", raising=False)
    monkeypatch.delenv(SWITCH, raising=False)
    monkeypatch.delenv("BACH_ALLOW_LIVE_WRITE", raising=False)
    monkeypatch.setenv("BACH_WORKTREES_DIR", str(worktrees))
    return SimpleNamespace(export=export, repo=repo, worktrees=worktrees, tmp=tmp_path)


@pytest.fixture
def lock_scan(monkeypatch, tmp_path):
    """Real ``_scan_locks`` over a fake scanner process.

    The fake mirrors the one fact that matters here: only a real Git
    repository has a confirmed physical twin (``ok``); a source export
    reports ``not-applicable``.
    """
    scanned = []

    def run(argv, **kwargs):
        path = Path(argv[argv.index("--check-dir") + 1])
        scanned.append(path)
        twin = "ok" if (path / ".git").exists() else "not-applicable"
        payload = {"checked": str(path), "locks": [], "twin_status": twin}
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload))

    monkeypatch.setattr(guard, "_scanner_path", lambda: tmp_path / "scanner.py")
    monkeypatch.setattr(guard, "_RUN", run)
    return scanned


# (a) Without the switch nothing changes.

def test_without_switch_root_is_the_code_location(pinned_export):
    assert worker_git.get_live_repo_root() == pinned_export.export


def test_without_switch_bach_root_still_selects_the_root(pinned_export, monkeypatch):
    monkeypatch.setenv("BACH_ROOT", str(pinned_export.repo))
    assert worker_git.get_live_repo_root() == pinned_export.repo


def test_without_switch_pinned_export_is_still_refused(pinned_export, lock_scan):
    with pytest.raises(guard.WorkerWriteGuardError, match="Twin"):
        guard._fresh_locks(pinned_export.export, pinned_export.worktrees, None)
    assert lock_scan == [pinned_export.export]


def test_without_switch_only_one_root_is_protected(pinned_export, monkeypatch):
    monkeypatch.setenv("BACH_ROOT", str(pinned_export.repo))
    assert worker_git.is_live_path_blocked(pinned_export.repo / "x.py")
    # Existing behaviour: with BACH_ROOT set, the code location is not extra protected.
    assert worker_git.is_live_path_blocked(pinned_export.export / "x.py") is None


# (b) With the switch the repository is canonical and the failing checks pass.

def test_switch_selects_the_repo(pinned_export, monkeypatch):
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    assert worker_git.get_live_repo_root() == pinned_export.repo


def test_switch_expands_home_like_the_other_roots(pinned_export, monkeypatch):
    monkeypatch.setenv("HOME", str(pinned_export.tmp))
    monkeypatch.setenv("USERPROFILE", str(pinned_export.tmp))
    monkeypatch.setenv(SWITCH, "~/canonical")
    assert worker_git.get_live_repo_root() == pinned_export.repo


def test_switch_lets_twin_and_lock_check_pass(pinned_export, lock_scan, monkeypatch):
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    repo, worktrees = guard._paths()
    assert repo == pinned_export.repo
    guard._fresh_locks(repo, worktrees, None)
    assert lock_scan[0] == pinned_export.repo  # canonical twin check ran on the repo
    assert pinned_export.export not in lock_scan  # never on the export


def test_switch_lets_commit_identity_come_from_the_repo(pinned_export, monkeypatch):
    with pytest.raises(RuntimeError, match="Autorquelle"):
        worker_git._trusted_commit_identity("ellmos-ai/bach")
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    assert worker_git._trusted_commit_identity("ellmos-ai/bach") == {
        "user.name": "Test Author", "user.email": "author@example.com"}


# (b') Precedence: the switch wins over BACH_ROOT; BACH_ROOT keeps its other readers.

def test_switch_wins_over_bach_root(pinned_export, monkeypatch):
    other = pinned_export.tmp / "other"
    other.mkdir()
    monkeypatch.setenv("BACH_ROOT", str(other))
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    assert worker_git.get_live_repo_root() == pinned_export.repo
    assert os.environ["BACH_ROOT"] == str(other)  # untouched for its other readers


# (c) An unusable switch closes; it never falls back to the code location.

@pytest.mark.parametrize("kind", ["empty", "blank", "relative", "missing", "file", "link"])
def test_unusable_switch_fails_closed(pinned_export, lock_scan, monkeypatch, kind):
    if kind == "empty":
        value = ""
    elif kind == "blank":
        value = "   "
    elif kind == "relative":
        value = "canonical"
    elif kind == "missing":
        value = str(pinned_export.tmp / "does-not-exist")
    elif kind == "file":
        file = pinned_export.tmp / "a-file"
        file.write_text("x", encoding="utf-8")
        value = str(file)
    else:
        link = pinned_export.tmp / "a-link"
        try:
            link.symlink_to(pinned_export.repo, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("Symlink creation is unavailable")
        value = str(link)
    monkeypatch.setenv(SWITCH, value)
    monkeypatch.setenv("BACH_ROOT", str(pinned_export.repo))  # a valid fallback must not rescue it
    with pytest.raises(RuntimeError, match=SWITCH):
        worker_git.get_live_repo_root()
    with pytest.raises(RuntimeError, match=SWITCH):
        guard._fresh_locks(pinned_export.repo, pinned_export.worktrees, None)
    with pytest.raises(RuntimeError, match=SWITCH):
        worker_git._trusted_commit_identity("ellmos-ai/bach")
    assert lock_scan == []  # nothing was scanned instead
    # The write guard blocks, it does not raise into the tool call.
    assert SWITCH in worker_git.is_live_path_blocked(pinned_export.repo / "x.py")
    assert SWITCH in worker_git.is_live_path_blocked(pinned_export.export / "x.py")


# (d) The live write guard locks both folders.

def test_live_write_guard_blocks_repo_and_running_code(pinned_export, monkeypatch):
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    assert worker_git.is_live_path_blocked(pinned_export.repo / "system" / "x.py")
    assert worker_git.is_live_path_blocked(pinned_export.export / "system" / "x.py")
    assert worker_git.is_live_path_blocked(pinned_export.worktrees / "task-1" / "x.py") is None
    assert worker_git.is_live_path_blocked(pinned_export.tmp / "elsewhere" / "x.py") is None


def test_live_write_guard_also_blocks_bach_root_when_switch_is_set(pinned_export, monkeypatch):
    data_root = pinned_export.tmp / "data-root"
    data_root.mkdir()
    monkeypatch.setenv("BACH_ROOT", str(data_root))
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    for root in (pinned_export.repo, pinned_export.export, data_root):
        assert worker_git.is_live_path_blocked(root / "x.py"), root


def test_live_write_override_still_works_with_switch(pinned_export, monkeypatch):
    monkeypatch.setenv(SWITCH, str(pinned_export.repo))
    monkeypatch.setenv("BACH_ALLOW_LIVE_WRITE", "1")
    assert worker_git.is_live_path_blocked(pinned_export.repo / "x.py") is None
