# SPDX-License-Identifier: MIT
"""Host-local, process-independent admission for one local model call.

OS file locks release on process death. Local calls register process-bound
tickets; the existing inference lock remains the single model-call owner.
Queue records contain no prompts, sessions, tokens, or model results.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import psutil
from hub._services.user_config_store import _exclusive_lock

_TICKET_SCHEMA = "bach.local-inference-ticket.v1"
_QUEUE_STATE_SCHEMA = "bach.local-inference-queue-state.v1"
_MAX_CONSECUTIVE_FOREGROUND = 3
_TICKET_ID = re.compile(r"[0-9a-f]{32}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OWNED_TURN = ContextVar("bach_host_inference_owner", default=None)


@dataclass
class _HeldTurn:
    gate: object
    record: dict
    task: object
    dispatch_handle: object = None


def _host_inference_root_override(value: str) -> Path:
    """Validate the trusted process-level host gate root without creating it."""
    candidate = Path(value)
    if (
        not value
        or not candidate.is_absolute()
        or str(candidate) != value
        or ".." in candidate.parts
        or any(part.lower().startswith("onedrive") for part in candidate.parts)
    ):
        raise RuntimeError("BACH_HOST_INFERENCE_DIR muss ein kanonischer absoluter Hostpfad sein")
    parent = candidate.parent
    try:
        if parent.resolve(strict=True) != parent or not parent.is_dir():
            raise ValueError("noncanonical-parent")
        if candidate.is_symlink():
            raise ValueError("gate-root-link")
        if candidate.exists() and (
            not candidate.is_dir() or candidate.resolve(strict=True) != candidate
        ):
            raise ValueError("noncanonical-gate-root")
    except (OSError, ValueError, RuntimeError) as exc:
        raise RuntimeError("BACH_HOST_INFERENCE_DIR ist nicht sicher auflösbar") from exc
    return candidate


class HostInferenceGate:
    def __init__(self, root: Path | None = None):
        runtime = Path(os.environ.get("BACH_RUNTIME_DIR") or Path.home() / ".bach" / "runtime")
        if root is not None:
            # Explicit callers retain the established test and internal API behavior.
            self.root = root.expanduser().resolve()
        else:
            override = os.environ.get("BACH_HOST_INFERENCE_DIR")
            self.root = (
                _host_inference_root_override(override)
                if override is not None
                else (runtime / "local-inference").expanduser().resolve()
            )
        if any(part.lower().startswith("onedrive") for part in self.root.parts):
            raise RuntimeError("Lokale Inferenzkoordination darf nicht in OneDrive liegen")

    @staticmethod
    def _identity():
        return {"pid": os.getpid(), "created": psutil.Process().create_time()}

    @staticmethod
    def _alive(record):
        pid, created = record.get("pid"), record.get("created")
        if type(pid) is not int or pid <= 0 or type(created) not in (int, float):
            raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
        try:
            valid_creation_time = math.isfinite(created) and created > 0
        except (OverflowError, TypeError, ValueError):
            valid_creation_time = False
        if not valid_creation_time:
            raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
        try:
            process = psutil.Process(pid)
            return (
                process.is_running()
                and process.status() != psutil.STATUS_ZOMBIE
                and abs(process.create_time() - created) < .001
            )
        except psutil.NoSuchProcess:
            return False
        except psutil.AccessDenied:
            return True  # Unknown is not proof that a request is abandoned.

    @staticmethod
    def _read(path):
        def unique(pairs):
            record = {}
            for key, value in pairs:
                if key in record:
                    raise ValueError("duplicate coordination field")
                record[key] = value
            return record
        def invalid(_value):
            raise ValueError("invalid coordination number")
        try:
            if path.is_symlink():
                raise ValueError("coordination link")
            result = json.loads(path.read_text(encoding="utf-8"),
                                object_pairs_hook=unique, parse_constant=invalid)
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, ValueError):
            raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg") from None
        if not isinstance(result, dict):
            raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
        return result

    @staticmethod
    def _write(path, record):
        temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            if os.name != "nt":
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)

    def _queue_lock_path(self):
        # _exclusive_lock adds ".lock", keeping this distinct from the JSON state.
        return self.root / "queue-state"

    def _queue_streak_locked(self):
        path = self.root / "queue-state.json"
        if path.is_symlink():
            raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
        record = self._read(path)
        if record is None:
            return 0
        if (
            set(record) != {"schema", "foreground_streak"}
            or record.get("schema") != _QUEUE_STATE_SCHEMA
            or type(record.get("foreground_streak")) is not int
            or not 0 <= record["foreground_streak"] <= _MAX_CONSECUTIVE_FOREGROUND
        ):
            raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
        return record["foreground_streak"]

    def _write_queue_streak_locked(self, foreground_streak):
        path = self.root / "queue-state.json"
        if path.is_symlink():
            raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
        self._write(path, {
            "schema": _QUEUE_STATE_SCHEMA,
            "foreground_streak": foreground_streak,
        })

    def _live_tickets_locked(self):
        tickets = []
        seen_sequences = set()
        expected_keys = {
            "schema", "ticket_id", "pid", "created", "priority",
            "sequence", "target_sha256",
        }
        for path in sorted(self.root.glob("ticket-*.json")):
            if path.is_symlink():
                raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
            ticket = self._read(path)
            if ticket is None:
                continue
            filename_id = path.name.removeprefix("ticket-").removesuffix(".json")
            if (
                set(ticket) != expected_keys
                or ticket.get("schema") != _TICKET_SCHEMA
                or not _TICKET_ID.fullmatch(filename_id)
                or ticket.get("ticket_id") != filename_id
                or type(ticket.get("pid")) is not int
                or ticket["pid"] <= 0
                or type(ticket.get("created")) not in (int, float)
                or not math.isfinite(ticket["created"])
                or ticket["created"] <= 0
                or type(ticket.get("sequence")) is not int
                or ticket["sequence"] <= 0
                or ticket.get("priority") not in {"foreground", "background"}
                or not isinstance(ticket.get("target_sha256"), str)
                or not _SHA256.fullmatch(ticket["target_sha256"])
            ):
                raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
            if ticket["sequence"] in seen_sequences:
                raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
            seen_sequences.add(ticket["sequence"])
            if self._alive(ticket):
                tickets.append((path, ticket))
            else:
                path.unlink(missing_ok=True)
        return sorted(tickets, key=lambda item: item[1]["sequence"])

    def _legacy_foreground_count_locked(self, live_ticket_ids):
        """Honor pre-queue foreground markers while older processes are alive."""
        count = 0
        legacy_keys = {"pid", "created"}
        queued_keys = legacy_keys | {"ticket_id"}
        for path in sorted(self.root.glob("foreground-*.json")):
            if path.is_symlink():
                raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
            record = self._read(path)
            if record is None:
                continue
            if set(record) not in (legacy_keys, queued_keys):
                raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
            ticket_id = record.get("ticket_id")
            if ticket_id is not None and (
                not isinstance(ticket_id, str) or not _TICKET_ID.fullmatch(ticket_id)
            ):
                raise RuntimeError("Ungültiger Inferenz-Koordinationsbeleg")
            if not self._alive(record):
                path.unlink(missing_ok=True)
            elif ticket_id not in live_ticket_ids:
                # Old-format markers have no ticket_id and remain visible to
                # both old and new workers as a foreground priority signal.
                count += 1
        return count

    def _queue_snapshot_locked(self):
        foreground_streak = self._queue_streak_locked()
        tickets = self._live_tickets_locked()
        live_ids = {ticket["ticket_id"] for _, ticket in tickets}
        legacy_foreground = self._legacy_foreground_count_locked(live_ids)
        return tickets, legacy_foreground, foreground_streak

    @staticmethod
    def _target_digest(model_target):
        binding = {"bound": model_target is not None, "model_target": model_target}
        encoded = json.dumps(
            binding, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    async def _register_ticket(self, identity, priority, model_target):
        while True:
            try:
                with _exclusive_lock(self._queue_lock_path(), timeout_seconds=0):
                    tickets, _, _ = self._queue_snapshot_locked()
                    sequence = max(
                        (ticket["sequence"] for _, ticket in tickets), default=0
                    ) + 1
                    ticket_id = uuid.uuid4().hex
                    ticket_path = self.root / f"ticket-{ticket_id}.json"
                    marker = (
                        self.root / f"foreground-{ticket_id}.json"
                        if priority == "foreground" else None
                    )
                    if marker is not None:
                        # Older workers understand this marker and will yield to it.
                        self._write(marker, {**identity, "ticket_id": ticket_id})
                    try:
                        self._write(ticket_path, {
                            "schema": _TICKET_SCHEMA,
                            "ticket_id": ticket_id,
                            **identity,
                            "priority": priority,
                            "sequence": sequence,
                            "target_sha256": self._target_digest(model_target),
                        })
                    except BaseException:
                        ticket_path.unlink(missing_ok=True)
                        if marker is not None:
                            marker.unlink(missing_ok=True)
                        raise
                    return ticket_path, marker, ticket_id
            except TimeoutError:
                await asyncio.sleep(.025)

    async def _remove_ticket(self, ticket_path, marker):
        while True:
            try:
                with _exclusive_lock(self._queue_lock_path(), timeout_seconds=0):
                    if ticket_path is not None:
                        ticket_path.unlink(missing_ok=True)
                    if marker is not None:
                        marker.unlink(missing_ok=True)
                return
            except TimeoutError:
                await asyncio.sleep(.025)

    def _admit_if_next(self, ticket_id):
        with _exclusive_lock(self._queue_lock_path(), timeout_seconds=0):
            tickets, legacy_foreground, foreground_streak = self._queue_snapshot_locked()
            own = next(
                (ticket for _, ticket in tickets if ticket["ticket_id"] == ticket_id),
                None,
            )
            if own is None:
                raise RuntimeError("Inferenz-Ticket fehlt")
            foreground = [
                ticket for _, ticket in tickets if ticket["priority"] == "foreground"
            ]
            background = [
                ticket for _, ticket in tickets if ticket["priority"] == "background"
            ]
            if legacy_foreground:
                # Let the older caller remove its own marker by acquiring the
                # existing owner lock; new tickets must not starve it.
                selected = None
            elif background and foreground_streak >= _MAX_CONSECUTIVE_FOREGROUND:
                selected = background[0]
            elif foreground:
                selected = foreground[0]
            else:
                selected = background[0] if background else None
            if selected is None or selected["ticket_id"] != ticket_id:
                return False

            if selected["priority"] == "background":
                next_streak = 0
            elif background:
                next_streak = min(
                    foreground_streak + 1, _MAX_CONSECUTIVE_FOREGROUND
                )
            else:
                next_streak = 0
            self._write_queue_streak_locked(next_streak)
            (self.root / f"ticket-{ticket_id}.json").unlink(missing_ok=True)
            if selected["priority"] == "foreground":
                (self.root / f"foreground-{ticket_id}.json").unlink(missing_ok=True)
            return True

    def _foreground_waiters(self):
        if not self.root.exists():
            return 0
        with _exclusive_lock(self._queue_lock_path(), timeout_seconds=1):
            tickets, legacy_foreground, _ = self._queue_snapshot_locked()
            return (
                sum(ticket["priority"] == "foreground" for _, ticket in tickets)
                + legacy_foreground
            )

    @classmethod
    def current_owner(cls):
        """Only the actual held turn, never a caller-provided admission dict."""
        held = _OWNED_TURN.get()
        if type(held) is not _HeldTurn or type(held.gate) is not cls:
            raise RuntimeError("Native Inferenzautorität fehlt")
        held.gate._check_owned_record()
        return held.gate

    def _check_owned_record(self):
        held = _OWNED_TURN.get()
        if (type(held) is not _HeldTurn or held.gate is not self
                or held.task is not asyncio.current_task()
                or self._read(self.root / "owner.json") != held.record):
            raise RuntimeError("Inferenz-Ownerbindung geändert")
        return held

    def begin_dispatch(self, request_sha256, target):
        """Durable intent under the existing OS owner, containing no prompt."""
        held = self._check_owned_record()
        if (not isinstance(request_sha256, str) or not _SHA256.fullmatch(request_sha256)
                or "dispatch_pending" in held.record
                or not isinstance(target, dict)
                or any(target.get(k) != v for k, v in held.record.get("model_target", {}).items())
                or not held.record.get("model_target")):
            raise RuntimeError("Ungültige Inferenz-Dispatchbindung")
        handle = object()
        record = {**held.record, "dispatch_pending": {
            "id": uuid.uuid4().hex, "request_sha256": request_sha256,
            "target_sha256": hashlib.sha256(json.dumps(target, sort_keys=True,
                ensure_ascii=False, allow_nan=False).encode()).hexdigest(),
        }}
        # Set the in-memory pending state before IO: a partial write must never
        # cause finally to erase a successfully persisted intent.
        held.record = record
        held.dispatch_handle = handle
        self._write(self.root / "owner.json", record)
        return handle

    def finish_dispatch(self, handle):
        """Transport calls this only after a complete, validated terminal reply."""
        held = self._check_owned_record()
        if handle is not held.dispatch_handle or handle is None:
            raise RuntimeError("Inferenz-Endbestätigung gehört zu anderem Dispatch")
        record = dict(held.record)
        del record["dispatch_pending"]
        self._write(self.root / "owner.json", record)
        held.record = record
        held.dispatch_handle = None

    def status(self):
        record = self._read(self.root / "owner.json")
        active = bool(record and ("dispatch_pending" in record or self._alive(record)))
        return {
            "active": active,
            "dispatch_pending": bool(record and "dispatch_pending" in record),
            "holder": "BACH" if active else None,
            "chat_id": record.get("chat_id") if active else None,
            "priority": record.get("priority") if active else None,
            "started_at": record.get("started_at") if active else None,
            "foreground_waiters": self._foreground_waiters(),
            "model_target": record.get("model_target") if active else None,
        }

    @asynccontextmanager
    async def turn(self, chat_id: str, priority: str, *, check_ready=None, model_target=None):
        if priority not in {"foreground", "background"}:
            raise ValueError("Ungültige Inferenzpriorität")
        if model_target is not None:
            fields = {"socket_id", "binding_id", "agent_id", "backend", "model"}
            if (not isinstance(model_target, dict) or set(model_target) != fields
                    or any(not isinstance(value, str) or not value or len(value) > 192
                           for value in model_target.values())):
                raise ValueError("Ungültiger Modellzielnachweis")
        self.root.mkdir(parents=True, exist_ok=True)
        identity = self._identity()
        ticket_path = marker = None
        acquired = None
        context_token = None
        held = None
        try:
            if check_ready is not None:
                check_ready()
            ticket_path, marker, ticket_id = await self._register_ticket(
                identity, priority, model_target
            )
            while acquired is None:
                if check_ready is not None:
                    check_ready()
                candidate = _exclusive_lock(self.root / "inference", timeout_seconds=0)
                try:
                    candidate.__enter__()
                except TimeoutError:
                    await asyncio.sleep(.025)
                    continue
                try:
                    # Watchdog writes intent before an unload POST and removes
                    # it only after a confirmed response. A timeout or crash
                    # must not admit a model call while that effect is unknown.
                    if os.path.lexists(self.root / "unload-pending.json"):
                        raise RuntimeError("Lokaler Modell-Unload noch ungeklärt")
                    previous_owner = self._read(self.root / "owner.json")
                    if previous_owner is not None and "dispatch_pending" in previous_owner:
                        raise RuntimeError("Lokaler Inferenzdispatch noch ungeklärt")
                    if previous_owner is not None:
                        self._alive(previous_owner)  # Validate even a dead, non-pending owner.
                    admitted = self._admit_if_next(ticket_id)
                except TimeoutError:
                    candidate.__exit__(None, None, None)
                    await asyncio.sleep(.025)
                    continue
                except BaseException:
                    candidate.__exit__(None, None, None)
                    raise
                if not admitted:
                    candidate.__exit__(None, None, None)
                    await asyncio.sleep(.025)
                    continue
                acquired = candidate
            held = _HeldTurn(self, {
                **identity, "chat_id": str(chat_id), "priority": priority, "started_at": time.time(),
                **({"model_target": dict(model_target)} if model_target is not None else {}),
            }, asyncio.current_task())
            self._write(self.root / "owner.json", held.record)
            context_token = _OWNED_TURN.set(held)
            yield
        finally:
            try:
                if ticket_path is not None:
                    await self._remove_ticket(ticket_path, marker)
            finally:
                if acquired is not None:
                    try:
                        record = self._read(self.root / "owner.json")
                        if (held is not None and record == held.record
                                and "dispatch_pending" not in record):
                            (self.root / "owner.json").unlink(missing_ok=True)
                    finally:
                        if context_token is not None:
                            _OWNED_TURN.reset(context_token)
                        acquired.__exit__(None, None, None)
