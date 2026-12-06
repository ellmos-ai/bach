#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Deploy helpers for the service host: worker snapshot/restore, busy guard, task source clone readback.

Run from ``<bach>/system`` (deploy.sh does). Everything goes through the authenticated Control API or
BACH's own modules; nothing reads the task database directly.

    workers_ctl.py snapshot <file>      record the running workers
    workers_ctl.py restore <file>       start exactly those workers again
    workers_ctl.py busy                 print how many workers are mid-task (0 = safe to restart)
    workers_ctl.py source-clone <sha>   provision the public source clone; exit 3 unless <sha> is selected
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = os.environ.get("BACH_CONTROL_URL", "http://127.0.0.1:8081")


def call(method, path, body=None):
    from hub._services.chat.control_auth import get_control_api_auth_header

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"authorization": get_control_api_auth_header(),
                                          "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def workers():
    return call("GET", "/api/workers")[1]["workers"]


def snapshot(out):
    running = [w["id"] for w in workers() if w.get("status") == "running"]
    Path(out).write_text(json.dumps({"running": running, "at": time.time()}))
    print("RUNNING_BEFORE", running)


def restore(src):
    want = json.loads(Path(src).read_text())["running"]
    for wid in want:
        status, res = call("POST", "/api/workers/run", {"id": wid, "start_request_id": uuid.uuid4().hex})
        print("START", wid, status, json.dumps(res, ensure_ascii=False)[:300])
    time.sleep(8)
    now = {w["id"]: w.get("status") for w in workers()}
    print("STATUS_AFTER", {w: now.get(w) for w in want})


def busy(_=None):
    """Count workers mid-task; any doubt counts as busy.

    The execution receipt names the bound task ``active_task_id`` (not ``task_id``) and an in-flight
    model call ``provider_request.state == "active"``. A lease reported by the selection preview
    (``lease_held``) counts too: a dead generation can still hold one, and a restart then cuts the run.
    """
    n = 0
    ws = workers()
    for w in ws:
        status, ex = call("GET", f"/api/workers/execution?id={w['id']}")
        e = ex.get("execution") or ex
        if (status != 200 or e.get("active_task_id") is not None
                or (e.get("provider_request") or {}).get("state") == "active"):
            print("BUSY_WORKER", w["id"], e.get("active_task_id"), file=sys.stderr)
            n += 1
    if ws:
        status, p = call("GET", f"/api/workers/selection-preview?id={ws[0]['id']}&limit=100&offset=0")
        held = (p.get("reason_counts") or {}).get("lease_held", 0) if status == 200 else 1
        if held:
            print("LEASE_HELD", held, file=sys.stderr)
            n += held
    print(n)
    return n


def source_clone(target):
    """Provision the public clone new task worktrees start from and check it is the deployed HEAD.

    Without it enrollments keep binding the newest older clone, however far behind it is.
    """
    from hub import worker_git
    from hub._services.chat import worker_repo_registry as registry

    data = registry.load_registry()
    # BACH moves to open201miles/mile200: the new name if registered, else the old key.
    repository = registry._registered(registry.DEFAULT_TASK_REPOSITORY, data["repositories"])
    if repository is None:
        sys.exit("SOURCE_CLONE_UNREGISTERED")
    made = worker_git.provision_public_source_clone(repository)
    record = data["repositories"][repository]
    selected = registry._select_verified_source_clone(0, repository, record)[0]
    print("SOURCE_CLONE", made["source_sha"], "created" if made["created"] else "existing", "SELECTED", selected)
    if selected != target:
        sys.exit(3)


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    {"snapshot": snapshot, "restore": restore, "busy": busy, "source-clone": source_clone}[sys.argv[1]](
        sys.argv[2] if len(sys.argv) > 2 else None)
