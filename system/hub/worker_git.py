# -*- coding: utf-8 -*-
"""hub/worker_git.py — Git-Arbeitsweise für BACH-Worker.

Implementiert:
1. start_task_worktree(task_id): Fetcht origin und erzeugt isolierten Worktree
   unter ~/services/bach-worktrees/task-<id> auf Branch bach-task/<id>.
2. finish_task(task_id, message): Secrets-Scan, git diff --check, Testlauf,
   Commit mit [task <id>], Push und PR auf den vertrauenswürdigen Default-Branch.
   Trägt PR-URL in Task ein und setzt Status auf review.
   Bei Abbruch/WIP: Sichert Stand als lokalen [WIP]-Commit, nie gepusht.
3. cleanup_task_worktree(task_id): Entfernt Worktree sauber.
4. is_live_path_blocked(path): Schützt den Live-Ordner ~/services/bach vor
   Schreibzugriffen außerhalb von bach-worktrees/.
5. Schutz vor unberechtigtem Task-Abschluss ohne PR bei vorhandenen Codeänderungen.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from filelock import FileLock, Timeout

log = logging.getLogger(__name__)

DEFAULT_WORKTREES_DIR = Path.home() / "services" / "bach-worktrees"
DEFAULT_BASE_BRANCH = "origin/main"

_PUBLIC_REPO = "ellmos-ai/bach"
_PUBLIC_SOURCE_SCHEMA = "bach.task-public-source.v2"
_LEGACY_PUBLIC_SOURCE_SCHEMA = "bach.task-public-source.v1"
_PUBLIC_SHA = re.compile(r"^[0-9a-f]{40}$")


def _canonical_public_origin(value: str, repository: str) -> str:
    """Return only the exact HTTPS/SSH URL for one trusted registry identity."""
    from hub._services.chat.worker_repo_registry import canonical_repository_id
    repository = canonical_repository_id(repository)
    canonical = f"https://github.com/{repository}"
    raw = str(value or "").strip()
    if raw.startswith("git@github.com:"):
        host, path = raw[len("git@"):].split(":", 1)
        if host.lower() != "github.com":
            raise RuntimeError("Repositoryquelle stimmt nicht mit der vertrauenswürdigen Repo-Bindung überein")
    else:
        from urllib.parse import urlsplit
        try:
            parsed = urlsplit(raw)
            port = parsed.port
        except ValueError:
            raise RuntimeError("Repositoryquelle stimmt nicht mit der vertrauenswürdigen Repo-Bindung überein") from None
        if parsed.scheme not in {"https", "ssh"} or parsed.hostname is None:
            raise RuntimeError("Repositoryquelle stimmt nicht mit der vertrauenswürdigen Repo-Bindung überein")
        if parsed.hostname.lower() != "github.com" or parsed.query or parsed.fragment:
            raise RuntimeError("Repositoryquelle stimmt nicht mit der vertrauenswürdigen Repo-Bindung überein")
        if parsed.scheme == "https" and (parsed.username or parsed.password or port not in (None, 443)):
            raise RuntimeError("Repositoryquelle stimmt nicht mit der vertrauenswürdigen Repo-Bindung überein")
        if parsed.scheme == "ssh" and (parsed.username not in (None, "git") or parsed.password or port not in (None, 22)):
            raise RuntimeError("Repositoryquelle stimmt nicht mit der vertrauenswürdigen Repo-Bindung überein")
        path = parsed.path.lstrip("/")
    path = path.rstrip("/")
    if path.endswith(".git"):
        path = path.removesuffix(".git")
    if path.lower() != repository:
        raise RuntimeError("Repositoryquelle stimmt nicht mit der vertrauenswürdigen Repo-Bindung überein")
    return canonical


def _canonical_bach_origin(value: str) -> str:
    """Compatibility wrapper for BACH-only call sites and older tests."""
    return _canonical_public_origin(value, _PUBLIC_REPO)


def _git_text(
    repo: Path, operation: str, *, task_id: int | str | None = None,
    branch: str | None = None, timeout: int = 8,
) -> str:
    """Run only fixed public-source reads with validated task/repo arguments."""
    if operation == "origin":
        argv = ["git", "remote", "get-url", "origin"]
    elif operation == "main":
        argv = ["git", "rev-parse", "--verify", "refs/heads/main^{commit}"]
    elif operation == "branch":
        from hub._services.chat.worker_repo_registry import canonical_default_branch
        try:
            selected = canonical_default_branch(branch)
        except Exception:
            raise RuntimeError("Öffentliche Git-Branch-Prüfung ist nicht zulässig") from None
        argv = ["git", "rev-parse", "--verify", f"refs/heads/{selected}^{{commit}}"]
    elif operation == "head":
        argv = ["git", "rev-parse", "--verify", "HEAD^{commit}"]
    elif operation == "registration":
        key = _public_source_config_key(task_id)
        argv = ["git", "config", "--local", "--get", key]
    else:
        raise RuntimeError("Öffentliche Git-Leseoperation ist nicht zulässig")
    try:
        result = subprocess.run(
            argv, cwd=str(repo), shell=False, capture_output=True, text=True,
            encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
            timeout=timeout, check=False,
        )
    except Exception:  # noqa: BLE001 - Gitfehler liefern keine Quellfreigabe.
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden") from None
    if result.returncode != 0:
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
    return (result.stdout or "").strip()


class _GitHubRateLimitError(RuntimeError):
    """Raised when the anonymous GitHub REST API returns 403/429."""


_PUBLIC_METADATA_CACHE: dict[tuple[int, str, str], tuple[float, dict[str, str | bool]]] = {}
_PUBLIC_METADATA_TTL_SEC = 60.0


def _github_json(url: str) -> dict:
    """Read anonymous GitHub metadata; credentials and response bodies stay private."""
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "BACH-task-reader"})
    try:
        with urlopen(request, timeout=8) as response:
            from urllib.parse import urlsplit
            final_url = urlsplit(response.geturl())
            if (getattr(response, "status", 200) != 200
                    or final_url.scheme != "https" or final_url.hostname != "api.github.com"):
                raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
            payload = response.read(65537)
        if len(payload) > 65536:
            raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
        value = json.loads(payload.decode("utf-8"))
    except HTTPError as exc:
        if getattr(exc, "code", None) in (403, 429):
            raise _GitHubRateLimitError("Öffentliche Quellbindung konnte nicht bestätigt werden") from None
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden") from None
    except Exception:  # noqa: BLE001 - Netzwerk-/JSONfehler liefern keine Quellfreigabe.
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden") from None
    if not isinstance(value, dict):
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")  # noqa: TRY004 - RuntimeError ist der öffentliche Fail-closed-Vertrag.
    return value


_DEFAULT_GITHUB_JSON = _github_json


def _public_ls_remote_metadata(repository: str, default_branch: str) -> dict[str, str | bool]:
    """Verify anonymous public visibility, default branch HEAD symref, and commit SHA via git ls-remote."""
    import tempfile
    expected_ref = f"refs/heads/{default_branch}"
    remote_url = f"https://github.com/{repository}.git"
    with tempfile.TemporaryDirectory(prefix="bach-ls-remote-") as temp_dir:
        empty_cfg = Path(temp_dir) / "empty.gitconfig"
        empty_cfg.write_text("", encoding="utf-8")
        env = _isolated_git_environment(empty_cfg)
        try:
            res = subprocess.run(
                ["git", "ls-remote", "--symref", remote_url, "HEAD", expected_ref],
                cwd=temp_dir, shell=False, capture_output=True, text=True,
                encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                timeout=10, check=False, env=env,
            )
        except Exception:  # noqa: BLE001
            raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden") from None
    if res.returncode != 0:
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
    symref_ok = False
    sha: str | None = None
    for raw_line in (res.stdout or "").splitlines():
        line = raw_line.strip()
        if line == f"ref: {expected_ref}\tHEAD":
            symref_ok = True
        elif line.endswith(f"\t{expected_ref}"):
            candidate = line.split("\t", 1)[0].strip()
            if _PUBLIC_SHA.fullmatch(candidate):
                sha = candidate
    if not symref_ok or not sha:
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
    return {
        "schema": _PUBLIC_SOURCE_SCHEMA,
        "task_id": "",
        "repository": repository,
        "origin": f"https://github.com/{repository}",
        "source_ref": expected_ref,
        "source_sha": sha,
        "visibility": "public",
        "private": False,
        "metadata_verified": True,
        "ref_verified": True,
        "verified_at": _utc_now(),
    }


def _public_default_branch_metadata(repository: str, default_branch: str) -> dict[str, str | bool]:
    """Read the configured public default branch and exact commit without Git writes."""
    import time
    from urllib.parse import quote
    from hub._services.chat.worker_repo_registry import canonical_default_branch, canonical_repository_id
    repository = canonical_repository_id(repository)
    default_branch = canonical_default_branch(default_branch)
    use_cache = _github_json is _DEFAULT_GITHUB_JSON
    cache_key = (id(_github_json), repository, default_branch)
    now_mono = time.monotonic()
    if use_cache:
        cached = _PUBLIC_METADATA_CACHE.get(cache_key)
        if cached is not None and (now_mono - cached[0]) < _PUBLIC_METADATA_TTL_SEC:
            return {**cached[1], "verified_at": _utc_now()}
    base_url = f"https://api.github.com/repos/{repository}"
    try:
        metadata = _github_json(base_url)
        full_name = metadata.get("full_name")
        if not (
            isinstance(full_name, str) and full_name.lower() == repository
            and metadata.get("private") is False
            and metadata.get("visibility") == "public"
            and metadata.get("default_branch") == default_branch
        ):
            raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
        branch = _github_json(f"{base_url}/branches/{quote(default_branch, safe='')}")
        commit = branch.get("commit") if branch.get("name") == default_branch else None
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not _PUBLIC_SHA.fullmatch(sha):
            raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
        record: dict[str, str | bool] = {
            "schema": _PUBLIC_SOURCE_SCHEMA,
            "task_id": "",  # set by the caller before persistence
            "repository": repository,
            "origin": f"https://github.com/{repository}",
            "source_ref": f"refs/heads/{default_branch}",
            "source_sha": sha,
            "visibility": "public",
            "private": False,
            "metadata_verified": True,
            "ref_verified": True,
            "verified_at": _utc_now(),
        }
    except _GitHubRateLimitError:
        record = _public_ls_remote_metadata(repository, default_branch)
    if use_cache:
        _PUBLIC_METADATA_CACHE[cache_key] = (now_mono, dict(record))
    return record


def _public_main_metadata(repository: str = _PUBLIC_REPO) -> dict[str, str | bool]:
    """Compatibility wrapper for the historically BACH-main-only tests."""
    return _public_default_branch_metadata(repository, "main")


def _public_main_source(repo: Path, binding=None) -> dict[str, str | bool]:
    """Pin only the exact current, anonymously verified public default branch."""
    repository = getattr(binding, "repository", _PUBLIC_REPO)
    branch_name = getattr(binding, "default_branch", "main")
    origin = _canonical_public_origin(_git_text(repo, "origin"), repository)
    proof = _public_default_branch_metadata(repository, branch_name)
    if origin != proof["origin"]:
        raise RuntimeError("Öffentliche Quellbindung konnte nicht bestätigt werden")
    local_sha = _git_text(repo, "branch", branch=branch_name)
    if local_sha != proof["source_sha"]:
        message = ("Lokale BACH-Basis entspricht nicht dem verifizierten öffentlichen main"
                   if repository == _PUBLIC_REPO and branch_name == "main"
                   else "Lokale öffentliche Basis entspricht nicht dem verifizierten Default-Branch")
        raise RuntimeError(message)
    _assert_source_clone_clean(repo)
    proof["origin"] = origin
    return proof


def _isolated_git_environment(global_config: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith("GIT_"):
            env.pop(key, None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = str(global_config)
    return env


def _assert_source_clone_clean(repo: Path) -> None:
    """Reject dirty/untracked/filter-configured source trees without side effects."""
    config_dir = tempfile.TemporaryDirectory(prefix="bach-worker-git-config-")
    global_config = Path(config_dir.name) / "empty.gitconfig"
    global_config.write_text("", encoding="utf-8")
    env = _isolated_git_environment(global_config)
    commands = (
        (["git", "config", "--local", "--get-regexp", r"^filter\..*\.(process|clean|smudge)$"], (0, 1)),
        (["git", "status", "--porcelain=v1", "-z", "--untracked-files=all",
          "--ignore-submodules=none"], (0,)),
        (["git", "ls-files", "--cached", "-v", "-z"], (0,)),
    )
    outputs = []
    try:
        for argv, allowed in commands:
            result = subprocess.run(
                argv, cwd=str(repo), shell=False, capture_output=True,
                stdin=subprocess.DEVNULL, timeout=10, check=False, env=env,
            )
            if result.returncode not in allowed:
                raise RuntimeError("Public-Source-Clone konnte nicht sicher geprüft werden")
            outputs.append(result.stdout or b"")
    except RuntimeError:
        raise
    except Exception:  # noqa: BLE001 - Git/config failures fail closed.
        raise RuntimeError("Public-Source-Clone konnte nicht sicher geprüft werden") from None
    finally:
        config_dir.cleanup()
    if outputs[0]:
        raise RuntimeError("Public-Source-Clone enthält einen konfigurierten Filter")
    if outputs[1]:
        raise RuntimeError("Public-Source-Clone ist nicht sauber")
    entries = outputs[2].split(b"\x00")
    if entries[-1] != b"" or any(not entry.startswith(b"H ") for entry in entries[:-1]):
        raise RuntimeError("Public-Source-Clone hat einen nicht sicheren Git-Index")


def _validate_pinned_source_clone(repo: Path, binding, *, require_current: bool) -> dict[str, str | bool]:
    """Recheck a task's exact immutable pin without invalidating older pins."""
    repository = binding.repository
    origin = _canonical_public_origin(_git_text(repo, "origin"), repository)
    local_sha = _git_text(repo, "branch", branch=binding.default_branch)
    if origin != binding.origin or local_sha != binding.source_sha:
        raise RuntimeError("Public-Source-Clone weicht von der unveränderlichen Task-Repo-Bindung ab")
    _assert_source_clone_clean(repo)
    if require_current and _public_default_branch_metadata(
            repository, binding.default_branch)["source_sha"] != binding.source_sha:
        raise RuntimeError("Task-Source-Pin ist nicht mehr der aktuelle öffentliche Default-Branch; explizite Neubindung erforderlich")
    return {
        "schema": _PUBLIC_SOURCE_SCHEMA,
        "task_id": "",
        "repository": repository,
        "origin": origin,
        "source_ref": f"refs/heads/{binding.default_branch}",
        "source_sha": binding.source_sha,
        "visibility": "public",
        "private": False,
        "metadata_verified": True,
        "ref_verified": True,
        "verified_at": _utc_now(),
    }


def _safe_source_clone_path(binding):
    import stat
    from hub._services.chat.worker_repo_registry import (
        RepositoryBindingError, source_clone_path,
    )
    try:
        root = source_clone_path(binding.repository, binding.source_sha)
        home = Path.home()
        bach_root = home / ".bach"
        fixed_root = bach_root / "task-repo-sources"
        if home.is_symlink() or home.resolve(strict=True) != home or bach_root.is_symlink():
            raise RepositoryBindingError("Public-Source-Root ist nicht physisch gebunden")
        bach_stat = bach_root.stat()
        if (not stat.S_ISDIR(bach_stat.st_mode)
                or (os.name != "nt" and bach_stat.st_mode & 0o077)
                or (os.name != "nt" and hasattr(os, "getuid") and bach_stat.st_uid != os.getuid())):
            raise RepositoryBindingError("BACH-Konfigurationsverzeichnis ist nicht geschützt")
        if root.resolve(strict=False) != root or not str(root).startswith(str(fixed_root) + os.sep):
            raise RepositoryBindingError("Public-Source-Pfad liegt außerhalb des geschützten Source-Verzeichnisses")
        cursor = fixed_root
        if cursor.is_symlink():
            raise RepositoryBindingError("Public-Source-Verzeichnis ist ein Link")
        if not cursor.is_dir():
            raise RepositoryBindingError("Public-Source-Verzeichnis fehlt")
        source_stat = cursor.stat()
        if (os.name != "nt" and source_stat.st_mode & 0o077) or (
                os.name != "nt" and hasattr(os, "getuid") and source_stat.st_uid != os.getuid()):
            raise RepositoryBindingError("Public-Source-Verzeichnis ist nicht geschützt")
        for part in root.relative_to(fixed_root).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise RepositoryBindingError("Public-Source-Pfad enthält einen Link")
            if not cursor.is_dir():
                raise RepositoryBindingError("Public-Source-Clone fehlt")
        return root
    except (RepositoryBindingError, OSError, ValueError):
        raise RuntimeError("Trusted Public-Source-Bindung ist ungültig") from None


def _resolve_task_source(task_id, *, require_current=False):
    """Resolve only a task-keyed registry entry and its immutable source clone."""
    from hub._services.chat.worker_repo_registry import resolve_task_repository
    try:
        binding = resolve_task_repository(task_id)
    except Exception as exc:
        raise RuntimeError(str(exc) if type(exc).__name__ == "RepositoryBindingError"
                           else "Trusted Task-Repo-Bindung ist nicht verfügbar") from None
    source = _safe_source_clone_path(binding)
    if not source.is_dir() or source.is_symlink():
        raise RuntimeError("Verifizierter Public-Source-Clone fehlt; Provisionierung durch Operator erforderlich")
    proof = _validate_pinned_source_clone(source, binding, require_current=require_current)
    return binding, source, proof


def _local_commit_identity(repo: Path, *, allow_missing=False) -> dict[str, str]:
    """Read exactly one explicit repository-local author; never infer a person."""
    identity = {}
    with tempfile.TemporaryDirectory(prefix="bach-author-config-") as temp:
        empty = Path(temp) / "empty.gitconfig"
        empty.write_text("", encoding="utf-8")
        env = _isolated_git_environment(empty)
        for key in ("user.name", "user.email"):
            result = subprocess.run(
                ["git", "config", "--no-includes", "--local", "--get-all", key],
                cwd=str(repo), capture_output=True, text=True, encoding="utf-8",
                errors="strict", stdin=subprocess.DEVNULL, timeout=10, check=False, env=env)
            values = result.stdout.splitlines()
            if allow_missing and result.returncode == 1 and not values:
                continue
            if (result.returncode != 0 or len(values) != 1
                    or not values[0] or values[0] != values[0].strip()
                    or len(values[0]) > 254
                    or any(ord(char) < 32 or ord(char) == 127 for char in values[0])):
                raise RuntimeError("Repo-lokale Git-Autoridentität fehlt oder ist mehrdeutig")
            identity[key] = values[0]
    if identity and set(identity) != {"user.name", "user.email"}:
        raise RuntimeError("Repo-lokale Git-Autoridentität ist unvollständig")
    if identity and not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+", identity["user.email"]):
        raise RuntimeError("Repo-lokale Git-Autoradresse ist ungültig")
    return identity


def _trusted_commit_identity(repository: str) -> dict[str, str]:
    """Only the same canonical project's explicit local identity is authority."""
    canonical = get_live_repo_root()
    config = canonical / ".git" / "config"
    if (canonical.is_symlink() or (canonical / ".git").is_symlink()
            or config.is_symlink() or not config.is_file()
            or (os.name != "nt" and (config.stat().st_uid != os.getuid()
                                     or config.stat().st_mode & 0o022))):
        raise RuntimeError("Kanonische Git-Autorquelle ist nicht geschützt")
    _canonical_public_origin(_git_text(canonical, "origin"), repository)
    return _local_commit_identity(canonical)


def _require_source_commit_identity(repo: Path, repository: str) -> dict[str, str]:
    expected = _trusted_commit_identity(repository)
    _canonical_public_origin(_git_text(repo, "origin"), repository)
    if _local_commit_identity(repo) != expected:
        raise RuntimeError("Sourceclone-Autoridentität weicht von der kanonischen Projektquelle ab")
    return expected


def _seed_staged_commit_identity(stage: Path, repository: str) -> None:
    """Seed only an unpublished clone; existing clones require operator repair."""
    expected = _trusted_commit_identity(repository)
    _canonical_public_origin(_git_text(stage, "origin"), repository)
    current = _local_commit_identity(stage, allow_missing=True)
    if current and current != expected:
        raise RuntimeError("Vorhandene Sourceclone-Autoridentität wird nicht überschrieben")
    if not current:
        for key, value in expected.items():
            subprocess.run(["git", "config", "--local", "--add", key, value],
                           cwd=str(stage), capture_output=True, check=True, timeout=10,
                           env=_isolated_git_environment(Path(os.devnull)))
    _require_source_commit_identity(stage, repository)


def _guard_public_source_capacity(bach_root: Path, stage: Path, missing_parents: int) -> None:
    """Reserve the checkout's directory footprint in the macOS maintenance scan."""
    from hub._services.chat.worker_write_guard import _darwin_hydrate_argv, _scan_locks, _scanner_path

    def raise_walk_error(error):
        raise error

    scanner = _scanner_path()
    config_path = scanner.with_name("lock_roots.json")
    try:
        config_bytes = config_path.read_bytes()
        config = json.loads(config_bytes)
        limit = config.get("check_dir_max_descendants", 1024)
        if type(limit) is not int or not 1 <= limit <= 1_000_000:
            raise ValueError("invalid lock scanner directory limit")
        reserve = 1 + missing_parents
        for _, directories, _ in os.walk(stage, onerror=raise_walk_error, followlinks=False):
            # .git is excluded by both deployed and current full lock scanners.
            directories[:] = [name for name in directories if name != ".git"]
            reserve += len(directories)
        if reserve >= limit:
            raise RuntimeError("Public-Source-Clone überschreitet das Verzeichnisbudget des Sperrscans")
        if _scan_locks(stage).get("descendants_complete") is not True:
            raise RuntimeError("Public-Source-Staging konnte nicht vollständig geprüft werden")
        config["check_dir_max_descendants"] = limit - reserve
        reduced_config = stage.parent / "lock_roots-reserved.json"
        reduced_config.write_text(json.dumps(config), encoding="utf-8")
        cmd = [sys.executable, "-S", str(scanner), "--roots-file", str(reduced_config),
               "--check-dir", str(bach_root), "--json"]
        result = subprocess.run(_darwin_hydrate_argv(cmd, run_fn=subprocess.run),
                                cwd=str(bach_root), capture_output=True, text=True, encoding="utf-8",
                                stdin=subprocess.DEVNULL, timeout=15, check=False)
        from hub._services.chat.worker_write_guard import has_blocking_hook_guards
        receipt = json.loads(result.stdout)
        if (result.returncode != 0 or receipt.get("checked") != str(bach_root)
                or receipt.get("descendants_complete") is not True
                or receipt.get("locks") != [] or has_blocking_hook_guards(receipt, bach_root)
                or receipt.get("twin_status") not in {"ok", "not-applicable"}
                or config_path.read_bytes() != config_bytes):
            raise RuntimeError("Sperrscan mit Verzeichnisreserve für den Public-Source-Clone nicht bestätigt")
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Verzeichnisreserve des Sperrscans konnte nicht geprüft werden") from exc


def provision_public_source_clone(repository_id: str) -> dict[str, Any]:
    """Explicit operator step: stage and validate an immutable public-default clone.

    This function is intentionally never called by task-start or pre-tool hooks.
    It creates a new SHA-addressed source tree and never updates an existing one.
    """
    from hub._services.user_config_store import _exclusive_lock
    from hub._services.chat.worker_repo_registry import (
        RepositoryBindingError, load_registry, source_clone_path,
    )
    try:
        registry = load_registry()
        record = registry["repositories"].get(repository_id)
        if not isinstance(record, dict):
            raise RepositoryBindingError("Repository fehlt in der Trusted Repo-Registry")
        canonical = _canonical_public_origin(record["origin"], repository_id)
        _trusted_commit_identity(repository_id)
        metadata = _public_default_branch_metadata(repository_id, record["default_branch"])
        final_path = source_clone_path(repository_id, str(metadata["source_sha"]))
        home = Path.home()
        bach_root = home / ".bach"
        fixed_root = bach_root / "task-repo-sources"
        if home.resolve(strict=True) != home or bach_root.is_symlink():
            raise RepositoryBindingError("Public-Source-Root ist nicht physisch gebunden")
        if final_path.resolve(strict=False) != final_path or not str(final_path).startswith(str(fixed_root) + os.sep):
            raise RepositoryBindingError("Public-Source-Pfad liegt außerhalb des geschützten Source-Verzeichnisses")
        bach_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        parents = [path for path in reversed(final_path.parents) if bach_root in path.parents]

        def missing_source_parents():
            missing = []
            for path in [bach_root, *parents]:
                if path.is_symlink():
                    raise RepositoryBindingError("Public-Source-Pfad enthält einen Link")
                if not path.exists():
                    missing.append(path)
                    continue
                info = path.stat()
                if (not stat.S_ISDIR(info.st_mode) or
                        (os.name != "nt" and (stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.getuid()))):
                    raise RepositoryBindingError("Public-Source-Pfad ist nicht geschützt")
            return missing

        missing_source_parents()
        if final_path.is_symlink():
            raise RepositoryBindingError("Public-Source-Clone ist ein Link")
        if final_path.exists():
            proof = _public_main_source(final_path, type("Binding", (), {
                "repository": repository_id, "default_branch": record["default_branch"]})())
            if proof["origin"] != canonical or proof["source_sha"] != metadata["source_sha"]:
                raise RuntimeError("Vorhandener Public-Source-Clone stimmt nicht mit dem aktuellen verifizierten Default-Branch überein")
            _require_source_commit_identity(final_path, repository_id)
            return {"repository": repository_id, "source_sha": str(metadata["source_sha"]),
                    "path": str(final_path), "created": False}
        # The staging checkout must not consume capacity in the protected live tree.
        stage_parent = Path(tempfile.mkdtemp(prefix=".bach-source-", dir=str(home)))
        stage = stage_parent / "clone"
        try:
            global_config = stage_parent / "empty.gitconfig"
            global_config.write_text("", encoding="utf-8")
            clone_env = _isolated_git_environment(global_config)
            result = subprocess.run(
                ["git", "clone", "--single-branch", "--branch", record["default_branch"], "--", canonical, str(stage)],
                cwd=str(stage_parent), shell=False, capture_output=True, text=True,
                encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                timeout=180, check=False, env=clone_env,
            )
            if result.returncode != 0:
                raise RuntimeError("Public-Source-Provisionierung fehlgeschlagen")
            proof = _public_main_source(stage, type("Binding", (), {
                "repository": repository_id, "default_branch": record["default_branch"]})())
            if proof["source_sha"] != metadata["source_sha"]:
                raise RuntimeError("Öffentlicher Default-Branch änderte sich während der Source-Provisionierung")
            _seed_staged_commit_identity(stage, repository_id)
            with _exclusive_lock(bach_root / "public-source-provision", timeout_seconds=30):
                missing = missing_source_parents()
                if final_path.is_symlink():
                    raise RepositoryBindingError("Public-Source-Clone ist ein Link")
                created = not final_path.exists()
                if created:
                    current = _public_default_branch_metadata(repository_id, record["default_branch"])
                    if current["source_sha"] != metadata["source_sha"]:
                        raise RuntimeError("Öffentlicher Default-Branch änderte sich während der Source-Provisionierung")
                    existing_parent = missing[0].parent if missing else final_path.parent
                    if stage.stat().st_dev != existing_parent.stat().st_dev:
                        raise RuntimeError("Public-Source-Staging liegt auf einem anderen Dateisystem")
                    if sys.platform == "darwin":
                        _guard_public_source_capacity(bach_root, stage, len(missing))
                    for path in missing:
                        path.mkdir(mode=0o700)
                    try:
                        os.replace(stage, final_path)
                    except OSError:
                        raise RuntimeError("Public-Source-Clone konnte nicht atomar bereitgestellt werden") from None
            check = _public_main_source(final_path, type("Binding", (), {
                "repository": repository_id, "default_branch": record["default_branch"]})())
            if check["source_sha"] != metadata["source_sha"]:
                raise RuntimeError("Provisionierter Public-Source-Clone konnte nicht bestätigt werden")
            _require_source_commit_identity(final_path, repository_id)
        finally:
            shutil.rmtree(stage_parent, ignore_errors=True)
        return {"repository": repository_id, "source_sha": str(metadata["source_sha"]),
                "path": str(final_path), "created": created}
    except RepositoryBindingError as exc:
        raise RuntimeError(str(exc)) from None


def _public_source_config_key(task_id: int | str) -> str:
    if not (type(task_id) is int
            or (type(task_id) is str and re.fullmatch(r"[1-9][0-9]{0,18}", task_id))):
        raise RuntimeError("Öffentliche Taskkennung ist nicht gültig")
    numeric_id = int(task_id)
    if not 0 < numeric_id <= 2**63 - 1:
        raise RuntimeError("Öffentliche Taskkennung ist nicht gültig")
    return f"branch.bach-task/{numeric_id}.bach-public-source"


def _store_public_source_registration(repo: Path, target: Path, task_id: int | str, proof: dict) -> dict:
    from hub._services.chat.worker_repo_registry import RepositoryBinding, registry_path, resolve_task_repository
    record = dict(proof)
    source_sha = record.get("source_sha")
    try:
        binding = resolve_task_repository(task_id)
    except Exception:
        if registry_path().exists() and record.get("schema") != _LEGACY_PUBLIC_SOURCE_SCHEMA:
            raise
        binding = RepositoryBinding(
            task_id=int(task_id),
            repository=_PUBLIC_REPO,
            origin="https://github.com/ellmos-ai/bach",
            default_branch="main",
            source_sha=str(source_sha or ""),
        )
    if not (
        record.get("schema") in {_PUBLIC_SOURCE_SCHEMA, _LEGACY_PUBLIC_SOURCE_SCHEMA}
        and record.get("repository") == binding.repository
        and record.get("origin") == binding.origin
        and record.get("source_ref") == f"refs/heads/{binding.default_branch}"
        and isinstance(source_sha, str) and _PUBLIC_SHA.fullmatch(source_sha)
        and source_sha == binding.source_sha
        and record.get("visibility") == "public" and record.get("private") is False
        and record.get("metadata_verified") is True and record.get("ref_verified") is True
        and isinstance(record.get("verified_at"), str)
    ):
        raise RuntimeError("Task-Quellregistrierung konnte nicht bestätigt werden")
    record["task_id"] = str(task_id)
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    key = _public_source_config_key(task_id)
    try:
        write = subprocess.run(["git", "config", "--local", "--replace-all", key, encoded],
                               cwd=str(target), capture_output=True, text=True, encoding="utf-8",
                               errors="replace", stdin=subprocess.DEVNULL, timeout=8, check=False)
        read = subprocess.run(["git", "config", "--local", "--get", key],
                              cwd=str(target), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=8, check=False)
    except Exception:  # noqa: BLE001 - Schreib-/Readbackfehler verhindern die Registrierung.
        raise RuntimeError("Task-Quellregistrierung konnte nicht bestätigt werden") from None
    if write.returncode != 0 or read.returncode != 0 or (read.stdout or "").strip() != encoded:
        raise RuntimeError("Task-Quellregistrierung konnte nicht bestätigt werden")
    return record


def read_task_public_source_registration(repo: Path, target: Path, task_id: int | str) -> dict:
    """Validate the stored task-worktree source pin without fetching or moving it."""
    from hub._services.chat.worker_repo_registry import RepositoryBinding, registry_path, resolve_task_repository
    try:
        raw = _git_text(target, "registration", task_id=task_id)
        record = json.loads(raw)
    except Exception:  # noqa: BLE001 - fehlerhafte Taskbindung bleibt unverfügbar.
        raise RuntimeError("Öffentliche Task-Quellregistrierung fehlt oder ist ungültig") from None
    if not isinstance(record, dict):
        raise RuntimeError("Öffentliche Task-Quellregistrierung fehlt oder ist ungültig")  # noqa: TRY004 - RuntimeError ist der öffentliche Fail-closed-Vertrag.
    try:
        binding = resolve_task_repository(task_id)
    except Exception:
        if registry_path().exists() and record.get("schema") != _LEGACY_PUBLIC_SOURCE_SCHEMA:
            raise RuntimeError("Öffentliche Task-Quellregistrierung fehlt oder ist ungültig") from None
        binding = RepositoryBinding(
            task_id=int(task_id),
            repository=_PUBLIC_REPO,
            origin="https://github.com/ellmos-ai/bach",
            default_branch="main",
            source_sha=str(record.get("source_sha") or ""),
        )
    try:
        origin = _canonical_public_origin(_git_text(repo, "origin"), binding.repository)
    except Exception:  # noqa: BLE001 - fehlerhafte Taskbindung bleibt unverfügbar.
        raise RuntimeError("Öffentliche Task-Quellregistrierung fehlt oder ist ungültig") from None
    if not (
        record.get("schema") in {_PUBLIC_SOURCE_SCHEMA, _LEGACY_PUBLIC_SOURCE_SCHEMA}
        and record.get("task_id") == str(task_id)
        and record.get("repository") == binding.repository
        and record.get("origin") == origin == binding.origin
        and record.get("source_ref") == f"refs/heads/{binding.default_branch}"
        and (record.get("schema") != _LEGACY_PUBLIC_SOURCE_SCHEMA or binding.repository == _PUBLIC_REPO)
        and isinstance(record.get("source_sha"), str)
        and _PUBLIC_SHA.fullmatch(record["source_sha"])
        and record.get("source_sha") == binding.source_sha
        and record.get("visibility") == "public"
        and record.get("private") is False
        and record.get("metadata_verified") is True
        and record.get("ref_verified") is True
        and isinstance(record.get("verified_at"), str)
    ):
        raise RuntimeError("Öffentliche Task-Quellregistrierung fehlt oder ist ungültig")
    head = _git_text(target, "head")
    base = record["source_sha"]
    try:
        check = subprocess.run(["git", "merge-base", "--is-ancestor", base, head], cwd=str(target),
                               capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               timeout=8, check=False)
    except Exception:  # noqa: BLE001 - Fehler beim Ancestorcheck sperren den Arbeitsbaum.
        raise RuntimeError("Task-Arbeitsbaum weicht von der gepinnten öffentlichen Basis ab") from None
    if check.returncode != 0:
        raise RuntimeError("Task-Arbeitsbaum weicht von der gepinnten öffentlichen Basis ab")
    return record


# Regex-Muster fuer Secrets-Scan (API Keys, Tokens, Private Keys)
SECRET_PATTERNS = [
    re.compile(r"""(?:api[_-]?key|secret|token|password|auth|bearer)\s*[:=]\s*['"][A-Za-z0-9_\-\.]{12,}['"]""", re.IGNORECASE),
    re.compile(r"ghp_[A-Za-z0-9]{30,}", re.IGNORECASE),
    re.compile(r"github_pat_[A-Za-z0-9]{20,}", re.IGNORECASE),
    re.compile(r"sk-[A-Za-z0-9]{20,}", re.IGNORECASE),
    re.compile(r"-----BEGIN (?:RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY-----"),
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_worktrees_dir() -> Path:
    env_dir = os.environ.get("BACH_WORKTREES_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return DEFAULT_WORKTREES_DIR.expanduser().resolve()


def get_live_repo_root() -> Path:
    env_root = os.environ.get("BACH_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path(__file__).resolve().parents[2].expanduser().resolve()


def _resolve(p: str | Path) -> Path:
    try:
        return Path(p).expanduser().resolve()
    except OSError:
        return Path(p).expanduser()


def _is_under(child: Path, parent: Path) -> bool:
    c = os.path.normcase(str(child)).rstrip(r"\/")
    par = os.path.normcase(str(parent)).rstrip(r"\/")
    return c == par or c.startswith(par + os.sep)


def is_live_path_blocked(path: str | Path) -> Optional[str]:
    """Prüft, ob der Pfad unter dem Live-Ordner ~/services/bach liegt, außerhalb

    von bach-worktrees/. Falls ja, blockieren mit 'Nutze start_task_worktree()'.
    """
    if os.environ.get("BACH_ALLOW_LIVE_WRITE") == "1":
        return None

    resolved = _resolve(path)
    worktrees_root = get_worktrees_dir()
    if _is_under(resolved, worktrees_root):
        return None

    live_root = get_live_repo_root()
    if _is_under(resolved, live_root):
        return "Nutze start_task_worktree()"

    return None


def _task_worktree_lifecycle_lock(worktrees_dir: Path, task_id: int | str) -> FileLock:
    """Serialize provisioning and removal for the same worktree across processes."""
    key = hashlib.sha256(str(task_id).strip().encode("utf-8")).hexdigest()
    lock_path = worktrees_dir / f".task-lifecycle-{key}.lock"
    if lock_path.is_symlink():
        raise RuntimeError("Worktree-Sperrdatei ist ein Link")
    return FileLock(str(lock_path))


def start_task_worktree(
    task_id: int | str,
    *,
    base_branch: str = DEFAULT_BASE_BRANCH,
    repo_root: Path | None = None,
    worker_task_binding=None,
    require_task_binding: bool = False,
    task_code_capability: bool = False,
    expected_repository: str | None = None,
) -> Path:
    """Create a bound task worktree from its trusted public-source pin."""
    if require_task_binding and worker_task_binding is None:
        raise RuntimeError("Private Taskbindung fehlt")
    if type(task_code_capability) is not bool or (task_code_capability and worker_task_binding is None):
        raise RuntimeError("Task-Codefähigkeit ist nicht privat gebunden")
    if task_code_capability:
        # Reject aliases before authorization, mkdir, or any Git side effect.
        _public_source_config_key(task_id)
    worktrees_dir = get_worktrees_dir()
    try:
        with _task_worktree_lifecycle_lock(worktrees_dir, task_id).acquire(timeout=30):
            return _start_task_worktree(
                task_id,
                worktrees_dir=worktrees_dir,
                base_branch=base_branch,
                repo_root=repo_root,
                worker_task_binding=worker_task_binding,
                task_code_capability=task_code_capability,
                expected_repository=expected_repository,
            )
    except Timeout as exc:
        raise RuntimeError("Task-Worktree wird gerade bereitgestellt oder bereinigt") from exc


def _start_task_worktree(
    task_id: int | str,
    *,
    worktrees_dir: Path,
    base_branch: str,
    repo_root: Path | None,
    worker_task_binding,
    task_code_capability: bool,
    expected_repository: str | None,
) -> Path:
    task_id_str = str(task_id).strip()
    target_dir = worktrees_dir / f"task-{task_id_str}"
    branch_name = f"bach-task/{task_id_str}"
    repo = Path(repo_root or get_live_repo_root()).resolve()

    if worker_task_binding is not None:
        from hub._services.chat.worker_repo_registry import RepositoryBinding, registry_path, resolve_task_repository
        has_registry = registry_path().exists()
        if repo_root is None and has_registry:
            binding, repo, public_record = _resolve_task_source(
                task_id, require_current=False)
        elif repo_root is not None and has_registry:
            try:
                binding = resolve_task_repository(task_id)
            except Exception as exc:
                raise RuntimeError(str(exc) if type(exc).__name__ == "RepositoryBindingError"
                                   else "Trusted Task-Repo-Bindung ist nicht verfügbar") from None
            repo = Path(repo_root).resolve(strict=True)
            if repo != _safe_source_clone_path(binding):
                raise RuntimeError("Expliziter Repo-Pfad weicht von der Trusted Task-Repo-Bindung ab")
            public_record = _validate_pinned_source_clone(
                repo, binding, require_current=False)
        else:
            repo = Path(repo_root or get_live_repo_root()).resolve(strict=True)
            public_record = _public_main_source(repo) if (task_code_capability and not target_dir.exists()) else None
            binding = RepositoryBinding(
                task_id=int(task_id_str),
                repository=_PUBLIC_REPO,
                origin="https://github.com/ellmos-ai/bach",
                default_branch="main",
                source_sha=str(public_record["source_sha"]) if public_record else "0" * 40,
            )
        if expected_repository is not None:
            from hub._services.chat.worker_repo_registry import canonical_repository_id
            try:
                expected = canonical_repository_id(expected_repository)
            except Exception:
                raise RuntimeError("Erwartete Task-Repo-Fähigkeit ist ungültig") from None
            if binding.repository != expected:
                raise RuntimeError("Task-Repo-Bindung änderte sich vor der Scope-Provisionierung")
        from hub._services.chat.worker_write_guard import authorize_start, authorize_mutation
        target_dir = authorize_start(worker_task_binding, task_id, repo_root=repo,
                                     worktrees_dir=worktrees_dir)
        if target_dir.exists():
            if task_code_capability:
                read_task_public_source_registration(repo, target_dir, task_id_str)
                authorize_start(worker_task_binding, task_id, repo_root=repo, worktrees_dir=worktrees_dir)
            return target_dir
        allowed_bases = {"main", "origin/main", binding.default_branch,
                         f"origin/{binding.default_branch}"}
        if base_branch not in allowed_bases:
            raise RuntimeError("Gebundener Worker darf nur vom konfigurierten öffentlichen Default-Branch starten")
        if worktrees_dir.is_symlink():
            raise RuntimeError("Worktree-Zielverzeichnis ist ein Link")
        worktrees_dir.mkdir(parents=True, exist_ok=True)
        authorize_start(worker_task_binding, task_id, repo_root=repo, worktrees_dir=worktrees_dir)
        if public_record:
            selected_base = public_record["source_sha"]
        elif has_registry:
            selected_base = _git_text(repo, "main")
        else:
            base = subprocess.run(["git", "rev-parse", "--verify", f"{base_branch}^{{commit}}"],
                                  cwd=str(repo), capture_output=True, text=True, check=False, timeout=10)
            if base.returncode != 0:
                raise RuntimeError("Task-Basisbranch ist lokal nicht verfügbar; kein Fetch wurde gestartet")
            selected_base = base.stdout.strip()
        branch = subprocess.run(["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
                                cwd=str(repo), capture_output=True, text=True, check=False, timeout=10)
        if branch.returncode == 0:
            raise RuntimeError("Task-Branch existiert bereits, ist aber nicht an diesen Worktree gebunden")
        authorize_start(worker_task_binding, task_id, repo_root=repo, worktrees_dir=worktrees_dir)
        res = subprocess.run(
            ["git", "worktree", "add", str(target_dir), "-b", branch_name, selected_base],
            cwd=str(repo), capture_output=True, text=True, check=False, timeout=30,
        )
        if res.returncode != 0:
            raise RuntimeError("Task-Worktree konnte nicht sicher registriert werden")
        authorize_mutation(worker_task_binding, task_id, repo_root=repo, worktrees_dir=worktrees_dir)
        if task_code_capability:
            public_record["task_id"] = task_id_str
            authorize_mutation(worker_task_binding, task_id, repo_root=repo, worktrees_dir=worktrees_dir)
            _store_public_source_registration(repo, target_dir, task_id_str, public_record)
            read_task_public_source_registration(repo, target_dir, task_id_str)
            authorize_mutation(worker_task_binding, task_id, repo_root=repo, worktrees_dir=worktrees_dir)
        return target_dir.resolve(strict=True)

    worktrees_dir.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(["git", "fetch", "origin"], cwd=str(repo), capture_output=True,
                       text=True, check=False, timeout=30)
    except Exception:
        pass
    if target_dir.exists() and (target_dir / ".git").exists():
        return target_dir.resolve()
    result = subprocess.run(
        ["git", "worktree", "add", str(target_dir), "-b", branch_name, base_branch],
        cwd=str(repo), capture_output=True, text=True, check=False, timeout=30,
    )
    if result.returncode != 0:
        result = subprocess.run(
            ["git", "worktree", "add", str(target_dir), branch_name],
            cwd=str(repo), capture_output=True, text=True, check=False, timeout=30,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Fehler beim Erstellen des Worktrees {target_dir}: {result.stderr}")
    return target_dir.resolve()


def _git_read_bytes(worktree_path: Path, argv: list[str], *, timeout=15) -> bytes:
    try:
        result = subprocess.run(argv, cwd=str(worktree_path), capture_output=True,
                                check=False, timeout=timeout)
    except Exception:
        raise RuntimeError("Git-Leseprüfung konnte nicht vollständig ausgeführt werden") from None
    if result.returncode != 0:
        raise RuntimeError("Git-Leseprüfung konnte nicht vollständig ausgeführt werden")
    output = result.stdout or b""
    return output.encode("utf-8", errors="surrogateescape") if isinstance(output, str) else bytes(output)


def _untracked_names(worktree_path: Path) -> list[str]:
    raw = _git_read_bytes(worktree_path,
                          ["git", "ls-files", "--others", "--exclude-standard", "-z"])
    return [os.fsdecode(item) for item in raw.split(b"\x00") if item]


def _read_untracked_file(worktree_path: Path, relative: str) -> bytes:
    root = Path(worktree_path).resolve(strict=True)
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise RuntimeError("Untracked-Pfad liegt außerhalb des Arbeitsbaums")
    parent = root
    for part in rel.parts[:-1]:
        parent = parent / part
        mode = parent.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise RuntimeError("Untracked-Pfad enthält einen Link oder Nichtordner")
    path = parent / rel.parts[-1]
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return os.fsencode(os.readlink(path))
    if not stat.S_ISREG(mode):
        raise RuntimeError("Untracked-Datei ist kein regulärer Inhalt")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise RuntimeError("Untracked-Datei änderte während der Prüfung ihren Typ")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            return stream.read()
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def scan_for_secrets(worktree_path: Path) -> list[str]:
    """Check tracked changes and every nonignored untracked file before staging."""
    try:
        diff = _git_read_bytes(worktree_path,
            ["git", "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD"])
        pieces = [diff.decode("utf-8", errors="replace")]
        for relative in _untracked_names(worktree_path):
            content = _read_untracked_file(worktree_path, relative)
            pieces.append(relative + "\n" + content.decode("utf-8", errors="replace"))
    except Exception:
        return ["Git-Änderungen oder untracked Dateien konnten nicht vollständig geprüft werden"]
    diff_text = "\n".join(pieces)
    findings: list[str] = []
    for pattern in SECRET_PATTERNS:
        matches = pattern.findall(diff_text)
        if matches:
            findings.append(f"Muster erkannt: {pattern.pattern[:30]} ({len(matches)} Treffer)")
    return findings


def changed_worktree_files(worktree_path: Path) -> list[str]:
    """Return tracked and untracked relative paths without reading their contents."""
    root = Path(worktree_path).resolve(strict=True)
    raw = _git_read_bytes(root, ["git", "diff", "--name-only", "--no-renames", "-z", "HEAD"])
    tracked = [os.fsdecode(item) for item in raw.split(b"\x00") if item]
    return sorted(set(tracked + _untracked_names(root)))


def stage_task_changes(worktree_path: Path, run=subprocess.run) -> Optional[str]:
    """Stage exactly the task's changed paths, never the whole tree (no ``git add -A``).

    Refuses runtime data (``hub.data_path_guard``) before and after staging, so a
    missing ``.gitignore`` entry cannot leak data into a commit or push
    (SEC-bach-rescue-tag-2026-11-22). Returns an error text, or ``None`` on success.
    """
    from hub.data_path_guard import data_paths, staged_data_paths
    try:
        root = Path(worktree_path).resolve(strict=True)
        changed = changed_worktree_files(root)
    except Exception:
        return "Geänderte Dateien konnten nicht vollständig gelesen werden"
    present = [p for p in changed if os.path.lexists(root / p)]  # deleting a leaked file stays allowed
    blocked = data_paths(present)
    if blocked:
        return f"Datenpfade dürfen nicht committet werden: {blocked}"
    if changed:
        res = run(["git", "--literal-pathspecs", "add", "--pathspec-from-file=-", "--pathspec-file-nul"],
                  cwd=str(root), input=b"\x00".join(os.fsencode(p) for p in changed),
                  capture_output=True, check=False, timeout=15)
        if res.returncode != 0:
            return "git add der Task-Pfade nicht bestätigt"
    try:
        staged = staged_data_paths(str(root))
    except Exception:
        return "Gestagte Pfade konnten nicht geprüft werden"
    if staged:
        run(["git", "reset", "-q"], cwd=str(root), capture_output=True, check=False, timeout=15)
        return f"Datenpfade dürfen nicht committet werden: {staged}"
    return None


def check_git_diff(worktree_path: Path) -> list[str]:
    """Check tracked diffs and untracked text for whitespace errors, failing closed."""
    try:
        result = subprocess.run(
            ["git", "-c", "core.whitespace=-cr-at-eol", "diff", "--no-ext-diff", "--no-textconv", "--check", "HEAD"],
            cwd=str(worktree_path), capture_output=True, check=False, timeout=15,
        )
        output = result.stdout or b""
        errors = output.decode("utf-8", errors="replace").splitlines()
        stderr = result.stderr or b""
        if result.returncode != 0 or output or stderr:
            detail = stderr.decode("utf-8", errors="replace").splitlines()
            return [line.strip() for line in errors + detail if line.strip()] or [
                "Git-Diff-Prüfung nicht bestätigt"
            ]
        for index, relative in enumerate(_untracked_names(worktree_path), start=1):
            content = _read_untracked_file(worktree_path, relative)
            for line_number, line in enumerate(content.splitlines(), start=1):
                if line.endswith((b" ", b"\t")):
                    errors.append(f"Untracked-Datei {index}, Zeile {line_number}: trailing whitespace")
                leading = line[:len(line) - len(line.lstrip(b" \t"))]
                if b" \t" in leading:
                    errors.append(f"Untracked-Datei {index}, Zeile {line_number}: space before tab")
        return errors
    except Exception:
        return ["Git-Diff- oder untracked-Datei-Prüfung konnte nicht vollständig ausgeführt werden"]



def _get_db(db_path: Path | None = None) -> sqlite3.Connection:
    if db_path is not None:
        p = db_path
    else:
        from hub.bach_paths import BACH_DB
        p = BACH_DB
    conn = sqlite3.connect(str(p), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def record_task_file_change(
    task_id: int | str,
    file_path: str | Path,
    db_path: Path | None = None,
) -> None:
    """Registriert eine Dateiänderung für task_id in task_history."""
    task_id_int = int(task_id)
    now = _utc_now()
    with _get_db(db_path) as conn:
        conn.execute(
            """INSERT INTO task_history
               (task_id, action, field_changed, old_value, new_value, changed_by, changed_at)
               VALUES (?, 'file_modified', 'file', '', ?, 'worker', ?)
            """,
            (task_id_int, str(file_path), now),
        )
        conn.commit()


def task_has_file_changes(
    task_id: int | str,
    conn_or_db_path: sqlite3.Connection | Path | None = None,
) -> bool:
    """Prüft, ob für diese Aufgabe Code- oder Dateiänderungen registriert wurden."""
    task_id_int = int(task_id)
    if isinstance(conn_or_db_path, sqlite3.Connection):
        try:
            cur = conn_or_db_path.cursor()
            cur.execute(
                "SELECT count(*) FROM task_history WHERE task_id = ? AND action = 'file_modified'",
                (task_id_int,),
            )
            count = cur.fetchone()[0]
            if count > 0:
                return True
        except Exception:
            pass
    else:
        try:
            with _get_db(conn_or_db_path) as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT count(*) FROM task_history WHERE task_id = ? AND action = 'file_modified'",
                    (task_id_int,),
                )
                count = cur.fetchone()[0]
                if count > 0:
                    return True
        except Exception:
            pass

    # Auch im Worktree prüfen falls vorhanden
    worktree = get_worktrees_dir() / f"task-{task_id_int}"
    if worktree.exists() and (worktree / ".git").exists():
        try:
            res = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(worktree),
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if res.stdout and res.stdout.strip():
                return True
            res_diff = subprocess.run(
                ["git", "diff", "--name-only", "refs/heads/main...HEAD"],
                cwd=str(worktree),
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if res_diff.stdout and res_diff.stdout.strip():
                return True
        except Exception:
            pass

    return False


def auto_commit_task_worktree(
    task_id: int | str,
    worker_task_binding=None,
    db_path: Path | None = None,
) -> dict:
    """Sichert ungecommittete Änderungen im Task-Arbeitsbaum als Commit auf dem
    Task-Zweig (ohne push/PR). Nutzerentscheid 25.10.2026: submit_result soll
    ungecommittete Änderungen nicht abweisen, sondern automatisch sichern.

    Rückgabe:
      {"committed": True, "commit": <hash>, "message": <msg>}
      {"committed": False, "reason": "ungültige-task-id"|"kein-worktree"|"keine-änderungen"}
      {"committed": False, "error": <Meldung>} bei Secrets-/Diff-/Commit-Fehlern
    """
    task_id_str = str(task_id).strip()
    try:
        task_id_int = int(task_id_str)
    except (TypeError, ValueError):
        return {"committed": False, "reason": "ungültige-task-id"}
    target_dir = get_worktrees_dir() / f"task-{task_id_int}"
    if not (target_dir.exists() and (target_dir / ".git").exists()):
        return {"committed": False, "reason": "kein-worktree"}

    def run_checked(cmd, **kwargs):
        if worker_task_binding is not None:
            from hub._services.chat.worker_write_guard import authorize_mutation
            bound_cwd = kwargs.get("cwd", target_dir)
            registered, _ = authorize_mutation(
                worker_task_binding, task_id_int, paths=(bound_cwd,))
            kwargs["cwd"] = str(registered)
        return subprocess.run(cmd, **kwargs)

    if not task_has_file_changes(task_id_int, db_path):
        return {"committed": False, "reason": "keine-änderungen"}

    if worker_task_binding is not None:
        from hub._services.chat.worker_write_guard import authorize_mutation
        authorize_mutation(worker_task_binding, task_id_int, paths=(target_dir,))

    secrets = scan_for_secrets(target_dir)
    if secrets:
        return {"committed": False, "error": f"Secrets-Scan fehlgeschlagen: {secrets}"}

    diff_errs = check_git_diff(target_dir)
    if diff_errs:
        return {"committed": False, "error": f"git diff --check fehlgeschlagen: {diff_errs}"}

    commit_msg = f"[task {task_id_str}] Auto-Commit ungecommitteter Änderungen vor submit_result"
    stage_error = stage_task_changes(target_dir, run_checked)
    if stage_error:
        return {"committed": False, "error": stage_error}
    res_commit = run_checked(
        ["git", "commit", "-m", commit_msg],
        cwd=str(target_dir),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if res_commit.returncode != 0:
        out = f"{res_commit.stdout or ''}\n{res_commit.stderr or ''}"
        if "nothing to commit" in out:
            return {"committed": False, "reason": "keine-änderungen"}
        return {"committed": False, "error": f"Auto-Commit fehlgeschlagen: {out.strip()}"}

    res_rev = run_checked(
        ["git", "rev-parse", "HEAD"],
        cwd=str(target_dir),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    commit_hash = (res_rev.stdout or "").strip() if res_rev.returncode == 0 else ""
    return {"committed": True, "commit": commit_hash, "message": commit_msg}


def _confirmed_finish_submission(binding, task_id):
    """Read/reconstruct the existing submission owner; never replay a mutation."""
    state = binding.result_state()
    record = state.get("result") if isinstance(state, dict) else None
    if record is None:
        return None
    observed = binding._client.task_result_snapshot(task_id)
    current = observed.get("result")
    if (not isinstance(current, dict) or current.get("task_id") != task_id
            or any(current.get(key) != record.get(key) for key in
                   ("result_id", "fence", "generation", "task_version", "result_sha256"))):
        raise RuntimeError("Kanonische Ergebnisbindung nicht bestätigt")
    # A submission ACK and a separately observed free lease are distinct facts.
    lease = binding._client.read(task_id)
    if lease.leased is not False:
        raise RuntimeError("Leasefreiheit nach Ergebnisabgabe nicht bestätigt")
    scope = current.get("scope")
    revision = current.get("result_revision")
    scope_confirmed = (isinstance(scope, dict) and scope.get("availability") == "available"
                       and isinstance(revision, str) and len(revision) == 64)
    try:
        submitted = json.loads(current["result"])
        pr_url = submitted.get("pr_url", "") if isinstance(submitted, dict) else ""
    except (ValueError, TypeError, KeyError):
        pr_url = ""
    status_confirmed = ((observed.get("status") == "review" and current.get("accepted") is False)
                        or (observed.get("status") in {"done", "completed"}
                            and current.get("accepted") is True))
    return {"success": scope_confirmed and status_confirmed, "submission_confirmed": True,
            "scope_confirmed": scope_confirmed, "lease_released": True,
            "status": observed.get("status"), "accepted": current.get("accepted"),
            "result_id": current["result_id"], "result_revision": revision,
            "pr_url": pr_url,
            **({} if scope_confirmed and status_confirmed else {"error": "Ergebnis gespeichert; aktuelle Scope-/Statusabnahme noch nicht bestätigt"})}


def finish_task(task_id, message, *, is_wip=False, run_tests=True, repo_root=None, db_path=None,
                worker_task_binding=None, require_task_binding=False,
                result_annotation=None, needs_split=False, push=True):
    """Preserve private ownership through every Git mutation and task receipt.

    A WIP stand is always committed locally only and never contacts the remote
    (PB-14; SEC-bach-rescue-tag-2026-11-22: snapshots must not reach the public
    origin). Only a regular finish with PR pushes. ``is_wip`` with ``push=True``
    is downgraded to local and logged.
    """
    if is_wip and push:
        log.warning("wip_push_downgraded_to_local task_id=%s", task_id)
        push = False
        message = f"[WIP] [task {str(task_id).strip()}] {message}"
    if not push and not is_wip:
        return {"success": False, "error": "Nur ein WIP-Stand darf ohne Push gesichert werden"}
    if require_task_binding and worker_task_binding is None:
        return {"success": False, "error": "Taskbindung fehlt"}
    if worker_task_binding is None:
        # Explicit legacy/manual invocation still needs exclusive authority;
        # it cannot turn a local projection or another holder into permission.
        from hub._services.task_lease_client import TaskLeaseClient
        from hub._services.chat.worker_lease_binding import WorkerLeaseBinding
        from hub._services.chat.worker_lease_supervisor import WorkerLeaseSupervisor
        from hub.bach_paths import BACH_DB
        binding = None
        cleanup_confirmed = False
        try:
            if isinstance(task_id, bool) or not str(task_id).isdecimal() or int(task_id) <= 0:
                raise ValueError("Task-ID ist ungültig")
            generation = uuid.uuid4().hex
            # The lease host is a bounded machine identifier, not a full DNS
            # name. Match the short-host convention used by manual task claims.
            host = socket.gethostname().split(".", 1)[0]
            binding = WorkerLeaseBinding.acquire(TaskLeaseClient(db_path=db_path or BACH_DB), int(task_id),
                worker_id=f"worktree-finish-{generation}@{host}", host=host, generation=generation,
                is_current=lambda: True, stop_event=threading.Event())
            with WorkerLeaseSupervisor(binding):
                result = finish_task(task_id, message, is_wip=is_wip, run_tests=run_tests, repo_root=repo_root,
                                     worker_task_binding=binding, require_task_binding=True,
                                     result_annotation=result_annotation, needs_split=needs_split,
                                     push=push)
        except Exception:
            result = {"success": False, "error": "Kanonische Worktree-Taskbindung nicht bestätigt"}
        finally:
            if binding is not None:
                cleanup_confirmed = binding.closed or binding.return_lease()
        if binding is not None and not cleanup_confirmed:
            return {"success": False, "error": "Kanonische Taskfreigabe nicht bestätigt"}
        return result
    if worker_task_binding is not None:
        try:
            if isinstance(task_id, bool) or str(task_id) != str(worker_task_binding.task_id):
                raise ValueError("Fremde Task")
            if not is_wip:
                confirmed = _confirmed_finish_submission(worker_task_binding, int(task_id))
                if confirmed is not None:
                    return confirmed
            worker_task_binding.assert_active()
            return _finish_task(task_id, message, is_wip=is_wip, run_tests=run_tests,
                                repo_root=repo_root, db_path=db_path, worker_task_binding=worker_task_binding,
                                result_annotation=result_annotation, needs_split=needs_split, push=push)
        except Exception:
            return {"success": False, "error": "Worktree-Ergebnis oder Taskänderung nicht bestätigt"}


def _finish_task(
    task_id: int | str,
    message: str,
    *,
    is_wip: bool = False,
    run_tests: bool = True,
    repo_root: Path | None = None,
    db_path: Path | None = None,
    worker_task_binding=None,
    result_annotation: str | None = None,
    needs_split: bool = False,
    push: bool = True,
) -> dict[str, Any]:
    """Schließt einen Task im Worktree ab oder sichert den WIP-Stand.

    Normaler Modus:
    1. Secrets-Scan & git diff --check
    2. Tests der geänderten Dateien ausführen
    3. stage_task_changes (nur Task-Pfade, Datenpfade verweigert) && commit [task <id>] message
    4. git push -u origin bach-task/<id>
    5. gh pr create --base <trusted default branch>
    6. PR-URL in Task eintragen, Status auf review

    WIP-Modus:
    1. Secrets-Scan & git diff --check
    2. stage_task_changes && commit message (lokal, nie gepusht)
    4. Vermerk in Task
    """
    if worker_task_binding is None:
        return {"success": False, "error": "Private Taskbindung fehlt"}
    if type(needs_split) is not bool:
        return {"success": False, "error": "needs_split muss boolesch sein"}
    if result_annotation is not None and (not isinstance(result_annotation, str) or not result_annotation.strip()):
        return {"success": False, "error": "WIP-Notiz darf nicht leer sein"}

    def run_checked(cmd, **kwargs):
        if worker_task_binding is not None:
            from hub._services.chat.worker_write_guard import authorize_mutation
            bound_cwd = kwargs.get("cwd", target_dir)
            registered, _ = authorize_mutation(
                worker_task_binding, int(task_id), paths=(bound_cwd,))
            kwargs["cwd"] = str(registered)
        if list(cmd[:2]) == ["git", "commit"] and commit_identity is not None:
            # Commit with the freshly checked project identity, ignoring inherited overrides.
            commit_env = _isolated_git_environment(Path(os.devnull))
            for role in ("AUTHOR", "COMMITTER"):
                commit_env[f"GIT_{role}_NAME"] = commit_identity["user.name"]
                commit_env[f"GIT_{role}_EMAIL"] = commit_identity["user.email"]
            kwargs["env"] = commit_env
        return subprocess.run(cmd, **kwargs)

    task_id_str = str(task_id).strip()
    target_dir = get_worktrees_dir() / f"task-{task_id_str}"
    branch_name = f"bach-task/{task_id_str}"

    if not target_dir.exists():
        return {
            "success": False,
            "error": f"Worktree {target_dir} existiert nicht. Nutze start_task_worktree({task_id_str})",
        }

    from hub._services.chat.worker_repo_registry import RepositoryBinding, registry_path, resolve_task_repository
    if registry_path().exists():
        try:
            repo_binding = resolve_task_repository(task_id_str)
        except Exception as exc:
            reason = str(exc) if type(exc).__name__ == "RepositoryBindingError" else "Trusted Task-Repo-Bindung ist nicht verfügbar"
            return {"success": False, "error": reason}

        try:
            _, source, _ = _resolve_task_source(task_id_str, require_current=False)
            _require_source_commit_identity(source, repo_binding.repository)
            commit_identity = _require_source_commit_identity(target_dir, repo_binding.repository)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            return {"success": False, "error": "Git-Autoridentität braucht kanonische Operator-Provisionierung"}
    else:
        repo_binding = RepositoryBinding(
            task_id=int(task_id_str),
            repository=_PUBLIC_REPO,
            origin="https://github.com/ellmos-ai/bach",
            default_branch="main",
            source_sha="0" * 40,
        )
        commit_identity = None

    # Revalidate before all pre-commit inspection; these commands use the
    # exact registered task tree, never a caller-provided cwd.
    from hub._services.chat.worker_write_guard import authorize_mutation
    authorize_mutation(worker_task_binding, int(task_id_str), paths=(target_dir,))
    # Secrets-Scan
    secrets = scan_for_secrets(target_dir)
    if secrets:
        return {
            "success": False,
            "error": f"Secrets-Scan fehlgeschlagen: {secrets}",
        }

    # Diff-Check
    authorize_mutation(worker_task_binding, int(task_id_str), paths=(target_dir,))
    diff_errs = check_git_diff(target_dir)
    if diff_errs:
        return {
            "success": False,
            "error": f"git diff --check fehlgeschlagen: {diff_errs}",
        }

    if is_wip:
        # WIP-Commit
        commit_msg = message
        stage_error = stage_task_changes(target_dir, run_checked)
        if stage_error:
            return {"success": False, "error": stage_error}
        res_commit = run_checked(
            ["git", "commit", "-m", commit_msg],
            cwd=str(target_dir),
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if res_commit.returncode != 0 and "nothing to commit" not in (res_commit.stdout or ""):
            return {"success": False, "error": "WIP-Commit nicht bestätigt"}
        if res_commit.returncode == 0:
            note_progress = getattr(worker_task_binding, "note_progress", None)
            if callable(note_progress):
                note_progress()  # PB-1: a real commit keeps the lease out of the no-progress count
        # Never pushed (SEC-bach-rescue-tag-2026-11-22): the stand stays in the local task tree.
        worker_task_binding.record_worktree_result(
            int(task_id_str), result_annotation or f"[WIP] Stand lokal auf {branch_name} committet (ohne Push)",
            needs_split=needs_split)
        return {"success": True, "wip": True, "branch": branch_name,
                "status": "wip_committed", "needs_split": needs_split}

    # Normaler Abschluss: Tests aller geänderten getrackten und neuen Dateien.
    test_evidence = "Kein Testlauf angefordert" if not run_tests else "Keine geänderten Testdateien gefunden; kein Testlauf"
    if run_tests:
        try:
            diff_result = run_checked(
                ["git", "diff", "--name-only", "--no-renames", "-z", "HEAD"],
                cwd=str(target_dir), capture_output=True, text=True, encoding="utf-8",
                errors="surrogateescape", check=False, timeout=10,
            )
            if diff_result.returncode != 0:
                raise RuntimeError("tracked Dateiänderungen nicht bestätigt")
            untracked_result = run_checked(
                ["git", "ls-files", "--others", "--exclude-standard", "-z"],
                cwd=str(target_dir), capture_output=True, text=True, encoding="utf-8",
                errors="surrogateescape", check=False, timeout=10,
            )
            if untracked_result.returncode != 0:
                raise RuntimeError("untracked Dateien nicht bestätigt")
            changed_paths = (diff_result.stdout or "").split("\x00")
            changed_paths += (untracked_result.stdout or "").split("\x00")
            diff_files = list(dict.fromkeys(path for path in changed_paths if path))
        except Exception:
            return {"success": False,
                    "error": "Geänderte Dateien und Testeingaben konnten nicht vollständig gelesen werden"}

        test_files = [f for f in diff_files if "test_" in f and f.endswith(".py")]
        if test_files:
            cmd_test = ["python", "-m", "pytest", "-q", "--", *test_files]
            try:
                from hub._services.chat.worker_write_guard import run_bound_check
                from core.sandbox import SandboxResult
                test_res = run_bound_check(
                    worker_task_binding, shlex.join(cmd_test), cwd=str(target_dir), timeout=60,
                    return_result=True,
                )
            except Exception:
                return {"success": False, "error": "Gebundener Testlauf nicht sicher bestätigt"}
            if (not isinstance(test_res, SandboxResult)
                    or type(getattr(test_res, "returncode", None)) is not int
                    or type(getattr(test_res, "timed_out", None)) is not bool
                    or type(getattr(test_res, "memory_exceeded", None)) is not bool):
                return {"success": False, "error": "Gebundener Testlauf nicht sicher bestätigt"}
            if test_res.timed_out or test_res.memory_exceeded or test_res.returncode != 0:
                if test_res.timed_out:
                    reason = "Timeout nach 60 Sekunden"
                elif test_res.memory_exceeded:
                    reason = "Speichergrenze"
                else:
                    reason = f"Exitcode {test_res.returncode}"
                output = test_res.stdout or test_res.stderr or ""
                detail = f": {output[:3000]}" if isinstance(output, str) and output else ""
                return {"success": False, "error": f"Tests fehlgeschlagen ({reason}){detail}"}

            test_evidence = f"Gebundener pytest-Lauf: Exitcode 0; {len(test_files)} Testdateien"

    # Stage & Commit: only the task's paths, data paths refused (SEC-bach-rescue-tag-2026-11-22)
    stage_error = stage_task_changes(target_dir, run_checked)
    if stage_error:
        return {"success": False, "error": stage_error}
    commit_msg = f"[task {task_id_str}] {message}"
    res_commit = run_checked(
        ["git", "commit", "-m", commit_msg],
        cwd=str(target_dir),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if res_commit.returncode != 0 and "nothing to commit" not in res_commit.stdout:
        return {
            "success": False,
            "error": f"git commit fehlgeschlagen: {res_commit.stderr or res_commit.stdout}",
        }

    # Push
    res_push = run_checked(
        ["git", "push", "-u", "origin", branch_name],
        cwd=str(target_dir),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if res_push.returncode != 0:
        return {
            "success": False,
            "error": f"git push fehlgeschlagen: {res_push.stderr}",
        }

    # PR erstellen
    cmd_pr = [
        "gh", "pr", "create",
        "--head", branch_name,
        "--base", repo_binding.default_branch,
        "--title", commit_msg,
        "--body", f"Automatisierter PR für Task #{task_id_str}: {message}",
    ]
    res_pr = run_checked(
        cmd_pr,
        cwd=str(target_dir),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    pr_url = ""
    if res_pr.returncode == 0:
        for line in res_pr.stdout.splitlines():
            clean = line.strip()
            if clean.startswith("https://github.com/") and "/pull/" in clean:
                pr_url = clean
                break
    else:
        # Vielleicht existiert der PR schon
        if "already exists" in (res_pr.stderr or ""):
            pr_view = run_checked(
                ["gh", "pr", "view", branch_name, "--json", "url", "-q", ".url"],
                cwd=str(target_dir),
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            pr_url = pr_view.stdout.strip()
        else:
            return {
                "success": False,
                "error": f"gh pr create fehlgeschlagen: {res_pr.stderr}",
            }

    # The PR seam is not a result submission. Keep ownership until the
    # existing canonical submit_result owner confirms the inserted result.
    import re
    if not re.fullmatch(r"https://github\.com/" + re.escape(repo_binding.repository)
                        + r"/pull/[1-9][0-9]*", pr_url):
        return {"success": False, "error": "Bestätigte PR-Referenz zum Task-Repository fehlt"}
    if not registry_path().exists():
        worker_task_binding.record_worktree_result(int(task_id_str), f"PR: {pr_url}", review=True, result_ref=pr_url)
        return {"success": True, "pr_url": pr_url, "status": "review"}
    from hub._services.chat.worker_write_guard import snapshot_task_scope
    scope = snapshot_task_scope(int(task_id_str))
    if (scope.get("availability") != "available" or scope.get("repository") != repo_binding.repository
            or not isinstance(scope.get("source_pin"), dict)):
        return {"success": False, "error": "Frische registrierte Taskscope vor Abgabe fehlt"}
    clean_msg = (message or "").strip()
    completed_work = (
        clean_msg if len(clean_msg) >= 12
        else f"Task #{task_id_str}: {clean_msg or 'PR aktualisiert'} ({pr_url})"
    )[:1500]
    text = json.dumps({"schema": "bach.worker-self-check.v1", "complete": True,
                       "completed_work": completed_work, "pr_url": pr_url,
                       "commit": scope["head_oid"], "source_pin": scope["source_pin"],
                       "checks": ["Secrets-Scan und git diff --check bestanden", test_evidence],
                       "remaining_required_work": []}, ensure_ascii=False)
    from hub._services.task_result_service import validate_submission
    validate_submission({"generation": worker_task_binding._generation, "result": text},
                        max_chars=worker_task_binding.task_snapshot().get("result_max_chars"))
    pr_marker = f"PR: {pr_url}"
    existing_desc = str(worker_task_binding.task_snapshot().get("description") or "")
    if pr_marker not in existing_desc:
        worker_task_binding.record_worktree_result(int(task_id_str), pr_marker)
    try:
        worker_task_binding.execute_task_manage({"action": "submit_result", "task_id": int(task_id_str),
                                                "result": text})
    except Exception:
        confirmed = _confirmed_finish_submission(worker_task_binding, int(task_id_str))
        if confirmed is not None:
            return confirmed
        raise
    worker_task_binding.capture_confirmed_scope()
    confirmed = _confirmed_finish_submission(worker_task_binding, int(task_id_str))
    if confirmed is None:
        raise RuntimeError("Kanonische Ergebnisabgabe nicht bestätigt")
    return confirmed


from contextlib import contextmanager


@contextmanager
def _db_context(conn_or_db_path: sqlite3.Connection | Path | str | None = None):
    if isinstance(conn_or_db_path, sqlite3.Connection):
        old_factory = conn_or_db_path.row_factory
        conn_or_db_path.row_factory = sqlite3.Row
        try:
            yield conn_or_db_path
        finally:
            conn_or_db_path.row_factory = old_factory
    else:
        db_file = Path(conn_or_db_path) if conn_or_db_path is not None else None
        conn = _get_db(db_file)
        try:
            yield conn
        finally:
            conn.close()


def _verify_accepted_result_and_scope(
    conn: sqlite3.Connection,
    tid: int,
    row_dict: Mapping[str, Any],
) -> tuple[bool, str, str, dict[str, Any]]:
    """Prüft Ergebnisabnahme und Scope-Evidenz über read_result sowie unveränderte historische Abnahme-Receipts."""
    from hub._services.task_result_service import read_result
    from hub._services.worker_scope_evidence import _digest as _scope_digest, _snapshot_valid

    readback = read_result(conn, tid)
    res_record = readback.get("result") if isinstance(readback, dict) else None
    if isinstance(res_record, dict) and res_record.get("accepted") is True and res_record.get("reason") == "accepted":
        scope_record = res_record.get("scope")
        if isinstance(scope_record, dict) and scope_record.get("availability") in {"recorded", "available"}:
            snap = scope_record.get("snapshot")
            return True, "eligible", "accepted", snap if isinstance(snap, dict) else {}
        scope_reason = (scope_record or {}).get("reason", "no_scope") if isinstance(scope_record, dict) else "no_scope"
        return (
            False,
            "missing_scope_evidence",
            f"Scope-Evidenz im DB-Vertrag fehlt oder ist ungültig ({scope_reason})",
            {},
        )

    if (
        str(row_dict.get("status") or "").strip().lower() == "done"
        and (
            "[MERGE-RECEIPT]" in str(row_dict.get("description") or "")
            or "[MERGE-RECEIPT]" in str(row_dict.get("result") or "")
        )
    ):
        return True, "eligible", "merge_receipt", {}

    # Falls task_content_version durch ein späteres Schema-Upgrade (z.B. Backfill-Spalten) abweicht,
    # prüfen wir, ob ein kryptographisch vollständiges, nach Abnahme unverändertes Receipt vorliegt.
    reason_detail = (res_record or {}).get("reason", "no_result") if isinstance(res_record, dict) else "no_result"
    if reason_detail == "task_content_changed":
        try:
            wtr_row = conn.execute(
                "SELECT * FROM worker_task_results WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if wtr_row is not None:
                wtr = dict(wtr_row)
                status_rev_row = conn.execute(
                    "SELECT MAX(id) FROM task_history WHERE task_id = ? AND field_changed = 'status' AND action = 'status_change'",
                    (tid,),
                ).fetchone()
                status_rev = int((status_rev_row[0] if status_rev_row else 0) or 0)
                max_hist_row = conn.execute(
                    "SELECT MAX(id) FROM task_history WHERE task_id = ?",
                    (tid,),
                ).fetchone()
                max_hist = int((max_hist_row[0] if max_hist_row else 0) or 0)
                acc_event_id = wtr.get("acceptance_event_id")
                acc_status_id = wtr.get("accepted_status_event_id")
                same_fence = int(row_dict.get("claim_fence") or 0) == int(wtr.get("fence") or -1)
                same_digest = (
                    hashlib.sha256(str(wtr.get("result") or "").encode("utf-8")).hexdigest()
                    == wtr.get("result_sha256")
                )
                if (
                    same_fence
                    and same_digest
                    and bool(wtr.get("accepted_by"))
                    and type(acc_event_id) is int
                    and type(acc_status_id) is int
                    and acc_status_id == status_rev
                    and max_hist == acc_event_id
                ):
                    acc_ev = conn.execute(
                        "SELECT changed_by, new_value FROM task_history WHERE id = ? AND task_id = ? AND action = 'result_acceptance'",
                        (acc_event_id, tid),
                    ).fetchone()
                    if acc_ev is not None and acc_ev[0] == wtr["accepted_by"]:
                        acc_payload = json.loads(acc_ev[1])
                        if acc_payload == {
                            "result_id": wtr["id"],
                            "result_sha256": wtr["result_sha256"],
                            "task_version": wtr["task_version"],
                            "status_revision": acc_status_id,
                        }:
                            wse_table = conn.execute(
                                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'worker_scope_evidence'"
                            ).fetchone()
                            wse_row = (
                                conn.execute(
                                    "SELECT * FROM worker_scope_evidence WHERE result_id = ?",
                                    (wtr["id"],),
                                ).fetchone()
                                if wse_table is not None
                                else None
                            )
                            if wse_row is None:
                                return (
                                    False,
                                    "missing_scope_evidence",
                                    "Scope-Evidenz im DB-Vertrag fehlt (scope_not_recorded)",
                                    {},
                                )
                            wse = dict(wse_row)
                            receipt = json.loads(wse["receipt"])
                            if (
                                wse.get("task_id") == tid
                                and wse.get("fence") == wtr["fence"]
                                and wse.get("generation") == wtr["generation"]
                                and wse.get("task_version") == wtr["task_version"]
                                and isinstance(receipt, dict)
                                and _scope_digest(receipt) == wse.get("receipt_sha256")
                                and _snapshot_valid(receipt.get("snapshot"), tid)
                            ):
                                return True, "eligible", "accepted_historical_receipt", receipt["snapshot"]
                            return (
                                False,
                                "missing_scope_evidence",
                                "Scope-Evidenz im DB-Vertrag ist ungültig (scope_evidence_invalid)",
                                {},
                            )
        except Exception:
            pass

    return (
        False,
        "missing_result_acceptance",
        f"Keine bestätigte Ergebnisabnahme im DB-Vertrag ({reason_detail})",
        {},
    )


def _has_unpushed_commits(
    repo: Path,
    worktree_path: Path,
    task_id: int,
    head_oid: str | None = None,
) -> tuple[bool, str]:
    """Prüft fail-closed, ob im Task-Worktree Commits liegen, die noch nicht gepusht/gemergt sind."""
    try:
        if not head_oid:
            head_res = subprocess.run(
                ["git", "rev-parse", "--verify", "HEAD^{commit}"],
                cwd=str(worktree_path), capture_output=True, text=True, check=False, timeout=10,
            )
            if head_res.returncode != 0:
                return True, "head_unverified"
            head_oid = (head_res.stdout or "").strip()
        if not _PUBLIC_SHA.fullmatch(head_oid):
            return True, "head_unverified"

        remote_refs = (
            f"refs/remotes/origin/bach-task/{task_id}",
            "refs/remotes/origin/main",
        )
        has_remote_refs = False
        for ref in remote_refs:
            rev = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
            )
            if rev.returncode == 0 and _PUBLIC_SHA.fullmatch((rev.stdout or "").strip()):
                has_remote_refs = True
                ref_oid = (rev.stdout or "").strip()
                anc = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", head_oid, ref_oid],
                    cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
                )
                if anc.returncode == 0:
                    return False, f"ancestor_of:{ref}"

        if not has_remote_refs:
            main_rev = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", "refs/heads/main^{commit}"],
                cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
            )
            if main_rev.returncode == 0 and _PUBLIC_SHA.fullmatch((main_rev.stdout or "").strip()):
                main_oid = (main_rev.stdout or "").strip()
                anc = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", head_oid, main_oid],
                    cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
                )
                if anc.returncode == 0:
                    return False, "ancestor_of:refs/heads/main"

        return True, "unpushed_commits"
    except Exception:
        return True, "git_push_check_failed"


def inspect_task_worktree_cleanup(
    task_id: int | str,
    *,
    db_path: sqlite3.Connection | Path | str | None = None,
    repo_root: Path | None = None,
    worktrees_dir: Path | None = None,
    whitelist_task_ids: set[int] | list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Prüft alle Vertrags- und Git-Vorbedingungen für das sichere Aufräumen eines Task-Worktrees."""
    task_id_str = str(task_id).strip()
    if isinstance(task_id, bool) or not task_id_str.isdecimal() or int(task_id_str) <= 0:
        return {
            "task_id": task_id,
            "worktree_path": None,
            "branch": None,
            "eligible": False,
            "reason": "invalid_task_id",
            "detail": "Task-ID ist ungültig",
            "task_status": None,
            "head_oid": None,
        }
    tid = int(task_id_str)
    repo = (repo_root or get_live_repo_root()).resolve()
    wt_root = _resolve(worktrees_dir) if worktrees_dir is not None else get_worktrees_dir()
    target_guess = wt_root / f"task-{tid}"
    branch_name = f"bach-task/{tid}"

    whitelist = {
        int(str(x).strip())
        for x in (whitelist_task_ids or ())
        if not isinstance(x, bool) and str(x).strip().isdecimal()
    }
    if tid in whitelist:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": "whitelisted",
            "detail": "Task steht auf der Lease-/Schutz-Whitelist",
            "task_status": None,
            "head_oid": None,
        }

    try:
        with _db_context(db_path) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
            if row is None:
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "task_not_found",
                    "detail": "Task existiert nicht in der TaskDB",
                    "task_status": None,
                    "head_oid": None,
                }
            row_dict = dict(row)
            task_status = str(row_dict.get("status") or "").strip().lower()
            if row_dict.get("claim_id") or row_dict.get("claimed_by"):
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "active_lease",
                    "detail": "Task besitzt eine aktive Lease oder Claim-Bindung",
                    "task_status": task_status,
                    "head_oid": None,
                }
            if task_status == "review":
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "status_review",
                    "detail": "Offenes Review darf nicht aufgeräumt werden",
                    "task_status": task_status,
                    "head_oid": None,
                }
            if task_status == "in_progress":
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "status_in_progress",
                    "detail": "Aktiver Lauf darf nicht aufgeräumt werden",
                    "task_status": task_status,
                    "head_oid": None,
                }
            if task_status != "done":
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": f"status_{task_status or 'unknown'}",
                    "detail": f"Task-Status ist '{task_status}', erforderlich ist 'done'",
                    "task_status": task_status,
                    "head_oid": None,
                }

            contract_ok, contract_reason, contract_detail, scope_snapshot = (
                _verify_accepted_result_and_scope(conn, tid, row_dict)
            )
    except Exception as exc:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": "db_check_failed",
            "detail": f"DB-Vertragsprüfung fehlgeschlagen: {exc}",
            "task_status": None,
            "head_oid": None,
        }

    if not contract_ok:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": contract_reason,
            "detail": contract_detail,
            "task_status": task_status,
            "head_oid": None,
        }

    try:
        from hub._services.chat import worker_write_guard as guard
        _, resolved_wt_root = guard._paths(repo, wt_root)
        target = guard._registered_tree(repo, resolved_wt_root, tid)
        guard._fresh_locks(repo, resolved_wt_root, target)
    except Exception as exc:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": "worktree_not_registered_or_locked",
            "detail": str(exc),
            "task_status": task_status,
            "head_oid": None,
        }

    try:
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(target), capture_output=True, text=True, check=False, timeout=15,
        )
    except Exception as exc:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "git_status_failed",
            "detail": str(exc),
            "task_status": task_status,
            "head_oid": None,
        }

    if status.returncode != 0:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "git_status_failed",
            "detail": (status.stderr or "").strip() or "git status fehlgeschlagen",
            "task_status": task_status,
            "head_oid": None,
        }
    if status.stdout.strip():
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "dirty_worktree",
            "detail": "Arbeitsbaum enthält uncommittete oder ungetrackte Dateien",
            "task_status": task_status,
            "head_oid": None,
        }

    head_res = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD^{commit}"],
        cwd=str(target), capture_output=True, text=True, check=False, timeout=10,
    )
    head_oid = (head_res.stdout or "").strip() if head_res.returncode == 0 else ""
    if not _PUBLIC_SHA.fullmatch(head_oid):
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "head_unverified",
            "detail": "HEAD-Commit im Worktree konnte nicht verifiziert werden",
            "task_status": task_status,
            "head_oid": None,
        }

    recorded_head = scope_snapshot.get("head_oid")
    if isinstance(recorded_head, str) and recorded_head and recorded_head != head_oid:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "scope_head_mismatch",
            "detail": f"Worktree-HEAD ({head_oid[:12]}) weicht vom Scope-Beleg ({recorded_head[:12]}) ab",
            "task_status": task_status,
            "head_oid": head_oid,
        }

    unpushed, push_detail = _has_unpushed_commits(repo, target, tid, head_oid)
    if unpushed:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "unpushed_commits",
            "detail": f"Task-Branch enthält ungepushte Commits ({push_detail})",
            "task_status": task_status,
            "head_oid": head_oid,
        }

    return {
        "task_id": tid,
        "worktree_path": str(target),
        "branch": branch_name,
        "eligible": True,
        "reason": "eligible",
        "detail": f"Worktree erfüllt alle Abschluss-, Scope- und Git-Gates ({push_detail})",
        "task_status": task_status,
        "head_oid": head_oid,
    }


def cleanup_task_worktree(
    task_id: int | str,
    *,
    delete_branch: bool = False,
    repo_root: Path | None = None,
    worktrees_dir: Path | None = None,
    db_path: sqlite3.Connection | Path | str | None = None,
    enforce_completion_contract: bool = False,
    worker_task_binding=None,
    require_task_binding: bool = False,
) -> bool:
    """Remove only a registered, clean task worktree without unpushed commits; never force-delete files."""
    if require_task_binding and worker_task_binding is None:
        return False
    if worker_task_binding is not None:
        # A live worker must leave its registered tree for independent review.
        return False
    repo = (repo_root or get_live_repo_root()).resolve()
    wt_root = _resolve(worktrees_dir) if worktrees_dir is not None else get_worktrees_dir()
    task_id_str = str(task_id).strip()
    try:
        tid = int(task_id_str)
        if isinstance(task_id, bool) or tid <= 0 or str(tid) != task_id_str:
            return False
        if enforce_completion_contract or db_path is not None:
            diag = inspect_task_worktree_cleanup(
                tid, db_path=db_path, repo_root=repo, worktrees_dir=wt_root,
            )
            if not diag.get("eligible"):
                return False
        from hub._services.chat import worker_write_guard as guard
        _, resolved_wt_root = guard._paths(repo, wt_root)
        target = guard._registered_tree(repo, resolved_wt_root, tid)
        guard._fresh_locks(repo, resolved_wt_root, target)
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(target), capture_output=True, text=True, check=False, timeout=15,
        )
        if status.returncode != 0 or status.stdout.strip():
            return False
        head_res = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=str(target), capture_output=True, text=True, check=False, timeout=10,
        )
        head_oid = (head_res.stdout or "").strip() if head_res.returncode == 0 else ""
        unpushed, _ = _has_unpushed_commits(repo, target, tid, head_oid)
        if unpushed:
            return False
        guard._fresh_locks(repo, resolved_wt_root, target)
        removed = subprocess.run(
            ["git", "worktree", "remove", str(target)],
            cwd=str(repo), capture_output=True, text=True, check=False, timeout=30,
        )
        if removed.returncode != 0:
            return False
        if delete_branch:
            guard._fresh_locks(repo, resolved_wt_root, None)
            deleted = subprocess.run(
                ["git", "branch", "-d", f"bach-task/{task_id_str}"],
                cwd=str(repo), capture_output=True, text=True, check=False, timeout=15,
            )
            if deleted.returncode != 0:
                cas_del = subprocess.run(
                    ["git", "update-ref", "-d", f"refs/heads/bach-task/{task_id_str}", head_oid],
                    cwd=str(repo), capture_output=True, text=True, check=False, timeout=15,
                )
                if cas_del.returncode != 0:
                    return False
        return True
    except Exception:
        return False


def _verify_accepted_result_and_scope(
    conn: sqlite3.Connection,
    tid: int,
    row_dict: Mapping[str, Any],
) -> tuple[bool, str, str, dict[str, Any]]:
    """Prüft Ergebnisabnahme und Scope-Evidenz über read_result sowie unveränderte historische Abnahme-Receipts."""
    from hub._services.task_result_service import read_result
    from hub._services.worker_scope_evidence import _digest as _scope_digest, _snapshot_valid

    readback = read_result(conn, tid)
    res_record = readback.get("result") if isinstance(readback, dict) else None
    if isinstance(res_record, dict) and res_record.get("accepted") is True and res_record.get("reason") == "accepted":
        scope_record = res_record.get("scope")
        if isinstance(scope_record, dict) and scope_record.get("availability") in {"recorded", "available"}:
            snap = scope_record.get("snapshot")
            return True, "eligible", "accepted", snap if isinstance(snap, dict) else {}
        scope_reason = (scope_record or {}).get("reason", "no_scope") if isinstance(scope_record, dict) else "no_scope"
        return (
            False,
            "missing_scope_evidence",
            f"Scope-Evidenz im DB-Vertrag fehlt oder ist ungültig ({scope_reason})",
            {},
        )

    if (
        str(row_dict.get("status") or "").strip().lower() == "done"
        and (
            "[MERGE-RECEIPT]" in str(row_dict.get("description") or "")
            or "[MERGE-RECEIPT]" in str(row_dict.get("result") or "")
        )
    ):
        return True, "eligible", "merge_receipt", {}

    # Falls task_content_version durch ein späteres Schema-Upgrade (z.B. Backfill-Spalten) abweicht,
    # prüfen wir, ob ein kryptographisch vollständiges, nach Abnahme unverändertes Receipt vorliegt.
    reason_detail = (res_record or {}).get("reason", "no_result") if isinstance(res_record, dict) else "no_result"
    if reason_detail == "task_content_changed":
        try:
            wtr_row = conn.execute(
                "SELECT * FROM worker_task_results WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if wtr_row is not None:
                wtr = dict(wtr_row)
                status_rev_row = conn.execute(
                    "SELECT MAX(id) FROM task_history WHERE task_id = ? AND field_changed = 'status' AND action = 'status_change'",
                    (tid,),
                ).fetchone()
                status_rev = int((status_rev_row[0] if status_rev_row else 0) or 0)
                max_hist_row = conn.execute(
                    "SELECT MAX(id) FROM task_history WHERE task_id = ?",
                    (tid,),
                ).fetchone()
                max_hist = int((max_hist_row[0] if max_hist_row else 0) or 0)
                acc_event_id = wtr.get("acceptance_event_id")
                acc_status_id = wtr.get("accepted_status_event_id")
                same_fence = int(row_dict.get("claim_fence") or 0) == int(wtr.get("fence") or -1)
                same_digest = (
                    hashlib.sha256(str(wtr.get("result") or "").encode("utf-8")).hexdigest()
                    == wtr.get("result_sha256")
                )
                if (
                    same_fence
                    and same_digest
                    and bool(wtr.get("accepted_by"))
                    and type(acc_event_id) is int
                    and type(acc_status_id) is int
                    and acc_status_id == status_rev
                    and max_hist == acc_event_id
                ):
                    acc_ev = conn.execute(
                        "SELECT changed_by, new_value FROM task_history WHERE id = ? AND task_id = ? AND action = 'result_acceptance'",
                        (acc_event_id, tid),
                    ).fetchone()
                    if acc_ev is not None and acc_ev[0] == wtr["accepted_by"]:
                        acc_payload = json.loads(acc_ev[1])
                        if acc_payload == {
                            "result_id": wtr["id"],
                            "result_sha256": wtr["result_sha256"],
                            "task_version": wtr["task_version"],
                            "status_revision": acc_status_id,
                        }:
                            wse_table = conn.execute(
                                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'worker_scope_evidence'"
                            ).fetchone()
                            wse_row = (
                                conn.execute(
                                    "SELECT * FROM worker_scope_evidence WHERE result_id = ?",
                                    (wtr["id"],),
                                ).fetchone()
                                if wse_table is not None
                                else None
                            )
                            if wse_row is None:
                                return (
                                    False,
                                    "missing_scope_evidence",
                                    "Scope-Evidenz im DB-Vertrag fehlt (scope_not_recorded)",
                                    {},
                                )
                            wse = dict(wse_row)
                            receipt = json.loads(wse["receipt"])
                            if (
                                wse.get("task_id") == tid
                                and wse.get("fence") == wtr["fence"]
                                and wse.get("generation") == wtr["generation"]
                                and wse.get("task_version") == wtr["task_version"]
                                and isinstance(receipt, dict)
                                and _scope_digest(receipt) == wse.get("receipt_sha256")
                                and _snapshot_valid(receipt.get("snapshot"), tid)
                            ):
                                return True, "eligible", "accepted_historical_receipt", receipt["snapshot"]
                            return (
                                False,
                                "missing_scope_evidence",
                                "Scope-Evidenz im DB-Vertrag ist ungültig (scope_evidence_invalid)",
                                {},
                            )
        except Exception:
            pass

    return (
        False,
        "missing_result_acceptance",
        f"Keine bestätigte Ergebnisabnahme im DB-Vertrag ({reason_detail})",
        {},
    )


def _has_unpushed_commits(
    repo: Path,
    worktree_path: Path,
    task_id: int,
    head_oid: str | None = None,
) -> tuple[bool, str]:
    """Prüft fail-closed, ob im Task-Worktree Commits liegen, die noch nicht gepusht/gemergt sind."""
    try:
        if not head_oid:
            head_res = subprocess.run(
                ["git", "rev-parse", "--verify", "HEAD^{commit}"],
                cwd=str(worktree_path), capture_output=True, text=True, check=False, timeout=10,
            )
            if head_res.returncode != 0:
                return True, "head_unverified"
            head_oid = (head_res.stdout or "").strip()
        if not _PUBLIC_SHA.fullmatch(head_oid):
            return True, "head_unverified"

        remote_refs = (
            f"refs/remotes/origin/bach-task/{task_id}",
            "refs/remotes/origin/main",
        )
        has_remote_refs = False
        for ref in remote_refs:
            rev = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
            )
            if rev.returncode == 0 and _PUBLIC_SHA.fullmatch((rev.stdout or "").strip()):
                has_remote_refs = True
                ref_oid = (rev.stdout or "").strip()
                anc = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", head_oid, ref_oid],
                    cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
                )
                if anc.returncode == 0:
                    return False, f"ancestor_of:{ref}"

        if not has_remote_refs:
            main_rev = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", "refs/heads/main^{commit}"],
                cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
            )
            if main_rev.returncode == 0 and _PUBLIC_SHA.fullmatch((main_rev.stdout or "").strip()):
                main_oid = (main_rev.stdout or "").strip()
                anc = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", head_oid, main_oid],
                    cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
                )
                if anc.returncode == 0:
                    return False, "ancestor_of:refs/heads/main"

        return True, "unpushed_commits"
    except Exception:
        return True, "git_push_check_failed"


def _reachable_from_origin_main(repo: Path, head_oid: str) -> bool:
    """True nur, wenn origin/main existiert und head_oid darin enthalten ist (fail-closed)."""
    try:
        main = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}"],
            cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
        )
        main_oid = (main.stdout or "").strip()
        if main.returncode != 0 or not _PUBLIC_SHA.fullmatch(main_oid):
            return False
        anc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", head_oid, main_oid],
            cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
        )
        return anc.returncode == 0
    except Exception:
        return False


# Zurückgegebene/blockierte Tasks behalten sonst ewig ihren Worktree (nur "done" wurde je aufgeräumt).
_CLEANUP_ABANDONED_STATUSES = frozenset({"blocked", "pending", "open", "cancelled"})
_CLEANUP_ABANDONED_MIN_IDLE_SECONDS = 3600
_CLEANUP_CACHE_PARTS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache"})


def _task_cleanup_repo(target: Path, live_repo: Path) -> Path:
    """Repo, in dem der Worktree registriert ist: der gepinnte Task-Quellklon, sonst das Live-Repo.

    Gebundene Worker-Worktrees hängen an ~/.bach/task-repo-sources/<repo>/<sha>, nicht am
    Live-Repo; die Registrierungsprüfung gegen das Live-Repo lehnte sie bisher alle ab.
    """
    try:
        from hub._services.chat.worker_repo_registry import source_root
        res = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=str(target), capture_output=True, text=True, check=False, timeout=10,
        )
        common = Path((res.stdout or "").strip()).resolve(strict=True)
        root = source_root().resolve(strict=True)
        if res.returncode == 0 and common.name == ".git" and root in common.parent.parents:
            return common.parent
    except Exception:
        pass
    return live_repo


def _unexpected_ignored_content(target: Path) -> list[str]:
    """Ignorierte Dateien außer Caches; `git worktree remove` würde sie still mitlöschen."""
    res = subprocess.run(
        ["git", "status", "--porcelain", "--ignored=matching", "--untracked-files=all"],
        cwd=str(target), capture_output=True, text=True, check=False, timeout=30,
    )
    if res.returncode != 0:
        return ["<git_status_failed>"]
    found = []
    for line in (res.stdout or "").splitlines():
        if line.startswith("!! ") and not (set(Path(line[3:].rstrip("/")).parts) & _CLEANUP_CACHE_PARTS):
            found.append(line[3:])
    return found


def _worktree_idle_seconds(target: Path) -> float:
    """Sekunden seit der letzten erkennbaren Aktivität (Arbeitsbaum, HEAD, Index)."""
    import time
    stamps = [target.stat().st_mtime]
    res = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-dir"],
        cwd=str(target), capture_output=True, text=True, check=False, timeout=10,
    )
    gitdir = Path((res.stdout or "").strip())
    for name in ("HEAD", "index"):
        try:
            stamps.append((gitdir / name).stat().st_mtime)
        except OSError:
            pass
    return time.time() - max(stamps)


def inspect_task_worktree_cleanup(
    task_id: int | str,
    *,
    db_path: sqlite3.Connection | Path | str | None = None,
    repo_root: Path | None = None,
    worktrees_dir: Path | None = None,
    whitelist_task_ids: set[int] | list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Prüft alle Vertrags- und Git-Vorbedingungen für das sichere Aufräumen eines Task-Worktrees."""
    task_id_str = str(task_id).strip()
    if isinstance(task_id, bool) or not task_id_str.isdecimal() or int(task_id_str) <= 0:
        return {
            "task_id": task_id,
            "worktree_path": None,
            "branch": None,
            "eligible": False,
            "reason": "invalid_task_id",
            "detail": "Task-ID ist ungültig",
            "task_status": None,
            "head_oid": None,
        }
    tid = int(task_id_str)
    repo = (repo_root or get_live_repo_root()).resolve()
    wt_root = _resolve(worktrees_dir) if worktrees_dir is not None else get_worktrees_dir()
    target_guess = wt_root / f"task-{tid}"
    branch_name = f"bach-task/{tid}"

    whitelist = {
        int(str(x).strip())
        for x in (whitelist_task_ids or ())
        if not isinstance(x, bool) and str(x).strip().isdecimal()
    }
    if tid in whitelist:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": "whitelisted",
            "detail": "Task steht auf der Lease-/Schutz-Whitelist",
            "task_status": None,
            "head_oid": None,
        }

    try:
        with _db_context(db_path) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
            if row is None:
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "task_not_found",
                    "detail": "Task existiert nicht in der TaskDB",
                    "task_status": None,
                    "head_oid": None,
                }
            row_dict = dict(row)
            task_status = str(row_dict.get("status") or "").strip().lower()
            if row_dict.get("claim_id") or row_dict.get("claimed_by"):
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "active_lease",
                    "detail": "Task besitzt eine aktive Lease oder Claim-Bindung",
                    "task_status": task_status,
                    "head_oid": None,
                }
            if task_status == "review":
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "status_review",
                    "detail": "Offenes Review darf nicht aufgeräumt werden",
                    "task_status": task_status,
                    "head_oid": None,
                }
            if task_status == "in_progress":
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": "status_in_progress",
                    "detail": "Aktiver Lauf darf nicht aufgeräumt werden",
                    "task_status": task_status,
                    "head_oid": None,
                }
            abandoned = task_status in _CLEANUP_ABANDONED_STATUSES
            if task_status != "done" and not abandoned:
                return {
                    "task_id": tid,
                    "worktree_path": str(target_guess),
                    "branch": branch_name,
                    "eligible": False,
                    "reason": f"status_{task_status or 'unknown'}",
                    "detail": f"Task-Status ist '{task_status}', erforderlich ist 'done'",
                    "task_status": task_status,
                    "head_oid": None,
                }

            if abandoned:
                # Kein Ergebnisvertrag nötig; geschützt durch Git-Gates (sauber, gepusht) und Leerlaufzeit.
                contract_ok, contract_reason, contract_detail, scope_snapshot = True, "eligible", "abandoned", {}
            else:
                contract_ok, contract_reason, contract_detail, scope_snapshot = (
                    _verify_accepted_result_and_scope(conn, tid, row_dict)
                )
    except Exception as exc:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": "db_check_failed",
            "detail": f"DB-Vertragsprüfung fehlgeschlagen: {exc}",
            "task_status": None,
            "head_oid": None,
        }

    if not contract_ok:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": contract_reason,
            "detail": contract_detail,
            "task_status": task_status,
            "head_oid": None,
        }

    try:
        from hub._services.chat import worker_write_guard as guard
        repo = _task_cleanup_repo(target_guess, repo)
        _, resolved_wt_root = guard._paths(repo, wt_root)
        target = guard._registered_tree(repo, resolved_wt_root, tid)
        guard._fresh_locks(repo, resolved_wt_root, target)
    except Exception as exc:
        return {
            "task_id": tid,
            "worktree_path": str(target_guess),
            "branch": branch_name,
            "eligible": False,
            "reason": "worktree_not_registered_or_locked",
            "detail": str(exc),
            "task_status": task_status,
            "head_oid": None,
        }

    try:
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(target), capture_output=True, text=True, check=False, timeout=15,
        )
    except Exception as exc:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "git_status_failed",
            "detail": str(exc),
            "task_status": task_status,
            "head_oid": None,
        }

    if status.returncode != 0:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "git_status_failed",
            "detail": (status.stderr or "").strip() or "git status fehlgeschlagen",
            "task_status": task_status,
            "head_oid": None,
        }
    if status.stdout.strip():
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "dirty_worktree",
            "detail": "Arbeitsbaum enthält uncommittete oder ungetrackte Dateien",
            "task_status": task_status,
            "head_oid": None,
        }
    ignored = _unexpected_ignored_content(target)
    if ignored:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "ignored_content",
            "detail": f"Ignorierte Nicht-Cache-Dateien würden mitgelöscht: {', '.join(ignored[:3])}",
            "task_status": task_status,
            "head_oid": None,
        }
    if abandoned and _worktree_idle_seconds(target) < _CLEANUP_ABANDONED_MIN_IDLE_SECONDS:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "recently_active",
            "detail": "Arbeitsbaum wurde in der letzten Stunde verändert",
            "task_status": task_status,
            "head_oid": None,
        }

    head_res = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD^{commit}"],
        cwd=str(target), capture_output=True, text=True, check=False, timeout=10,
    )
    head_oid = (head_res.stdout or "").strip() if head_res.returncode == 0 else ""
    if not _PUBLIC_SHA.fullmatch(head_oid):
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "head_unverified",
            "detail": "HEAD-Commit im Worktree konnte nicht verifiziert werden",
            "task_status": task_status,
            "head_oid": None,
        }

    recorded_head = scope_snapshot.get("head_oid")
    if isinstance(recorded_head, str) and recorded_head and recorded_head != head_oid:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "scope_head_mismatch",
            "detail": f"Worktree-HEAD ({head_oid[:12]}) weicht vom Scope-Beleg ({recorded_head[:12]}) ab",
            "task_status": task_status,
            "head_oid": head_oid,
        }

    unpushed, push_detail = _has_unpushed_commits(repo, target, tid, head_oid)
    if unpushed:
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "unpushed_commits",
            "detail": f"Task-Branch enthält ungepushte Commits ({push_detail})",
            "task_status": task_status,
            "head_oid": head_oid,
        }
    if abandoned and not _reachable_from_origin_main(repo, head_oid):
        # Eine erneute Bereitstellung startet immer bei main, nie bei origin/bach-task/<id>:
        # nur auf dem Task-Branch gepushte Arbeit würde verwaisen. Fail-closed (auch ohne origin/main).
        return {
            "task_id": tid,
            "worktree_path": str(target),
            "branch": branch_name,
            "eligible": False,
            "reason": "pushed_unmerged_work",
            "detail": "HEAD liegt nicht in origin/main (Arbeit nur auf origin/bach-task gesichert oder origin/main fehlt)",
            "task_status": task_status,
            "head_oid": head_oid,
        }

    return {
        "task_id": tid,
        "worktree_path": str(target),
        "branch": branch_name,
        "eligible": True,
        "reason": "eligible",
        "detail": f"Worktree erfüllt alle Abschluss-, Scope- und Git-Gates ({push_detail})",
        "task_status": task_status,
        "head_oid": head_oid,
    }


def cleanup_task_worktree(
    task_id: int | str,
    *,
    delete_branch: bool = False,
    repo_root: Path | None = None,
    worktrees_dir: Path | None = None,
    db_path: sqlite3.Connection | Path | str | None = None,
    enforce_completion_contract: bool = False,
    worker_task_binding=None,
    require_task_binding: bool = False,
) -> bool:
    """Remove only a registered, clean task worktree without unpushed commits; never force-delete files."""
    if require_task_binding and worker_task_binding is None:
        return False
    if worker_task_binding is not None:
        # A live worker must leave its registered tree for independent review.
        return False
    repo = (repo_root or get_live_repo_root()).resolve()
    wt_root = _resolve(worktrees_dir) if worktrees_dir is not None else get_worktrees_dir()
    task_id_str = str(task_id).strip()
    try:
        tid = int(task_id_str)
        if isinstance(task_id, bool) or tid <= 0 or str(tid) != task_id_str:
            return False
        with _task_worktree_lifecycle_lock(wt_root, tid).acquire(timeout=0):
            repo = _task_cleanup_repo(wt_root / f"task-{tid}", repo)
            if enforce_completion_contract or db_path is not None:
                diag = inspect_task_worktree_cleanup(
                    tid, db_path=db_path, repo_root=repo, worktrees_dir=wt_root,
                )
                if not diag.get("eligible"):
                    return False
            from hub._services.chat import worker_write_guard as guard
            _, resolved_wt_root = guard._paths(repo, wt_root)
            target = guard._registered_tree(repo, resolved_wt_root, tid)
            guard._fresh_locks(repo, resolved_wt_root, target)
            status = subprocess.run(
                ["git", "status", "--porcelain", "--untracked-files=all"],
                cwd=str(target), capture_output=True, text=True, check=False, timeout=15,
            )
            if status.returncode != 0 or status.stdout.strip():
                return False
            head_res = subprocess.run(
                ["git", "rev-parse", "--verify", "HEAD^{commit}"],
                cwd=str(target), capture_output=True, text=True, check=False, timeout=10,
            )
            head_oid = (head_res.stdout or "").strip() if head_res.returncode == 0 else ""
            unpushed, _ = _has_unpushed_commits(repo, target, tid, head_oid)
            if unpushed:
                return False
            guard._fresh_locks(repo, resolved_wt_root, target)
            removed = subprocess.run(
                ["git", "worktree", "remove", str(target)],
                cwd=str(repo), capture_output=True, text=True, check=False, timeout=30,
            )
            if removed.returncode != 0:
                return False
            if delete_branch:
                guard._fresh_locks(repo, resolved_wt_root, None)
                deleted = subprocess.run(
                    ["git", "branch", "-d", f"bach-task/{task_id_str}"],
                    cwd=str(repo), capture_output=True, text=True, check=False, timeout=15,
                )
                if deleted.returncode != 0:
                    cas_del = subprocess.run(
                        ["git", "update-ref", "-d", f"refs/heads/bach-task/{task_id_str}", head_oid],
                        cwd=str(repo), capture_output=True, text=True, check=False, timeout=15,
                    )
                    if cas_del.returncode != 0:
                        return False
            return True
    except Exception:
        return False


def cleanup_completed_task_worktree(
    task_id: int | str,
    *,
    db_path: sqlite3.Connection | Path | str | None = None,
    repo_root: Path | None = None,
    worktrees_dir: Path | None = None,
    delete_branch: bool = True,
    dry_run: bool = False,
    whitelist_task_ids: set[int] | list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Räumt einen abgeschlossenen Task-Worktree nach vollständiger Vertrags- und Git-Prüfung auf."""
    diag = inspect_task_worktree_cleanup(
        task_id,
        db_path=db_path,
        repo_root=repo_root,
        worktrees_dir=worktrees_dir,
        whitelist_task_ids=whitelist_task_ids,
    )
    result = {**diag, "dry_run": bool(dry_run), "cleaned": False, "branch_deleted": False}
    if not diag.get("eligible") or dry_run:
        return result

    repo = (repo_root or get_live_repo_root()).resolve()
    wt_root = _resolve(worktrees_dir) if worktrees_dir is not None else get_worktrees_dir()
    repo = _task_cleanup_repo(wt_root / f"task-{diag['task_id']}", repo)
    if diag.get("task_status") != "done":
        # Ein bestehender Task-Branch ohne Worktree blockiert die erneute Provisionierung des Tasks.
        delete_branch = True
    cleaned = cleanup_task_worktree(
        diag["task_id"],
        delete_branch=delete_branch,
        repo_root=repo,
        worktrees_dir=wt_root,
        db_path=db_path,
        enforce_completion_contract=True,
    )
    result["cleaned"] = bool(cleaned)
    if cleaned and delete_branch:
        ref_check = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/bach-task/{diag['task_id']}"],
            cwd=str(repo), capture_output=True, text=True, check=False, timeout=10,
        )
        result["branch_deleted"] = ref_check.returncode != 0
    elif not cleaned:
        result["reason"] = "cleanup_execution_failed"
        result["detail"] = "git worktree remove oder Branch-Löschung fehlgeschlagen"
    return result


def gc_completed_task_worktrees(
    *,
    db_path: sqlite3.Connection | Path | str | None = None,
    repo_root: Path | None = None,
    worktrees_dir: Path | None = None,
    delete_branch: bool = True,
    dry_run: bool = True,
    whitelist_task_ids: set[int] | list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Scant alle task-<id>-Worktrees, schützt aktive Leases per Whitelist und räumt erledigte Bäume auf."""
    repo = (repo_root or get_live_repo_root()).resolve()
    wt_root = _resolve(worktrees_dir) if worktrees_dir is not None else get_worktrees_dir()
    active_whitelist: set[int] = {
        int(str(x).strip())
        for x in (whitelist_task_ids or ())
        if not isinstance(x, bool) and str(x).strip().isdecimal()
    }
    try:
        with _db_context(db_path) as conn:
            rows = conn.execute(
                "SELECT id FROM tasks WHERE claim_id IS NOT NULL OR claimed_by IS NOT NULL"
            ).fetchall()
            for r in rows:
                if r[0] is not None and str(r[0]).isdecimal():
                    active_whitelist.add(int(r[0]))
    except Exception:
        pass

    candidate_ids: list[int] = []
    if wt_root.exists() and wt_root.is_dir():
        for entry in wt_root.iterdir():
            name = entry.name
            if name.startswith("task-"):
                suffix = name[len("task-"):]
                if suffix.isdecimal() and int(suffix) > 0:
                    candidate_ids.append(int(suffix))
    candidate_ids.sort()

    diagnostics: list[dict[str, Any]] = []
    for tid in candidate_ids:
        res = cleanup_completed_task_worktree(
            tid,
            db_path=db_path,
            repo_root=repo,
            worktrees_dir=wt_root,
            delete_branch=delete_branch,
            dry_run=dry_run,
            whitelist_task_ids=active_whitelist,
        )
        diagnostics.append(res)

    return {
        "dry_run": bool(dry_run),
        "worktrees_dir": str(wt_root),
        "whitelist_task_ids": sorted(active_whitelist),
        "total_scanned": len(diagnostics),
        "eligible_task_ids": [d["task_id"] for d in diagnostics if d.get("eligible")],
        "cleaned_task_ids": [d["task_id"] for d in diagnostics if d.get("cleaned")],
        "skipped_task_ids": [d["task_id"] for d in diagnostics if not d.get("eligible")],
        "diagnostics": diagnostics,
    }


_GC_INTERVAL_SECONDS = 1800
_gc_last_start: float | None = None
_gc_guard = threading.Lock()


def maybe_gc_task_worktrees(*, interval: float = _GC_INTERVAL_SECONDS) -> bool:
    """Startet höchstens alle `interval` Sekunden einen echten GC-Lauf im Hintergrund.

    Wird beim Worker-Start aufgerufen: bisher rief nichts im Produktivbetrieb
    `gc_completed_task_worktrees` auf, die Worktrees wuchsen ohne Obergrenze.
    Fail-closed über die Gates von `inspect_task_worktree_cleanup`; Fehler bleiben folgenlos.
    """
    import time
    global _gc_last_start
    with _gc_guard:
        now = time.monotonic()
        if _gc_last_start is not None and now - _gc_last_start < interval:
            return False
        _gc_last_start = now

    def _run() -> None:
        try:
            gc_completed_task_worktrees(dry_run=False)
        except Exception:
            logging.getLogger(__name__).warning("Task-Worktree-GC fehlgeschlagen", exc_info=True)

    threading.Thread(target=_run, name="task-worktree-gc", daemon=True).start()
    return True


def reconcile_github_pr_task_state(
    task_id: int,
    pr_state: dict[str, Any],
    *,
    db_path: sqlite3.Connection | Path | str | None = None,
    allow_internal_review: bool = False,
) -> dict[str, Any]:
    """Koppelt den GitHub-PR-Status an den BACH-Taskstatus (#2453).

    - Gemergter PR -> Task done mit Beleg (PR-Nummer, Merge-SHA, Merger, URL).
    - Geschlossener PR ohne Merge -> Task pending (Korrektur) mit Korrekturhinweis.
    - Offener PR -> Task 
eview mit github_external_review=True (kein doppeltes internes Review im Default).
    """
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
        raise ValueError("task_id muss eine positive Ganzzahl sein")
    if not isinstance(pr_state, dict):
        raise ValueError("pr_state muss ein dict sein")

    state_raw = str(pr_state.get("state") or "").strip().upper()
    merged = bool(pr_state.get("merged")) or state_raw == "MERGED"
    pr_number = pr_state.get("number")
    merge_sha = str(pr_state.get("merge_commit_sha") or pr_state.get("mergeCommit") or "").strip()
    merged_by = str(pr_state.get("merged_by") or pr_state.get("mergedBy") or "github").strip()
    pr_url = str(pr_state.get("url") or "").strip()
    close_reason = str(pr_state.get("close_reason") or "PR ohne Merge geschlossen").strip()
    external_review = not bool(allow_internal_review)

    with _db_context(db_path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        row = conn.execute(
            "SELECT id, status, description FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Task #{task_id} nicht gefunden")

        if merged:
            receipt = (
                f"GitHub PR #{pr_number} merged (merge_sha={merge_sha or 'n/a'}, "
                f"merged_by={merged_by}{', url=' + pr_url if pr_url else ''})"
            )
            old_desc = str(row[2] or "")
            new_desc = old_desc if receipt in old_desc else (old_desc + "\n[MERGE-RECEIPT] " + receipt).strip()
            if "result" in cols:
                conn.execute(
                    "UPDATE tasks SET status = 'done', completed_at = datetime('now'), description = ?, result = ? WHERE id = ?",
                    (new_desc, receipt, task_id),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET status = 'done', completed_at = datetime('now'), description = ? WHERE id = ?",
                    (new_desc, task_id),
                )
            conn.commit()
            cleaned = False
            try:
                cleaned = bool(cleanup_task_worktree(task_id, delete_branch=False, db_path=conn))
            except Exception:
                cleaned = False
            return {
                "task_id": task_id,
                "status": "done",
                "action": "completed_on_merge",
                "github_external_review": external_review,
                "receipt": receipt,
                "worktree_cleaned": bool(cleaned),
            }

        if state_raw == "CLOSED":
            old_desc = str(row[2] or "")
            note = f"\n[PR-KORREKTUR #{pr_number}] {close_reason}"
            updated_desc = old_desc if note in old_desc else (old_desc + note).strip()
            conn.execute(
                "UPDATE tasks SET status = 'pending', description = ? WHERE id = ?",
                (updated_desc, task_id),
            )
            conn.commit()
            return {
                "task_id": task_id,
                "status": "pending",
                "action": "reopened_for_correction",
                "github_external_review": external_review,
                "reason": close_reason,
            }

        return {
            "task_id": task_id,
            "status": str(row[1] or "review"),
            "action": "awaiting_external_pr_review" if external_review else "awaiting_internal_review",
            "github_external_review": external_review,
        }
