"""Trusted task-to-repository bindings for isolated worker source trees.

The registry is deliberately outside every task worktree. Worker hooks only
read it; source provisioning is an explicit operator action implemented in
``worker_git`` and never runs as part of a provider or pre-tool hook.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from hub._services import repo_names

REGISTRY_SCHEMA = "bach.worker-repo-registry.v1"
ENROLLED_SCHEMA = "bach.worker-repo-registry.v2"
# New name first; a registry that still carries the old key keeps working (repo_names).
DEFAULT_TASK_REPOSITORY = "open201miles/mile200"
_REPOSITORY_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?/[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?\Z")
_TASK_ID = re.compile(r"[1-9][0-9]{0,18}\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")
_OPERATOR_ID = re.compile(r"operator:[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}\Z")
_MAX_REGISTRY_BYTES = 1_048_576
_log = logging.getLogger(__name__)


class RepositoryBindingError(RuntimeError):
    """A trusted task repository or its source clone could not be confirmed."""

    def __init__(self, message, *, reason_code="repository_unverified"):
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class RepositoryBinding:
    task_id: int
    repository: str
    origin: str
    default_branch: str
    source_sha: str
    task_version: str | None = None


def registry_path() -> Path:
    """Return the fixed per-user registry path; environment overrides are forbidden."""
    return Path.home() / ".bach" / "worker_repo_registry.v1.json"


def source_root() -> Path:
    """Return the fixed source-clone root, separate from task worktrees."""
    return Path.home() / ".bach" / "task-repo-sources"


def canonical_task_id(value) -> int:
    if isinstance(value, bool) or not (type(value) is int or type(value) is str):
        raise RepositoryBindingError("Task-Repo-Bindung fehlt oder ist ungültig")
    raw = str(value)
    if not _TASK_ID.fullmatch(raw) or int(raw) > 2**63 - 1:
        raise RepositoryBindingError("Task-Repo-Bindung fehlt oder ist ungültig")
    return int(raw)


def canonical_repository_id(value) -> str:
    if type(value) is not str or not _REPOSITORY_ID.fullmatch(value):
        raise RepositoryBindingError("Kanonische Repository-ID fehlt oder ist ungültig")
    owner, name = value.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise RepositoryBindingError("Kanonische Repository-ID fehlt oder ist ungültig")
    return value


def canonical_default_branch(value) -> str:
    if (type(value) is not str or not _BRANCH.fullmatch(value)
            or value.startswith("/") or value.endswith("/") or "//" in value
            or ".." in value or "@{" in value
            or any(part.endswith(".lock") for part in value.split("/"))):
        raise RepositoryBindingError("Repo-Registry enthält einen ungültigen Default-Branch")
    return value


def _json_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RepositoryBindingError("Trusted Repo-Registry enthält doppelte Felder")
        result[key] = value
    return result


def _read_registry_bytes(path: Path) -> bytes:
    try:
        expected_parent = Path.home() / ".bach"
        if (expected_parent.is_symlink() or path.parent != expected_parent
                or expected_parent.resolve(strict=True) != expected_parent):
            raise RepositoryBindingError("Trusted Repo-Registry liegt nicht im geschützten lokalen BACH-Verzeichnis")
        parent_info = expected_parent.stat()
        if not stat.S_ISDIR(parent_info.st_mode):
            raise RepositoryBindingError("Trusted Repo-Registry-Elternpfad ist kein Verzeichnis")
        if os.name != "nt" and parent_info.st_mode & 0o077:
            raise RepositoryBindingError("BACH-Konfigurationsverzeichnis ist nicht auf den Eigentümer beschränkt")
        if os.name != "nt" and hasattr(os, "getuid") and parent_info.st_uid != os.getuid():
            raise RepositoryBindingError("BACH-Konfigurationsverzeichnis gehört nicht dem aktuellen Eigentümer")
        if path.is_symlink():
            raise RepositoryBindingError("Trusted Repo-Registry ist ein Symlink")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_REGISTRY_BYTES:
                raise RepositoryBindingError("Trusted Repo-Registry ist keine zulässige reguläre Datei")
            if os.name != "nt" and info.st_mode & 0o077:
                raise RepositoryBindingError("Trusted Repo-Registry ist nicht auf den Eigentümer beschränkt")
            if os.name != "nt" and hasattr(os, "getuid") and info.st_uid != os.getuid():
                raise RepositoryBindingError("Trusted Repo-Registry gehört nicht dem aktuellen Eigentümer")
            chunks = []
            remaining = _MAX_REGISTRY_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            if len(raw) > _MAX_REGISTRY_BYTES:
                raise RepositoryBindingError("Trusted Repo-Registry überschreitet das Größenlimit")
            return raw
        finally:
            os.close(descriptor)
    except RepositoryBindingError:
        raise
    except OSError:
        raise RepositoryBindingError("Trusted Repo-Registry fehlt oder ist nicht lesbar") from None


def load_registry(path: Path | None = None) -> dict:
    """Read and strictly validate the trusted, task-keyed repository registry."""
    selected = path or registry_path()
    try:
        value = json.loads(_read_registry_bytes(selected).decode("utf-8"),
                           object_pairs_hook=_json_no_duplicates)
    except RepositoryBindingError:
        raise
    except (UnicodeError, ValueError, TypeError):
        raise RepositoryBindingError("Trusted Repo-Registry ist ungültig") from None
    if (not isinstance(value, dict) or set(value) != {"schema", "repositories", "tasks"}
            or value.get("schema") not in {REGISTRY_SCHEMA, ENROLLED_SCHEMA}
            or not isinstance(value.get("repositories"), dict)
            or not isinstance(value.get("tasks"), dict)):
        raise RepositoryBindingError("Trusted Repo-Registry hat ein nicht unterstütztes Schema")

    repositories = value["repositories"]
    for repository_id, record in repositories.items():
        canonical_repository_id(repository_id)
        expected_origin = f"https://github.com/{repository_id}"
        if (not isinstance(record, dict)
                or set(record) != {"origin", "default_branch", "visibility"}
                or record.get("origin") != expected_origin
                or record.get("visibility") != "public"):
            raise RepositoryBindingError("Trusted Repo-Registry enthält einen ungültigen Repo-Eintrag")
        canonical_default_branch(record.get("default_branch"))

    for task_key, task_record in value["tasks"].items():
        if type(task_key) is not str or not _TASK_ID.fullmatch(task_key):
            raise RepositoryBindingError("Trusted Repo-Registry enthält eine ungültige Task-ID")
        canonical_task_id(task_key)
        legacy = {"repository", "source_sha"}
        enrolled = legacy | {"task_version", "operator", "registered_at", "source_proof_sha256"}
        if (not isinstance(task_record, dict)
                or set(task_record) not in (legacy, enrolled)
                or value["schema"] == REGISTRY_SCHEMA and set(task_record) != legacy):
            raise RepositoryBindingError("Trusted Repo-Registry enthält eine ungültige Task-Bindung")
        repository_id = task_record.get("repository")
        canonical_repository_id(repository_id)
        if repository_id not in repositories:
            raise RepositoryBindingError("Task-Repo-Bindung verweist auf keinen registrierten Repo-Eintrag")
        if type(task_record.get("source_sha")) is not str or not _SHA.fullmatch(task_record["source_sha"]):
            raise RepositoryBindingError("Task-Repo-Bindung enthält keinen gültigen öffentlichen Source-Pin")
        if set(task_record) == enrolled:
            if (any(type(task_record[k]) is not str or re.fullmatch(r"[0-9a-f]{64}", task_record[k]) is None
                    for k in ("task_version", "source_proof_sha256"))
                    or type(task_record["operator"]) is not str
                    or re.fullmatch(r"operator:[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}", task_record["operator"]) is None):
                raise RepositoryBindingError("Versionierte Operatorbindung ist ungültig")
            try:
                timestamp = datetime.fromisoformat(task_record["registered_at"])
                if timestamp.tzinfo is None:
                    raise ValueError
            except (ValueError, TypeError):
                raise RepositoryBindingError("Operatorzeitpunkt ist ungültig") from None
    return value


def is_verified_result_only_task(snapshot, slot, allowed_repositories):
    """Recognise an explicitly routed result-only task with no repository binding."""
    from ..worker_completion_contract import parse_contract
    slot_id = slot.get("id")
    raw_contract = snapshot.get("completion_contract_json")
    if raw_contract is None:
        result_only_contract = True
    else:
        parsed = parse_contract(raw_contract)
        result_only_contract = (parsed is not None and all(
            item["kind"] != "git_blob_sha256" for item in parsed["criteria"]))
    if (not isinstance(slot_id, str) or not slot_id or snapshot.get("assigned_slot") != slot_id
            or slot.get("allowed_tools") != ["task_manage"]
            or allowed_repositories or not registry_path().exists()
            or snapshot.get("github_pr_review_required") not in (None, False, 0)
            or not result_only_contract):
        return False
    return str(canonical_task_id(snapshot.get("id"))) not in load_registry()["tasks"]


def resolve_task_repository(task_id, *, path: Path | None = None) -> RepositoryBinding:
    tid = canonical_task_id(task_id)
    registry = load_registry(path)
    task_record = registry["tasks"].get(str(tid))
    if task_record is None:
        raise RepositoryBindingError("Für diese Task fehlt eine vertrauenswürdige Repo-Bindung")
    repository_id = task_record["repository"]
    record = registry["repositories"][repository_id]
    version = task_record.get("task_version")
    return RepositoryBinding(tid, repository_id, record["origin"], record["default_branch"],
                             task_record["source_sha"], version)


def _require_unleased_enrollment_task(conn, task_id, task_version, *, allow_open=False):
    """Validate the task under its native writer lock before enrollment."""
    from hub._services import task_lease as native

    row = native._row(conn, task_id)
    if row is None:
        raise RepositoryBindingError("Task ist nicht mehr vorhanden")
    if native.task_content_version(row) != task_version:
        raise RepositoryBindingError("Taskversion änderte sich; frisch zuordnen")
    allowed_statuses = native.CLAIMABLE_STATUSES if allow_open else {"pending"}
    if row.get("status") not in allowed_statuses:
        raise RepositoryBindingError("Task ist nicht mehr ausstehend und frei")
    state = native._lease_state(row, datetime.now(timezone.utc), native.LeaseConfig.from_env())
    if (state.get("live") or row.get("claim_id") or row.get("claimed_by")):
        raise RepositoryBindingError("Task hat einen aktiven oder nicht eindeutig gelösten Claim")


def enroll_task_repository(client, task_id, *, repository, task_version, source_sha,
                           expected_registry_sha256, operator, rebind_existing=False):
    """Explicit trusted operator repair, never a provider/selector fallback.

    The operator establishes the semantic task-to-project mapping independently.
    This entry point verifies native task identity/version, existing public repo
    authority and real pinned-source evidence; supplied hashes grant nothing.
    Existing bindings change only with explicit same-repository rebind, a fresh
    task version, no live lease, and no existing task worktree. Repository authority
    belongs to the stable task ID; later ordinary content updates cannot grant
    another repository. Every execution still needs its separate current lease.
    """
    from hub._services.task_lease_client import TaskLeaseClient
    if type(client) is not TaskLeaseClient or client.mode != "local" or client._conn is not None:
        raise RepositoryBindingError("Lokaler kanonischer Tasklead ohne geborgene Connection erforderlich")
    # Registration is a lead-side operator operation, never authority supplied
    # by an injected DB/transport or a caller-replaced snapshot method.
    database = Path.home() / ".bach" / "bach.db"
    if (database.is_symlink() or not database.is_file()
            or database.resolve(strict=True) != database
            or client._db_path is not None and Path(client._db_path) != database
            or getattr(client._task_policy_snapshot, "__func__", None) is not TaskLeaseClient._task_policy_snapshot
            or getattr(client._get_local_connection, "__func__", None) is not TaskLeaseClient._get_local_connection):
        raise RepositoryBindingError("Taskclient ist nicht an die kanonische Lead-Datei gebunden")
    identity = database.stat()
    if not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1 or os.name != "nt" and identity.st_uid != os.getuid():
        raise RepositoryBindingError("Kanonische Taskdatei ist nicht physisch eigentümergebunden")
    def current_task_version(tid, *, read_only=False):
        current = database.lstat()
        if (not stat.S_ISREG(current.st_mode) or current.st_dev != identity.st_dev
                or current.st_ino != identity.st_ino):
            raise RepositoryBindingError("Kanonische Taskdatei wurde ausgetauscht")
        # This same-authority reader has no ensure_schema/migration path.
        observed = client._task_policy_snapshot(tid, _read_only=read_only)
        if (not isinstance(observed, dict) or observed.get("schema") != "bach.task-worker-policy-override.v1"
                or observed.get("availability") != "available" or observed.get("task_id") != tid):
            raise RepositoryBindingError("Kanonischer Taskreadback fehlt")
        return observed.get("task_version")
    tid = canonical_task_id(task_id)
    canonical_repository_id(repository)
    if (type(rebind_existing) is not bool
            or type(operator) is not str or re.fullmatch(r"operator:[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}", operator) is None
            or any(type(v) is not str or re.fullmatch(r"[0-9a-f]{64}", v) is None
                   for v in (task_version, expected_registry_sha256))
            or type(source_sha) is not str or _SHA.fullmatch(source_sha) is None):
        raise RepositoryBindingError("Operator-CAS-Pins sind ungültig")
    path = registry_path()
    marker = path.with_name(path.name + ".operator-lock")
    # Same canonical operator marker as source maintenance, not another registry.
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = None
    temporary = None
    enrollment_conn = None
    try:
        initial = _read_registry_bytes(path)
        if hashlib.sha256(initial).hexdigest() != expected_registry_sha256:
            raise RepositoryBindingError("Registry änderte sich; frisch lesen")
        registry = load_registry()
        existing = registry["tasks"].get(str(tid))
        if existing is not None:
            if (not rebind_existing or existing.get("repository") != repository
                    or existing.get("task_version") not in (None, task_version)):
                raise RepositoryBindingError("Vorhandene Taskbindung erfordert expliziten gleichen Repo-Rebind")
            from hub import worker_git
            target = worker_git.get_worktrees_dir() / f"task-{tid}"
            if target.exists() or target.is_symlink():
                raise RepositoryBindingError("Bestehender Task-Arbeitsbaum muss vor dem Source-Rebind erhalten und separat geprüft werden")
            lease = client.read(tid)
            if lease.leased or lease.status != "pending":
                raise RepositoryBindingError("Task hat keinen unbelegten Pending-Status für den Source-Rebind")
        elif rebind_existing:
            raise RepositoryBindingError("Source-Rebind braucht eine vorhandene Taskbindung")
        record = registry["repositories"].get(repository)
        if record is None:
            raise RepositoryBindingError("Projekt-Repository ist nicht kanonisch registriert")
        binding = RepositoryBinding(tid, repository, record["origin"], record["default_branch"], source_sha, task_version)
        if current_task_version(tid) != task_version:
            raise RepositoryBindingError("Taskversion änderte sich; frisch zuordnen")
        from hub import worker_git
        validate_source = getattr(worker_git, "_validate_pinned_source_clone", None)
        physical_source = getattr(worker_git, "_safe_source_clone_path", None)
        if not callable(validate_source) or not callable(physical_source):
            raise RepositoryBindingError("Installierter Sourceowner unterstützt keine gepinnte Enrollmentprüfung")
        source = physical_source(binding)
        if source != source_clone_path(repository, source_sha):
            raise RepositoryBindingError("Sourceowner bestätigt nicht den kanonischen Clonepfad")
        from .worker_write_guard import _scan_locks, has_blocking_hook_guards
        def source_fences():
            # The canonical scanner accepts directories. Scanning the registry
            # parent also observes locks protecting this existing file.
            for target in (path.parent, source):
                observed = _scan_locks(target)
                if has_blocking_hook_guards(observed, target):
                    raise RepositoryBindingError("Sourcefence-Scan ist unvollständig")
        source_fences()
        if marker.exists():
            raise RepositoryBindingError("Kanonische Source-Operatorfence ist belegt")
        proof = validate_source(source, binding, require_current=True)
        if (not isinstance(proof, dict) or proof.get("schema") != "bach.task-public-source.v2"
                or proof.get("source_ref") != f"refs/heads/{record['default_branch']}"
                or proof.get("repository") != repository
                or proof.get("source_sha") != source_sha or proof.get("origin") != record["origin"]
                or proof.get("visibility") != "public" or proof.get("private") is not False
                or proof.get("metadata_verified") is not True or proof.get("ref_verified") is not True):
            raise RepositoryBindingError("Public-Source-Owner bestätigt die Zuordnung nicht")
        descriptor = os.open(marker, flags, 0o600)
        marker_identity = os.fstat(descriptor)
        if (not stat.S_ISREG(marker_identity.st_mode) or marker_identity.st_nlink != 1
                or os.name != "nt" and (marker_identity.st_uid != os.getuid() or marker_identity.st_mode & 0o077)):
            raise RepositoryBindingError("Operatorfence ist keine reguläre Datei")
        source_fences()
        # Recheck the same physical immutable source while holding the existing
        # cooperative source-maintenance marker; caller assertions are unused.
        rechecked = validate_source(source, binding, require_current=True)
        if any(rechecked.get(k) != proof.get(k) for k in
               ("repository", "origin", "source_sha", "source_ref", "visibility", "private", "metadata_verified", "ref_verified")):
            raise RepositoryBindingError("Sourceowner änderte seine Bestätigung")
        if _read_registry_bytes(path) != initial or current_task_version(tid) != task_version:
            raise RepositoryBindingError("Task oder Registry änderte sich vor Enrollment")
        registered_at = datetime.now(timezone.utc).isoformat()
        registry["schema"] = ENROLLED_SCHEMA
        enrollment_record = {"repository": repository, "source_sha": source_sha,
            "task_version": task_version, "operator": operator, "registered_at": registered_at,
            "source_proof_sha256": hashlib.sha256(json.dumps(proof, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}
        registry["tasks"][str(tid)] = enrollment_record
        raw = (json.dumps(registry, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".repo-enrollment-", delete=False) as output:
            temporary = Path(output.name)
            os.chmod(temporary, 0o600)
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        # Keep the established lock order: registry operator fence, then TaskDB
        # writer fence. Lease/acquire operations take only TaskDB, so a concurrent
        # claim either wins first and is rejected below, or waits until this
        # binding has been published and the read-only transaction released.
        _assert_database_identity(database, identity)
        try:
            enrollment_conn = sqlite3.connect(
                database.as_uri() + "?mode=rw", uri=True, timeout=30.0, isolation_level=None)
        except sqlite3.Error:
            raise RepositoryBindingError("Kanonische Taskdatei ist nicht schreibgesperrt lesbar") from None
        enrollment_conn.row_factory = sqlite3.Row
        _assert_database_identity(database, identity)
        main_files = [row[2] for row in enrollment_conn.execute("PRAGMA database_list") if row[1] == "main"]
        if main_files != [str(database)]:
            raise RepositoryBindingError("Taskverbindung ist nicht an die kanonische Lead-Datei gebunden")
        try:
            enrollment_conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if isinstance(code, int) and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise RepositoryBindingError("TaskDB-Schreibfence ist belegt; Enrollment erneut prüfen",
                                             reason_code="taskdb_busy") from None
            raise RepositoryBindingError("TaskDB-Schreibfence konnte nicht bestätigt werden",
                                         reason_code="taskdb_unavailable") from None
        _require_unleased_enrollment_task(enrollment_conn, tid, task_version,
                                          allow_open=existing is None)
        _assert_database_identity(database, identity)
        if (_read_registry_bytes(path) != initial
                or marker.lstat().st_ino != marker_identity.st_ino
                or rebind_existing and (target.exists() or target.is_symlink())):
            raise RepositoryBindingError("Enrollmentfence, Task-Status oder Preimage änderte sich")
        replace_error_recovered = False
        try:
            os.replace(temporary, path)
            temporary = None
        except OSError:
            # A failed replace call is normally pre-publication, but verify the
            # exact target before telling the operator that nothing was written.
            try:
                replaced_bytes = _read_registry_bytes(path)
            except Exception:
                raise RepositoryBindingError(
                    "Registryzustand nach Replace-Fehler unbestätigt; Enrollment erneut frisch prüfen",
                    reason_code="registry_published_unconfirmed") from None
            if replaced_bytes == initial:
                raise RepositoryBindingError(
                    "Registry blieb unverändert; Enrollment wurde nicht veröffentlicht",
                    reason_code="registry_publish_failed") from None
            if replaced_bytes != raw:
                raise RepositoryBindingError(
                    "Registryzustand nach Replace-Fehler unbestätigt; Enrollment erneut frisch prüfen",
                    reason_code="registry_published_unconfirmed") from None
            temporary = None
            replace_error_recovered = True

        directory_fsync = "not_supported"
        if os.name != "nt":
            try:
                directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
                directory_fsync = "confirmed"
            except OSError:
                directory_fsync = "unconfirmed"

        try:
            published_bytes = _read_registry_bytes(path)
            if published_bytes != raw:
                raise RepositoryBindingError("Veröffentlichte Registry weicht von der beabsichtigten Bindung ab")
            observed = resolve_task_repository(tid)
            if observed != binding:
                raise RepositoryBindingError("Veröffentlichte Task-Repo-Bindung stimmt nicht überein")
            if current_task_version(tid, read_only=True) != task_version:
                raise RepositoryBindingError("Task-Readback änderte sich nach der Veröffentlichung")
        except Exception:
            raise RepositoryBindingError(
                "Registry wurde ersetzt, aber frische Registry- und Taskreadbacks bestätigen die beabsichtigte Bindung nicht; Zustand erneut prüfen",
                reason_code="registry_published_unconfirmed") from None
        release_confirmed = True
        try:
            enrollment_conn.rollback()  # No TaskDB fields change; release the lease fence.
        except sqlite3.Error:
            release_confirmed = False
        try:
            enrollment_conn.close()
        except sqlite3.Error:
            release_confirmed = False
        finally:
            enrollment_conn = None
        if not release_confirmed:
            raise RepositoryBindingError(
                "Registry wurde ersetzt und Readbacks stimmen; TaskDB-Freigabe blieb unbestätigt; Zustand erneut prüfen",
                reason_code="registry_published_unconfirmed") from None
        return {"task_id": tid, "repository": repository, "source_sha": source_sha,
                "task_version": task_version, "operator": operator,
                "registry_sha256": hashlib.sha256(published_bytes).hexdigest(),
                "registered_at": registered_at, "task_mutated": False,
                "publication_state": ("verified_durability_unconfirmed" if directory_fsync == "unconfirmed"
                                      else "verified_after_replace_error" if replace_error_recovered
                                      else "verified"),
                "registry_readback_verified": True, "task_readback_verified": True,
                "directory_fsync": directory_fsync}
    except FileExistsError:
        raise RepositoryBindingError("Kanonische Source-Operatorfence ist belegt") from None
    finally:
        if enrollment_conn is not None:
            try:
                if enrollment_conn.in_transaction:
                    enrollment_conn.rollback()
            finally:
                enrollment_conn.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if descriptor is not None:
            try:
                current = marker.lstat()
            except FileNotFoundError:
                current = None
            finally:
                os.close(descriptor)
            if (current is not None and current.st_ino == marker_identity.st_ino
                    and current.st_dev == marker_identity.st_dev):
                marker.unlink()


def source_clone_path(repository_id: str, source_sha: str, *, root: Path | None = None) -> Path:
    repository_id = canonical_repository_id(repository_id)
    if type(source_sha) is not str or not _SHA.fullmatch(source_sha):
        raise RepositoryBindingError("Öffentlicher Source-Pin ist ungültig")
    owner, name = repository_id.split("/", 1)
    source_root_path = root or source_root()
    path = source_root_path / owner / name / source_sha
    # The layout is entirely derived from validated owner/repo/SHA fields.
    if any(part in {".", ".."} for part in path.parts):
        raise RepositoryBindingError("Public-Source-Pfad ist ungültig")
    return path


class _RegistryWriter:
    """Existing operator fence shared by enrollment and native child inheritance."""

    def __init__(self, expected_sha256=None):
        self.path = registry_path()
        self.marker = self.path.with_name(self.path.name + ".operator-lock")
        self.expected = expected_sha256
        self.descriptor = None
        self.identity = None
        self.before = None

    def __enter__(self):
        if self.expected is not None and (
                type(self.expected) is not str or re.fullmatch(r"[0-9a-f]{64}", self.expected) is None):
            raise RepositoryBindingError("Registry-CAS-Pin ist ungültig", reason_code="registry_changed")
        self.before = _read_registry_bytes(self.path)
        if self.expected is not None and hashlib.sha256(self.before).hexdigest() != self.expected:
            raise RepositoryBindingError("Registry wurde geändert; frisch lesen", reason_code="registry_changed")
        self.check_fences()  # No marker creation beneath an already active native lock.
        try:
            self.descriptor = os.open(self.marker,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            raise RepositoryBindingError("Registry-Schreibfence ist belegt", reason_code="registry_busy") from None
        try:
            self.identity = os.fstat(self.descriptor)
            if (not stat.S_ISREG(self.identity.st_mode) or self.identity.st_nlink != 1
                    or os.name != "nt" and (self.identity.st_uid != os.getuid()
                                            or self.identity.st_mode & 0o077)):
                raise RepositoryBindingError("Registry-Schreibfence ist ungültig", reason_code="registry_busy")
            self.check_fences()
            self.assert_current()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def check_fences(self):
        from .worker_write_guard import _scan_locks, has_blocking_hook_guards
        try:
            if has_blocking_hook_guards(_scan_locks(self.path.parent), self.path.parent):
                raise ValueError
        except Exception:
            raise RepositoryBindingError("Native Registry-Sperrprüfung nicht bestätigt",
                                         reason_code="registry_fence_unavailable") from None

    def assert_current(self):
        try:
            current = self.marker.lstat()
            unchanged = ((current.st_dev, current.st_ino) == (self.identity.st_dev, self.identity.st_ino)
                         and stat.S_ISREG(current.st_mode) and current.st_nlink == 1
                         and (os.name == "nt" or current.st_uid == os.getuid() and not current.st_mode & 0o077))
        except OSError:
            unchanged = False
        if not unchanged:
            raise RepositoryBindingError("Registry-Schreibfence wurde geändert", reason_code="registry_changed")
        if _read_registry_bytes(self.path) != self.before:
            raise RepositoryBindingError("Registry-Preimage wurde geändert", reason_code="registry_changed")

    def publish(self, value):
        self.assert_current()
        raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        if len(raw) > _MAX_REGISTRY_BYTES:
            raise RepositoryBindingError("Registry überschreitet das Größenlimit", reason_code="registry_changed")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".repo-inherit-", delete=False) as output:
                temporary = Path(output.name)
                os.chmod(temporary, 0o600)
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            self.assert_current()
            os.replace(temporary, self.path)
            temporary = None
            self.before = raw
            if os.name != "nt":
                directory = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            self.assert_current()
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def __exit__(self, *_):
        if self.descriptor is None:
            return
        descriptor = self.descriptor
        self.descriptor = None
        try:
            current = self.marker.lstat()
        except OSError:
            current = None
        try:
            os.close(descriptor)
        finally:
            if (current is not None and self.identity is not None
                    and (current.st_dev, current.st_ino) == (self.identity.st_dev, self.identity.st_ino)):
                self.marker.unlink(missing_ok=True)


def _canonical_review_client(client):
    from hub._services.task_lease_client import TaskLeaseClient
    database = Path.home() / ".bach" / "bach.db"
    if (type(client) is not TaskLeaseClient or client.mode != "local" or client._conn is not None
            or client._db_path is not None and Path(client._db_path) != database
            or getattr(client._get_local_connection, "__func__", None) is not TaskLeaseClient._get_local_connection):
        raise RepositoryBindingError("Kanonischer lokaler Leadclient erforderlich", reason_code="canonical_lead_required")
    try:
        identity = database.lstat()
        if (database.is_symlink() or database.resolve(strict=True) != database
                or not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1
                or os.name != "nt" and identity.st_uid != os.getuid()):
            raise OSError
    except OSError:
        raise RepositoryBindingError("Kanonische Lead-Datei nicht bestätigt", reason_code="canonical_lead_required") from None
    return database, identity


def _assert_database_identity(database, identity):
    try:
        current = database.lstat()
        valid = (stat.S_ISREG(current.st_mode) and current.st_nlink == 1
                 and (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino))
    except OSError:
        valid = False
    if not valid:
        raise RepositoryBindingError("Kanonische Lead-Datei wurde geändert", reason_code="canonical_lead_required")


def canonical_review_connection(conn):
    """No side effects: a borrowed or test database must never write live registry state."""
    database = Path.home() / ".bach" / "bach.db"
    try:
        files = [row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"]
        return (not conn.in_transaction and files == [str(database)]
                and database.is_file() and not database.is_symlink()
                and database.resolve(strict=True) == database)
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return False


def _review_repository_evidence(conn, task_id, task_version):
    from hub._services import worker_result_review as review
    from hub._services.worker_result_provenance import source_kind
    found = review._intent(conn, task_id)
    if found is None:
        raise RepositoryBindingError("Privater Review-Intent fehlt oder ist ungültig",
                                     reason_code="review_provenance_unavailable")
    task = found["task"]
    if task.get("status") not in {"pending", "open"} or task.get("claim_id"):
        raise RepositoryBindingError("Review ist nicht frei und ausstehend", reason_code="review_not_pending")
    if review.task_content_version(task) != task_version:
        raise RepositoryBindingError("Review-Auftragsversion wurde geändert", reason_code="review_provenance_changed")
    pair = review._intent_target(conn, found)
    if pair is None or source_kind(pair[0]) != "native":
        raise RepositoryBindingError("Frische native Parent-/Result-Provenienz fehlt",
                                     reason_code="review_provenance_unavailable")
    target, authority = pair
    pin = (found["row"]["intent_sha256"], target["task_id"], target["result_id"],
           target["result_revision"], target["task_version"], task_version,
           authority["policy_version"], authority["identity_version"])
    return found, target, authority, pin


def enroll_review_task_repository(client, review_task_id, *, task_version,
                                  expected_registry_sha256, operator):
    """Derive a native review's repository solely from its verified parent result.

    It inherits the parent's immutable source pin; it never provisions a clone,
    substitutes a current main revision, issues review grants or accepts results.
    Canonical source checks happen outside SQLite transactions. Final intent,
    task and result CAS run under the SQLite writer while the existing registry
    operator fence is held. No alternate registry or caller-selected repo exists.
    """
    from hub import worker_git
    from hub._services import worker_result_review as review
    from .worker_write_guard import _scan_locks, has_blocking_hook_guards
    tid = canonical_task_id(review_task_id)
    if (type(task_version) is not str or re.fullmatch(r"[0-9a-f]{64}", task_version) is None
            or type(operator) is not str
            or re.fullmatch(r"operator:[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}", operator) is None):
        raise RepositoryBindingError("Review-Enrollment-Pins sind ungültig", reason_code="review_provenance_changed")
    if (type(expected_registry_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", expected_registry_sha256) is None):
        raise RepositoryBindingError("Expliziter Registry-CAS-Pin fehlt oder ist ungültig",
                                     reason_code="registry_changed")
    database, identity = _canonical_review_client(client)
    conn = client._get_local_connection()
    try:
        with _RegistryWriter(expected_registry_sha256) as writer:
            _assert_database_identity(database, identity)
            found, target, authority, initial_pin = _review_repository_evidence(conn, tid, task_version)
            data = load_registry()
            parent = data["tasks"].get(str(target["task_id"]))
            if parent is None:
                raise RepositoryBindingError("Verifizierte Repository-Bindung des Elternresultats fehlt",
                                             reason_code="parent_binding_missing")
            repository = parent["repository"]
            record = data["repositories"][repository]
            parent_binding = RepositoryBinding(target["task_id"], repository, record["origin"],
                record["default_branch"], parent["source_sha"], parent.get("task_version"))
            existing = data["tasks"].get(str(tid))
            if existing is not None and any(existing.get(key) != parent[key] for key in ("repository", "source_sha")):
                raise RepositoryBindingError("Vorhandene Review-Bindung widerspricht dem Elternresultat",
                                             reason_code="review_binding_conflict")

            def verify_source():
                try:
                    source = worker_git._safe_source_clone_path(parent_binding)
                    if source != source_clone_path(repository, parent_binding.source_sha):
                        raise ValueError
                    for path in (writer.path.parent, source):
                        if has_blocking_hook_guards(_scan_locks(path), path):
                            raise ValueError
                    proof = worker_git._validate_pinned_source_clone(source, parent_binding, require_current=False)
                    expected = {"schema": "bach.task-public-source.v2", "repository": repository,
                        "origin": parent_binding.origin, "source_sha": parent_binding.source_sha,
                        "source_ref": "refs/heads/" + parent_binding.default_branch,
                        "visibility": "public", "private": False, "metadata_verified": True, "ref_verified": True}
                    if (not isinstance(proof, dict)
                            or any(proof.get(k) != value for k, value in expected.items())
                            or proof.get("private") is not False
                            or proof.get("metadata_verified") is not True
                            or proof.get("ref_verified") is not True):
                        raise ValueError
                    return proof
                except (RuntimeError, OSError, ValueError, TypeError, KeyError):
                    raise RepositoryBindingError("Gepinnte Parent-Source ist nicht frisch bestätigt",
                                                 reason_code="review_source_unverified") from None

            verify_source()
            proof = verify_source()
            fresh_found, fresh_target, fresh_authority, fresh_pin = _review_repository_evidence(conn, tid, task_version)
            if fresh_pin != initial_pin:
                raise RepositoryBindingError("Review-Provenienz wurde vor Enrollment geändert",
                                             reason_code="review_provenance_changed")
            _assert_database_identity(database, identity)
            conn.execute("BEGIN IMMEDIATE")
            try:
                # No Git, network or nested DB client reads while holding this writer.
                current = review._intent(conn, tid)
                if (current is None or current["row"]["intent_sha256"] != fresh_found["row"]["intent_sha256"]
                        or review.task_content_version(current["task"]) != task_version
                        or current["task"].get("status") not in {"pending", "open"}
                        or current["task"].get("claim_id")
                        or not review._same_target_db(conn, fresh_target, fresh_authority)):
                    raise RepositoryBindingError("Review-/Parent-CAS ist nicht mehr aktuell",
                                                 reason_code="review_provenance_changed")
                _assert_database_identity(database, identity)
                writer.assert_current()
                if existing is None:
                    registered_at = datetime.now(timezone.utc).isoformat()
                    data["schema"] = ENROLLED_SCHEMA
                    data["tasks"][str(tid)] = {
                        "repository": repository, "source_sha": parent_binding.source_sha,
                        "task_version": task_version, "operator": operator, "registered_at": registered_at,
                        "source_proof_sha256": hashlib.sha256(json.dumps(
                            proof, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                    }
                    writer.publish(data)
            finally:
                conn.rollback()  # Only held the writer for a cross-store CAS; no task changes.
            observed = resolve_task_repository(tid)
            if (observed.repository != repository or observed.source_sha != parent_binding.source_sha):
                raise RepositoryBindingError("Review-Enrollment-Readback stimmt nicht", reason_code="registry_changed")
            return {"state": "already_bound" if existing is not None else "enrolled",
                    "task_id": tid, "parent_task_id": target["task_id"],
                    "target_result_id": target["result_id"], "repository": repository,
                    "source_sha": parent_binding.source_sha, "task_version": task_version,
                    "registry_sha256": hashlib.sha256(_read_registry_bytes(writer.path)).hexdigest(),
                    "task_mutated": False}
    finally:
        conn.close()


def _native_decomposition_receipt(conn, task_id, task_version=None):
    """Read the existing native audit relation, never IDs asserted by task text."""
    from hub._services import task_lease as native
    row = conn.execute(
        "SELECT id,new_value,field_changed FROM task_history "
        "WHERE task_id=? AND action='lease_decompose' ORDER BY id DESC LIMIT 1",
        (task_id,)).fetchone()
    if row is None:
        raise RepositoryBindingError("Kein nativer Zerlegungsbeleg vorhanden",
                                     reason_code="decomposition_receipt_missing")
    try:
        if row[2] != "lease" or type(row[1]) is not str or len(row[1]) > 65536:
            raise ValueError
        record = json.loads(row[1], object_pairs_hook=_json_no_duplicates)
        children = record["created_ids"]
        if (not isinstance(record, dict) or record.get("parent_closed") is not False
                or type(record.get("fence")) is not int or record["fence"] <= 0
                or task_version is not None and record.get("task_version") != task_version
                or not isinstance(children, list) or not 1 <= len(children) <= 100
                or len(set(children)) != len(children)
                or any(type(tid) is not int or canonical_task_id(tid) != tid for tid in children)
                or not isinstance(record.get("reused_ids"), list)
                or any(tid not in children for tid in record["reused_ids"])
                or any(type(record.get(key)) is not str
                       or re.fullmatch(r"[0-9a-f]{64}", record[key]) is None
                       for key in ("previous_task_version", "task_version"))):
            raise ValueError
        request_digest = record.get("request_sha256")
        if request_digest is not None and (type(request_digest) is not str
                or re.fullmatch(r"[0-9a-f]{64}", request_digest) is None):
            raise ValueError
        versions = record.get("child_task_versions")
        if versions is not None and (not isinstance(versions, dict)
                or set(versions) != {str(tid) for tid in children}
                or any(type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None
                       for value in versions.values())):
            raise ValueError
        return {**record, "event_id": row[0],
                "event_sha256": hashlib.sha256(row[1].encode()).hexdigest()}
    except (TypeError, ValueError, KeyError, RepositoryBindingError):
        raise RepositoryBindingError("Nativer Zerlegungsbeleg fehlt oder ist nicht aktuell",
                                     reason_code="decomposition_receipt_unavailable") from None


def inherit_decomposed_task_repositories(binding, *, expected_child_ids=None,
                                        request_sha256=None, inspect_only=False):
    """Complete an existing native decomposition under fresh holder and child CAS.

    Completion readback uses the native event and existing trusted bindings.
    Missing bindings need a matching native operation and exact parent/child
    content pins under a fresh canonical parent lease. Callers cannot choose
    other IDs, repositories, source pins or a different database.
    """
    from .worker_lease_binding import WorkerLeaseBinding
    from hub._services import task_lease as native
    if type(binding) is not WorkerLeaseBinding:
        raise RepositoryBindingError("Native Parentbindung fehlt", reason_code="parent_lease_unconfirmed")
    binding.assert_active(soft=True)
    client = binding._client
    database, identity = _canonical_review_client(client)
    version = binding._snapshot["task_version"]
    conn = client._get_local_connection()
    try:
        receipt = _native_decomposition_receipt(conn, binding.task_id)
        children = tuple(receipt["created_ids"])
        if expected_child_ids is not None and tuple(expected_child_ids) != children:
            raise RepositoryBindingError("Kind-IDs widersprechen dem nativen Beleg",
                                         reason_code="decomposition_receipt_unavailable")
        def holder_check():
            binding._assert_authority_active(soft=True)
            _assert_database_identity(database, identity)
            _parent, problem = native._load_for_holder(conn, binding.task_id,
                binding._ack.lease_id, binding._ack.fence, binding._clock(),
                native.LeaseConfig.from_env(), version)
            if problem:
                raise RepositoryBindingError("Aktuelle Parent-Lease nicht bestätigt",
                                             reason_code="parent_lease_unconfirmed")

        holder_check()
        with _RegistryWriter() as writer:
            data = load_registry()
            parent = data["tasks"].get(str(binding.task_id))
            if parent is None:
                raise RepositoryBindingError("Parent-Repository-Bindung fehlt",
                                             reason_code="parent_binding_missing")
            writer.check_fences()
            conn.execute("BEGIN IMMEDIATE")
            try:
                holder_check()
                fresh = _native_decomposition_receipt(conn, binding.task_id)
                if fresh != receipt:
                    raise RepositoryBindingError("Zerlegungsbeleg wurde geändert",
                                                 reason_code="decomposition_receipt_changed")
                matching_request = (request_sha256 is not None
                                    and request_sha256 == receipt.get("request_sha256"))
                all_bound = all(
                    isinstance(data["tasks"].get(str(child_id)), dict)
                    and all(data["tasks"][str(child_id)].get(key) == parent[key]
                            for key in ("repository", "source_sha"))
                    for child_id in children)
                if all_bound or inspect_only:
                    # Existing authority is stable by task ID. Historical content
                    # versions constrain new publication, not later ordinary edits.
                    writer.assert_current()
                    return {"state": "bound" if all_bound else "pending",
                            "task_id": binding.task_id, "created_ids": children,
                            "task_version": version, "event_id": receipt["event_id"],
                            "request_matches": matching_request, "changed": False}
                if receipt["task_version"] != version:
                    raise RepositoryBindingError("Parentversion wurde seit der Zerlegung geändert",
                                                 reason_code="decomposition_receipt_unavailable")
                if expected_child_ids is None and not matching_request:
                    raise RepositoryBindingError("Aufruf passt nicht zum nativen Zerlegungsbeleg",
                                                 reason_code="decomposition_request_changed")
                changed = False
                for child_id in children:
                    row = native._row(conn, child_id)
                    versions = receipt.get("child_task_versions")
                    if row is None or (versions is not None
                            and native.task_content_version(row) != versions[str(child_id)]):
                        raise RepositoryBindingError("Kindversion wurde geändert",
                                                     reason_code="child_version_changed")
                    existing = data["tasks"].get(str(child_id))
                    if existing is not None:
                        if any(existing.get(key) != parent[key] for key in ("repository", "source_sha")):
                            raise RepositoryBindingError("Vorhandene Kindbindung widerspricht dem Parent",
                                                         reason_code="child_binding_conflict")
                        continue
                    if versions is None:
                        raise RepositoryBindingError("Historischer Zerlegungsbeleg braucht explizite Operatorreparatur",
                                                     reason_code="decomposition_receipt_legacy")
                    if row.get("status") not in {"pending", "open"} or row.get("claim_id"):
                        raise RepositoryBindingError("Kind ist nicht frei und ausstehend",
                                                     reason_code="child_not_pending")
                    entry = {"repository": parent["repository"], "source_sha": parent["source_sha"]}
                    if "source_proof_sha256" in parent:
                        data["schema"] = ENROLLED_SCHEMA
                        entry.update(task_version=receipt["child_task_versions"][str(child_id)],
                            operator=parent["operator"], registered_at=datetime.now(timezone.utc).isoformat(),
                            source_proof_sha256=parent["source_proof_sha256"])
                    data["tasks"][str(child_id)] = entry
                    changed = True
                holder_check()
                writer.assert_current()
                if changed:
                    writer.publish(data)
            finally:
                conn.rollback()
            return {"state": "bound", "task_id": binding.task_id, "created_ids": children,
                    "task_version": version, "event_id": receipt["event_id"],
                    "request_matches": matching_request, "changed": changed}
    finally:
        conn.close()


def enroll_maintenance_task_repository(client, task_id, *, expected_registry_sha256):
    """Enroll only an atomically recorded native documentation producer task.

    The private receipt supplies repository, source and the original task pin.
    Public project/source/title fields and cache references confer no authority.
    Existing matching bindings remain complete after ordinary task edits. An
    unbound task needs its original version, a free pending state and fresh CAS.
    """
    from hub._services.docs import maintenance_task_provenance as producer
    from hub._services.task_lease import task_content_version
    tid = canonical_task_id(task_id)
    if (type(expected_registry_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", expected_registry_sha256) is None):
        raise RepositoryBindingError("registry_changed", reason_code="registry_changed")
    database, identity = _canonical_review_client(client)
    try:
        conn = sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=5.0)
    except sqlite3.Error:
        raise RepositoryBindingError("canonical_lead_required", reason_code="canonical_lead_required") from None
    conn.row_factory = sqlite3.Row

    def evidence():
        found = producer._read_intent(conn, tid)
        if found is None:
            raise RepositoryBindingError("maintenance_provenance_unavailable",
                                         reason_code="maintenance_provenance_unavailable")
        return found

    def require_pending(found):
        task, intent = found["task"], found["intent"]
        if task.get("status") not in {"pending", "open"} or task.get("claim_id"):
            raise RepositoryBindingError("maintenance_task_not_pending",
                                         reason_code="maintenance_task_not_pending")
        if task_content_version(task) != intent["task_version"]:
            raise RepositoryBindingError("maintenance_task_version_changed",
                                         reason_code="maintenance_task_version_changed")

    try:
        with _RegistryWriter(expected_registry_sha256) as writer:
            _assert_database_identity(database, identity)
            found = evidence()
            intent = found["intent"]
            data = load_registry()
            repository = intent["repository"]
            if data["repositories"].get(repository) != intent["repository_record"]:
                raise RepositoryBindingError("maintenance_source_unverified",
                                             reason_code="maintenance_source_unverified")
            existing = data["tasks"].get(str(tid))
            if existing is not None:
                if (existing["repository"] != repository
                        or existing["source_sha"] != intent["revision"]):
                    raise RepositoryBindingError("maintenance_binding_conflict",
                                                 reason_code="maintenance_binding_conflict")
                writer.assert_current()
                _assert_database_identity(database, identity)
                return {"state": "already_bound", "task_id": tid, "repository": repository,
                        "source_sha": intent["revision"], "task_mutated": False}
            require_pending(found)
            # This immutable pin was proved current by the producer before the
            # native create commit; subsequent main drift never repins the task.
            producer._verify_source(intent, require_current=False)
            writer.check_fences()
            fresh = evidence()
            if fresh["row"]["intent_sha256"] != found["row"]["intent_sha256"]:
                raise RepositoryBindingError("maintenance_provenance_changed",
                                             reason_code="maintenance_provenance_changed")
            require_pending(fresh)
            producer._verify_source(intent, require_current=False)
            _assert_database_identity(database, identity)
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = evidence()
                if current["row"]["intent_sha256"] != found["row"]["intent_sha256"]:
                    raise RepositoryBindingError("maintenance_provenance_changed",
                                                 reason_code="maintenance_provenance_changed")
                require_pending(current)
                _assert_database_identity(database, identity)
                writer.assert_current()
                data["schema"] = ENROLLED_SCHEMA
                data["tasks"][str(tid)] = {
                    "repository": repository, "source_sha": intent["revision"],
                    "task_version": intent["task_version"],
                    "operator": "operator:native-docs-maintenance",
                    "registered_at": datetime.now(timezone.utc).isoformat(),
                    "source_proof_sha256": producer._digest(intent["source_proof"]),
                }
                writer.publish(data)
            finally:
                conn.rollback()  # Cross-store CAS only: no task or lease mutation.
            observed = resolve_task_repository(tid)
            if (observed.repository != repository or observed.source_sha != intent["revision"]):
                raise RepositoryBindingError("registry_changed", reason_code="registry_changed")
            return {"state": "enrolled", "task_id": tid, "repository": repository,
                    "source_sha": intent["revision"], "task_version": intent["task_version"],
                    "registry_sha256": hashlib.sha256(_read_registry_bytes(writer.path)).hexdigest(),
                    "task_mutated": False}
    finally:
        conn.close()


def _registered(repository: str, repositories) -> str | None:
    """The registered name of a repository: the new name if registered, else its old one."""
    return next((name for name in repo_names.names(repository) if name in repositories), None)


def validate_creatable_repository(repository) -> str:
    """Validate an explicit repository selected during task creation (fail-closed)."""
    selected = canonical_repository_id(repository)
    path = registry_path()
    if path.exists():
        data = load_registry(path)
        registered = _registered(selected, data["repositories"])
        if registered is None:
            raise RepositoryBindingError(
                "Projekt-Repository ist nicht kanonisch registriert",
                reason_code="repository_not_registered",
            )
        return registered
    return selected


def _resolve_default_repository(data: dict, explicit_repository: str | None = None) -> str:
    repositories = data["repositories"]
    if explicit_repository is not None:
        selected = _registered(canonical_repository_id(explicit_repository), repositories)
        if selected is None:
            raise RepositoryBindingError(
                "Projekt-Repository ist nicht kanonisch registriert",
                reason_code="repository_not_registered",
            )
        return selected
    configured = os.environ.get("BACH_DEFAULT_TASK_REPOSITORY", "").strip()
    if configured:
        selected = _registered(canonical_repository_id(configured), repositories)
        if selected is None:
            raise RepositoryBindingError(
                "Konfiguriertes Standard-Repository ist nicht registriert",
                reason_code="repository_not_registered",
            )
        return selected
    default = _registered(DEFAULT_TASK_REPOSITORY, repositories)
    if default is not None:
        return default
    if len(repositories) == 1:
        return next(iter(repositories))
    raise RepositoryBindingError(
        "Standard-Repository ist nicht eindeutig bestimmbar",
        reason_code="default_repository_ambiguous",
    )


def _clone_commit_timestamp(clone_path: Path, default_branch: str) -> int:
    try:
        branch = canonical_default_branch(default_branch)
        result = subprocess.run(
            ["git", "show", "-s", "--format=%ct", f"refs/heads/{branch}^{{commit}}"],
            cwd=str(clone_path),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        if result.returncode == 0 and (result.stdout or "").strip().isdigit():
            return int(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError, RepositoryBindingError):
        return 0
    return 0


def _proof_matches(proof, *, repository: str, record: dict, source_sha: str) -> bool:
    expected = {
        "schema": "bach.task-public-source.v2",
        "repository": repository,
        "origin": record["origin"],
        "source_sha": source_sha,
        "source_ref": f"refs/heads/{record['default_branch']}",
        "visibility": "public",
        "private": False,
        "metadata_verified": True,
        "ref_verified": True,
    }
    return (
        isinstance(proof, dict)
        and all(proof.get(k) == value for k, value in expected.items())
        and proof.get("private") is False
        and proof.get("metadata_verified") is True
        and proof.get("ref_verified") is True
    )


def _select_verified_source_clone(
    tid: int,
    repository: str,
    record: dict,
    *,
    require_current: bool = False,
) -> tuple[str, Path, dict]:
    """Choose and verify an existing operator-provisioned immutable public clone.

    Never downloads, clones, or mutates repositories. Prefers the live/current
    default-branch SHA if already provisioned; otherwise picks the newest clean
    operator-provisioned clone for the registered repository.
    """
    from hub import worker_git

    from .worker_write_guard import _scan_locks, has_blocking_hook_guards

    owner, name = repository.split("/", 1)
    root = source_root()
    owner_dir = root / owner
    repo_dir = owner_dir / name
    for directory in (root, owner_dir, repo_dir):
        if directory.is_symlink() or not directory.is_dir():
            raise RepositoryBindingError(
                "Verifizierter Public-Source-Clone fehlt",
                reason_code="source_clone_missing",
            )
    candidates: list[str] = []
    try:
        for entry in repo_dir.iterdir():
            if not entry.is_symlink() and entry.is_dir() and _SHA.fullmatch(entry.name):
                candidates.append(entry.name)
    except OSError:
        raise RepositoryBindingError(
            "Public-Source-Verzeichnis ist nicht lesbar",
            reason_code="source_clone_missing",
        ) from None
    if not candidates:
        raise RepositoryBindingError(
            "Kein provisionierter Public-Source-Clone vorhanden",
            reason_code="source_clone_missing",
        )

    preferred: list[str] = []
    if require_current:
        try:
            meta = worker_git._public_default_branch_metadata(repository, record["default_branch"])
            current_sha = meta.get("source_sha") if isinstance(meta, dict) else None
        except Exception:  # noqa: BLE001
            current_sha = None
        if not isinstance(current_sha, str) or current_sha not in candidates:
            raise RepositoryBindingError(
                "Aktueller Public-Source-Clone fehlt",
                reason_code="source_clone_missing",
            )
        ordered = [current_sha]
    else:
        try:
            live_root = worker_git.get_live_repo_root()
            if live_root.is_dir() and not live_root.is_symlink():
                live_origin = worker_git._canonical_public_origin(
                    worker_git._git_text(live_root, "origin"), repository
                )
                if live_origin == record["origin"]:
                    live_sha = worker_git._git_text(live_root, "head")
                    if live_sha in candidates:
                        preferred.append(live_sha)
        except (OSError, RuntimeError, ValueError):
            preferred = []

        def sort_key(sha: str) -> tuple[int, float, str]:
            clone_dir = repo_dir / sha
            try:
                mtime = clone_dir.stat().st_mtime
            except OSError:
                mtime = 0.0
            return (_clone_commit_timestamp(clone_dir, record["default_branch"]), mtime, sha)

        remaining = [sha for sha in candidates if sha not in preferred]
        remaining.sort(key=sort_key, reverse=True)
        ordered = [*preferred, *remaining]

    validate_source = getattr(worker_git, "_validate_pinned_source_clone", None)
    physical_source = getattr(worker_git, "_safe_source_clone_path", None)
    if not callable(validate_source) or not callable(physical_source):
        raise RepositoryBindingError(
            "Installierter Sourceowner unterstützt keine gepinnte Enrollmentprüfung",
            reason_code="source_unverified",
        )

    for sha in ordered:
        binding = RepositoryBinding(tid, repository, record["origin"], record["default_branch"], sha)
        try:
            source = physical_source(binding)
            if source != source_clone_path(repository, sha):
                raise ValueError
            if has_blocking_hook_guards(_scan_locks(source), source):
                raise ValueError
            proof = validate_source(source, binding, require_current=require_current)
            if not _proof_matches(proof, repository=repository, record=record, source_sha=sha):
                raise ValueError
            return sha, source, proof
        except (RuntimeError, OSError, ValueError, TypeError, KeyError):
            continue

    raise RepositoryBindingError(
        "Kein verifizierter Public-Source-Clone bestätigt",
        reason_code="source_unverified",
    )


def auto_enroll_created_task(
    task_id,
    *,
    db_path: str | Path | None = None,
    repository: str | None = None,
    operator: str = "operator:bach-task-create",
    require_current: bool = False,
) -> dict:
    """Bind a newly created canonical task to its trusted public repository.

    Only operates on the canonical per-user ``~/.bach/bach.db`` and an existing
    valid ``~/.bach/worker_repo_registry.v1.json``. Non-canonical/test databases
    and hosts without a repo registry return ``state='skipped'`` without touching
    host state. Uses the shared ``.operator-lock`` fence and cross-store CAS.
    """
    from hub import worker_git
    from hub._services.task_lease import task_content_version

    from .worker_write_guard import _scan_locks, has_blocking_hook_guards

    tid = canonical_task_id(task_id)
    if type(operator) is not str or _OPERATOR_ID.fullmatch(operator) is None:
        raise RepositoryBindingError("Ungültige Operator-Kennung", reason_code="operator_invalid")
    path = registry_path()
    if not path.exists():
        return {"state": "skipped", "reason_code": "registry_absent", "task_id": tid, "task_mutated": False}

    database = Path.home() / ".bach" / "bach.db"
    if db_path is not None:
        raw_db = str(db_path).strip()
        if not raw_db:
            return {"state": "skipped", "reason_code": "non_canonical_db", "task_id": tid, "task_mutated": False}
        try:
            if not database.exists() or Path(raw_db).resolve(strict=False) != database.resolve(strict=False):
                return {"state": "skipped", "reason_code": "non_canonical_db", "task_id": tid, "task_mutated": False}
        except OSError:
            return {"state": "skipped", "reason_code": "non_canonical_db", "task_id": tid, "task_mutated": False}

    try:
        identity = database.lstat()
        if (database.is_symlink() or database.resolve(strict=True) != database
                or not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1
                or os.name != "nt" and identity.st_uid != os.getuid()):
            raise OSError
    except OSError:
        raise RepositoryBindingError("Kanonische Lead-Datei nicht bestätigt",
                                     reason_code="canonical_lead_required") from None

    try:
        conn = sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=5.0)
    except sqlite3.Error:
        raise RepositoryBindingError("Kanonische Lead-Datei nicht erreichbar",
                                     reason_code="canonical_lead_required") from None
    conn.row_factory = sqlite3.Row
    try:
        with _RegistryWriter() as writer:
            _assert_database_identity(database, identity)
            data = load_registry()
            existing = data["tasks"].get(str(tid))
            if existing is not None:
                if repository is not None and existing.get("repository") != canonical_repository_id(repository):
                    raise RepositoryBindingError(
                        "Vorhandene Taskbindung widerspricht dem angeforderten Repository",
                        reason_code="binding_conflict",
                    )
                writer.assert_current()
                _assert_database_identity(database, identity)
                return {
                    "state": "already_bound",
                    "task_id": tid,
                    "repository": existing["repository"],
                    "source_sha": existing["source_sha"],
                    "task_mutated": False,
                }

            selected_repo = _resolve_default_repository(data, explicit_repository=repository)
            record = data["repositories"][selected_repo]
            sha, source, proof = _select_verified_source_clone(
                tid, selected_repo, record, require_current=require_current
            )

            # Re-verify source and fences outside the SQLite write transaction.
            binding = RepositoryBinding(tid, selected_repo, record["origin"], record["default_branch"], sha)
            try:
                if worker_git._safe_source_clone_path(binding) != source:
                    raise ValueError
                if has_blocking_hook_guards(_scan_locks(source), source):
                    raise ValueError
                rechecked = worker_git._validate_pinned_source_clone(
                    source, binding, require_current=require_current
                )
                if not _proof_matches(rechecked, repository=selected_repo, record=record, source_sha=sha):
                    raise ValueError
            except (RuntimeError, OSError, ValueError, TypeError, KeyError):
                raise RepositoryBindingError(
                    "Public-Source-Owner bestätigt die Zuordnung nicht",
                    reason_code="source_unverified",
                ) from None

            writer.check_fences()
            _assert_database_identity(database, identity)
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                if row is None:
                    raise RepositoryBindingError("Task nicht gefunden", reason_code="task_not_found")
                task = dict(row)
                if task.get("status") not in {"pending", "open"} or task.get("claim_id"):
                    raise RepositoryBindingError("Task ist nicht frei und ausstehend", reason_code="task_not_pending")
                task_version = task_content_version(task)
                _assert_database_identity(database, identity)
                writer.assert_current()
                registered_at = datetime.now(timezone.utc).isoformat()
                data["schema"] = ENROLLED_SCHEMA
                data["tasks"][str(tid)] = {
                    "repository": selected_repo,
                    "source_sha": sha,
                    "task_version": task_version,
                    "operator": operator,
                    "registered_at": registered_at,
                    "source_proof_sha256": hashlib.sha256(
                        json.dumps(proof, sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest(),
                }
                writer.publish(data)
            finally:
                conn.rollback()  # Cross-store CAS only: no task or lease mutation.

            observed = resolve_task_repository(tid)
            if observed.repository != selected_repo or observed.source_sha != sha:
                raise RepositoryBindingError("Task-Enrollment-Readback stimmt nicht", reason_code="registry_changed")
            return {
                "state": "enrolled",
                "task_id": tid,
                "repository": selected_repo,
                "source_sha": sha,
                "task_version": task_version,
                "operator": operator,
                "registered_at": registered_at,
                "registry_sha256": hashlib.sha256(_read_registry_bytes(writer.path)).hexdigest(),
                "task_mutated": False,
            }
    finally:
        conn.close()


def try_auto_enroll_created_task(
    task_id,
    *,
    db_path: str | Path | None = None,
    repository: str | None = None,
    operator: str = "operator:bach-task-create",
) -> dict:
    """Fail-safe wrapper for task creation entry points; never breaks task creation."""
    try:
        return auto_enroll_created_task(
            task_id,
            db_path=db_path,
            repository=repository,
            operator=operator,
            require_current=False,
        )
    except RepositoryBindingError as exc:
        _log.warning("auto_enroll_created_task_unavailable task_id=%s reason=%s", task_id, exc.reason_code)
        return {"state": "unavailable", "task_id": task_id, "reason_code": exc.reason_code, "task_mutated": False}
    except Exception:  # noqa: BLE001 -- Never expose private paths or break task creation.
        _log.warning("auto_enroll_created_task_unavailable task_id=%s reason=enrollment_failed", task_id)
        return {"state": "unavailable", "task_id": task_id, "reason_code": "enrollment_failed", "task_mutated": False}


_RESOLVER_SOURCE = re.compile(r"resolver:task:([1-9][0-9]{0,18})\Z")
_RESOLVER_OPERATOR = "operator:bach-auto-resolver"


def _resolver_origin(conn, tid: int) -> int:
    """Return the origin task of a native block resolver from its audit receipt.

    Authority comes from the native ``task_history`` receipt written in the same
    transaction as the resolver row (``task_audit._ensure_block_resolver``), not
    from the resolver's own text fields alone. Both must agree.
    """
    cursor = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,))
    found = cursor.fetchone()
    if found is None:
        raise RepositoryBindingError("Task nicht gefunden", reason_code="task_not_found")
    row = dict(zip([column[0] for column in cursor.description], found))
    status, claim_id = row.get("status"), row.get("claim_id")
    created_by, source = row.get("created_by"), row.get("source")
    match = _RESOLVER_SOURCE.fullmatch(source or "")
    if created_by != "auto-resolver" or match is None:
        raise RepositoryBindingError("Keine native Auflöser-Task", reason_code="resolver_provenance_unavailable")
    if status not in {"pending", "open"} or claim_id:
        raise RepositoryBindingError("Task ist nicht frei und ausstehend", reason_code="task_not_pending")
    origin = int(match.group(1))
    receipts = conn.execute(
        "SELECT new_value FROM task_history WHERE task_id=? AND action='resolver_task' "
        "AND changed_by='auto-resolver'", (origin,)).fetchall()
    for (raw,) in receipts:
        try:
            value = json.loads(raw) if isinstance(raw, str) and len(raw) <= 4096 else None
        except ValueError:
            value = None
        if isinstance(value, dict) and value.get("resolver_task_id") == tid:
            return origin
    raise RepositoryBindingError("Nativer Auflöser-Beleg fehlt", reason_code="resolver_provenance_unavailable")


def enroll_resolver_task_repository(task_id, *, operator: str = _RESOLVER_OPERATOR) -> dict:
    """Bind a native block resolver to the repository of its bound origin task.

    Resolver tasks are created inside the caller's block transaction, so the
    creation-time auto-enrollment (which needs a committed row and its own
    writer) cannot run there. This completes it afterwards: the repository is
    taken only from the origin task's existing trusted binding; the source pin
    is verified freshly by ``auto_enroll_created_task`` under the usual fences.
    """
    tid = canonical_task_id(task_id)
    path = registry_path()
    if not path.exists():
        return {"state": "skipped", "reason_code": "registry_absent", "task_id": tid, "task_mutated": False}
    database = Path.home() / ".bach" / "bach.db"
    try:
        conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        raise RepositoryBindingError("Kanonische Lead-Datei nicht erreichbar",
                                     reason_code="canonical_lead_required") from None
    try:
        origin = _resolver_origin(conn, tid)
    finally:
        conn.close()
    parent = load_registry(path)["tasks"].get(str(origin))
    if parent is None:
        raise RepositoryBindingError("Ursprungstask hat keine Repo-Bindung", reason_code="parent_binding_missing")
    return auto_enroll_created_task(tid, repository=parent["repository"], operator=operator)


# Resolvers that could not be bound (e.g. ``parent_binding_missing``) are not
# retried on every sweep: they rest for a cooldown so that ``limit`` bounds the
# actual work per sweep and later resolvers are not starved by earlier ones.
# Resolvers whose origin is already blocked/terminal and lacks a registry
# binding stay deferred until that origin or its binding changes.
_RESOLVER_RETRY_COOLDOWN_SECONDS = 1800.0
_TERMINAL_OR_BLOCKED_ORIGIN_STATUSES = frozenset({"blocked", "done", "completed", "cancelled"})


@dataclass(frozen=True)
class _ResolverOriginState:
    origin_id: int | None
    status: str | None
    binding: RepositoryBinding | None

    def defers_missing_binding(self) -> bool:
        return self.binding is None and self.status in _TERMINAL_OR_BLOCKED_ORIGIN_STATUSES


@dataclass(frozen=True)
class _ResolverSweepFailure:
    failed_at: float
    reason: str
    origin_state: _ResolverOriginState


_resolver_sweep_failures: dict[tuple[str, int], _ResolverSweepFailure] = {}
_resolver_sweep_log_sigs: dict[str, tuple] = {}
_resolver_sweep_failures_lock = threading.Lock()


def _resolver_origin_state(origin_id: int | None, statuses: dict[int, str], registry: dict) -> _ResolverOriginState:
    """Capture retry inputs. Enrollment still verifies the receipt and live registry."""
    parent = registry["tasks"].get(str(origin_id)) if origin_id is not None else None
    binding = None
    if parent is not None:
        repository_id = parent["repository"]
        repository = registry["repositories"][repository_id]
        binding = RepositoryBinding(origin_id, repository_id, repository["origin"],
                                    repository["default_branch"], parent["source_sha"])
    return _ResolverOriginState(origin_id, statuses.get(origin_id) if origin_id is not None else None, binding)


def enroll_pending_resolver_tasks(*, limit: int = 3, monotonic=None) -> dict:
    """Self-healing sweep: attempt at most ``limit`` unbound pending native resolvers.

    ``limit`` bounds attempts, not successes. A resolver that could not be bound
    is skipped until its cooldown passes or its origin or binding changes.
    A blocked or terminal origin without a binding waits for such a change.
    Never raises; skipped/failed tasks are reported by reason code only.
    """
    result = {"enrolled": [], "skipped": {}}
    now = (monotonic or time.monotonic)()
    origin_statuses: dict[int, str] = {}
    task_origins: dict[int, int] = {}
    try:
        path = registry_path()
        database = Path.home() / ".bach" / "bach.db"
        if not path.exists() or not database.is_file():
            return result
        registry = load_registry(path)
        bound = registry["tasks"]
        conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5.0)
        try:
            conn.execute("BEGIN")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            claim_filter = " AND (claim_id IS NULL OR claim_id='')" if "claim_id" in columns else ""
            rows = conn.execute(
                "SELECT id, source FROM tasks WHERE created_by='auto-resolver' AND source LIKE 'resolver:task:%' "
                "AND status IN ('pending','open')" + claim_filter + " ORDER BY id"
            ).fetchall()
            for tid, src in rows:
                match = _RESOLVER_SOURCE.fullmatch(src or "")
                if match is not None:
                    task_origins[int(tid)] = int(match.group(1))
            if task_origins:
                unique_origins = sorted(set(task_origins.values()))
                placeholders = ",".join("?" for _ in unique_origins)
                for oid, status in conn.execute(
                    f"SELECT id, status FROM tasks WHERE id IN ({placeholders})",
                    tuple(unique_origins),
                ).fetchall():
                    origin_statuses[int(oid)] = str(status or "")
        finally:
            conn.close()
        origin_states = {
            tid: _resolver_origin_state(task_origins.get(tid), origin_statuses, registry)
            for tid, _src in rows if str(tid) not in bound
        }
    except Exception:  # noqa: BLE001 -- a sweep must never disturb the caller.
        return result
    db_key = str(database)
    resting = set()
    with _resolver_sweep_failures_lock:
        local_keys = [key for key in _resolver_sweep_failures if key[0] == db_key]
        if not local_keys:
            _resolver_sweep_log_sigs.pop(db_key, None)
        for key in local_keys:
            tid = key[1]
            failure = _resolver_sweep_failures[key]
            state = origin_states.get(tid)
            if state is None or state != failure.origin_state:
                del _resolver_sweep_failures[key]
                continue
            if ((failure.reason == "parent_binding_missing" and state.defers_missing_binding())
                    or now - failure.failed_at < _RESOLVER_RETRY_COOLDOWN_SECONDS):
                resting.add(tid)
            else:
                del _resolver_sweep_failures[key]
    attempts = 0
    for tid in origin_states:
        if attempts >= limit:
            break
        if tid in resting:
            continue
        attempts += 1
        try:
            receipt = enroll_resolver_task_repository(tid)
            if receipt.get("state") in {"enrolled", "already_bound"}:
                result["enrolled"].append(tid)
            else:
                result["skipped"][tid] = receipt.get("reason_code")
        except RepositoryBindingError as exc:
            result["skipped"][tid] = exc.reason_code
        except Exception:  # noqa: BLE001
            result["skipped"][tid] = "enrollment_failed"
    if result["skipped"]:
        with _resolver_sweep_failures_lock:
            for tid, reason_code in result["skipped"].items():
                _resolver_sweep_failures[(db_key, tid)] = _ResolverSweepFailure(
                    now, reason_code, origin_states[tid])
    if result["enrolled"] or result["skipped"]:
        all_blocked_parent_missing = bool(result["skipped"]) and not result["enrolled"] and all(
            reason_code == "parent_binding_missing"
            and origin_states[tid].defers_missing_binding()
            for tid, reason_code in result["skipped"].items()
        )
        if all_blocked_parent_missing:
            _log.debug(
                "resolver_enrollment_sweep deferred_blocked_origins=%s skipped=%s",
                sorted(result["skipped"]),
                sorted(set(result["skipped"].values())),
            )
        else:
            log_sig = (tuple(result["enrolled"]), tuple(
                (tid, reason, origin_states[tid]) for tid, reason in result["skipped"].items()))
            with _resolver_sweep_failures_lock:
                seen_before = not result["enrolled"] and _resolver_sweep_log_sigs.get(db_key) == log_sig
                _resolver_sweep_log_sigs[db_key] = log_sig
            if seen_before:
                _log.debug("resolver_enrollment_sweep enrolled=%s skipped=%s",
                           result["enrolled"], sorted(set(result["skipped"].values())))
            else:
                _log.info("resolver_enrollment_sweep enrolled=%s skipped=%s",
                          result["enrolled"], sorted(set(result["skipped"].values())))
    return result
