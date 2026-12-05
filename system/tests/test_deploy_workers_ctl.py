"""Deploy guard and source clone readback of system/tools/deploy (fake Control API, no network, no database)."""
from __future__ import annotations

import shutil
import subprocess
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


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
@pytest.mark.parametrize("script", ["deploy.sh", "gui_dist_switch.sh"])
def test_shell_scripts_parse_and_carry_no_host_paths(script):
    path = DEPLOY_DIR / script
    assert subprocess.run(["bash", "-n", str(path)], check=False).returncode == 0
    assert "/Users/" not in path.read_text(encoding="utf-8")
