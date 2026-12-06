"""The preview shows a task bound to a public source commit behind the live HEAD (05.12.2026)."""
import subprocess
import time
from types import SimpleNamespace

import pytest

from hub import worker_git
from hub._services.chat import worker_repo_registry
from hub._services.chat import worker_selection_preview as preview

VERSION = "a" * 64


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class Authority:
    mode = "local"

    def __init__(self, ids):
        self.tasks = [{"id": i, "task_version": VERSION, "status": "pending", "assigned_to": "BACH"} for i in ids]

    def task_candidates(self, **kwargs):
        return {"tasks": self.tasks, "total": len(self.tasks), "offset": 0, "has_more": False}

    def read(self, task_id):
        return SimpleNamespace(task_version=VERSION, leased=False)


def live_repo(tmp_path, monkeypatch, *, origin="https://github.com/ellmos-ai/bach"):
    repo = tmp_path / "live"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "commit", "-q", "--allow-empty", "-m", "old")
    old = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "-q", "--allow-empty", "-m", "live")
    live = git(repo, "rev-parse", "HEAD")
    git(repo, "remote", "add", "origin", origin)
    registry = {"schema": "x", "repositories": {"ellmos-ai/bach": {
        "origin": "https://github.com/ellmos-ai/bach", "default_branch": "main", "visibility": "public"}},
        "tasks": {"1": {"repository": "ellmos-ai/bach", "source_sha": old},
                  "2": {"repository": "ellmos-ai/bach", "source_sha": live},
                  "4": {"repository": "ellmos-ai/bach", "source_sha": "f" * 40}}}
    monkeypatch.setattr(worker_repo_registry, "load_registry", lambda *a, **k: registry)
    monkeypatch.setattr(worker_git, "get_live_repo_root", lambda: repo)


def observed(result):
    return {item["task_id"]: item["observations"] for item in result["items"]}


def run(ids):
    return preview.preview_worker_selection(Authority(ids), {"id": "our-slot"}, configuration_version=VERSION,
                                            execution_profile_version=VERSION)


def test_only_a_task_bound_behind_the_live_head_is_marked(tmp_path, monkeypatch):
    live_repo(tmp_path, monkeypatch)
    result = run([1, 2, 3, 4])
    # 1: ancestor of live HEAD; 2: equal; 3: unbound; 4: unknown commit -> not comparable.
    assert observed(result) == {1: ["basis_behind_live"], 2: [], 3: [], 4: []}
    assert result["reason_counts"].get("basis_behind_live") == 1
    projected = preview.project_selection_preview(result, "our-slot")
    assert projected is not None and projected["items"][0]["observations"] == ["basis_behind_live"]


def test_a_live_checkout_of_another_repository_marks_nothing(tmp_path, monkeypatch):
    live_repo(tmp_path, monkeypatch, origin="https://github.com/someone-else/fork")
    assert observed(run([1, 2])) == {1: [], 2: []}


def test_missing_registry_is_only_an_unanswered_observation(monkeypatch):
    def absent(*_a, **_k):
        raise worker_repo_registry.RepositoryBindingError("absent")
    monkeypatch.setattr(worker_repo_registry, "load_registry", absent)
    assert observed(run([1])) == {1: []}


@pytest.mark.parametrize("registry", [
    None,
    {"repositories": {}, "tasks": [{"repository": "ellmos-ai/bach"}]},
    {"repositories": {"ellmos-ai/bach": {"origin": "https://github.com/ellmos-ai/bach"}},
     "tasks": {"1": {"repository": "ellmos-ai/bach"}}},
])
def test_malformed_registry_never_breaks_the_preview(tmp_path, monkeypatch, registry):
    """load_registry validates strictly; a changed or mocked one stays a mere observation."""
    live_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(worker_repo_registry, "load_registry", lambda *a, **k: registry)
    assert observed(run([1])) == {1: []}


@pytest.mark.parametrize("hanging", ["every git read", "merge-base"])
def test_a_hanging_git_stays_inside_the_preview_budget(tmp_path, monkeypatch, hanging):
    """A git that never answers is killed at the observation's share; the preview still answers."""
    live_repo(tmp_path, monkeypatch)
    real_run = subprocess.run
    waited = []

    def git_that_hangs(argv, *args, timeout=None, **kwargs):
        if argv[0] == "git" and (hanging == "every git read" or argv[1] == "merge-base"):
            assert timeout is not None  # unbounded, a real hang would block the preview
            time.sleep(timeout)  # what subprocess.run does before it kills the child
            waited.append(timeout)
            raise subprocess.TimeoutExpired(argv, timeout)
        return real_run(argv, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(subprocess, "run", git_that_hangs)
    began = time.monotonic()
    # Task 1 is behind the live HEAD; unanswered, it stays unmarked instead of failing.
    assert observed(run([1, 4])) == {1: [], 4: []}
    assert time.monotonic() - began < preview.PREVIEW_SECONDS
    assert waited and sum(waited) <= preview.GIT_OBSERVATION_SECONDS + 0.05
