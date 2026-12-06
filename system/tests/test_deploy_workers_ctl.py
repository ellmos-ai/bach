"""Deploy guard and source clone readback of system/tools/deploy (fake Control API, no network, no database)."""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from tools.deploy import workers_ctl

DEPLOY_DIR = Path(workers_ctl.__file__).parent
IDLE = {"active_task_id": None, "provider_request": {"state": "idle"}}


def fake_api(monkeypatch, executions, *, lease_held=0, preview_status=200):
    """executions: worker id -> (status, execution receipt)."""
    def call(method, path, body=None):
        if path == "/api/workers":
            return 200, {"workers": [{"id": wid, "status": "running"} for wid in executions]}
        if path.startswith("/api/workers/execution?id="):
            status, receipt = executions[path.split("=", 1)[1]]
            return status, {"execution": receipt}
        if path.startswith("/api/workers/selection-preview?id="):
            return preview_status, {"reason_counts": {"lease_held": lease_held}}
        raise AssertionError(path)
    monkeypatch.setattr(workers_ctl, "call", call)


def test_idle_workers_allow_the_restart(monkeypatch, capsys):
    fake_api(monkeypatch, {"worker-a": (200, IDLE), "worker-b": (200, IDLE)})
    assert workers_ctl.busy() == 0
    assert capsys.readouterr().out.strip() == "0"


@pytest.mark.parametrize("receipt", [
    # Shape of the real receipt: the bound task is active_task_id; the old guard looked for task_id and saw nothing.
    {"active_task_id": 4243, "lease_worker_id": "worker-a", "provider_request": {"state": "idle"}},
    {"active_task_id": None, "provider_request": {"state": "active"}},
])
def test_a_worker_mid_task_blocks_the_restart(monkeypatch, receipt):
    fake_api(monkeypatch, {"worker-a": (200, receipt), "worker-b": (200, IDLE)})
    assert workers_ctl.busy() == 1


def test_a_lease_of_a_dead_generation_blocks_the_restart(monkeypatch):
    # Every live receipt is idle, but an earlier generation still holds a task lease.
    fake_api(monkeypatch, {"worker-a": (200, IDLE)}, lease_held=1)
    assert workers_ctl.busy() == 1


@pytest.mark.parametrize(("execution_status", "preview_status"), [(503, 200), (200, 503)])
def test_an_unreadable_answer_counts_as_busy(monkeypatch, execution_status, preview_status):
    fake_api(monkeypatch, {"worker-a": (execution_status, IDLE)}, preview_status=preview_status)
    assert workers_ctl.busy() >= 1


@pytest.mark.parametrize(("selected", "code"), [("a" * 40, None), ("b" * 40, 3)])
def test_source_clone_readback(monkeypatch, selected, code):
    from hub import worker_git
    from hub._services.chat import worker_repo_registry as registry

    monkeypatch.setattr(worker_git, "provision_public_source_clone",
                        lambda repo: {"source_sha": "a" * 40, "created": True})
    monkeypatch.setattr(registry, "load_registry", lambda: {"repositories": {"ellmos-ai/bach": {}}})
    monkeypatch.setattr(registry, "_select_verified_source_clone", lambda tid, repo, record: (selected, None, {}))
    if code is None:
        workers_ctl.source_clone("a" * 40)
    else:
        with pytest.raises(SystemExit) as stop:
            workers_ctl.source_clone("a" * 40)
        assert stop.value.code == code


@pytest.mark.parametrize(("registered", "used"), [
    ({"ellmos-ai/bach"}, "ellmos-ai/bach"),
    ({"ellmos-ai/bach", "open201miles/mile200"}, "open201miles/mile200"),
    ({"open201miles/skills"}, None),
])
def test_source_clone_uses_the_registered_bach_name(monkeypatch, registered, used):
    from hub import worker_git
    from hub._services.chat import worker_repo_registry as registry

    seen = []
    monkeypatch.setattr(worker_git, "provision_public_source_clone",
                        lambda repo: seen.append(repo) or {"source_sha": "a" * 40, "created": False})
    monkeypatch.setattr(registry, "load_registry", lambda: {"repositories": {name: {} for name in registered}})
    monkeypatch.setattr(registry, "_select_verified_source_clone", lambda tid, repo, record: ("a" * 40, None, {}))
    if used is None:
        with pytest.raises(SystemExit) as stop:
            workers_ctl.source_clone("a" * 40)
        assert stop.value.code == "SOURCE_CLONE_UNREGISTERED" and seen == []
    else:
        workers_ctl.source_clone("a" * 40)
        assert seen == [used]


def test_snapshot_marker_is_written_last_and_heads_are_never_overwritten():
    text = (DEPLOY_DIR / "deploy.sh").read_text(encoding="utf-8")
    block = text[text.index("if [ ! -f snapshot.done ]; then"):]
    block = block[:block.index("\nfi\n")]
    # An abort anywhere in the block leaves no marker, so the next run repeats the whole snapshot.
    assert block.rstrip().endswith("touch snapshot.done")
    assert block.index('ctl snapshot "$D/prev-workers.json"') < block.index("touch snapshot.done")
    assert "bach.db.pre-deploy.bak" in block
    # The installed open-ocean files are the only way back for OO_WHEEL; they belong to the snapshot, too.
    assert "prev-open-ocean-dist.tgz" in block
    # The heads stay outside the marker and are only written while missing.
    assert '[ ! -f "prev-$r-head" ] && git -C "$SERVICES/$r" rev-parse HEAD > "prev-$r-head"' in text
    assert "prev-$r-head" not in block
    # The busy guard runs again right before the restart.
    assert text.index("BUSY=$(ctl busy)", text.index("# --- Restart")) < text.index('launchctl kickstart -k "gui/')


STUB_CTL = """import os, pathlib, sys
state = pathlib.Path(os.environ["STUB_STATE"])
if sys.argv[1] == "busy":
    seq = (state / "busy").read_text().split()
    print(seq[0])
    (state / "busy").write_text(" ".join(seq[1:]))
elif sys.argv[1] == "snapshot":
    pathlib.Path(sys.argv[2]).write_text("{}")
"""


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="needs a POSIX bash")
def test_an_aborted_phase_keeps_snapshot_and_rollback_for_the_rerun(tmp_path):
    """Runs deploy.sh against throwaway repos: launchctl and curl are stubs, nothing reaches a service."""
    tools, stubs, state, services = (tmp_path / n for n in ("tools", "bin", "state", "services"))
    for d in (tools, stubs, state, services / "bach" / "system", tmp_path / "nohooks"):
        d.mkdir(parents=True)
    shutil.copy(DEPLOY_DIR / "deploy.sh", tools)
    (tools / "workers_ctl.py").write_text(STUB_CTL)
    for name in ("launchctl", "curl"):
        (stubs / name).write_text("#!/bin/sh\nexit 0\n")
        (stubs / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "DEPLOY_FROZEN"}
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hooksPath", GIT_CONFIG_VALUE_0=str(tmp_path / "nohooks"),
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def git(*args, cwd=services / "bach"):
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()

    bach = services / "bach"
    (bach / "system" / "bach.py").write_text("print('{\"runs\": {\"active\": 0}}')\n")
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "--no-gpg-sign", "-m", "old")
    old = git("rev-parse", "HEAD")
    (bach / "new.txt").write_text("new\n")
    git("add", ".")
    git("commit", "-q", "--no-gpg-sign", "-m", "new")
    new = git("rev-parse", "HEAD")
    git("clone", "-q", "--bare", str(bach), str(tmp_path / "origin.git"), cwd=tmp_path)
    git("reset", "-q", "--hard", old)
    git("remote", "add", "origin", str(tmp_path / "origin.git"))

    env.update(PHASE="t", BACH_T=new, BACH_ROOT=str(bach), SERVICES=str(services), DEPLOY_BASE=str(tmp_path / "deploy"),
               BACH_PY=sys.executable, BACH_HOME=str(tmp_path / "home"), BACH_DB=str(tmp_path / "bach.db"),
               LABELS="none", STUB_STATE=str(state), PATH=f"{stubs}{os.pathsep}{env['PATH']}")
    d = tmp_path / "deploy" / "t"

    def run(busy):
        (state / "busy").write_text(busy)
        return subprocess.run(["bash", str(tools / "deploy.sh")], env=env, capture_output=True, text=True, timeout=120, check=False)

    # Abort inside the snapshot (database unreadable): no marker, no rollback, no code change.
    first = run("0 0")
    assert first.returncode != 0 and not (d / "snapshot.done").exists() and not (d / "deploy_rollback.sh").exists()
    assert git("rev-parse", "HEAD") == old

    # Abort after the snapshot and the fast-forward, right before the restart.
    sqlite3.connect(tmp_path / "bach.db").close()
    second = run("0 1")
    assert second.returncode == 1 and "before restart" in second.stdout, second.stdout + second.stderr
    assert git("rev-parse", "HEAD") == new
    for name in ("snapshot.done", "bach.db.pre-deploy.bak", "prev-workers.json", "deploy_rollback.sh"):
        assert (d / name).exists(), name

    # The rerun must keep the pre-deploy head; recording the new one would make the rollback a no-op.
    third = run("0 1")
    assert third.returncode == 1 and "before restart" in third.stdout, third.stdout + third.stderr
    assert (d / "prev-bach-head").read_text().strip() == old
    reset = next(line for line in (d / "deploy_rollback.sh").read_text().splitlines() if "reset -q --keep" in line)
    subprocess.run(["bash", "-c", reset], env=env, check=True)
    assert git("rev-parse", "HEAD") == old


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
@pytest.mark.parametrize("script", ["deploy.sh", "gui_dist_switch.sh"])
def test_shell_scripts_parse_and_carry_no_host_paths(script):
    path = DEPLOY_DIR / script
    assert subprocess.run(["bash", "-n", str(path)], check=False).returncode == 0
    assert "/Users/" not in path.read_text(encoding="utf-8")
