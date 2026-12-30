#!/bin/bash
# SPDX-License-Identifier: MIT
# Deploy BACH (and optionally open-ocean, ocean-resources, the hook repos, taskplan, ellmos-scheduler) on the
# macOS service host, restart the LaunchAgents and start again exactly the workers that were running.
#
#   PHASE=<name> BACH_T=<sha> [OO_T=<sha> [OO_WHEEL=1]] [OR_T=<sha>] [HOOKS=1 WH_T=<sha> MH_T=<sha> HM_T=<sha>]
#   [TASKPLAN_T=<sha>] [SCHED_T=<sha>] bash system/tools/deploy/deploy.sh
#
# OO_WHEEL=1 builds the open-ocean wheel from a clean export of OO_T and installs it into the service venv. The
# installed distribution is saved file by file first, because the wheel it came from usually no longer exists.
#
# Every phase gets its own directory with a snapshot, a database backup and deploy_rollback.sh, written
# before anything changes. Aborts while a worker is mid-task or a scheduler run is active.
# Layout (override by environment): the service clones are siblings of this BACH checkout.
set -euo pipefail
: "${PHASE:?PHASE fehlt}" "${BACH_T:?BACH_T fehlt}"
[ -z "${OO_WHEEL:-}" ] || : "${OO_T:?OO_WHEEL braucht OO_T}"
HERE=$(cd "$(dirname "$0")" && pwd)
export BACH_ROOT=${BACH_ROOT:-$(git -C "$HERE" rev-parse --show-toplevel)}
SERVICES=${SERVICES:-$(dirname "$BACH_ROOT")}
D=${DEPLOY_BASE:-$HOME/compute/bach-deploy}/$PHASE
PY=${BACH_PY:-$HOME/.venvs/bach/bin/python}
BACH_HOME=${BACH_HOME:-$HOME/.bach}
GUI_URL=${GUI_URL:-http://127.0.0.1:8000}
export BACH_CONTROL_URL=${BACH_CONTROL_URL:-http://127.0.0.1:8081}
LABELS=${LABELS:-com.bach.gui-server com.bach.scheduler-daemon com.bach.telegram-bot org.ellmos.bach.docs-maintenance}
UIDN=$(id -u)
# Run a frozen copy: the fast-forward below rewrites this checkout while bash is still reading the script.
if [ "${DEPLOY_FROZEN:-}" != 1 ]; then
  mkdir -p "$D/tools"
  cp "$HERE/deploy.sh" "$HERE/workers_ctl.py" "$D/tools/"
  export DEPLOY_FROZEN=1
  exec bash "$D/tools/deploy.sh"
fi
CTL="$D/tools/workers_ctl.py"
ctl() { (cd "$BACH_ROOT/system" && "$PY" "$CTL" "$@"); }
cd "$D"
# --- Snapshot ------------------------------------------------------------------------------------------------------------
# The heads only while missing: a rerun after the fast-forward must not record the new state as the old one.
for r in bach open-ocean ocean-resources workflowhooker memoryhooker; do
  [ -d "$SERVICES/$r/.git" ] && [ ! -f "prev-$r-head" ] && git -C "$SERVICES/$r" rev-parse HEAD > "prev-$r-head"
done
# The rest until snapshot.done, written last: a run that aborts in here changed nothing yet and the next one repeats it.
if [ ! -f snapshot.done ]; then
  "$PY" -c 'import json,importlib.metadata as m; print(json.loads(m.distribution("ellmos-scheduler").read_text("direct_url.json"))["vcs_info"]["commit_id"])' > prev-sched-commit || true
  "$PY" -m pip freeze > prev-pip-freeze.txt 2>&1 || true
  launchctl list | grep -E "com\.(bach|ellmos)|org\.ellmos" > prev-launchctl.txt || true
  [ -f "$BACH_HOME/worker_repo_registry.v1.json" ] && cp -p "$BACH_HOME/worker_repo_registry.v1.json" worker_repo_registry.v1.json.pre-deploy.bak
  # Online backup through SQLite's backup API (read-only source); the only direct database access here.
  "$PY" - "${BACH_DB:-$BACH_HOME/bach.db}" <<'PY'
import os, sqlite3, pathlib, sys
src = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
dst = sqlite3.connect(os.path.join(os.getcwd(), "bach.db.pre-deploy.bak"))
src.backup(dst); dst.close(); src.close(); print("DB_BACKUP_OK")
PY
  ctl snapshot "$D/prev-workers.json"
  if [ -n "${OO_WHEEL:-}" ]; then
    "$PY" - "$D/prev-open-ocean-dist.tgz" <<'PY'
import importlib.metadata as m, os, sys, tarfile
root = os.path.realpath(sys.prefix)
n = 0
with tarfile.open(sys.argv[1], "w:gz") as tar:
    for f in m.distribution("open-ocean").files:
        path = os.path.realpath(f.locate())
        if os.path.isfile(path):
            tar.add(path, arcname=os.path.relpath(path, root)); n += 1
print("OO_DIST_BACKUP_OK", m.version("open-ocean"), n, "files")
PY
  fi
  touch snapshot.done
fi
# --- Guard: no worker mid-task, no scheduler run (Control API and bach.py, no direct database read) -------------------
BUSY=$(ctl busy)
[ "$BUSY" = "0" ] || { echo "BUSY_WORKERS $BUSY -- abort"; exit 1; }
RUNS=$(cd "$BACH_ROOT/system" && "$PY" bach.py scheduler external status --json 2>/dev/null | "$PY" -c 'import sys,json; s=sys.stdin.read(); print(json.loads(s[s.index("{"):])["runs"]["active"])')
[ "$RUNS" = "0" ] || { echo "SCHEDULER_RUNS_ACTIVE $RUNS -- abort"; exit 1; }
echo LEASES_FREE
ANON_URL=git+https://github.com/open201miles/anonymizer.git
PREV_ANON=$("$PY" -c 'import json,importlib.metadata as m; print(json.loads(m.distribution("anonymizer-modul").read_text("direct_url.json"))["vcs_info"]["commit_id"])' 2>/dev/null || true)
# --- Rollback, written before anything changes (only what this phase changes) ------------------------------------------
reset_line() { echo "git -C \"$SERVICES/$1\" reset -q --keep \"\$(cat $D/prev-$1-head)\""; }
{
  echo '#!/bin/bash'
  echo 'set -euo pipefail'
  reset_line bach
  [ -n "${OO_T:-}" ] && reset_line open-ocean
  [ -n "${OR_T:-}" ] && reset_line ocean-resources
  if [ -n "${HOOKS:-}" ]; then
    reset_line workflowhooker
    reset_line memoryhooker
    echo "\"$PY\" -m pip uninstall -y hook-master || true"
  fi
  [ -n "${TASKPLAN_T:-}" ] && echo "\"$PY\" -m pip install -q --no-deps --force-reinstall -e \"$SERVICES/task-master\""
  if [ -n "${OO_WHEEL:-}" ]; then
    echo "\"$PY\" -m pip uninstall -y open-ocean || true"
    echo "tar -xzf \"$D/prev-open-ocean-dist.tgz\" -C \"$("$PY" -c 'import os, sys; print(os.path.realpath(sys.prefix))')\""
  fi
  [ -n "${SCHED_T:-}" ] && echo "\"$PY\" -m pip install -q --no-deps --force-reinstall \"ellmos-scheduler @ git+https://github.com/ellmos-ai/ellmos-scheduler.git@$(cat prev-sched-commit)\""
  if [ -n "$PREV_ANON" ]; then
    echo "\"$PY\" -m pip install -q --no-deps --force-reinstall \"anonymizer-modul @ $ANON_URL@$PREV_ANON\""
  else
    echo "\"$PY\" -m pip uninstall -y anonymizer-modul || true"
  fi
  for l in $LABELS; do echo "launchctl kickstart -k gui/$UIDN/$l || true"; done
  echo 'sleep 20'
  echo "(cd \"$BACH_ROOT/system\" && \"$PY\" \"$CTL\" restore \"$D/prev-workers.json\") || true"
  echo "echo \"ROLLED_BACK bach=\$(git -C \"$BACH_ROOT\" rev-parse --short=11 HEAD)\""
} > deploy_rollback.sh
chmod +x deploy_rollback.sh
# --- Code -----------------------------------------------------------------------------------------------------------------
ff() {  # <repo> <sha> <tag>
  git -C "$SERVICES/$1" fetch -q origin main
  git -C "$SERVICES/$1" merge -q --ff-only "$2"
  [ "$(git -C "$SERVICES/$1" rev-parse HEAD)" = "$2" ] || { echo "$3_HEAD_MISMATCH -- check, deploy_rollback.sh is ready"; exit 1; }
  echo "$3_OK $2"
}
ff bach "$BACH_T" BACH
# New task worktrees start from this clone; without it they keep binding the newest older one.
if ctl source-clone "$BACH_T"; then echo SOURCE_CLONE_OK
else echo "SOURCE_CLONE_NOT_LIVE_HEAD rc=$? (main moved past BACH_T or provisioning failed) -- check before enrolling"; fi
[ -n "${OO_T:-}" ] && ff open-ocean "$OO_T" OO
if [ -n "${OO_WHEEL:-}" ]; then
  rm -rf "$D/oo-src" "$D/oo-wheel"; mkdir -p "$D/oo-src" "$D/oo-wheel"
  git -C "$SERVICES/open-ocean" archive "$OO_T" | tar -x -C "$D/oo-src"
  "$PY" -m pip wheel -q --no-deps -w "$D/oo-wheel" "$D/oo-src" 2>&1 | tail -2
  WHL=$(ls "$D"/oo-wheel/open_ocean-*.whl)
  # ocean_resources is its own package now; a wheel that still vendors it would shadow the real one.
  if "$PY" -m zipfile -l "$WHL" | grep -q "^ocean_resources/"; then echo "OO_WHEEL_STILL_VENDORS -- abort before install"; exit 1; fi
  "$PY" -m pip install -q --no-deps --force-reinstall "$WHL" 2>&1 | tail -2
  SP=$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
  [ -e "$SP/ocean_resources" ] && echo "SITE_OCEAN_RESOURCES_STILL_THERE" || echo "SITE_OCEAN_RESOURCES_GONE"
  echo "OO_WHEEL_OK $(basename "$WHL") ocean_resources=$("$PY" -c 'import importlib.util as u; print(u.find_spec("ocean_resources").origin)')"
fi
[ -n "${OR_T:-}" ] && ff ocean-resources "$OR_T" OR
if [ -n "${HOOKS:-}" ]; then
  : "${WH_T:?WH_T fehlt}" "${MH_T:?MH_T fehlt}" "${HM_T:?HM_T fehlt}"
  ff workflowhooker "$WH_T" WH
  ff memoryhooker "$MH_T" MH
  "$PY" -m pip install -q --no-deps "hook-master @ git+https://github.com/ellmos-ai/hook-master.git@$HM_T" 2>&1 | tail -2
  "$PY" -c 'import hook_master, workflowhooker.providers, memoryhooker; print("HOOK_IMPORT_OK")'
  (cd "$BACH_ROOT/system" && "$PY" -c 'import sys; sys.path.insert(0, "."); import hub.memory_hook_provider, hub.workflow_hook_provider; print("BACH_HOOK_PROVIDERS_OK")' 2>&1 | tail -1) || true
fi
if [ -n "${TASKPLAN_T:-}" ]; then
  "$PY" -m pip install -q --no-deps --force-reinstall "taskplan @ git+https://github.com/ellmos-ai/task-master.git@$TASKPLAN_T" 2>&1 | tail -2
fi
if [ -n "${SCHED_T:-}" ]; then
  "$PY" -m pip install -q --no-deps --force-reinstall "ellmos-scheduler @ git+https://github.com/ellmos-ai/ellmos-scheduler.git@$SCHED_T" 2>&1 | tail -2
  echo "SCHED_OK $("$PY" -c 'import json,importlib.metadata as m; print(json.loads(m.distribution("ellmos-scheduler").read_text("direct_url.json"))["vcs_info"]["commit_id"])')"
fi
# anonymizer-modul: immer genau die Version aus requirements.txt
ANON_T=$(grep -o "anonymizer.git@[0-9a-f]*" "$BACH_ROOT/requirements.txt" 2>/dev/null | cut -d@ -f2 || true)
if [ -n "$ANON_T" ]; then   # ein Stand ohne Pin braucht das Modul nicht
  "$PY" -m pip install -q --no-deps --force-reinstall "anonymizer-modul @ $ANON_URL@$ANON_T" 2>&1 | tail -2
  (cd "$BACH_ROOT/system" && "$PY" -c 'import sys; sys.path.pop(0); sys.path += [".", "hub"]; import hub._services.document.anonymizer_service; print("ANONYMIZER_OK")')
fi
grep -o "task-master.git@[0-9a-f]*" "$BACH_ROOT/requirements.txt" | sed 's/^/PIN /' || true
# --- Restart (docs-maintenance runs BACH and scheduler code in-process and needs the restart too) -------------------------
# Fetch and install took a while; ask again right before the restart. A rerun of the phase is safe from here.
BUSY=$(ctl busy)
[ "$BUSY" = "0" ] || { echo "BUSY_WORKERS $BUSY before restart -- code updated, not restarted; rerun the phase"; exit 1; }
for l in $LABELS; do launchctl kickstart -k "gui/$UIDN/$l"; done
for u in "$GUI_URL" "$BACH_CONTROL_URL"; do
  for _ in $(seq 1 45); do curl -s -o /dev/null -m 3 "$u/" && break; sleep 2; done
done
launchctl list | grep -E 'com\.bach\.' || true
echo "HTTP_ROOT $(curl -s -o /dev/null -w '%{http_code}' -m 5 "$GUI_URL/")"
echo "CONTROL_ANON $(curl -s -o /dev/null -w '%{http_code}' -m 5 "$BACH_CONTROL_URL/api/workers")"
sleep 5
ctl restore "$D/prev-workers.json"
if [ -n "${OO_WHEEL:-}" ]; then
  (cd "$BACH_ROOT/system" && "$PY" -c 'from hub._services import ocean_resources_provider as p
p.load_verified(("ocean_resources.model_dispatch", "ocean_resources.model_loading")); print("LOAD_VERIFIED_OK")' 2>&1 | tail -1) || true
fi
echo DEPLOY_DONE
