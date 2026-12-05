# -*- coding: utf-8 -*-
"""TDD tests for B1 (T-20261122-370920224): data-leak prevention, public WIP/rescue push gate, and provenance trailers."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=check,
        timeout=30,
    )


class TestGitignoreHardening:
    @pytest.mark.parametrize(
        "path",
        [
            "data/bach.db",
            "subdir/user.sqlite3",
            "subdir/cache.sqlite-backup",
            "system/data/abo_export.csv",
            "reports/customer_export.csv",
            "exports/summary.md",
            "data/temp/msg_dump_1033_1197.txt",
            "TO-DECIDE-USER.txt",
            "notes/TO-DECIDE-AGENT.txt",
            "system/gui/server.py.bak",
            "system/gui/server.py.bak2",
            "config/inbox_config.json",
            r"system/C:\_Local_DEV\CREDENTIALS\umbruchmail\mails.db",
        ],
    )
    def test_gitignore_blocks_forbidden_runtime_data(self, path: str) -> None:
        res = _git(REPO_ROOT, "check-ignore", "--no-index", "-q", path, check=False)
        assert res.returncode == 0, f".gitignore did not ignore {path!r}"

    def test_gitignore_allows_explicit_test_fixture_csv(self) -> None:
        res = _git(
            REPO_ROOT,
            "check-ignore",
            "--no-index",
            "-q",
            "system/tests/fixtures/sample_budget.csv",
            check=False,
        )
        assert res.returncode != 0, "tests/fixtures/*.csv must remain allowed"


class TestPathSafetyFilter:
    def test_filter_blocks_forbidden_paths_and_allows_code_and_fixture_csv(self) -> None:
        from hub.worker_git import PathSafetyFilter

        flt = PathSafetyFilter()
        audit = flt.evaluate(
            [
                "system/hub/worker_git.py",
                "system/tests/fixtures/sample.csv",
                "reports/billing.csv",
                "local.db",
                "archive.sqlite3",
                "notes/TO-DECIDE-NEXT.txt",
                "system/gui/server.py.bak2",
                "nested/inbox_config.json",
                "exports/daily.md",
                "tmp/chat_dump.json",
                "system/C:bad_path.txt",
                r"system\backslash_name.txt",
            ],
            repo_visibility=None,  # unknown -> fail-closed public
        )
        assert audit["allowed"] is False
        assert audit["fail_closed_public"] is True
        assert sorted(audit["safe_paths"]) == [
            "system/hub/worker_git.py",
            "system/tests/fixtures/sample.csv",
        ]
        assert set(audit["blocked_paths"]) == {
            "reports/billing.csv",
            "local.db",
            "archive.sqlite3",
            "notes/TO-DECIDE-NEXT.txt",
            "system/gui/server.py.bak2",
            "nested/inbox_config.json",
            "exports/daily.md",
            "tmp/chat_dump.json",
            "system/C:bad_path.txt",
            r"system\backslash_name.txt",
        }
        assert len(audit["reasons"]) == len(audit["blocked_paths"])

    def test_stage_task_changes_rejects_csv_outside_fixtures(self, tmp_path: Path) -> None:
        from hub.worker_git import stage_task_changes

        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "Test")
        (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "ok.py")
        _git(repo, "commit", "-q", "-m", "init")

        (repo / "reports").mkdir()
        (repo / "reports" / "export.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        err = stage_task_changes(repo)
        assert err is not None
        assert "reports/export.csv" in err
        assert _git(repo, "diff", "--cached", "--name-only").stdout.strip() == ""

    def test_stage_task_changes_allows_fixture_csv(self, tmp_path: Path) -> None:
        from hub.worker_git import stage_task_changes

        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "Test")
        (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "ok.py")
        _git(repo, "commit", "-q", "-m", "init")

        fixture = repo / "system" / "tests" / "fixtures" / "sample.csv"
        fixture.parent.mkdir(parents=True)
        fixture.write_text("col1,col2\n1,2\n", encoding="utf-8")
        err = stage_task_changes(repo)
        assert err is None
        assert "system/tests/fixtures/sample.csv" in _git(repo, "diff", "--cached", "--name-only").stdout


class TestPublicWipAndRescuePushGate:
    @pytest.mark.parametrize(
        "ref_name",
        [
            "archive/rescue/mac-live-wip-20261005",
            "rescue/mac-live-wip-20261005",
            "refs/tags/archive/rescue/demo",
            "refs/tags/rescue/demo",
            "refs/heads/rescue/demo",
            "refs/rescue/onedrive-2026-09-13/tags/v1",
            "HEAD:refs/tags/archive/test",
            "HEAD:rescue/wip-1",
        ],
    )
    def test_rejects_archive_and_rescue_refs_and_tags(self, ref_name: str) -> None:
        from hub.worker_git import validate_worker_push_target

        ok, reason = validate_worker_push_target(ref_name, is_wip=False, repo_visibility="private")
        assert ok is False
        assert "archive" in reason.lower() or "rescue" in reason.lower()

    @pytest.mark.parametrize("visibility", [None, "", "unknown", "public"])
    def test_rejects_wip_push_when_public_or_unknown_visibility(self, visibility: str | None) -> None:
        from hub.worker_git import validate_worker_push_target

        ok, reason = validate_worker_push_target("bach-task/42", is_wip=True, repo_visibility=visibility)
        assert ok is False
        assert "wip" in reason.lower()

    def test_allows_normal_task_branch_push(self) -> None:
        from hub.worker_git import validate_worker_push_target

        ok, reason = validate_worker_push_target("bach-task/42", is_wip=False, repo_visibility="public")
        assert ok is True
        assert reason == "ok"

    def test_finish_task_wip_never_pushes_even_with_push_true(self, tmp_path: Path, monkeypatch) -> None:
        from hub import worker_git
        from hub._services.chat import worker_write_guard

        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "Test")
        (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "a.py")
        _git(repo, "commit", "-q", "-m", "init")
        wt_root = tmp_path / "wt"
        wt_root.mkdir()
        wt = wt_root / "task-77"
        _git(repo, "worktree", "add", "-q", "-b", "bach-task/77", str(wt))
        (wt / "a.py").write_text("x = 2\n", encoding="utf-8")

        monkeypatch.setenv("BACH_ROOT", str(repo))
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(wt_root))
        monkeypatch.setattr(worker_git, "get_live_repo_root", lambda: repo)
        monkeypatch.setattr(worker_git, "get_worktrees_dir", lambda: wt_root)
        monkeypatch.setattr(worker_write_guard, "authorize_mutation", lambda b, tid, paths=(): (wt, None))

        from hub._services.chat import worker_repo_registry
        monkeypatch.setattr(worker_repo_registry, "registry_path", lambda: tmp_path / "missing_registry.json")

        recorded: list[tuple] = []

        class _FakeBinding:
            task_id = 77

            def assert_active(self) -> None:
                return None

            def record_worktree_result(self, tid, msg, **kw) -> None:
                recorded.append((tid, msg, kw))

        pushed_cmds: list[list[str]] = []
        real_run = subprocess.run

        def spy_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["git", "push"]:
                pushed_cmds.append(cmd)
            return real_run(cmd, **kwargs)

        monkeypatch.setattr(worker_git.subprocess, "run", spy_run)

        res = worker_git.finish_task(
            77,
            "Zwischenstand",
            is_wip=True,
            push=True,
            worker_task_binding=_FakeBinding(),
            require_task_binding=True,
        )
        assert res["success"] is True
        assert res["wip"] is True
        assert pushed_cmds == []
        # Commit must carry ellmos.github-provenance.v1 trailers
        commit_body = _git(wt, "log", "-1", "--format=%B").stdout
        ok, missing = worker_git.validate_commit_provenance(commit_body)
        assert ok is True, f"missing trailers: {missing}\n{commit_body}"


class TestWorkerProvenanceTrailers:
    def test_append_and_validate_provenance_trailers(self) -> None:
        from hub.worker_git import (
            PROVENANCE_SCHEMA,
            append_provenance_trailers,
            validate_commit_provenance,
        )

        assert PROVENANCE_SCHEMA == "ellmos.github-provenance.v1"
        env = {
            "ELLMOS_AGENT_ACTOR": "w6-n1@WORKSTATION-LG",
            "ELLMOS_AGENT_MODEL": "gemini-4-neon-high",
            "ELLMOS_AGENT_SESSION": "sess-1234",
            "ELLMOS_AGENT_TASK": "T-20261122-370920224",
        }
        msg = append_provenance_trailers("[task 42] feat: guard staging", task_id=42, env=env)
        assert msg.splitlines()[0] == "[task 42] feat: guard staging"
        assert "Agent-Actor: w6-n1@WORKSTATION-LG" in msg
        assert "Agent-Model: gemini-4-neon-high" in msg
        assert "Agent-Session: sess-1234" in msg
        assert "Agent-Task: T-20261122-370920224" in msg

        ok, errors = validate_commit_provenance(msg)
        assert ok is True
        assert errors == []

        # Idempotent when called twice
        msg2 = append_provenance_trailers(msg, task_id=42, env=env)
        assert msg2.count("Agent-Actor:") == 1

    def test_validate_commit_provenance_rejects_missing_or_invalid_trailers(self) -> None:
        from hub.worker_git import validate_commit_provenance

        ok, errors = validate_commit_provenance("feat: plain commit without trailers")
        assert ok is False
        assert len(errors) == 4

        ok2, errors2 = validate_commit_provenance(
            "feat: bad actor\n\nAgent-Actor: anonymous\nAgent-Model: m\nAgent-Session: s\nAgent-Task: T-1"
        )
        assert ok2 is False
        assert any("Agent-Actor" in e for e in errors2)

    def test_auto_commit_embeds_all_four_provenance_trailers(self, tmp_path: Path, monkeypatch) -> None:
        from hub import worker_git

        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "Test")
        (repo / "base.txt").write_text("basis\n", encoding="utf-8")
        _git(repo, "add", "base.txt")
        _git(repo, "commit", "-q", "-m", "basis")

        wt_root = tmp_path / "worktrees"
        wt_root.mkdir()
        wt = wt_root / "task-88"
        _git(repo, "worktree", "add", "-q", "-b", "bach-task/88", str(wt))
        (wt / "feature.py").write_text("value = 1\n", encoding="utf-8")

        monkeypatch.setenv("BACH_WORKTREES_DIR", str(wt_root))
        monkeypatch.setenv("ELLMOS_AGENT_ACTOR", "bach-worker@WORKSTATION-LG")
        monkeypatch.setenv("ELLMOS_AGENT_MODEL", "gemini-4-neon-high")
        monkeypatch.setenv("ELLMOS_AGENT_SESSION", "sess-88")
        monkeypatch.setenv("ELLMOS_AGENT_TASK", "T-20261122-370920224")

        result = worker_git.auto_commit_task_worktree(88, db_path=tmp_path / "leer.db")
        assert result["committed"] is True, result
        body = _git(wt, "log", "-1", "--format=%B").stdout
        ok, errors = worker_git.validate_commit_provenance(body)
        assert ok is True, f"errors={errors}\n{body}"
        assert "Agent-Actor: bach-worker@WORKSTATION-LG" in body
        assert "Agent-Task: T-20261122-370920224" in body
