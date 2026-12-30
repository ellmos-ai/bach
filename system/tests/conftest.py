#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Testweite Isolation der BACH-Datenbank + produktiver ~/.bach-Pfade.

hub.bach_paths loest Pfade zuerst ueber Env-Vars auf (BACH_LOCAL_DIR, BACH_DB,
BACH_BACKUPS_DIR).
Ohne diese Isolation laufen Tests, die App/Database/Backup ohne eigenen Pfad
instanziieren (z. B. TestApp.test_db_lazy), gegen die ECHTE Produktiv-DB
~/.bach/bach.db — am 2026-09-01 hat genau das real Migrationen gegen
Produktivdaten ausgefuehrt (PR-#10-Review, Vorfallsbericht; Bereinigung
dokumentiert in T-20260901-620606145).

Die urspruengliche Isolation deckte nur BACH_DB ab. Ein Volllauf am 2026-09-02
zeigte, dass Tests trotzdem in ~/.bach/bach_secrets.json, ~/.bach/backups/
und ~/.bach/plans schreiben, weil secrets_handler.py und plan_agent.py ihre
Pfade nicht (nur) ueber hub.bach_paths aufloesen (T-20260902-646684582).
Deshalb hier zusaetzlich BACH_BACKUPS_DIR/BACH_SECRETS_FILE/BACH_PLANS_DIR
setzen — dieselbe Env-Var-Isolation, nur fuer die drei weiteren Pfade.

Auf Modulebene (nicht als Fixture), damit die Env-Vars gesetzt sind, BEVOR
Testmodule die betroffenen Module importieren. Die Suite erzwingt ihre privaten
Pfade; geerbte Shell- oder CI-Werte duerfen nie auf Produktivdaten zeigen.
"""

import importlib.abc
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# On macOS, TMPDIR can start with /var, an alias for /private/var.
# Reserve policy paths deliberately reject symlinked parents.
_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="bach_test_db_")).resolve()

# HOME-Isolation (T-20261122-421847637): rund 65 Stellen im Code loesen
# ``Path.home() / ".bach"`` direkt auf, an den Env-Vars unten vorbei. Die Suite
# laeuft deshalb gegen ein eigenes, leeres Heimverzeichnis; auch Subprozesse
# erben es. Das echte ~/.bach (``_REAL_HOME``) erreicht ein Test dann nur noch
# ueber einen absoluten Pfad, und genau das prueft ``_guard_production_bach_dir``.
# Vorher meldete der Waechter auf dem Mac bei jedem Lauf, dass der Live-Dienst
# ~/.bach/chat/slots_config.json alle 6-12 s neu schreibt.
# Muss vor jedem weiteren Import stehen, der ``Path.home()`` auswerten koennte.
_REAL_HOME = Path.home()
_TEST_HOME = _TEST_DB_DIR / "home"
_TEST_HOME.mkdir()
os.environ["HOME"] = str(_TEST_HOME)
os.environ["USERPROFILE"] = str(_TEST_HOME)
# Read-only host tool that worker_write_guard finds under the real home on macOS
# (~/services/lock-master). Name it explicitly, so the isolated home does not
# hide it; tests that need a fake scanner still set the variable themselves.
if sys.platform == "darwin" and not (os.environ.get("BACH_LOCK_SCAN")
                                     or os.environ.get("BACH_HARVEST_LOCK_SCAN")):
    for _scanner in (_REAL_HOME / "services" / "lock-master" / "pure-locking" / "lock_scan.py",
                     _REAL_HOME / "services" / "lock-master" / "lock_scan.py"):
        if _scanner.is_file():
            os.environ["BACH_LOCK_SCAN"] = str(_scanner)
            break

# The repository root has shims called bach.py and bach_api.py next to the real
# modules in system/. pytest puts the root on sys.path as well, so the import order
# of the session decided which one a test got. Always give tests the real modules.
class _SystemModulesFirst(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if path is None and name in ("bach", "bach_api"):
            return importlib.util.spec_from_file_location(
                name, Path(__file__).resolve().parents[1] / f"{name}.py")
        return None


sys.meta_path.insert(0, _SystemModulesFirst())

# Two packages are called ``llmauto``: the pinned MarbleRun distribution and the
# legacy copy under system/tools. Several test modules put system/tools first on
# sys.path, so whichever is imported first would win for the whole session. Load
# the installed one here; test_chain_control loads the legacy copy on its own.
try:
    import llmauto.core.embedded  # noqa: F401
except ImportError:
    pass  # not installed: test_native_sequences reports it

import pytest
from tests._test_process_guard.native_scheduler_gate import guard_native_gate

_TEST_PROCESS_GUARD_DIR = Path(__file__).resolve().parent / "_test_process_guard"
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
# GUI Host allowlist (DNS-rebinding gate): Starlette's TestClient talks to "testserver".
os.environ["BACH_GUI_ALLOWED_HOSTS"] = "testserver"
os.environ["BACH_LOCAL_DIR"] = str(_TEST_DB_DIR)
os.environ["BACH_DB"] = str(_TEST_DB_DIR / "bach_test.db")
os.environ["BACH_BACKUPS_DIR"] = str(_TEST_DB_DIR / "backups")
os.environ["BACH_SECRETS_FILE"] = str(_TEST_DB_DIR / "bach_secrets.json")
os.environ["BACH_PLANS_DIR"] = str(_TEST_DB_DIR / "plans")
os.environ["BACH_RESEARCH_DIR"] = str(_TEST_DB_DIR / "research")
# Sicherheitsgrenzen werden von der Suite erzwungen. Geerbte Shell-/CI-Werte
# dürfen Testisolation und Host-Prozessschutz nicht abschalten.
os.environ["BACH_RUNTIME_DIR"] = str(_TEST_DB_DIR / "runtime")
os.environ["BACH_TEST_MODE"] = "1"
os.environ["PYTHONPATH"] = os.pathsep.join(
    part
    for part in (
        str(_TEST_PROCESS_GUARD_DIR),
        os.environ.get("PYTHONPATH", ""),
    )
    if part
)
os.environ["BACH_FACKEL_PREFERENCE_PATH"] = str(
    _TEST_DB_DIR / "fackel_preference.json"
)
os.environ["BACH_SLOTS_CONFIG_PATH"] = str(_TEST_DB_DIR / "slots_config.json")


@pytest.fixture(scope="session", autouse=True)
def _ensure_distribution_manifest():
    """Create distribution_manifest table and seed core system file hashes.

    ``tools/fs_protection.py::check_integrity`` queries this table with
    ``dist_type >= 1`` during some dry-run tests. The table and its rows are
    normally maintained by the fs_protection tooling; for the test suite we
    bootstrap it once per session with the current SHA256 hashes of all files
    under ``system/`` so integrity checks do not fail on missing records.
    """
    import hashlib
    import sqlite3

    db_path = os.environ.get("BACH_DB")
    if not db_path:
        return

    system_dir = Path(__file__).resolve().parent.parent
    conn = sqlite3.connect(db_path)
    schema_file = system_dir / "data" / "schema" / "schema.sql"
    if schema_file.exists():
        conn.executescript(schema_file.read_text(encoding="utf-8"))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS distribution_manifest (
            path TEXT PRIMARY KEY,
            template_hash TEXT,
            dist_type INTEGER
        )
    """)
    conn.commit()

    if system_dir.exists():
        for root, dirs, files in os.walk(system_dir):
            dirs[:] = [d for d in dirs if d not in ("node_modules", "dist", ".git", ".astro", "__pycache__", ".pytest_cache")]
            for file_name in sorted(files):
                file_path = Path(root) / file_name
                rel = file_path.relative_to(system_dir)
                rel_path = f"system/{rel.as_posix()}"
                file_hash = hashlib.sha256(file_path.read_bytes()).hexdigest()
                conn.execute(
                    "INSERT OR REPLACE INTO distribution_manifest (path, template_hash, dist_type) VALUES (?, ?, ?)",
                    (rel_path, file_hash, 1),
                )
    conn.commit()
    conn.close()


def pytest_configure(config):
    """Redirect pytest's basetemp out of the protected source checkout.

    Pytest registers an atexit cleanup for ``--basetemp`` that removes the
    directory. When the user points that into ``system/data`` or similar
    protected source-runtime roots, the audit hook blocks the cleanup writes
    (``RuntimeError: source runtime write blocked: os.mkdir``) and the
    ``_guard_source_runtime_dirs`` fixture fails its final assertion. We
    therefore force basetemp into the per-test ``BACH_RUNTIME_DIR`` unless the
    caller explicitly chose a location outside the protected checkout roots.
    """
    basetemp = config.getoption("basetemp")
    if basetemp is not None and not _source_runtime_path(basetemp):
        return
    target = Path(os.environ["BACH_RUNTIME_DIR"])
    target.mkdir(parents=True, exist_ok=True)
    config.option.basetemp = str(target)


@pytest.fixture(scope="session", autouse=True)
def _bootstrap_private_slots_config():
    """Materialize the private slots config before strict Control API tests."""
    from hub._services.chat import slots_config

    path = os.environ["BACH_SLOTS_CONFIG_PATH"]
    initialize = getattr(slots_config, "initialize_slots_config", None)
    if initialize is not None:
        initialize(path)
    else:
        slots_config.load_slots_config(path)

_SOURCE_SYSTEM_ROOT = Path(__file__).resolve().parent.parent
_PROTECTED_SOURCE_RUNTIME_ROOTS = (
    _SOURCE_SYSTEM_ROOT / "data",
    _SOURCE_SYSTEM_ROOT / "system" / "data",
    _SOURCE_SYSTEM_ROOT / "tools" / "llmauto" / "logs",
)
_SOURCE_RUNTIME_WRITE_ATTEMPTS = set()


def _source_runtime_path(path_like):
    """Return a protected source-runtime path, if *path_like* resolves there."""
    try:
        candidate = Path(path_like).resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    if candidate.name.endswith(".pyc") or "__pycache__" in candidate.parts:
        return None
    for root in _PROTECTED_SOURCE_RUNTIME_ROOTS:
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        return candidate
    return None


def _audit_source_runtime_writes(event, args):
    """Fail closed when tests try to write runtime state into the checkout."""
    if event == "open":
        if not _opens_for_write(
            args[1] if len(args) > 1 else None,
            args[2] if len(args) > 2 else None,
        ):
            return
        targets = args[:1]
    elif event in _WRITE_EVENTS:
        targets = args[:2] if event in {"os.rename", "os.replace", "shutil.move"} else args[:1]
    else:
        return
    for target in targets:
        protected = _source_runtime_path(target)
        if protected is not None:
            message = f"source runtime write blocked: {event}: {protected}"
            _SOURCE_RUNTIME_WRITE_ATTEMPTS.add(message)
            raise RuntimeError(message)


def _destructive_process_reason(command):
    """Describe process-control commands that must never run from tests."""
    if isinstance(command, (str, bytes)):
        rendered = os.fsdecode(command)
        executable = rendered
    elif isinstance(command, (list, tuple)):
        rendered = " ".join(
            os.fsdecode(part)
            for part in command
            if isinstance(part, (str, bytes, os.PathLike))
        )
        executable = os.fsdecode(command[0]) if command else ""
    else:
        return None
    lowered = rendered.casefold()
    executable_lower = executable.casefold()
    executable_name = Path(executable_lower).name
    from tests._test_process_guard.python_options import python_without_site_guard

    if python_without_site_guard(command):
        return "Python child without inherited safety guard"
    if "onedrive" in executable_lower and "/shutdown" in lowered:
        return "OneDrive shutdown"
    if any(token in executable_lower for token in (
        "taskkill", "stop-process", "kill-process", "pkill", "killall",
    )):
        return "process termination"
    if "osascript" in executable_lower and "quit" in lowered:
        return "application termination"
    if executable_name in {
        "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
        "sh", "bash", "zsh",
    } and any(token in lowered for token in (
        "taskkill", "stop-process", "kill-process", "pkill", "killall",
        "onedrive.exe /shutdown", "onedrive.exe\" /shutdown", " kill ",
    )):
        return "shell-mediated process termination"
    return None


def _protected_subprocess_env(env=None):
    """Force the test safety contract into every spawned child process."""
    protected = dict(os.environ if env is None else env)
    existing = protected.get("PYTHONPATH", "")
    paths = [part for part in existing.split(os.pathsep) if part]
    guard_path = str(_TEST_PROCESS_GUARD_DIR)
    paths = [part for part in paths if Path(part) != _TEST_PROCESS_GUARD_DIR]
    protected["PYTHONPATH"] = os.pathsep.join([guard_path, *paths])
    protected["BACH_TEST_MODE"] = "1"
    protected["BACH_RUNTIME_DIR"] = os.environ["BACH_RUNTIME_DIR"]
    return protected


def _snapshot_home_bach():
    """mtime jeder Datei/jedes Ordners unter ~/.bach, sofern vorhanden.

    Eintraege, die waehrend des Scans verschwinden oder nicht lesbar sind,
    werden uebersprungen: der Waechter soll ein Urteil liefern, nicht den
    ganzen Lauf mit einem Error abbrechen.
    """
    root = _HOME_BACH_DIR
    if not root.exists():
        return None
    snapshot = {}
    for path in root.rglob("*"):
        try:
            snapshot[str(path.relative_to(root))] = path.stat().st_mtime_ns
        except OSError:
            continue
    return snapshot


# --------------------------------------------------------------------------
# Zurechnung der ~/.bach-Schreibzugriffe (T-20260912-679116669)
#
# Der mtime-Vergleich oben sieht das VERZEICHNIS, nicht den Verursacher. Auf
# einem Rechner mit laufendem BACH-Dienst (chat_tray.py haelt sein Log unter
# ~/.bach) war damit jeder Volllauf rot, ohne dass die Suite etwas angefasst
# hatte. Ein Waechter, der regelmaessig grundlos anschlaegt, wird ignoriert --
# und dann faellt der echte Schreibzugriff nicht mehr auf.
#
# Deshalb zwei Quellen statt einer:
#   1. mtime-Diff  -> deckt auch Subprozesse ab, kann aber nicht zurechnen;
#      zaehlt als Beweis nur, wenn beim Sitzungsstart KEIN fremder BACH-Dienst
#      lief. Ohne solche Dienste (CI, sauberer Rechner) ist er damit exakt und
#      die Suite bleibt so streng wie bisher.
#   2. Audit-Hook  -> was DIESER Prozess unter ~/.bach oeffnet/anlegt. Exakt
#      zurechenbar, weil ein fremder Prozess ihn nie ausloest. Er wird NUR
#      installiert, wenn tatsaechlich ein fremder Dienst laeuft: ein
#      Audit-Hook verteuert jedes open() im Prozess (hier gemessen: rund 30 %
#      auf E/A-lastigen Abschnitten). Genau dann ist er aber noetig, weil
#      Punkt 1 in dieser Lage nichts mehr beweisen kann.
# --------------------------------------------------------------------------

_HOME_BACH_DIR = _REAL_HOME / ".bach"
_OWN_HOME_WRITES = set()

#: Audit-Events, die eine Datei anlegen/veraendern (open wird gesondert geprueft).
_WRITE_EVENTS = frozenset({
    "os.mkdir", "os.rmdir", "os.rename", "os.remove", "os.replace",
    "os.truncate", "os.link", "os.symlink", "shutil.copyfile",
    "shutil.copymode", "shutil.copystat", "shutil.move",
})

#: Woran ein residenter BACH-Dienst in der Prozessliste erkennbar ist.
_BACH_SERVICE_HINTS = (
    "chat_tray.py", "session_daemon.py", "bridge_daemon.py",
    "daemon_service.py", "bach.py",
    "hub._services.chat.telegram_chat", "system/gui/server.py", r"system\gui\server.py",
)

# Source-runtime writes must be blocked independently of resident BACH services.
sys.addaudithook(_audit_source_runtime_writes)


def _note_write_if_under(path, root, sink):
    """Legt `path` relativ in `sink` ab, wenn es unter `root` liegt.

    Laeuft im Audit-Hook bei JEDEM open() -- darf deshalb niemals werfen und
    nichts Teures tun. Unbrauchbare Argumente (Dateideskriptor als int, Bytes
    mit kaputtem Encoding) werden still verworfen.
    """
    try:
        target = os.path.abspath(os.fsdecode(os.fspath(path)))
        base = os.path.abspath(os.fsdecode(os.fspath(root)))
    except (TypeError, ValueError, OSError, UnicodeDecodeError):
        return
    if os.name == "nt":
        target_cmp, base_cmp = target.lower(), base.lower()
    else:
        target_cmp, base_cmp = target, base
    # Nur echte Kinder: "~/.bach_backup" ist NICHT "~/.bach".
    if not target_cmp.startswith(base_cmp + os.sep):
        return
    try:
        sink.add(os.path.relpath(target, base).replace("\\", "/"))
    except (TypeError, ValueError):
        return


def _opens_for_write(mode, flags):
    """True, wenn dieses open() schreiben kann.

    builtins.open meldet den Modus als String, os.open die O_*-Flags als int.
    """
    if isinstance(mode, str):
        return any(zeichen in mode for zeichen in "wax+")
    if isinstance(flags, int):
        return bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND
                             | os.O_CREAT | os.O_TRUNC))
    return False


def _audit_home_writes(event, args):
    """Audit-Hook: merkt sich Schreibzugriffe DIESES Prozesses unter ~/.bach."""
    try:
        if event == "open":
            if not _opens_for_write(
                args[1] if len(args) > 1 else None,
                args[2] if len(args) > 2 else None,
            ):
                return
        elif event not in _WRITE_EVENTS:
            return
        if args:
            _note_write_if_under(args[0], _HOME_BACH_DIR, _OWN_HOME_WRITES)
    except Exception:  # ein Waechter darf den Lauf nie zum Absturz bringen
        return


def _foreign_bach_processes():
    """Residente BACH-Dienste, die NICHT zu diesem Testlauf gehoeren.

    Wird bewusst beim Sitzungsstart erhoben: Was schon lief, bevor der erste
    Test begann, kann kein Waisenprozess dieses Laufs sein.
    """
    try:
        import psutil
    except ImportError:
        return []
    eigene = {os.getpid()}
    try:
        eigene |= {kind.pid for kind in psutil.Process().children(recursive=True)}
    except Exception:
        pass
    gefunden = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            pid = proc.info["pid"]
            if pid in eigene:
                continue
            kommandozeile = " ".join(proc.info.get("cmdline") or ())
            treffer = next(
                (hinweis for hinweis in _BACH_SERVICE_HINTS if hinweis in kommandozeile),
                None,
            )
            if treffer:
                gefunden.append((pid, treffer))
        except Exception:
            continue
    return gefunden


def _classify_home_writes(own_writes, changed, foreign):
    """Urteil des Waechters: (fail, meldung).

    - Eigene Schreibzugriffe sind immer rot, auch wenn nebenher ein Dienst
      laeuft -- sonst waere der Waechter genau dann blind, wenn entwickelt wird.
    - Eine Verzeichnisaenderung ohne eigenen Schreibzugriff ist nur dann rot,
      wenn kein fremder Dienst als Verursacher in Frage kommt.
    """
    eigene = sorted(own_writes)
    if eigene:
        return True, (
            "Testlauf hat produktives ~/.bach veraendert "
            f"(T-20260902-646684582): {eigene} -- dieser Testprozess hat dort "
            "geschrieben (Audit-Hook)."
        )
    geaendert = sorted(changed)
    if not geaendert:
        return False, None
    if foreign:
        # Kein eigener Schreibzugriff und HOME ist isoliert (T-20261122-421847637):
        # Die Aenderung stammt vom laufenden Dienst. Still bleiben, sonst
        # stumpft die Meldung bei jedem Mac-Lauf ab (T-20260912-679116669).
        return False, None
    return True, (
        "Testlauf hat produktives ~/.bach veraendert "
        f"(T-20260902-646684582): {geaendert} -- kein fremder BACH-Dienst lief "
        "beim Sitzungsstart, die Aenderung geht auf diesen Lauf (z. B. ueber "
        "einen Subprozess)."
    )


@pytest.fixture(scope="session", autouse=True)
def _guard_production_bach_dir():
    """Regressionswaechter: kein Testlauf darf ~/.bach anfassen (T-20260902-646684582).

    Ein Volllauf am 2026-09-02 zeigte Schreibzugriffe auf die produktive
    ~/.bach/bach_secrets.json, ~/.bach/backups und ~/.bach/plans trotz
    BACH_DB-Isolation. Diese Fixture haelt die Zusage ein: mtime jeder Datei
    unter ~/.bach muss vor und nach der Suite identisch sein.

    Frueher meldete dieser Waechter auch fremde Schreiber (T-20260912-679116669):
    Er misst das VERZEICHNIS, nicht den Verursacher. Laeuft nebenher ein
    residenter BACH-Prozess -- chat_tray.py, session_daemon.py oder ein
    manueller `bach`-Aufruf --, schreibt DER nach ~/.bach, ohne die Env-Vars
    dieser conftest je zu sehen. Gemessen am 2026-09-12: chat_tray.log, PID
    10204, gestartet sieben Stunden vor dem Lauf -- die Suite war rot, ohne
    etwas angefasst zu haben. Deshalb zaehlt jetzt der Audit-Hook (exakt
    zurechenbar), und der mtime-Diff ist nur noch dann ein Beweis, wenn beim
    Sitzungsstart kein fremder Dienst lief. Details: _classify_home_writes().
    """
    if os.environ.get("BACH_ALLOW_HOME_WRITES"):
        # Opt-out fuer Laeufe, in denen sich ~/.bach legitim aendert.
        yield
        return
    before = _snapshot_home_bach()
    foreign = _foreign_bach_processes()
    _OWN_HOME_WRITES.clear()
    if foreign:
        # Nur hier noetig -- und nur hier ist der Aufschlag gerechtfertigt.
        sys.addaudithook(_audit_home_writes)
    yield
    changed = []
    if before is not None:
        after = _snapshot_home_bach()
        changed = [
            k for k in before.keys() | (after or {}).keys()
            if before.get(k) != (after or {}).get(k)
        ]
    fail, meldung = _classify_home_writes(_OWN_HOME_WRITES, changed, foreign)
    assert not fail, meldung


@pytest.fixture(scope="session", autouse=True)
def _guard_source_runtime_dirs():
    """Make swallowed source-runtime write errors fail the complete test run."""
    yield
    assert not _SOURCE_RUNTIME_WRITE_ATTEMPTS, (
        "Tests attempted writes below checkout runtime directories: "
        f"{sorted(_SOURCE_RUNTIME_WRITE_ATTEMPTS)}"
    )


@pytest.fixture(autouse=True)
def _reset_lang_cache():
    """Reihenfolge-Leckage ueber hub.lang beheben (T-20260902-646684582, Befund B).

    hub.lang haelt die aufgeloeste Sprache in einem PROZESSWEITEN globalen
    Cache (_t_lang_cache). Jeder Test/Handler, der get_lang()/set_lang() auf
    Spanisch/Englisch stellt (direkt oder ueber einen DB-Wert), aendert diesen
    Cache fuer den Rest der Suite — unabhaengig davon, welche DB spaeter
    genutzt wird. Vor/nach jedem Test zuruecksetzen macht den naechsten Test
    unabhaengig vom vorherigen.
    """
    from hub.lang import clear_t_cache
    clear_t_cache()
    yield
    clear_t_cache()


@pytest.fixture(autouse=True)
def _guard_real_model_unload(monkeypatch):
    """PB-26: the suite runs next to a live Ollama on the Mac; no test may unload its model."""
    from hub._services.llm.model_backend import OllamaBackend
    monkeypatch.setattr(OllamaBackend, "unload", lambda self, model=None, timeout=5.0: False)


@pytest.fixture(autouse=True)
def _guard_real_run_cooldown(monkeypatch):
    """PB-26: no test samples the host's swap or waits for the RAM distributor's cooldown."""
    from hub._services.chat import run_cooldown
    monkeypatch.setattr(run_cooldown, "open_gate", lambda backend, model: None)


@pytest.fixture(autouse=True)
def _guard_real_process_control(monkeypatch):
    """Do not let unit/integration tests terminate real host processes."""
    real_run = subprocess.run
    real_popen = subprocess.Popen
    real_os_kill = os.kill

    def guarded_run(args, *popenargs, **kwargs):
        # The read-only lock scanner is started with -S for speed. Run it without,
        # so that it inherits the safety guard like every other Python child.
        if (isinstance(args, list) and len(args) > 2 and args[1] == "-S"
                and Path(str(args[2])).name == "lock_scan.py"):
            args = [args[0], *args[2:]]
        reason = _destructive_process_reason(args)
        if reason:
            raise RuntimeError(f"real {reason} blocked in test: {args!r}")
        kwargs["env"] = _protected_subprocess_env(kwargs.get("env"))
        return real_run(args, *popenargs, **kwargs)

    class GuardedPopen(real_popen):
        def __init__(self, args, *popenargs, **kwargs):
            guarded_gate = guard_native_gate(args, kwargs) if not popenargs else None
            reason = _destructive_process_reason(args)
            if reason and guarded_gate is None:
                raise RuntimeError(f"real {reason} blocked in test: {args!r}")
            kwargs["env"] = _protected_subprocess_env(kwargs.get("env"))
            super().__init__(guarded_gate if guarded_gate is not None else args, *popenargs, **kwargs)

    def is_own_test_process(pid):
        if pid == os.getpid():
            return True
        try:
            import psutil

            process = psutil.Process(pid)
            while process is not None:
                if process.ppid() == os.getpid():
                    return True
                process = process.parent()
        except Exception:
            return False
        return False

    def guarded_os_kill(pid, sig):
        if sig != 0 and not is_own_test_process(pid):
            raise RuntimeError(f"real foreign process termination blocked in test: PID {pid}")
        return real_os_kill(pid, sig)

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)
    monkeypatch.setattr(os, "kill", guarded_os_kill)

    try:
        import psutil
    except ImportError:
        return

    real_terminate = psutil.Process.terminate
    real_kill = psutil.Process.kill

    def guarded_terminate(process):
        if not is_own_test_process(process.pid):
            raise RuntimeError(
                f"real foreign process termination blocked in test: PID {process.pid}"
            )
        return real_terminate(process)

    def guarded_kill(process):
        if not is_own_test_process(process.pid):
            raise RuntimeError(
                f"real foreign process kill blocked in test: PID {process.pid}"
            )
        return real_kill(process)

    monkeypatch.setattr(psutil.Process, "terminate", guarded_terminate)
    monkeypatch.setattr(psutil.Process, "kill", guarded_kill)


@pytest.fixture(autouse=True)
def _guard_real_worker_repo_registry(monkeypatch):
    """Isolate the host-wide trusted repo registry (~/.bach/worker_repo_registry.v1.json).

    On hosts where a real registry is present (e.g. Mac Studio), tests that exercise
    unbound tasks or synthesize custom tasks without setting up an explicit repo registry
    must not fail with repository_unverified against the host file (T-20261107-308602710).
    Tests that test the registry directly and isolate HOME/USERPROFILE to tmp_path are unaffected.
    """
    from hub._services.chat import worker_repo_registry

    orig_reg_path = worker_repo_registry.registry_path
    real_reg = _HOME_BACH_DIR / "worker_repo_registry.v1.json"
    fake_reg = Path(os.environ["BACH_RUNTIME_DIR"]) / "isolated_worker_repo_registry.json"

    def safe_registry_path():
        cur = orig_reg_path()
        if cur == real_reg and real_reg.exists():
            return fake_reg
        return cur

    monkeypatch.setattr(worker_repo_registry, "registry_path", safe_registry_path)


@pytest.fixture
def isolated_runtime(tmp_path, monkeypatch):
    """Yield an isolated BACH runtime directory for a single test.

    Mirrors the user's ~/.bach/.runtime into a temp directory if it exists,
    sets BACH_RUNTIME_DIR to that directory, and restores the previous value
    after the test.
    """
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)

    user_runtime = _HOME_BACH_DIR / ".runtime"
    if user_runtime.exists():
        if user_runtime.is_dir():
            shutil.copytree(user_runtime, runtime_dir, dirs_exist_ok=True)
        else:
            shutil.copy2(user_runtime, runtime_dir / user_runtime.name)

    monkeypatch.setenv("BACH_RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setenv("BACH_RUNTIME", str(runtime_dir))
    yield runtime_dir


@pytest.fixture
def run_mcp_stdio():
    """Run a coroutine that drives a stdio MCP child; fail instead of hanging.

    A child that lives but never answers made the Mac suite wait forever
    (T-20261107-512211369). ``asyncio.TimeoutError`` is raised after ``timeout`` seconds.
    """
    import asyncio

    def run(coro, timeout=180):
        return asyncio.run(asyncio.wait_for(coro, timeout))

    return run


@pytest.fixture(autouse=True)
def _fixed_name_model(monkeypatch):
    """anonymizer-modul arbeitet nie ohne Sprachmodell; Tests bekommen eines ohne Treffer.

    Die Regel bleibt: Wer die Ablehnung oder bestimmte Treffer prüft, setzt das selbst und überschreibt diesen Stand.
    """
    try:
        from anonymizer_modul import core
    except ImportError:
        return
    if core.SPACY_AVAILABLE and core._get_spacy_model("de_core_news_lg") is not None:
        return  # echtes Modell vorhanden: nichts ersetzen
    monkeypatch.setattr(core, "SPACY_AVAILABLE", True)
    monkeypatch.setattr(core, "_get_spacy_model", lambda _name: object())
    monkeypatch.setattr(core, "detect_person_names_ner", lambda *_args, **_kwargs: [])
