# -*- coding: utf-8 -*-
"""Tests für das sichere Aufräumen abgeschlossener Task-Worktrees und GC (Task #2227)."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import subprocess
import threading

import pytest

from hub.worker_git import (
    cleanup_completed_task_worktree,
    cleanup_task_worktree,
    gc_completed_task_worktrees,
    inspect_task_worktree_cleanup,
    reconcile_github_pr_task_state,
    start_task_worktree,
)


class TestCompletedWorktreeCleanupAndGC:
    @staticmethod
    def _init_repo(tmp_path: Path) -> tuple[Path, Path]:
        fake_repo = tmp_path / "repo"
        fake_repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=str(fake_repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(fake_repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(fake_repo), check=True)
        (fake_repo / "README.md").write_text("# Hello\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(fake_repo), check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=str(fake_repo), check=True, capture_output=True)
        main_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(fake_repo), check=True, capture_output=True, text=True
        ).stdout.strip()
        subprocess.run(
            ["git", "update-ref", "refs/remotes/origin/main", main_sha],
            cwd=str(fake_repo), check=True, capture_output=True,
        )
        fake_worktrees = tmp_path / "worktrees"
        fake_worktrees.mkdir()
        return fake_repo, fake_worktrees

    @staticmethod
    def _init_db(tmp_path: Path):
        db_file = tmp_path / "cleanup_test.db"
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT,
                status TEXT DEFAULT 'pending',
                claimed_by TEXT,
                claim_id TEXT,
                claim_fence INTEGER DEFAULT 1,
                completed_at TEXT,
                result TEXT
            );
        """)
        conn.commit()
        return conn, db_file

    @staticmethod
    def _head_oid(worktree: Path) -> str:
        return subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=str(worktree), check=True, capture_output=True, text=True,
        ).stdout.strip()

    @staticmethod
    def _stub_read_result(monkeypatch, mapping: dict[int, dict]):
        from hub._services import task_result_service
        monkeypatch.setattr(
            task_result_service,
            "read_result",
            lambda conn, tid, **kw: mapping.get(
                int(tid),
                {"schema": "bach.task-result-readback.v1", "task_id": int(tid), "status": "done", "result": None},
            ),
        )

    @staticmethod
    def _accepted_readback(task_id: int, head_oid: str, *, accepted: bool = True, scope_avail: str = "recorded") -> dict:
        return {
            "schema": "bach.task-result-readback.v1",
            "task_id": task_id,
            "status": "done",
            "verified": True,
            "result": {
                "schema": "bach.worker-result.v1",
                "result_id": 100 + task_id,
                "task_id": task_id,
                "accepted": accepted,
                "reason": "accepted" if accepted else "awaiting_review",
                "scope": {
                    "schema": "bach.worker-scope-evidence.v1",
                    "availability": scope_avail,
                    "reason": "recorded" if scope_avail in {"recorded", "available"} else "scope_not_recorded",
                    "snapshot": {
                        "task_id": task_id,
                        "branch": f"refs/heads/bach-task/{task_id}",
                        "head_oid": head_oid,
                    },
                },
            },
        }

    def test_rejects_open_review_active_lease_and_whitelist(self, tmp_path, monkeypatch):
        from hub._services.chat import worker_write_guard
        monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *a, **k: None)
        fake_repo, fake_worktrees = self._init_repo(tmp_path)
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(fake_worktrees))
        conn, db_file = self._init_db(tmp_path)

        for tid, status, claim_id in [
            (101, "review", None),
            (102, "in_progress", None),
            (103, "done", "lease-secret-103"),
            (104, "done", None),
        ]:
            start_task_worktree(tid, base_branch="main", repo_root=fake_repo)
            conn.execute(
                "INSERT INTO tasks (id, title, status, claim_id) VALUES (?, ?, ?, ?)",
                (tid, f"Task {tid}", status, claim_id),
            )
        conn.commit()
        conn.close()

        r_review = cleanup_completed_task_worktree(101, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert r_review["eligible"] is False and r_review["reason"] == "status_review"
        assert (fake_worktrees / "task-101").exists()

        r_prog = cleanup_completed_task_worktree(102, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert r_prog["eligible"] is False and r_prog["reason"] == "status_in_progress"
        assert (fake_worktrees / "task-102").exists()

        r_lease = cleanup_completed_task_worktree(103, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert r_lease["eligible"] is False and r_lease["reason"] == "active_lease"
        assert (fake_worktrees / "task-103").exists()

        r_white = cleanup_completed_task_worktree(
            104, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees, whitelist_task_ids={104}
        )
        assert r_white["eligible"] is False and r_white["reason"] == "whitelisted"
        assert (fake_worktrees / "task-104").exists()

    def test_rejects_done_without_accepted_result_or_scope_evidence(self, tmp_path, monkeypatch):
        from hub._services.chat import worker_write_guard
        monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *a, **k: None)
        fake_repo, fake_worktrees = self._init_repo(tmp_path)
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(fake_worktrees))
        conn, db_file = self._init_db(tmp_path)

        wt_no_acc = start_task_worktree(201, base_branch="main", repo_root=fake_repo)
        wt_no_scope = start_task_worktree(202, base_branch="main", repo_root=fake_repo)
        conn.execute("INSERT INTO tasks (id, title, status) VALUES (201, 'No Acceptance', 'done')")
        conn.execute("INSERT INTO tasks (id, title, status) VALUES (202, 'No Scope', 'done')")
        conn.commit()
        conn.close()

        self._stub_read_result(monkeypatch, {
            201: self._accepted_readback(201, self._head_oid(wt_no_acc), accepted=False, scope_avail="recorded"),
            202: self._accepted_readback(202, self._head_oid(wt_no_scope), accepted=True, scope_avail="unavailable"),
        })

        res_201 = cleanup_completed_task_worktree(201, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert res_201["eligible"] is False and res_201["reason"] == "missing_result_acceptance"
        assert wt_no_acc.exists()

        res_202 = cleanup_completed_task_worktree(202, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert res_202["eligible"] is False and res_202["reason"] == "missing_scope_evidence"
        assert wt_no_scope.exists()

    def test_rejects_dirty_tree_unpushed_commits_and_scope_mismatch(self, tmp_path, monkeypatch):
        from hub._services.chat import worker_write_guard
        monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *a, **k: None)
        fake_repo, fake_worktrees = self._init_repo(tmp_path)
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(fake_worktrees))
        conn, db_file = self._init_db(tmp_path)

        wt_dirty = start_task_worktree(301, base_branch="main", repo_root=fake_repo)
        (wt_dirty / "dirty.txt").write_text("untracked\n", encoding="utf-8")

        wt_unpushed = start_task_worktree(302, base_branch="main", repo_root=fake_repo)
        (wt_unpushed / "local_only.txt").write_text("unpushed commit\n", encoding="utf-8")
        subprocess.run(["git", "add", "local_only.txt"], cwd=str(wt_unpushed), check=True)
        subprocess.run(["git", "commit", "-m", "Local unpushed"], cwd=str(wt_unpushed), check=True, capture_output=True)
        unpushed_head = self._head_oid(wt_unpushed)

        wt_mismatch = start_task_worktree(303, base_branch="main", repo_root=fake_repo)

        conn.execute("INSERT INTO tasks (id, title, status) VALUES (301, 'Dirty', 'done')")
        conn.execute("INSERT INTO tasks (id, title, status) VALUES (302, 'Unpushed', 'done')")
        conn.execute("INSERT INTO tasks (id, title, status) VALUES (303, 'Mismatch', 'done')")
        conn.commit()
        conn.close()

        self._stub_read_result(monkeypatch, {
            301: self._accepted_readback(301, self._head_oid(wt_dirty)),
            302: self._accepted_readback(302, unpushed_head),
            303: self._accepted_readback(303, "f" * 40),
        })

        res_301 = cleanup_completed_task_worktree(301, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert res_301["eligible"] is False and res_301["reason"] == "dirty_worktree"
        assert wt_dirty.exists()

        res_302 = cleanup_completed_task_worktree(302, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert res_302["eligible"] is False and res_302["reason"] == "unpushed_commits"
        assert wt_unpushed.exists()
        assert cleanup_task_worktree(302, repo_root=fake_repo, worktrees_dir=fake_worktrees) is False
        assert wt_unpushed.exists()

        res_303 = inspect_task_worktree_cleanup(303, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert res_303["eligible"] is False and res_303["reason"] == "scope_head_mismatch"

    def test_cleans_completed_task_and_runs_gc_with_whitelist(self, tmp_path, monkeypatch):
        from hub._services.chat import worker_write_guard
        monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *a, **k: None)
        fake_repo, fake_worktrees = self._init_repo(tmp_path)
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(fake_worktrees))
        conn, db_file = self._init_db(tmp_path)

        wt_ok = start_task_worktree(401, base_branch="main", repo_root=fake_repo)
        (wt_ok / "feature.txt").write_text("shipped\n", encoding="utf-8")
        subprocess.run(["git", "add", "feature.txt"], cwd=str(wt_ok), check=True)
        subprocess.run(["git", "commit", "-m", "Shipped"], cwd=str(wt_ok), check=True, capture_output=True)
        ok_head = self._head_oid(wt_ok)
        subprocess.run(
            ["git", "update-ref", "refs/remotes/origin/bach-task/401", ok_head],
            cwd=str(fake_repo), check=True, capture_output=True,
        )

        wt_leased = start_task_worktree(402, base_branch="main", repo_root=fake_repo)
        leased_head = self._head_oid(wt_leased)

        conn.execute("INSERT INTO tasks (id, title, status, claim_id) VALUES (401, 'Done Task', 'done', NULL)")
        conn.execute("INSERT INTO tasks (id, title, status, claim_id) VALUES (402, 'Active Lease', 'in_progress', 'lease-402')")
        conn.commit()
        conn.close()

        self._stub_read_result(monkeypatch, {
            401: self._accepted_readback(401, ok_head),
            402: self._accepted_readback(402, leased_head),
        })

        dry = gc_completed_task_worktrees(
            db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees, dry_run=True
        )
        assert dry["dry_run"] is True
        assert dry["eligible_task_ids"] == [401]
        assert dry["cleaned_task_ids"] == []
        assert 402 in dry["whitelist_task_ids"]
        assert wt_ok.exists() and wt_leased.exists()

        applied = gc_completed_task_worktrees(
            db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees, dry_run=False, delete_branch=True
        )
        assert applied["dry_run"] is False
        assert applied["eligible_task_ids"] == [401]
        assert applied["cleaned_task_ids"] == [401]
        assert not wt_ok.exists()
        assert wt_leased.exists()

        branch_check = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", "refs/heads/bach-task/401"],
            cwd=str(fake_repo), capture_output=True, check=False,
        )
        assert branch_check.returncode != 0

    def test_historical_receipt_accepted_only_when_unmodified_after_acceptance(self, tmp_path, monkeypatch):
        import hashlib
        import json
        from hub._services.chat import worker_write_guard
        from hub._services.worker_scope_evidence import _digest as scope_digest

        monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *a, **k: None)
        fake_repo, fake_worktrees = self._init_repo(tmp_path)
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(fake_worktrees))
        conn, db_file = self._init_db(tmp_path)
        conn.executescript("""
            CREATE TABLE task_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                field_changed TEXT,
                old_value TEXT,
                new_value TEXT,
                changed_by TEXT,
                changed_at TEXT
            );
            CREATE TABLE worker_task_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                fence INTEGER NOT NULL,
                generation TEXT NOT NULL,
                task_version TEXT NOT NULL,
                result TEXT NOT NULL,
                result_sha256 TEXT NOT NULL,
                submitted_by TEXT NOT NULL,
                submitted_at TEXT NOT NULL,
                submission_event_id INTEGER,
                accepted_by TEXT,
                accepted_at TEXT,
                accepted_status_event_id INTEGER,
                acceptance_event_id INTEGER
            );
            CREATE TABLE worker_scope_evidence (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                result_id INTEGER NOT NULL UNIQUE,
                fence INTEGER NOT NULL,
                generation TEXT NOT NULL,
                task_version TEXT NOT NULL,
                submission_revision TEXT NOT NULL,
                receipt TEXT NOT NULL,
                receipt_sha256 TEXT NOT NULL,
                event_id INTEGER NOT NULL,
                captured_at TEXT NOT NULL
            );
        """)

        wt_hist = start_task_worktree(501, base_branch="main", repo_root=fake_repo)
        head_501 = self._head_oid(wt_hist)
        tree_501 = subprocess.run(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=str(wt_hist), check=True, capture_output=True, text=True
        ).stdout.strip()

        old_ver = "a" * 64
        res_text = "Vollständiger Ergebnisbericht für Task 501."
        res_sha = hashlib.sha256(res_text.encode("utf-8")).hexdigest()
        sub_rev = "sha256:" + "b" * 64

        conn.execute(
            "INSERT INTO tasks (id, title, status, claim_fence) VALUES (501, 'Hist Task', 'done', 2)"
        )
        cur_sub = conn.execute(
            "INSERT INTO task_history (task_id, action, field_changed, new_value, changed_by, changed_at) "
            "VALUES (501, 'status_change', 'status', 'review', 'worker@mac', '2026-10-19T10:00:00')"
        )
        sub_status_ev = cur_sub.lastrowid
        cur_sc = conn.execute(
            "INSERT INTO task_history (task_id, action, field_changed, new_value, changed_by, changed_at) "
            "VALUES (501, 'worker_result_scope_capture', 'lease', '{}', 'native-scope-controller', '2026-10-19T10:00:01')"
        )
        scope_ev = cur_sc.lastrowid
        cur_st = conn.execute(
            "INSERT INTO task_history (task_id, action, field_changed, new_value, changed_by, changed_at) "
            "VALUES (501, 'status_change', 'status', 'done', 'native-worker-completion-policy', '2026-10-19T10:00:05')"
        )
        done_status_ev = cur_st.lastrowid
        acc_json = json.dumps({
            "result_id": 1,
            "result_sha256": res_sha,
            "task_version": old_ver,
            "status_revision": done_status_ev,
        })
        cur_acc = conn.execute(
            "INSERT INTO task_history (task_id, action, field_changed, new_value, changed_by, changed_at) "
            "VALUES (501, 'result_acceptance', 'lease', ?, 'native-worker-completion-policy', '2026-10-19T10:00:05')",
            (acc_json,),
        )
        acc_ev = cur_acc.lastrowid

        conn.execute(
            "INSERT INTO worker_task_results "
            "(id, task_id, fence, generation, task_version, result, result_sha256, submitted_by, submitted_at, "
            "submission_event_id, accepted_by, accepted_at, accepted_status_event_id, acceptance_event_id) "
            "VALUES (1, 501, 2, 'gen501', ?, ?, ?, 'worker@mac', '2026-10-19T10:00:00', ?, "
            "'native-worker-completion-policy', '2026-10-19T10:00:05', ?, ?)",
            (old_ver, res_text, res_sha, sub_status_ev, done_status_ev, acc_ev),
        )

        empty_sha = hashlib.sha256(b"").hexdigest()
        snap = {
            "schema": "bach.task-scope-snapshot.v1",
            "availability": "available",
            "task_id": 501,
            "repository": "ellmos-ai/bach",
            "origin": "https://github.com/ellmos-ai/bach",
            "branch": "refs/heads/bach-task/501",
            "head_oid": head_501,
            "tree_oid": tree_501,
            "repo_path_sha256": "1" * 64,
            "worktree_path_sha256": "2" * 64,
            "common_dir_sha256": "3" * 64,
            "source_pin": None,
            "clean_scope": "porcelain-v1-z-all-untracked-no-ignored",
            "status_sha256": empty_sha,
            "index_sha256": "4" * 64,
            "project_state_ref": scope_digest({
                "repository": "ellmos-ai/bach",
                "origin": "https://github.com/ellmos-ai/bach",
                "source_pin": None,
                "head_oid": head_501,
            }),
            "workspace_fingerprint": scope_digest({
                "worktree_path_sha256": "2" * 64,
                "common_dir_sha256": "3" * 64,
                "branch": "refs/heads/bach-task/501",
                "tree_oid": tree_501,
                "clean_scope": "porcelain-v1-z-all-untracked-no-ignored",
                "status_sha256": empty_sha,
                "index_sha256": "4" * 64,
            }),
        }
        receipt = {
            "schema": "bach.worker-scope-receipt.v1",
            "task_id": 501,
            "result_id": 1,
            "fence": 2,
            "generation": "gen501",
            "task_scope_version": old_ver,
            "result_sha256": res_sha,
            "submission_revision": sub_rev,
            "submission_event_id": sub_status_ev,
            "submitted_status_event_id": sub_status_ev,
            "snapshot": snap,
            "captured_at": "2026-10-19T10:00:01Z",
        }
        r_sha = scope_digest(receipt)
        conn.execute(
            "INSERT INTO worker_scope_evidence "
            "(task_id, result_id, fence, generation, task_version, submission_revision, receipt, receipt_sha256, event_id, captured_at) "
            "VALUES (501, 1, 2, 'gen501', ?, ?, ?, ?, ?, '2026-10-19T10:00:01Z')",
            (old_ver, sub_rev, json.dumps(receipt, sort_keys=True, separators=(",", ":")), r_sha, scope_ev),
        )
        conn.commit()

        # Simulate schema-induced task_content_changed in read_result
        self._stub_read_result(monkeypatch, {
            501: {
                "schema": "bach.task-result-readback.v1",
                "task_id": 501,
                "status": "done",
                "verified": True,
                "result": {
                    "schema": "bach.worker-result.v1",
                    "result_id": 1,
                    "task_id": 501,
                    "accepted": False,
                    "reason": "task_content_changed",
                },
            }
        })

        diag_ok = inspect_task_worktree_cleanup(501, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert diag_ok["eligible"] is True

        # Now add a post-acceptance mutation event -> must fail closed!
        conn.execute(
            "INSERT INTO task_history (task_id, action, field_changed, new_value, changed_by, changed_at) "
            "VALUES (501, 'field_change', 'description', 'edited after done', 'user', '2026-10-20T00:00:00')"
        )
        conn.commit()
        conn.close()

        diag_after_edit = inspect_task_worktree_cleanup(
            501, db_path=db_file, repo_root=fake_repo, worktrees_dir=fake_worktrees
        )
        assert diag_after_edit["eligible"] is False
        assert diag_after_edit["reason"] == "missing_result_acceptance"

    def test_merge_receipt_and_reconcile_pr_cleans_worktree_keeping_branch(self, tmp_path, monkeypatch):
        from hub._services.chat import worker_write_guard
        import hub.worker_git as wg
        monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *a, **k: None)
        fake_repo, fake_worktrees = self._init_repo(tmp_path)
        monkeypatch.setenv("BACH_ROOT", str(fake_repo))
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(fake_worktrees))
        monkeypatch.setattr(wg, "get_live_repo_root", lambda: fake_repo)
        monkeypatch.setattr(wg, "get_worktrees_dir", lambda: fake_worktrees)
        conn, db_file = self._init_db(tmp_path)

        tid = 700
        start_task_worktree(tid, base_branch="main", repo_root=fake_repo)
        target_wt = fake_worktrees / f"task-{tid}"
        assert target_wt.exists()

        main_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(fake_repo), check=True, capture_output=True, text=True
        ).stdout.strip()

        conn.execute(
            "INSERT INTO tasks (id, title, description, status) VALUES (?, ?, ?, ?)",
            (tid, f"Task {tid}", "PR ready for merge", "review"),
        )
        conn.commit()

        # Stub read_result to simulate that worker result is not yet accepted in worker_task_results table
        self._stub_read_result(monkeypatch, {
            tid: {
                "schema": "bach.task-result-readback.v1",
                "task_id": tid,
                "status": "done",
                "result": None,
            }
        })

        reconcile_res = reconcile_github_pr_task_state(
            tid,
            {
                "state": "MERGED",
                "merged": True,
                "number": 700,
                "merge_commit_sha": main_sha,
                "merged_by": "octocat",
                "url": "https://github.com/ellmos-ai/bach/pull/700",
            },
            db_path=conn,
        )

        assert reconcile_res["status"] == "done"
        assert reconcile_res["action"] == "completed_on_merge"
        assert reconcile_res["worktree_cleaned"] is True

        # Worktree is removed
        assert not target_wt.exists()

        # Branch refs/heads/bach-task/700 is kept intact
        branch_check = subprocess.run(
            ["git", "rev-parse", "--verify", f"refs/heads/bach-task/{tid}"],
            cwd=str(fake_repo), capture_output=True, text=True, check=False,
        )
        assert branch_check.returncode == 0
        assert branch_check.stdout.strip() == main_sha

        # Verify inspect_task_worktree_cleanup reports eligible via merge_receipt on an existing worktree
        tid2 = 701
        start_task_worktree(tid2, base_branch="main", repo_root=fake_repo)
        target_wt2 = fake_worktrees / f"task-{tid2}"
        assert target_wt2.exists()

        conn.execute(
            "INSERT INTO tasks (id, title, description, status) VALUES (?, ?, ?, ?)",
            (tid2, f"Task {tid2}", "Merged PR\n[MERGE-RECEIPT] GitHub PR #701 merged (merge_sha=123)", "done"),
        )
        conn.commit()

        diag2 = inspect_task_worktree_cleanup(tid2, db_path=conn, repo_root=fake_repo, worktrees_dir=fake_worktrees)
        assert diag2["eligible"] is True
        assert diag2["reason"] == "eligible"

        cleaned2 = cleanup_task_worktree(
            tid2, delete_branch=False, db_path=conn, repo_root=fake_repo, worktrees_dir=fake_worktrees
        )
        assert cleaned2 is True
        assert not target_wt2.exists()

        branch_check2 = subprocess.run(
            ["git", "rev-parse", "--verify", f"refs/heads/bach-task/{tid2}"],
            cwd=str(fake_repo), capture_output=True, text=True, check=False,
        )
        assert branch_check2.returncode == 0
        conn.close()


class TestAbandonedTaskWorktreeGC:
    """Zurückgegebene/blockierte Tasks und Worktrees an gepinnten Quellklonen (PB-14, Dauerhygiene)."""

    H = TestCompletedWorktreeCleanupAndGC

    def _setup(self, tmp_path, monkeypatch, statuses, *, source_clone=False):
        from hub._services.chat import worker_repo_registry, worker_write_guard
        from hub import worker_git
        monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *a, **k: None)
        live_repo, fake_worktrees = self.H._init_repo(tmp_path)
        repo = live_repo
        if source_clone:
            src_root = tmp_path / "sources"
            repo = src_root / "ellmos-ai" / "bach" / ("a" * 40)
            repo.parent.mkdir(parents=True)
            sub_tmp = tmp_path / "srcbuild"
            sub_tmp.mkdir()
            built, _ = self.H._init_repo(sub_tmp)
            built.rename(repo)
            monkeypatch.setattr(worker_repo_registry, "source_root", lambda: src_root)
        monkeypatch.setenv("BACH_WORKTREES_DIR", str(fake_worktrees))
        # Frisch angelegte Bäume gelten sonst als "gerade aktiv".
        idle = {"s": 7200.0}
        monkeypatch.setattr(worker_git, "_worktree_idle_seconds", lambda target: idle["s"])
        conn, db_file = self.H._init_db(tmp_path)
        trees = {}
        for tid, status in statuses.items():
            trees[tid] = start_task_worktree(tid, base_branch="main", repo_root=repo)
            conn.execute("INSERT INTO tasks (id, title, status) VALUES (?, 'T', ?)", (tid, status))
        conn.commit()
        conn.close()
        return live_repo, repo, fake_worktrees, db_file, trees, idle

    @staticmethod
    def _branch_exists(repo, tid):
        return subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/bach-task/{tid}"],
            cwd=str(repo), check=False,
        ).returncode == 0

    def _commit_gitignore(self, repo, wt, content):
        (wt / ".gitignore").write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=str(wt), check=True)
        subprocess.run(["git", "commit", "-m", "ign"], cwd=str(wt), check=True, capture_output=True)
        subprocess.run(["git", "update-ref", "refs/remotes/origin/main", self.H._head_oid(wt)],
                       cwd=str(repo), check=True)

    def test_blocked_clean_worktree_is_removed_with_branch(self, tmp_path, monkeypatch):
        live, repo, wts, db, trees, _ = self._setup(
            tmp_path, monkeypatch, {1: "blocked", 2: "pending", 3: "in_progress", 4: "review"})
        res = gc_completed_task_worktrees(db_path=db, repo_root=live, worktrees_dir=wts, dry_run=False)
        assert sorted(res["cleaned_task_ids"]) == [1, 2]
        assert not trees[1].exists() and not trees[2].exists()
        assert trees[3].exists() and trees[4].exists()
        # Branch muss weg, sonst scheitert die erneute Provisionierung ("Task-Branch existiert bereits").
        assert not self._branch_exists(repo, 1)
        assert self._branch_exists(repo, 3)

    @pytest.mark.parametrize("case", ["dirty", "unpushed", "ignored", "lease", "recent"])
    def test_abandoned_gates_fail_closed(self, tmp_path, monkeypatch, case):
        live, repo, wts, db, trees, idle = self._setup(tmp_path, monkeypatch, {7: "blocked"})
        wt = trees[7]
        if case == "dirty":
            (wt / "x.txt").write_text("wip", encoding="utf-8")
        elif case == "unpushed":
            (wt / "x.txt").write_text("wip", encoding="utf-8")
            subprocess.run(["git", "add", "x.txt"], cwd=str(wt), check=True)
            subprocess.run(["git", "commit", "-m", "wip"], cwd=str(wt), check=True, capture_output=True)
        elif case == "ignored":
            self._commit_gitignore(repo, wt, "secret.env\n")
            (wt / "secret.env").write_text("TOKEN=1", encoding="utf-8")
        elif case == "lease":
            c = sqlite3.connect(db)
            c.execute("UPDATE tasks SET claim_id='lease-7' WHERE id=7")
            c.commit()
            c.close()
        elif case == "recent":
            idle["s"] = 10.0
        res = gc_completed_task_worktrees(db_path=db, repo_root=live, worktrees_dir=wts, dry_run=False)
        assert res["cleaned_task_ids"] == []
        assert wt.exists() and self._branch_exists(repo, 7)

    def test_blocked_with_work_pushed_only_to_task_branch_is_kept(self, tmp_path, monkeypatch):
        # Neu bereitgestellt wird ab main: nur auf origin/bach-task/<id> gesicherte Arbeit würde verwaisen.
        live, repo, wts, db, trees, _ = self._setup(tmp_path, monkeypatch, {10: "blocked"})
        wt = trees[10]
        (wt / "x.txt").write_text("partial", encoding="utf-8")
        subprocess.run(["git", "add", "x.txt"], cwd=str(wt), check=True)
        subprocess.run(["git", "commit", "-m", "partial"], cwd=str(wt), check=True, capture_output=True)
        subprocess.run(["git", "update-ref", "refs/remotes/origin/bach-task/10", self.H._head_oid(wt)],
                       cwd=str(repo), check=True)
        res = gc_completed_task_worktrees(db_path=db, repo_root=live, worktrees_dir=wts, dry_run=False)
        assert res["cleaned_task_ids"] == []
        assert wt.exists() and self._branch_exists(repo, 10)

    def test_cache_only_ignored_content_does_not_block(self, tmp_path, monkeypatch):
        live, repo, wts, db, trees, _ = self._setup(tmp_path, monkeypatch, {8: "blocked"})
        wt = trees[8]
        self._commit_gitignore(repo, wt, "__pycache__/\n.cache/\n")
        (wt / ".cache" / ".worker-check" / "home").mkdir(parents=True)
        (wt / ".cache" / ".worker-check" / "home" / "c").write_bytes(b"x")
        (wt / "__pycache__").mkdir()
        (wt / "__pycache__" / "m.pyc").write_bytes(b"x")
        res = gc_completed_task_worktrees(db_path=db, repo_root=live, worktrees_dir=wts, dry_run=False)
        assert res["cleaned_task_ids"] == [8]

    def test_worktree_at_pinned_source_clone_is_cleaned(self, tmp_path, monkeypatch):
        # Gebundene Worker-Worktrees hängen am Quellklon, nicht am Live-Repo (Ursache des ausbleibenden Abbaus).
        live, src, wts, db, trees, _ = self._setup(
            tmp_path, monkeypatch, {9: "blocked"}, source_clone=True)
        res = gc_completed_task_worktrees(db_path=db, repo_root=live, worktrees_dir=wts, dry_run=False)
        assert res["cleaned_task_ids"] == [9]
        assert not trees[9].exists() and not self._branch_exists(src, 9)

    def test_foreign_repo_outside_source_root_is_not_trusted(self, tmp_path, monkeypatch):
        from hub._services.chat import worker_repo_registry
        live, src, wts, db, trees, _ = self._setup(
            tmp_path, monkeypatch, {9: "blocked"}, source_clone=True)
        monkeypatch.setattr(worker_repo_registry, "source_root", lambda: tmp_path / "elsewhere")
        res = gc_completed_task_worktrees(db_path=db, repo_root=live, worktrees_dir=wts, dry_run=False)
        assert res["cleaned_task_ids"] == []
        assert trees[9].exists()

    def test_maybe_gc_is_throttled(self, monkeypatch):
        from hub import worker_git
        calls = []
        done = threading.Event()
        monkeypatch.setattr(worker_git, "gc_completed_task_worktrees",
                            lambda **kw: (calls.append(kw), done.set()))
        monkeypatch.setattr(worker_git, "_gc_last_start", None)
        assert worker_git.maybe_gc_task_worktrees() is True
        assert done.wait(5)
        assert worker_git.maybe_gc_task_worktrees() is False
        assert calls == [{"dry_run": False}]



def test_worktree_start_and_cleanup_share_lifecycle_lock(tmp_path, monkeypatch):
    from filelock import Timeout
    from hub import worker_git

    root = tmp_path / "worktrees"
    root.mkdir()
    target = root / "task-41"
    monkeypatch.setattr(worker_git, "get_worktrees_dir", lambda: root)
    inspections = []

    def inspect(task_id, **kwargs):
        lock = worker_git._task_worktree_lifecycle_lock(root, task_id)
        with pytest.raises(Timeout), lock.acquire(timeout=0):
            pytest.fail("Cleanup did not hold the lifecycle lock")
        inspections.append(task_id)
        return {"eligible": False}

    def start(task_id, *, worktrees_dir, **kwargs):
        with pytest.raises(Timeout), worker_git._task_worktree_lifecycle_lock(worktrees_dir, task_id).acquire(timeout=0):
            pytest.fail("Provisioning did not hold the lifecycle lock")
        assert not worker_git.cleanup_task_worktree(
            task_id, repo_root=tmp_path, worktrees_dir=root, enforce_completion_contract=True,
        )
        assert not inspections
        return target

    monkeypatch.setattr(worker_git, "inspect_task_worktree_cleanup", inspect)
    monkeypatch.setattr(worker_git, "_start_task_worktree", start)
    assert worker_git.start_task_worktree(41, repo_root=tmp_path) == target
    assert not worker_git.cleanup_task_worktree(
        41, repo_root=tmp_path, worktrees_dir=root, enforce_completion_contract=True,
    )
    assert inspections == [41]


def test_worker_git_has_no_duplicate_top_level_function_definitions():
    import ast
    from hub import worker_git

    src = Path(worker_git.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    seen: dict[str, list[int]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            seen.setdefault(node.name, []).append(node.lineno)
    duplicates = {name: lines for name, lines in seen.items() if len(lines) > 1}
    assert duplicates == {}
