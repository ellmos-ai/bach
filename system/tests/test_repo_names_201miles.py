# SPDX-License-Identifier: MIT
"""BACH and the repositories it pins move to open201miles: both names work, no third one does."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hub import worker_git
from hub._services import repo_names
from hub._services import worker_github_review as review
from hub._services.chat import worker_repo_registry as registry

OLD, NEW = "ellmos-ai/bach", "open201miles/mile200"


def test_names_new_first_and_nothing_else():
    assert repo_names.names(OLD) == repo_names.names(NEW) == (NEW, OLD)
    assert repo_names.names("ellmos-ai/open-ocean") == ("open201miles/201miles-adaptive-installer", "ellmos-ai/open-ocean")
    assert repo_names.names("open201miles/201miles-adaptive-installer") == repo_names.names("ellmos-ai/open-ocean")
    for new, old in repo_names.MOVED.items():
        assert new != old, "an entry that maps a name to itself drops the old-name fallback"
    assert repo_names.names("open201miles/skills") == ("open201miles/skills",)
    assert repo_names.same(NEW, OLD) and repo_names.same("Ellmos-AI/Bach", NEW)
    assert not repo_names.same("open201miles/bach", OLD)
    assert not repo_names.same("ellmos-ai/open-ocean", OLD)


@pytest.mark.parametrize("registered, expected", [
    ({OLD}, OLD),                        # registry still carries the old key: fallback
    ({OLD, NEW}, NEW),                   # new name first
    ({NEW}, NEW),
    ({"open201miles/skills"}, "open201miles/skills"),  # a single other repository stays the default as before
])
def test_default_repository_prefers_the_new_name(monkeypatch, registered, expected):
    monkeypatch.delenv("BACH_DEFAULT_TASK_REPOSITORY", raising=False)
    assert registry._resolve_default_repository({"repositories": {name: {} for name in registered}}) == expected


def test_explicit_and_configured_names_map_to_the_registered_key(monkeypatch, tmp_path):
    data = {"repositories": {OLD: {}, "open201miles/skills": {}}}
    assert registry._resolve_default_repository(data, explicit_repository=NEW) == OLD
    monkeypatch.setenv("BACH_DEFAULT_TASK_REPOSITORY", NEW)
    assert registry._resolve_default_repository(data) == OLD
    with pytest.raises(registry.RepositoryBindingError):
        registry._resolve_default_repository(data, explicit_repository="open201miles/bach")
    path = tmp_path / "registry.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(registry, "registry_path", lambda: path)
    monkeypatch.setattr(registry, "load_registry", lambda p: data)
    assert registry.validate_creatable_repository(NEW) == OLD
    with pytest.raises(registry.RepositoryBindingError):
        registry.validate_creatable_repository("open201miles/ocean-resources")


@pytest.mark.parametrize("origin", [
    "https://github.com/open201miles/mile200.git",
    "git@github.com:open201miles/mile200.git",
    "https://github.com/ellmos-ai/bach",
])
def test_clone_origin_may_name_either_address(origin):
    assert worker_git._canonical_public_origin(origin, OLD) == "https://github.com/ellmos-ai/bach"
    assert worker_git._canonical_public_origin(origin, NEW) == "https://github.com/open201miles/mile200"


@pytest.mark.parametrize("origin", [
    "https://github.com/open201miles/bach.git",
    "https://github.com/open201miles/201miles-adaptive-installer.git",
    "https://github.com/someone/mile200.git",
])
def test_clone_origin_refuses_a_third_name(origin):
    with pytest.raises(RuntimeError):
        worker_git._canonical_public_origin(origin, OLD)


def _api(monkeypatch, answers):
    """answers: URL -> payload, or an exception to raise (404 is a RuntimeError in _github_json)."""
    calls = []

    def fake(url):
        calls.append(url)
        answer = answers.get(url, RuntimeError("404"))
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(worker_git, "_github_json", fake)
    return calls


def _repo(full_name):
    return {"full_name": full_name, "private": False, "visibility": "public", "default_branch": "main"}


def test_after_the_move_the_old_key_accepts_the_redirected_answer(monkeypatch):
    api = "https://api.github.com/repos/"
    calls = _api(monkeypatch, {api + OLD: _repo(NEW), api + OLD + "/branches/main": {"name": "main", "commit": {"sha": "a" * 40}}})
    record = worker_git._public_default_branch_metadata(OLD, "main")
    assert record["repository"] == OLD and record["origin"] == "https://github.com/ellmos-ai/bach"
    assert record["source_sha"] == "a" * 40
    assert calls[0] == api + OLD


def test_before_the_move_the_new_key_falls_back_to_the_old_address(monkeypatch):
    api = "https://api.github.com/repos/"
    calls = _api(monkeypatch, {api + OLD: _repo(OLD), api + OLD + "/branches/main": {"name": "main", "commit": {"sha": "b" * 40}}})
    record = worker_git._public_default_branch_metadata(NEW, "main")
    assert record["repository"] == NEW and record["source_sha"] == "b" * 40
    assert calls[:2] == [api + NEW, api + OLD]


def test_a_foreign_full_name_stays_refused(monkeypatch):
    api = "https://api.github.com/repos/"
    _api(monkeypatch, {api + OLD: _repo("someone/bach"), api + OLD + "/branches/main": {"name": "main", "commit": {"sha": "c" * 40}}})
    with pytest.raises(RuntimeError):
        worker_git._public_default_branch_metadata(OLD, "main")


def test_no_address_answers_stays_refused(monkeypatch):
    _api(monkeypatch, {})
    with pytest.raises(RuntimeError):
        worker_git._public_default_branch_metadata(OLD, "main")


HEAD = "d" * 40
CONTRACT = {"schema": "bach.worker-github-review-contract.v1", "pull_url": "https://github.com/ellmos-ai/bach/pull/17",
            "required_checks": ["unit"], "min_approvals": 1, "require_merged": False}


def _observed(html_url, base):
    def observer(number):
        assert number == 17
        return {"pull": {"html_url": html_url, "head": {"sha": HEAD}, "base": {"repo": {"full_name": base}},
                         "user": {"login": "task-author"}, "draft": False, "state": "open"},
                "reviews": [{"id": 1, "submitted_at": "2026-12-06T10:00:00Z", "commit_id": HEAD,
                             "user": {"login": "reviewer"}, "author_association": "MEMBER", "state": "APPROVED"}],
                "checks": [{"head_sha": HEAD, "name": "unit", "conclusion": "success"}],
                "gate": {"reviewDecision": "APPROVED", "mergeStateStatus": "CLEAN"}}
    return observer


@pytest.mark.parametrize("html_url, base, status", [
    ("https://github.com/open201miles/mile200/pull/17", NEW, "verified"),     # old contract, moved repository
    ("https://github.com/ellmos-ai/bach/pull/17", OLD, "verified"),
    ("https://github.com/someone/bach/pull/17", OLD, "github_pr_not_current"),
    ("https://github.com/open201miles/mile200/pull/18", NEW, "github_pr_not_current"),
    ("https://github.com/open201miles/mile200/pull/17", "someone/mile200", "github_pr_not_current"),
])
def test_review_follows_the_move_and_nothing_else(html_url, base, status):
    result = review.observe_github_review(dict(CONTRACT), head_oid=HEAD, task_id=1, result_revision="r1",
                                          observer=_observed(html_url, base))
    assert result.get("status") == status or result.get("reason") == status


def test_contract_accepts_both_pull_urls_only():
    for url in ("https://github.com/open201miles/mile200/pull/3", "https://github.com/ellmos-ai/bach/pull/3"):
        review.canonical_contract({**CONTRACT, "pull_url": url})
    with pytest.raises(ValueError):
        review.canonical_contract({**CONTRACT, "pull_url": "https://github.com/open201miles/bach/pull/3"})


@pytest.mark.parametrize("live, ok", [(NEW, True), (OLD, True), ("someone/bach", False)])
def test_observer_talks_to_the_name_github_answers_with(monkeypatch, live, ok):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs["env"].get("GH_REPO")))
        args = argv[1:]
        if args == ["api", f"repos/{OLD}"]:
            out = {"full_name": live}
        elif args[:2] == ["api", f"repos/{live}/pulls/17"]:
            out = {"head": {"sha": HEAD}}
        elif args[0] == "api" and "/reviews" in args[1]:
            out = []
        elif args[0] == "api" and "/check-runs" in args[1]:
            out = {"total_count": 0, "check_runs": []}
        elif args[:2] == ["pr", "view"]:
            assert args[args.index("--repo") + 1] == live
            out = {"reviewDecision": "", "mergeStateStatus": "CLEAN"}
        else:
            raise AssertionError(argv)
        return SimpleNamespace(returncode=0, stdout=json.dumps(out))
    monkeypatch.setattr(review.subprocess, "run", run)
    if ok:
        review._public_observer(17)
        assert all(f"repos/{live}" in argv[2] or argv[1] == "pr" for argv, _ in calls[1:])
        assert {repo for _, repo in calls[1:]} == {live}
    else:
        with pytest.raises(ValueError):
            review._public_observer(17)
        assert len(calls) == 1


@pytest.mark.parametrize("url, admitted", [
    ("https://github.com/ellmos-ai/marblerun.git", True),
    ("https://github.com/open201miles/marblerun.git", True),
    ("https://github.com/open201miles/marblerun-fork.git", False),
    ("https://github.com/someone/marblerun.git", False),
])
def test_marblerun_provenance_follows_the_move(monkeypatch, url, admitted):
    from hub._services.chat import native_sequences as native
    record = {"url": url, "vcs_info": {"commit_id": native.MARBLERUN_COMMIT}}
    dist = SimpleNamespace(read_text=lambda _: json.dumps(record))
    monkeypatch.setattr(native.importlib.metadata, "distribution", lambda _: dist)
    monkeypatch.setattr(native.importlib, "import_module", lambda _: SimpleNamespace(EMBEDDED_SEQUENCE_API=1))
    if admitted:
        assert native.embedded_module().EMBEDDED_SEQUENCE_API == 1
    else:
        with pytest.raises(RuntimeError, match="gepinnten Modulrevision"):
            native.embedded_module()


@pytest.mark.parametrize("url, reason", [
    ("https://github.com/open201miles/policy-registry", "import_mismatch"),   # provenance passed
    ("https://github.com/open201miles/policy-registry.git", "import_mismatch"),
    ("https://github.com/open201miles/policy-registry-fork", "provenance_mismatch"),
    ("https://github.com/someone/policy-registry", "provenance_mismatch"),
])
def test_policy_registry_provenance_follows_the_move(monkeypatch, tmp_path, url, reason):
    from hub._services import policy_registry_adapter as adapter
    monkeypatch.setenv("BACH_POLICY_REGISTRY_ENABLED", "1")
    record = {"url": url, "vcs_info": {"vcs": "git", "commit_id": adapter.PIN}}
    dist = SimpleNamespace(version=adapter.VERSION, read_text=lambda _: json.dumps(record),
                           locate_file=lambda part: tmp_path / part)
    monkeypatch.setattr(adapter.metadata, "distribution", lambda _: dist)
    with pytest.raises(adapter.PolicyProviderUnavailable, match=reason):
        adapter._provider()
