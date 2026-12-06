#!/usr/bin/env python3
"""
Model-Backend-Abstraktion für BACH
===================================

Pluggbare LLM-Backends: Ollama (lokal), OpenAI-kompatibel, Anthropic.
Jeder User kann sein eigenes Backend konfigurieren.

Verwendung:
    from hub._services.llm.model_backend import OllamaBackend, OpenAIBackend

    backend = OllamaBackend(base_url='http://localhost:11434', default_model='qwen3.6:35b-mlx')
    result = await backend.chat(messages, tools=tools_list, think=True)
    # result = {'content': '...', 'tool_calls': [...] or None}
"""
import asyncio
from contextlib import asynccontextmanager
import errno
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from hub._services.limits import limit
from hub._services.model_provenance import reported_model


log = logging.getLogger(__name__)


class _OllamaRequestStopped(Exception):
    """Only the exact event supplied for this provider request can raise this."""


class OllamaModelCatalogUnavailable(RuntimeError):
    """Safe, bounded failure for a local Ollama model-catalog read."""

    _PUBLIC_MESSAGES = {
        "provider_unavailable": "Ollama ist derzeit nicht erreichbar.",
        "invalid_provider_response": "Ollama hat keine gültige Modellliste geliefert.",
    }

    def __init__(self, reason_code: str = "provider_unavailable"):
        if reason_code not in self._PUBLIC_MESSAGES:
            reason_code = "invalid_provider_response"
        self.reason_code = reason_code
        super().__init__(self._PUBLIC_MESSAGES[reason_code])


def _observe_ollama_request(observer, phase, **details):
    if observer is not None:
        try:
            observer(phase, **details)
        except BaseException:
            # Advisory lifecycle projection must not prevent physical cleanup.
            pass


async def _await_ollama_operation(operation, cancel_event, observer=None):
    """Interrupt one private transport operation, never a shared runtime/client."""
    if cancel_event is None:
        return await operation()
    if not isinstance(cancel_event, asyncio.Event):
        raise TypeError("cancel_event muss ein asyncio.Event sein")
    if cancel_event.is_set():
        _observe_ollama_request(observer, "request_aborted", reason="worker_stop")
        raise _OllamaRequestStopped
    active = asyncio.create_task(operation())
    stopped = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait({active, stopped}, return_when=asyncio.FIRST_COMPLETED)
        # Keep an acquired response/line if both events arrived together; its
        # caller owns cleanup and checks stop before the next operation.
        if active in done:
            return await active
        active.cancel()
        await asyncio.gather(active, return_exceptions=True)
        _observe_ollama_request(observer, "request_aborted", reason="worker_stop")
        raise _OllamaRequestStopped
    finally:
        for task in (active, stopped):
            if not task.done():
                task.cancel()
        await asyncio.gather(active, stopped, return_exceptions=True)


@asynccontextmanager
async def _ollama_client_scope(manager, observer):
    client = await manager.__aenter__()
    _observe_ollama_request(observer, "transport_open")
    try:
        yield client
    finally:
        await manager.__aexit__(*sys.exc_info())
        _observe_ollama_request(observer, "client_cleanup_complete")


@asynccontextmanager
async def _ollama_response_scope(manager, cancel_event, observer):
    _observe_ollama_request(observer, "awaiting_response_headers")
    response = await _await_ollama_operation(manager.__aenter__, cancel_event, observer)
    _observe_ollama_request(observer, "response_headers_received")
    try:
        yield response
    finally:
        await manager.__aexit__(*sys.exc_info())
        _observe_ollama_request(observer, "response_cleanup_complete")


def _probe_model_api(
    models_url: str,
    headers: dict[str, str],
    model: str | None,
    timeout: float,
) -> tuple[bool, str]:
    """Probe a model-list endpoint without returning credentials or provider text."""
    import httpx

    try:
        response = httpx.get(models_url, headers=headers, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        status_code = getattr(exc.response, "status_code", 0)
        if status_code in {401, 403}:
            return False, "Authentifizierung abgelehnt"
        return False, "Dienstfehler"
    except httpx.HTTPError:
        return False, "nicht erreichbar"
    except (TypeError, ValueError):
        return False, "ungültige Antwort"

    raw_models = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw_models, list):
        return False, "ungültige Antwort"

    model_ids = {
        str(item.get("id") or item.get("name") or item.get("model") or "")
        for item in raw_models
        if isinstance(item, dict)
    }
    model_ids.discard("")
    if not model_ids:
        return False, "keine Modelle"

    selected_model = str(model or "").strip()
    if selected_model and selected_model not in model_ids:
        return False, f"Modell fehlt: {selected_model}"
    return True, "bereit"


def _decode_tool_arguments(raw):
    """Decode OpenAI-style string arguments, repairing forms that carry no extra information.

    Free OpenRouter models send ``""``/``"null"`` for argument-less calls or JSON
    encoded twice; those become the object they mean. Truncated JSON, lists and
    scalars stay as they are, so the runtime still rejects them as ``invalid_tool_call``.
    """
    value = raw
    for _ in range(3):  # wire string, plus one level of double encoding
        if value is None or (isinstance(value, str) and not value.strip()):
            return {}
        if not isinstance(value, str):
            return value
        try:
            value = json.loads(value)
        except ValueError:
            return raw
    return raw


class ModelBackend(ABC):
    """Abstrakte Basis für LLM-Backends."""

    last_resolved_model: str = ""

    @abstractmethod
    async def chat(self, messages: list, tools: list = None,
                   think: bool = True, model: str = None) -> dict:
        """Chat-Completion mit optionalem Tool-Use.

        Returns:
            {'content': str, 'tool_calls': list|None, 'raw_message': dict}
        """
        ...

    @abstractmethod
    def list_models(self) -> list[str]:
        ...

    @abstractmethod
    def get_default_model(self) -> str:
        ...

    def tool_response_message(self, content: str, tool_call_id: str = "") -> dict:
        """Erzeugt die korrekte Tool-Response-Nachricht für dieses Backend."""
        msg = {"role": "tool", "content": str(content)}
        if tool_call_id:
            msg["tool_call_id"] = str(tool_call_id)
        return msg

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        """Return a bounded, side-effect-light, fail-closed readiness result."""
        return False, "nicht prüfbar"


# Ollama servers whose structured /api/generate contract (closed request, strict single-object reply, {"error": ...} for a
# terminal rejection) was checked; anything else stays fail-closed, add a version only after measuring it. 0.40.17 was
# measured on 2026-12-06 with a GGUF model; its MLX runner answers 501 "structured output is unavailable" for every model it
# serves, which the strict reader reports as a failed request (no silent fallback to free text).
STRUCTURED_VERIFIED_SERVER_VERSIONS = frozenset({"0.33.3", "0.40.17"})


class _StructuredRequestRejected(RuntimeError):
    """A bounded, completely consumed direct Ollama 4xx error envelope."""

    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__("structured_request_rejected")


class OllamaEmptyResponseError(RuntimeError):
    """A completed Ollama reply with no user-facing answer or tool call."""

    def __init__(self, diagnostic: dict[str, Any]):
        from hub._services.llm.backend_errors import normalize_provider_failure

        self.provider_failure = normalize_provider_failure({
            **diagnostic, "provider": "ollama", "kind": "empty_completed_reply",
        })
        super().__init__("Ollama lieferte eine leere Antwort")


class OllamaBackend(ModelBackend):
    """Ollama API Backend für lokale Modelle (Qwen, Llama, Mistral, etc.)."""

    def __init__(self, base_url: str = "http://localhost:11434",
                 default_model: str = "qwen3.8:27b-mlx",
                 keep_alive: str = "5m",
                 num_ctx: int | None = None,
                 request_timeout: float | None = None):
        self.base_url = base_url.rstrip("/")
        self.default_model = default_model
        self.keep_alive = keep_alive
        configured_num_ctx = num_ctx if num_ctx is not None else os.environ.get("OLLAMA_NUM_CTX", "4096")
        try:
            self.num_ctx = int(configured_num_ctx)
        except (TypeError, ValueError) as exc:
            raise ValueError("Ollama num_ctx muss eine ganze Zahl sein") from exc
        if not 512 <= self.num_ctx <= 262144:
            raise ValueError("Ollama num_ctx muss zwischen 512 und 262144 liegen")
        configured_timeout = (
            request_timeout
            if request_timeout is not None
            else os.environ.get("OLLAMA_TIMEOUT_SECONDS", "600")
        )
        try:
            self.request_timeout = float(configured_timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("Ollama request_timeout muss eine Zahl sein") from exc
        if not 1 <= self.request_timeout <= 3600:
            raise ValueError("Ollama request_timeout muss zwischen 1 und 3600 Sekunden liegen")
        self._models_cache: list[str] = []
        self._models_cache_time: float = 0

    def get_context_limit(self) -> int:
        """Return the same context cap that is sent to Ollama as ``num_ctx``."""
        return self.num_ctx

    def resolve_model_num_ctx(
        self,
        model: str | None = None,
        *,
        slot_override: dict | None = None,
        ollama_config_path: Path | None = None,
        reserve_policy: dict | None = None,
        host_ram_gib: float | None = None,
    ) -> dict:
        """Resolve hardware-/RAM-coupled effective `num_ctx` for a target model."""
        from hub._services.llm.model_tuning_resolver import resolve_effective_num_ctx

        target = model or self.default_model
        return resolve_effective_num_ctx(
            target,
            slot_override=slot_override,
            ollama_config_path=ollama_config_path,
            reserve_policy=reserve_policy,
            host_ram_gib=host_ram_gib,
        )

    def unload(self, model: str | None = None, timeout: float = 5.0) -> bool:
        """Entlädt das Modell sofort (keep_alive 0); der nächste Aufruf lädt es neu."""
        import httpx

        try:
            from hub._services.chat.host_inference_gate import HostInferenceGate
            if HostInferenceGate().status().get("dispatch_pending"):
                return False
        except Exception:
            return False
        try:
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                response = client.post(f"{self.base_url}/api/generate",
                                       json={"model": model or self.default_model, "keep_alive": 0})
            return response.is_success
        except httpx.HTTPError:
            return False

    async def _lebt(self, client, model: str) -> bool:
        """Prüfe billig, ob Ollama und das ausgewählte Modell noch leben."""
        try:
            r = await client.get(
                f"{self.base_url}/api/ps",
                timeout=limit("BACH_LLM_PING_TIMEOUT"),
            )
            geladen = [m.get("name", "") for m in (r.json() or {}).get("models", [])]
        except Exception:
            return False
        if not geladen:
            log.info("Ollama erreichbar, aber kein Modell geladen - lädt vermutlich")
            return True
        if any(g == model or g.startswith(model.split(":")[0]) for g in geladen):
            return True
        log.warning("Ollama hält %s statt %s - unser Modell wurde verdrängt", geladen, model)
        return False

    @staticmethod
    def structured_request(request, *, model, num_ctx):
        """Closed local Ollama contract; preserve the complete schema/prompt."""
        import hashlib
        fields = {"model", "prompt", "stream", "format", "options", "truncate", "shift", "keep_alive"}
        if (type(request) is not dict or set(request) != fields
                or request["model"] != model or type(request["prompt"]) is not str
                or not request["prompt"] or type(request["format"]) is not dict
                or request["format"].get("type") != "object"
                or request["stream"] is not False or request["truncate"] is not False
                or request["shift"] is not False or request["keep_alive"] != "0s"):
            raise ValueError("invalid_structured_request")
        options = request["options"]
        if (type(options) is not dict or set(options) != {"temperature", "num_ctx", "num_predict"}
                or type(options["temperature"]) is not int or options["temperature"] != 0
                or type(options["num_ctx"]) is not int or options["num_ctx"] != num_ctx
                or type(options["num_predict"]) is not int
                or not 1 <= options["num_predict"] <= min(8192, num_ctx // 2)):
            raise ValueError("invalid_structured_options")
        raw = json.dumps(request, sort_keys=True, ensure_ascii=False, allow_nan=False)
        if len(raw.encode()) > 2_000_000:
            raise ValueError("structured_request_resource_cap")
        return json.loads(raw), hashlib.sha256(raw.encode()).hexdigest()

    @staticmethod
    async def _structured_json(client, method, url, *, payload=None):
        """Bounded strict JSON, with redirects/proxies disabled by the client."""
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_structured_response_key")
                result[key] = value
            return result

        def nonfinite(_value):
            raise ValueError("nonfinite_structured_response")

        async with client.stream(method, url, **({"json": payload} if payload is not None else {})) as response:
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > 2_000_000:
                    raise ValueError("structured_response_resource_cap")
        result = json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=nonfinite)
        if type(result) is not dict:
            raise ValueError("invalid_structured_response")
        # Ollama (see STRUCTURED_VERIFIED_SERVER_VERSIONS) GenerateHandler returns a single {"error": string}
        # object for a terminal non-streaming rejection. Status alone, headers,
        # malformed JSON or a partially consumed body are no end attestation.
        if (400 <= response.status_code < 500 and set(result) == {"error"}
                and type(result["error"]) is str and result["error"].strip()):
            raise _StructuredRequestRejected(response.status_code)
        response.raise_for_status()
        return result

    async def structured_metadata(self, model):
        import httpx
        from hub._services.chat.local_resource_reserve import observe_ollama
        async with httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False) as client:
            version = await self._structured_json(client, "GET", self.base_url + "/api/version")
        if set(version) != {"version"} or version["version"] not in STRUCTURED_VERIFIED_SERVER_VERSIONS:
            raise ValueError("structured_server_version_unverified")
        observed = await observe_ollama(self, model)
        if observed.get("external") is not False:
            raise ValueError("structured_local_model_unverified")
        if observed.get("format") != "gguf":
            # The MLX runner (safetensors) of Ollama 0.40.17 has no structured output (HTTP 501, measured 2026-12-06): announce
            # nothing for it instead of failing every report run at the first call.
            raise ValueError("structured_model_format_unsupported")
        return {"server_version": version["version"], "digest": observed["digest"]}

    async def generate_structured(self, request, *, target):
        """Concrete transport under an actual native turn, no callback/grant API."""
        import httpx
        from hub._services.chat.host_inference_gate import HostInferenceGate
        payload, digest = self.structured_request(request, model=target["model"], num_ctx=self.num_ctx)
        owner = HostInferenceGate.current_owner()
        async with httpx.AsyncClient(timeout=self.request_timeout, follow_redirects=False, trust_env=False) as client:
            handle = owner.begin_dispatch(digest, target)
            # Any timeout, disconnect, cancellation, ambiguous or incomplete
            # response deliberately leaves the durable intent in owner.json.
            try:
                result = await self._structured_json(client, "POST", self.base_url + "/api/generate", payload=payload)
            except _StructuredRequestRejected:
                owner.finish_dispatch(handle)
                raise
            allowed = {"model", "created_at", "response", "thinking", "done", "done_reason", "context",
                       "total_duration", "load_duration", "prompt_eval_count", "prompt_eval_duration",
                       "eval_count", "eval_duration", "logprobs"}
            if (not set(result) <= allowed or result.get("model") != target["model"]
                    or result.get("done") is not True or result.get("done_reason") not in {"stop", "length"}
                    or type(result.get("response")) is not str
                    or any(type(result.get(key)) is not int or result[key] < 1
                           for key in ("prompt_eval_count", "eval_count"))):
                raise ValueError("structured_completion_unconfirmed")
            owner.finish_dispatch(handle)
            return result

    async def chat(self, messages, tools=None, think=True, model=None, *, cancel_event=None, lifecycle_observer=None):
        import httpx

        try:
            from hub.compute_lock import get_effective_keep_alive
            effective_ka = get_effective_keep_alive(default=self.keep_alive)
        except ImportError:
            effective_ka = self.keep_alive

        selected_model = model or self.default_model
        # Mac Studio live probe (2026-09-15): GLM 5.3 Cloud puts untagged
        # reasoning in message.content with think=false. Only literal True
        # was verified to separate message.thinking from the answer. Do not
        # silently change the caller's setting or pass unverified values.
        if selected_model == "glm-5.3:cloud" and think is not True:
            raise RuntimeError(
                "GLM 5.3 Cloud benötigt think=true (bool); andere think-Werte "
                "können Überlegungstext in der Antwort ausgeben"
            )
        payload = {
            "model": selected_model,
            "messages": messages,
            "stream": True,
            "think": think,
            "keep_alive": effective_ka,
            # Einige Modelle veröffentlichen sehr große Trainingskontexte. Ohne
            # explizite Grenze kann Ollama dafür zig GiB KV-Cache reservieren.
            "options": {"num_ctx": self.num_ctx},
        }
        if tools:
            payload["tools"] = tools

        idle = limit("BACH_LLM_IDLE_TIMEOUT")
        grace = limit("BACH_LLM_IDLE_GRACE")
        total_cap = limit("BACH_LLM_TOTAL_CAP")
        content_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list = []
        last_message: dict = {}
        prompt_tokens = None
        eval_tokens = None
        done_reason = None
        chunk_count = 0
        started = time.time()
        last_activity = started
        probes = 0
        completed = False
        reported_models: set[str] = set()
        reported_model_invalid = False

        def aborted(error: str, *, backend_error=None, transient_failure=None) -> dict:
            content = "".join(content_parts)
            raw_message = dict(last_message or {"role": "assistant"})
            raw_message["content"] = content
            if thinking_parts:
                raw_message["thinking"] = "".join(thinking_parts)
            if tool_calls:
                raw_message["tool_calls"] = list(tool_calls)
            return {
                "content": content,
                "tool_calls": list(tool_calls) or None,
                "raw_message": raw_message,
                "prompt_tokens": prompt_tokens,
                "error": error,
                "provider_reported_model": None,
                **({"backend_error": backend_error} if backend_error else {}),
                **({"transient_failure": transient_failure}
                   if transient_failure == "httpx_read_timeout" else {}),
            }

        read_timeout = min(float(idle), self.request_timeout * (1.5 if think else 1))
        timeouts = httpx.Timeout(connect=30.0, read=read_timeout, write=30.0, pool=30.0)
        from hub._services.chat.resource_load_transport import staged_chat_transport
        staged_load = staged_chat_transport()
        transport_options = ({"trust_env": False, "follow_redirects": False}
                             if staged_load is not None else {})
        async with _ollama_client_scope(
                httpx.AsyncClient(timeout=timeouts, **transport_options), lifecycle_observer) as client:
            if staged_load is not None:
                staged_load.begin(self, f"{self.base_url}/api/chat", payload)
            try:
                async with _ollama_response_scope(client.stream(
                    "POST", f"{self.base_url}/api/chat", json=payload
                ), cancel_event, lifecycle_observer) as response:
                    if response.status_code >= 400:
                        from hub._services.llm.backend_errors import classify_ollama_error, read_error_payload
                        error_budget = min(read_timeout, max(0, total_cap - (time.time() - started))) if total_cap > 0 else read_timeout
                        detail = classify_ollama_error(await _await_ollama_operation(
                            lambda: read_error_payload(response, timeout_seconds=error_budget),
                            cancel_event, lifecycle_observer),
                            status_code=response.status_code,
                            retry_after=response.headers.get("Retry-After"))
                        return aborted("HTTPStatusError: " + detail["message"], backend_error=detail)
                    response.raise_for_status()
                    lines = response.aiter_lines().__aiter__()
                    while True:
                        try:
                            line = await _await_ollama_operation(
                                lines.__anext__, cancel_event, lifecycle_observer)
                        except StopAsyncIteration:
                            break
                        except httpx.ReadTimeout as exc:
                            timeout_error = (
                                f"{type(exc).__name__}: {exc}".rstrip(": ")
                            )
                            # Ein echter HTTPX-Iterator ist nach ReadTimeout
                            # beendet. Ihn mit ``continue`` erneut zu lesen
                            # liefert nur EOF und verliert die Timeout-Ursache.
                            # Das verbleibende Grace-Budget wird deshalb hier
                            # begrenzt ueber /api/ps ausgewertet; fortsetzen
                            # laesst sich der abgebrochene Response-Stream nicht.
                            while probes < grace:
                                now = time.time()
                                if total_cap > 0 and (now - started) > total_cap:
                                    return aborted(
                                        f"{timeout_error}; Gesamtdeckel "
                                        f"{total_cap}s erreicht"
                                    )
                                if not await _await_ollama_operation(
                                    lambda: self._lebt(client, selected_model), cancel_event, lifecycle_observer):
                                    break
                                probes += 1
                                last_activity = now
                                log.info(
                                    "Ollama-Stream ReadTimeout, Modell lebt "
                                    "(%d/%d Grace-Pruefungen)",
                                    probes,
                                    grace,
                                )
                            return aborted(timeout_error, transient_failure="httpx_read_timeout")

                        now = time.time()
                        if line.strip():
                            if chunk_count == 0:
                                _observe_ollama_request(lifecycle_observer, "first_stream_chunk_received")
                            chunk_count = min(chunk_count + 1, 1_000_000)
                            last_activity = now
                            probes = 0
                            try:
                                chunk = (staged_load.decode_chunk(line)
                                         if staged_load is not None else json.loads(line))
                            except ValueError:
                                if staged_load is not None:
                                    raise RuntimeError("resource_model_dispatch_unconfirmed") from None
                                reported_model_invalid = True
                                continue
                            if "model" in chunk:
                                current_reported_model = reported_model(chunk["model"])
                                if current_reported_model is None:
                                    reported_model_invalid = True
                                else:
                                    reported_models.add(current_reported_model)
                            if chunk.get("error"):
                                from hub._services.llm.backend_errors import classify_ollama_error
                                detail = classify_ollama_error(chunk)
                                return aborted(detail["message"], backend_error=detail)
                            message = chunk.get("message") or {}
                            if message:
                                last_message = message
                                if message.get("content"):
                                    content_parts.append(message["content"])
                                if isinstance(message.get("thinking"), str) and message["thinking"]:
                                    thinking_parts.append(message["thinking"])
                                if message.get("tool_calls"):
                                    tool_calls.extend(message["tool_calls"])
                            if chunk.get("prompt_eval_count") is not None:
                                prompt_tokens = chunk["prompt_eval_count"]
                            if chunk.get("eval_count") is not None:
                                eval_tokens = chunk["eval_count"]
                            if chunk.get("done"):
                                done_reason = chunk.get("done_reason")
                                completed = True
                                if staged_load is None:
                                    _observe_ollama_request(lifecycle_observer, "response_completed")
                                    break
                                # A staged load is one complete HTTP response.
                                # Drain to EOF; conflicting tail or read/close
                                # failure must retain the durable intent.

                        if total_cap > 0 and (now - started) > total_cap:
                            return aborted(f"Gesamtdeckel {total_cap}s erreicht")
                        if (now - last_activity) > idle:
                            if probes < grace and await self._lebt(client, selected_model):
                                probes += 1
                                last_activity = now
                                continue
                            return aborted(
                                f"Ollama antwortet seit {idle}s nicht und meldet "
                                "unser Modell nicht mehr"
                            )
            except _OllamaRequestStopped:
                return {**aborted("Providerrequest gebunden abgebrochen"),
                        "provider_request_aborted": "worker_stop"}
            except httpx.HTTPError as exc:
                return aborted(
                    f"{type(exc).__name__}: {exc}".rstrip(": "),
                    transient_failure=(
                        "httpx_read_timeout" if isinstance(exc, httpx.ReadTimeout) else None
                    ),
                )

        if not completed:
            return aborted("Ollama-Stream endete ohne Abschlussmarker (done=true)")
        if staged_load is not None:
            staged_load.finish()

        content = "".join(content_parts)
        if not think and "</think>" in content:
            content = content.rsplit("</think>", 1)[1].strip()
        # An empty message list is Ollama's load request: done_reason "load"
        # with no content is its success signal, not an empty answer.
        load_only = not messages and done_reason == "load"
        if not content and not tool_calls and not load_only:
            # The completed stream contained no usable answer. Log only bounded
            # counters and a closed reason enum; never log model text or tools.
            def bounded_count(value):
                return value if type(value) is int and 0 <= value <= 1_000_000 else None

            diagnostic = {
                "done_reason": (done_reason if type(done_reason) is str
                                and done_reason in {"stop", "length", "load", "unload"}
                                else "unknown"),
                "eval_count": bounded_count(eval_tokens),
                "prompt_eval_count": bounded_count(prompt_tokens),
                "thinking_present": bool(thinking_parts),
                "thinking_chars": min(sum(len(part) for part in thinking_parts), 1_000_000),
                "chunk_count": chunk_count,
                "num_ctx": self.num_ctx,
                "think_flag": think if type(think) is bool else None,
            }
            log.warning("ollama_empty_response %s", json.dumps(diagnostic, sort_keys=True))
            raise OllamaEmptyResponseError(diagnostic)
        raw_message = dict(last_message or {"role": "assistant"})
        raw_message["content"] = content
        if thinking_parts:
            raw_message["thinking"] = "".join(thinking_parts)
        if tool_calls:
            raw_message["tool_calls"] = tool_calls
        self.last_resolved_model = selected_model
        return {
            "content": content,
            "tool_calls": tool_calls or None,
            "raw_message": raw_message,
            "prompt_tokens": prompt_tokens,
            "model": selected_model,
            "provider_reported_model": (
                next(iter(reported_models))
                if not reported_model_invalid and len(reported_models) == 1 else None
            ),
        }

    def list_models(self) -> list[str]:
        if self._models_cache and (time.time() - self._models_cache_time) < 60:
            return self._models_cache
        import httpx
        try:
            response = httpx.get(f"{self.base_url}/api/tags", timeout=5)
            response.raise_for_status()
        except httpx.HTTPError:
            raise OllamaModelCatalogUnavailable("provider_unavailable") from None
        try:
            payload = response.json()
        except (TypeError, ValueError):
            raise OllamaModelCatalogUnavailable("invalid_provider_response") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
            raise OllamaModelCatalogUnavailable("invalid_provider_response")
        models = []
        for item in payload["models"]:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
                raise OllamaModelCatalogUnavailable("invalid_provider_response")
            models.append(item["name"].strip())
        self._models_cache = models
        self._models_cache_time = time.time()
        return self._models_cache

    def get_default_model(self) -> str:
        return self.default_model

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        import httpx

        try:
            response = httpx.get(f"{self.base_url}/api/tags", timeout=timeout)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, TypeError, ValueError):
            return False, "nicht erreichbar"

        raw_models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            return False, "ungültige Antwort"

        model_names = {
            str(item.get("name") or item.get("model") or "")
            for item in raw_models
            if isinstance(item, dict)
        }
        model_names.discard("")
        if not model_names:
            return False, "keine Modelle"

        selected_model = str(model or self.default_model or "").strip()
        if selected_model and selected_model not in model_names:
            return False, f"Modell fehlt: {selected_model}"
        return True, "bereit"

    def tool_response_message(self, content: str, tool_call_id: str = "") -> dict:
        return {"role": "tool", "content": str(content)}


class OpenAIBackend(ModelBackend):
    """OpenAI-kompatibles API Backend (OpenAI, Together, Groq, vLLM, etc.)."""

    def __init__(self, base_url: str = "https://api.openai.com/v1",
                 api_key: str = "", default_model: str = "gpt-4o"):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.default_model = default_model
        self._last_tool_call_ids: list[str] = []

    async def chat(self, messages, tools=None, think=True, model=None):
        import httpx
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        headers["Content-Type"] = "application/json"

        payload: dict[str, Any] = {
            "model": model or self.default_model,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools

        async with httpx.AsyncClient() as client:
            r = await client.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=headers,
                timeout=120,
            )
            resp = r.json()

        choice = resp.get("choices", [{}])[0]
        msg = choice.get("message", {})
        raw_tool_calls = msg.get("tool_calls")

        tool_calls = None
        if raw_tool_calls:
            self._last_tool_call_ids = [tc.get("id", "") for tc in raw_tool_calls]
            tool_calls = []
            for tc in raw_tool_calls:
                fn = tc.get("function", {})
                args = fn.get("arguments", "{}")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                tool_calls.append({"function": {"name": fn.get("name", ""), "arguments": args}})

        resolved_model = resp.get("model") or (model or self.default_model)
        self.last_resolved_model = str(resolved_model)

        return {
            "content": msg.get("content", "") or "",
            "tool_calls": tool_calls,
            "raw_message": msg,
            "model": self.last_resolved_model,
            "provider_reported_model": reported_model(resp.get("model")),
        }

    def list_models(self) -> list[str]:
        import httpx
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            r = httpx.get(f"{self.base_url}/models", headers=headers, timeout=5)
            return [m["id"] for m in r.json().get("data", [])]
        except Exception:
            return []

    def get_default_model(self) -> str:
        return self.default_model

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        api_key = str(self.api_key or "").strip()
        if not api_key:
            return False, "Key fehlt"
        return _probe_model_api(
            f"{self.base_url}/models",
            {"Authorization": f"Bearer {api_key}"},
            model or self.default_model,
            timeout,
        )

    def tool_response_message(self, content: str, tool_call_id: str = "") -> dict:
        msg = {"role": "tool", "content": str(content)}
        if tool_call_id:
            msg["tool_call_id"] = tool_call_id
        return msg


class LMStudioBackend(OpenAIBackend):
    """LM Studio Backend für lokale Modelle via OpenAI-kompatibles API (Port 1234).

    Standardmäßig erreichbar unter http://localhost:1234/v1.
    Unterstützt automatische Modell-Erkennung geladener Modelle über /v1/models.
    """

    def __init__(
        self,
        base_url: str = "http://localhost:1234/v1",
        api_key: str = "lm-studio",
        default_model: str = "auto",
    ):
        super().__init__(
            base_url=base_url,
            api_key=api_key or "lm-studio",
            default_model=default_model,
        )
        self._models_cache: list[str] = []
        self._models_cache_time: float = 0

    def list_models(self) -> list[str]:
        if self._models_cache and (time.time() - self._models_cache_time) < 30:
            return self._models_cache
        import httpx

        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            r = httpx.get(f"{self.base_url}/models", headers=headers, timeout=5)
            r.raise_for_status()
            data = r.json().get("data", [])
            models = [
                str(m.get("id") or m.get("model") or m.get("name") or "")
                for m in data
                if isinstance(m, dict)
            ]
            self._models_cache = [m for m in models if m]
            self._models_cache_time = time.time()
        except Exception:
            return self._models_cache or []
        return self._models_cache

    def get_default_model(self) -> str:
        if self.default_model and self.default_model.lower() not in ("auto", "default"):
            return self.default_model
        models = self.list_models()
        if models:
            return models[0]
        return self.default_model or "auto"

    async def chat(self, messages, tools=None, think=True, model=None):
        target_model = model
        if not target_model:
            target_model = self.get_default_model()
            if target_model.lower() in ("auto", "default", ""):
                target_model = "local-model"
        return await super().chat(
            messages=messages, tools=tools, think=think, model=target_model
        )

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        import httpx

        # Fast non-blocking socket probe on local address when unmocked
        # to prevent Windows WSAConnect 2s+ delays when server is offline
        if getattr(httpx.get, "__module__", "").startswith("httpx"):
            import socket
            from urllib.parse import urlparse

            try:
                parsed = urlparse(self.base_url)
                host = parsed.hostname or "127.0.0.1"
                port = parsed.port or 1234
                if host in ("localhost", "127.0.0.1", "::1"):
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(min(timeout, 0.2))
                    try:
                        sock.connect(("127.0.0.1", port))
                    except Exception:
                        return False, "nicht erreichbar"
                    finally:
                        sock.close()
            except Exception:
                pass

        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        target_model = model or self.default_model
        probe_model = (
            None
            if (not target_model or target_model.lower() in ("auto", "default"))
            else target_model
        )
        return _probe_model_api(
            f"{self.base_url}/models",
            headers,
            probe_model,
            timeout,
        )


class HermesBackend(OpenAIBackend):
    """Nous Hermes API Backend für lokale und Cloud-Modelle (OpenRouter, Together, vLLM, Ollama).

    Unterstützt:
    - Standard OpenAI Function Calling
    - Automatisches Fallback-Parsing für Hermes <tool_call> XML-Tags im Text-Stream
    - Automatisches Extrahieren / Trennen von <thought> bzw. <reasoning> Tags
    - OpenRouter Default-Endpunkt (https://openrouter.ai/api/v1) mit Model nousresearch/hermes-3-llama-3.1-8b
    """

    HERMES_TOOL_REGEX = re.compile(
        r"<tool_call>\s*({.*?})\s*</tool_call>", re.DOTALL
    )
    HERMES_THOUGHT_REGEX = re.compile(
        r"<thought>(.*?)</thought>", re.DOTALL | re.IGNORECASE
    )

    def __init__(
        self,
        base_url: str = "https://openrouter.ai/api/v1",
        api_key: str = "",
        default_model: str = "nousresearch/hermes-3-llama-3.1-8b",
        site_url: str = "https://github.com/ellmos-ai/bach",
        app_name: str = "BACH Agent",
    ):
        super().__init__(
            base_url=base_url or "https://openrouter.ai/api/v1",
            api_key=api_key
            or os.environ.get("OPENROUTER_API_KEY", "")
            or os.environ.get("HERMES_API_KEY", ""),
            default_model=default_model or "nousresearch/hermes-3-llama-3.1-8b",
        )
        self.site_url = site_url
        self.app_name = app_name
        self.last_resolved_model: str = ""

    def _get_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if "openrouter.ai" in self.base_url:
            headers["HTTP-Referer"] = self.site_url
            headers["X-Title"] = self.app_name
        return headers

    def _error_provider(self):
        """Diagnostic identity only; endpoint/model/retry selection is unchanged."""
        from urllib.parse import urlsplit
        try:
            return "openrouter" if urlsplit(self.base_url).hostname == "openrouter.ai" else "hermes"
        except ValueError:
            return "hermes"

    async def chat(self, messages, tools=None, think=True, model=None, *, retry_transient=True):
        import httpx
        from hub._services.llm.backend_errors import BackendRequestFailure

        headers = self._get_headers()
        target_model = model or self.default_model
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools

        # A native worker owns bounded, guarded retries at its model-call
        # boundary. One receipt then represents exactly one provider request.
        max_retries = 4 if retry_transient else 1
        base_delay = 2.0
        data = None

        async with httpx.AsyncClient() as client:
            for attempt in range(max_retries):
                try:
                    r = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                        timeout=120,
                    )
                    r.raise_for_status()
                    data = r.json()
                    break
                except httpx.HTTPStatusError as exc:
                    failure = BackendRequestFailure.from_httpx(exc, provider=self._error_provider())
                    error_message = failure.backend_error["message"]

                    # Retry on 429 (Rate Limit) or transient 5xx server errors
                    if exc.response.status_code in (429, 502, 503, 529) and attempt < max_retries - 1:
                        retry_after_hdr = exc.response.headers.get("retry-after")
                        delay = None
                        if retry_after_hdr:
                            try:
                                delay = float(retry_after_hdr)
                            except ValueError:
                                pass
                        if delay is None:
                            delay = base_delay * (2 ** attempt)
                        log.warning(
                            f"{error_message} "
                            f"Warte {delay:.1f}s vor Wiederholungsversuch ({attempt + 1}/{max_retries - 1})..."
                        )
                        await asyncio.sleep(delay)
                        continue

                    log.error("%s", error_message)
                    raise failure from None
                except httpx.RequestError as exc:
                    failure = BackendRequestFailure.from_httpx(exc, provider=self._error_provider())
                    error_message = failure.backend_error["message"]
                    if attempt < max_retries - 1:
                        delay = base_delay * (2 ** attempt)
                        log.warning(
                            f"{error_message} "
                            f"Warte {delay:.1f}s vor Wiederholungsversuch ({attempt + 1}/{max_retries - 1})..."
                        )
                        await asyncio.sleep(delay)
                        continue
                    log.error("%s Nach %d Versuchen.", error_message, max_retries)
                    raise failure from None

        if not data:
            raise RuntimeError("Hermes/OpenRouter lieferte keine Daten")

        resolved_model = data.get("model") or target_model
        self.last_resolved_model = str(resolved_model)

        choice = data.get("choices", [{}])[0]
        msg = choice.get("message", {})
        raw_content = msg.get("content", "") or ""

        tool_calls = []
        # 1. Native OpenAI-style tool calls
        if "tool_calls" in msg and msg["tool_calls"]:
            for idx, tc in enumerate(msg["tool_calls"]):
                fn = tc.get("function", {})
                args = _decode_tool_arguments(fn.get("arguments", "{}"))
                cid = tc.get("id") or f"call_{idx}_{int(time.time())}"
                tc["id"] = cid
                tool_calls.append(
                    {
                        "id": cid,
                        "function": {"name": fn.get("name", ""), "arguments": args},
                    }
                )

        # 2. Hermes XML <tool_call> fallback
        cleaned_content = raw_content
        if not tool_calls and "<tool_call>" in raw_content:
            matches = self.HERMES_TOOL_REGEX.findall(raw_content)
            for idx, raw_json in enumerate(matches):
                try:
                    parsed = json.loads(raw_json)
                    fn_name = parsed.get("name", "")
                    fn_args = _decode_tool_arguments(parsed.get("arguments", {}))
                    if fn_name:
                        cid = f"hermes_call_{idx}_{int(time.time())}"
                        tool_calls.append(
                            {
                                "id": cid,
                                "function": {"name": fn_name, "arguments": fn_args},
                            }
                        )
                except Exception:
                    pass
            cleaned_content = self.HERMES_TOOL_REGEX.sub("", cleaned_content).strip()

        # 3. Hermes <thought> Tag Handling
        thought_content = ""
        thought_match = self.HERMES_THOUGHT_REGEX.search(cleaned_content)
        if thought_match:
            thought_content = thought_match.group(1).strip()
            if not think:
                cleaned_content = self.HERMES_THOUGHT_REGEX.sub("", cleaned_content).strip()

        self._last_tool_call_ids = [tc.get("id", "") for tc in tool_calls]

        res_msg = dict(msg)
        if thought_content:
            res_msg["thought"] = thought_content
        if tool_calls and not res_msg.get("tool_calls"):
            res_msg["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["function"]["name"],
                        "arguments": json.dumps(tc["function"]["arguments"]),
                    },
                }
                for tc in tool_calls
            ]

        return {
            "content": cleaned_content,
            "tool_calls": tool_calls or None,
            "raw_message": res_msg,
            "model": self.last_resolved_model,
            "provider_reported_model": reported_model(data.get("model")),
        }

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        import httpx

        if getattr(httpx.get, "__module__", "").startswith("httpx"):
            import socket
            from urllib.parse import urlparse

            try:
                parsed = urlparse(self.base_url)
                host = parsed.hostname or "127.0.0.1"
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                if host in ("localhost", "127.0.0.1", "::1"):
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(min(timeout, 0.2))
                    try:
                        sock.connect(("127.0.0.1", port))
                    except Exception:
                        return False, "nicht erreichbar"
                    finally:
                        sock.close()
            except Exception:
                pass

        headers = self._get_headers()
        return _probe_model_api(
            f"{self.base_url}/models",
            headers,
            model or self.default_model,
            timeout,
        )


_FREE_MODEL_OUTCOMES_LOCK = threading.Lock()
_FREE_MODEL_OUTCOMES: dict[str, tuple[int, int]] = {}


def record_free_model_outcome(model_id: str, *, ok: bool) -> None:
    """Record runtime turn outcome for a pinned OpenRouter free model."""
    key = str(model_id or "").strip()
    if not key or key == "openrouter/free":
        return
    with _FREE_MODEL_OUTCOMES_LOCK:
        succ, fail = _FREE_MODEL_OUTCOMES.get(key, (0, 0))
        if ok:
            _FREE_MODEL_OUTCOMES[key] = (succ + 1, fail)
        else:
            _FREE_MODEL_OUTCOMES[key] = (succ, fail + 1)


def reset_free_model_outcomes() -> None:
    """Clear recorded runtime outcomes for deterministic tests."""
    with _FREE_MODEL_OUTCOMES_LOCK:
        _FREE_MODEL_OUTCOMES.clear()


def free_model_success_rates():
    """Return an optimistic-prior reliability lookup when failures exist, else None."""
    with _FREE_MODEL_OUTCOMES_LOCK:
        if not any(fail > 0 for _, fail in _FREE_MODEL_OUTCOMES.values()):
            return None
        snapshot = dict(_FREE_MODEL_OUTCOMES)

    def _rate(model_id: str) -> float:
        succ, fail = snapshot.get(str(model_id or "").strip(), (0, 0))
        return (succ + 1.0) / (succ + fail + 1.0)

    return _rate


class OpenRouterBackend(HermesBackend):
    """OpenRouter provider with explicit model IDs and a safe free router default.

    openrouter/free is normally sent to OpenRouter unchanged and the
    provider, rather than this class, chooses a free model per request.
    Exception: with a ``run_id`` the backend pins one tool-capable free
    catalog model per run (stable across all calls of that run, rotating
    between runs; see hub._services.llm.free_model_pin) and substitutes
    that pinned model for the router ID. Without a ``run_id``, or when the
    catalog is stale or has no free candidates, it falls back to the
    ``openrouter/free`` router ID unchanged.
    """

    def __init__(
        self,
        base_url: str = "https://openrouter.ai/api/v1",
        api_key: str = "",
        default_model: str = "openrouter/free",
        site_url: str = "https://github.com/ellmos-ai/bach",
        app_name: str = "BACH Agent",
        run_id: str | None = None,
    ):
        if not api_key:
            from hub._services.llm.openrouter_catalog import read_openrouter_api_key

            api_key = read_openrouter_api_key()
        self.run_id = str(run_id) if run_id is not None else ""
        self.last_free_pin_decision = None
        self._free_pin_model: str | None = None
        super().__init__(
            base_url=base_url or "https://openrouter.ai/api/v1",
            api_key=api_key,
            default_model=default_model or "openrouter/free",
            site_url=site_url,
            app_name=app_name,
        )

    def list_models(self) -> list[str]:
        from hub._services.llm.openrouter_catalog import get_openrouter_catalog

        catalog = get_openrouter_catalog()
        return [item["id"] for item in catalog.get("models", []) if item.get("id")]

    @staticmethod
    def _require_catalog_selection(model_id: str) -> None:
        from hub._services.llm.openrouter_catalog import (
            OpenRouterCatalogError,
            get_openrouter_catalog,
        )

        catalog = get_openrouter_catalog(model_id=model_id)
        selection = catalog.get("selection")
        if not isinstance(selection, dict) or selection.get("allowed") is not True:
            code = selection.get("reason") if isinstance(selection, dict) else None
            raise OpenRouterCatalogError(
                code if isinstance(code, str) else "catalog_invalid_schema"
            )

    def _pin_free_router_model(self) -> str:
        """Pin one free catalog model for this run, else fall back to the router ID.

        The decision (including the fallback to the router ID) is made once
        per backend instance, i.e. once per run, and cached afterwards. A
        catalog refresh between two calls of the same run therefore cannot
        swap the model mid-run. Rotation between runs is preserved because
        every run gets its own backend instance with its own cache.
        """
        if self._free_pin_model is not None:
            return self._free_pin_model
        from hub._services.llm.free_model_pin import pick_free_model

        decision = pick_free_model(
            self.run_id,
            success_rates=free_model_success_rates(),
        )
        self.last_free_pin_decision = decision
        pinned_model = decision.get("model") if isinstance(decision, dict) else None
        if (
            isinstance(decision, dict)
            and decision.get("pinned") is True
            and isinstance(pinned_model, str)
            and pinned_model.strip()
        ):
            pinned_model = pinned_model.strip()
        else:
            pinned_model = "openrouter/free"
        self._free_pin_model = pinned_model
        return pinned_model

    async def chat(self, messages, tools=None, think=True, model=None, *, retry_transient=True):
        requested_model = str(model or self.default_model).strip()
        target_model = requested_model
        if target_model == "openrouter/free":
            target_model = self._pin_free_router_model()
        if target_model != "openrouter/free":
            self._require_catalog_selection(target_model)
        self.last_resolved_model = target_model
        result = await super().chat(
            messages=messages,
            tools=tools,
            think=think,
            model=target_model,
            retry_transient=retry_transient,
        )
        if (
            requested_model == "openrouter/free"
            and target_model != "openrouter/free"
            and isinstance(result, dict)
            and result.get("error")
        ):
            record_free_model_outcome(target_model, ok=False)
            self._free_pin_model = "openrouter/free"
            self.last_resolved_model = "openrouter/free"
            result = await super().chat(
                messages=messages,
                tools=tools,
                think=think,
                model="openrouter/free",
                retry_transient=retry_transient,
            )
        return result

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        if not str(self.api_key or "").strip():
            return False, "Key fehlt"
        target_model = str(model or self.default_model).strip()
        if target_model == "openrouter/free":
            target_model = self._pin_free_router_model()
        if target_model != "openrouter/free":
            try:
                self._require_catalog_selection(target_model)
            except ValueError as exc:
                return False, str(exc)
        return super().availability(model=target_model, timeout=timeout)


class AnthropicBackend(ModelBackend):
    """Anthropic Claude API Backend."""

    def __init__(self, api_key: str = "", default_model: str = "claude-sonnet-4-6"):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.default_model = default_model
        self.base_url = "https://api.anthropic.com/v1"

    async def chat(self, messages, tools=None, think=True, model=None):
        import httpx
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        system_msg = ""
        chat_msgs = []
        for m in messages:
            if m.get("role") == "system":
                system_msg = m.get("content", "")
            else:
                chat_msgs.append({"role": m["role"], "content": m.get("content", "")})

        payload: dict[str, Any] = {
            "model": model or self.default_model,
            "max_tokens": 4096,
            "messages": chat_msgs,
        }
        if system_msg:
            payload["system"] = system_msg
        if tools:
            anthropic_tools = []
            for t in tools:
                fn = t.get("function", {})
                anthropic_tools.append({
                    "name": fn["name"],
                    "description": fn.get("description", ""),
                    "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
                })
            payload["tools"] = anthropic_tools

        async with httpx.AsyncClient() as client:
            r = await client.post(
                f"{self.base_url}/messages",
                json=payload,
                headers=headers,
                timeout=120,
            )
            resp = r.json()

        content_blocks = resp.get("content", [])
        text_parts = []
        tool_calls = []
        for block in content_blocks:
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                tool_calls.append({
                    "function": {
                        "name": block["name"],
                        "arguments": block.get("input", {}),
                    }
                })

        resolved_model = resp.get("model") or model or self.default_model
        self.last_resolved_model = str(resolved_model)

        return {
            "content": "\n".join(text_parts),
            "tool_calls": tool_calls if tool_calls else None,
            "raw_message": resp,
            "model": self.last_resolved_model,
            "provider_reported_model": reported_model(resp.get("model")),
        }

    def list_models(self) -> list[str]:
        return [self.default_model]

    def get_default_model(self) -> str:
        return self.default_model

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        api_key = str(self.api_key or "").strip()
        if not api_key:
            return False, "Key fehlt"
        return _probe_model_api(
            f"{self.base_url}/models",
            {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            model or self.default_model,
            timeout,
        )

    def tool_response_message(self, content: str, tool_call_id: str = "") -> dict:
        return {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tool_call_id, "content": str(content)}
        ]}


class CLIBackend(ModelBackend):
    """Backend für CLI-basierte Agenten (Claude Code, Codex).

    Nutzt eine Hintergrund-CLI-Session mit --continue für Kontext-Erhalt.
    Die CLI verwaltet ihre eigenen Tools — kein externer Tool-Loop nötig.
    """

    manages_own_tools = True

    KNOWN_CLIS = {
        "claude": {
            "cmd_template": ["{path}", "-p", "--output-format", "text",
                             "--model", "{model}"],
            "continue_flag": "--continue",
            "models": ["sonnet", "opus", "haiku",
                       "claude-sonnet-4-6", "claude-opus-4-6"],
            "search_names": ["claude", "claude.exe", "claude.cmd"],
            "readiness_args": ["auth", "status"],
        },
        "codex": {
            "cmd_template": ["{path}", "--quiet", "--model", "{model}",
                             "--approval-mode", "auto-edit"],
            "continue_flag": None,
            "models": ["gpt-4o", "o4-mini", "o3"],
            "search_names": ["codex", "codex.exe", "codex.cmd"],
            "readiness_args": ["login", "status"],
        },
    }

    def __init__(self, cli_name: str = "claude", cli_path: str = "",
                 default_model: str = "", cwd: str = "",
                 permission_mode: str = "restricted",
                 allowed_tools: str = "Read,Grep,Glob,Bash,WebFetch,WebSearch",
                 max_turns: int = 30, timeout: int = 0):
        self.cli_name = cli_name
        self.cli_path = cli_path or self._find_cli(cli_name)
        preset = self.KNOWN_CLIS.get(cli_name, self.KNOWN_CLIS["claude"])
        self.default_model = default_model or (
            preset["models"][0] if preset["models"] else "sonnet"
        )
        self.cwd = cwd or str(Path.home())
        self.permission_mode = permission_mode
        self.allowed_tools = allowed_tools
        self.max_turns = max_turns
        self.timeout = timeout
        self._session_active = False

    def _find_cli(self, cli_name: str) -> str:
        preset = self.KNOWN_CLIS.get(cli_name, {})
        for name in preset.get("search_names", [cli_name]):
            found = shutil.which(name)
            if found:
                return found
        candidates = []
        if sys.platform == "win32":
            appdata = os.environ.get("APPDATA", "")
            if appdata:
                candidates.append(str(Path(appdata) / "npm" / f"{cli_name}.cmd"))
            localappdata = os.environ.get("LOCALAPPDATA", "")
            if localappdata:
                for p in Path(localappdata).glob(
                    f"Microsoft/WinGet/Packages/Anthropic*/**/{cli_name}.exe"
                ):
                    candidates.append(str(p))
        else:
            candidates.extend([
                f"/usr/local/bin/{cli_name}",
                str(Path.home() / ".local" / "bin" / cli_name),
            ])
        for c in candidates:
            if Path(c).exists():
                return c
        return cli_name

    async def chat(self, messages, tools=None, think=True, model=None):
        prompt = self._messages_to_prompt(messages)
        response = await self._run_cli(prompt, model=model)
        return self._cli_result(response)

    @staticmethod
    def _cli_result(response):
        if isinstance(response, dict):
            content = response.get("content", "")
            error = response.get("error")
            raw_message = {"content": content}
            if error:
                raw_message["error"] = error
            result = {
                "content": content,
                "tool_calls": None,
                "raw_message": raw_message,
                "provider_reported_model": None,
            }
            if error:
                result["error"] = error
            return result
        return {
            "content": response,
            "tool_calls": None,
            "raw_message": {"content": response},
            "provider_reported_model": None,
        }

    async def chat_bound(self, messages, tools=None, think=True, model=None, *,
                         binding, mode, guard, bach_app=None, allowed_tools=None, agent_operations=None):
        """One private invocation; never reuse a global CLI conversation.

        Codex remains denied until its complete tool/config isolation is
        verified. This method does not change any installed CLI settings.
        """
        if self.cli_name != "claude":
            raise RuntimeError("Privater Werkzeugtransport für dieses CLI-Backend fehlt")
        from hub._services.chat.worker_tool_bridge import WorkerToolBridge
        guard()
        relay = WorkerToolBridge(binding, mode=mode, guard=guard, bach_app=bach_app,
                                 default_model=lambda: model or self.default_model,
                                 allowed_tools=allowed_tools, agent_operations=agent_operations)
        relay.__enter__()
        try:
            environment = relay.private_environment()
            response = await self._run_cli(self._messages_to_prompt(messages), model=model,
                                            worker_environment=environment, worker_guard=guard)
            # Child stderr/output is untrusted and may contain its environment.
            def redact(value):
                if isinstance(value, str):
                    return value.replace(environment["BACH_WORKER_TOOL_TOKEN"], "[redacted]")
                if isinstance(value, dict):
                    return {key: redact(item) for key, item in value.items()}
                return value
            return self._cli_result(redact(response))
        except Exception:
            raise RuntimeError("Privater CLI-Aufruf konnte nicht bestätigt werden") from None
        finally:
            await self._await_cli_terminal(asyncio.create_task(asyncio.to_thread(relay.close)))

    @staticmethod
    async def _await_cli_terminal(future):
        """Cancellation cannot manufacture a physical process/RPC exit."""
        cancelled = None
        while True:
            try:
                result = await asyncio.shield(future)
                break
            except asyncio.CancelledError as exc:
                if future.cancelled():
                    raise RuntimeError("Physisches Prozessende konnte nicht bestätigt werden") from None
                cancelled = exc
        if cancelled is not None:
            raise cancelled
        return result

    def _bound_claude_command(self, model):
        # Current primary contract: code.claude.com/docs/en/cli-reference and
        # /mcp (explicit MCP config, ${VAR} env expansion, builtin tool removal).
        script = Path(__file__).resolve().parents[1] / "chat" / "worker_tool_mcp.py"
        variables = ("BACH_WORKER_TOOL_URL", "BACH_WORKER_TOOL_TOKEN",
                     "BACH_WORKER_TOOL_GENERATION", "BACH_WORKER_TOOL_TASK_ID")
        config = {"mcpServers": {"bach_worker": {
            "type": "stdio", "command": sys.executable,
            "args": ["-X", "utf8", str(script)],
            "env": {key: "${" + key + "}" for key in variables},
        }}}
        cmd = [self.cli_path, "-p", "--output-format", "text", "--model", model,
               "--tools", "", "--strict-mcp-config", "--mcp-config",
               json.dumps(config, ensure_ascii=False), "--no-session-persistence",
               "--setting-sources", "", "--settings",
               json.dumps({"disableAllHooks": True, "enabledPlugins": {}}),
               "--disable-slash-commands", "--no-chrome",
               "--allowedTools", "mcp__bach_worker__*"]
        # --bare would discard the selected subscription OAuth login and
        # require API credentials. Keep the account; omit discovered settings
        # and prohibit their hooks/plugins plus CLI builtins instead.
        if self.max_turns > 0:
            cmd += ["--max-turns", str(self.max_turns)]
        return cmd

    def _messages_to_prompt(self, messages: list) -> str:
        parts = []
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")
            if not content:
                continue
            if role == "system":
                parts.append(f"[System]\n{content}")
            elif role == "user":
                parts.append(content)
            elif role == "assistant":
                parts.append(f"[Vorherige Antwort]\n{content}")
        return "\n\n".join(parts)

    async def _run_cli(self, prompt: str, model: str = None, *,
                       worker_environment=None, worker_guard=None) -> str | dict[str, str]:
        model = model or self.default_model
        preset = self.KNOWN_CLIS.get(self.cli_name, self.KNOWN_CLIS["claude"])

        cmd = []
        for part in preset["cmd_template"]:
            cmd.append(part.replace("{path}", self.cli_path).replace("{model}", model))

        if self.max_turns > 0 and self.cli_name == "claude":
            cmd += ["--max-turns", str(self.max_turns)]

        if self._session_active and preset.get("continue_flag"):
            cmd.append(preset["continue_flag"])

        if self.cli_name == "claude":
            if self.permission_mode == "full":
                cmd.append("--dangerously-skip-permissions")
            else:
                cmd += ["--allowedTools", self.allowed_tools]

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        if worker_environment is not None:
            if self.cli_name != "claude" or not callable(worker_guard):
                raise RuntimeError("Privater Werkzeugtransport ist nicht verifizierbar")
            cmd = self._bound_claude_command(model)
            env.update(worker_environment)
        creation_flags = 0x08000000 if sys.platform == "win32" else 0

        loop = asyncio.get_event_loop()
        def invoke():
            if worker_environment is not None:
                worker_guard()
            return self._run_subprocess(cmd, prompt, env, creation_flags)
        future = loop.run_in_executor(None, invoke)
        response = await self._await_cli_terminal(future)

        if worker_environment is None and isinstance(response, str) and response and not response.startswith("Fehler:"):
            self._session_active = True

        return response

    def _run_subprocess(
        self, cmd: list, prompt: str, env: dict, creation_flags: int
    ) -> str | dict[str, str]:
        """Run a CLI with bounded, cross-platform pipe monitoring.

        ``select`` cannot reliably monitor subprocess pipes on Windows.  The
        pipe readers therefore run in daemon threads while this thread polls
        their event queue and the process.  A blocked reader can never hold
        the timeout loop hostage; killing the process and bounded waits then
        close the failure path with the output collected so far.
        """
        proc = None
        private_worker = bool(env.get("BACH_WORKER_TOOL_GENERATION"))
        if private_worker and sys.platform == "win32":
            return {"content": "", "error": "Privater CLI-Worker benötigt verifizierten Prozessgruppenschutz; Windows noch nicht abgenommen"}
        stdout_data: list[bytes] = []
        stderr_data: list[bytes] = []
        events: queue.Queue = queue.Queue()
        reader_threads: list[threading.Thread] = []
        writer_threads: list[threading.Thread] = []
        wait_thread: threading.Thread | None = None

        stdout_done = False
        stderr_done = False
        process_returncode: int | None = None
        output_error: BaseException | None = None
        input_error: BaseException | None = None
        process_wait_error: BaseException | None = None
        process_wait_started = False
        process_wait_deadline: float | None = None
        stream_drain_deadline: float | None = None
        stopped = False

        try:
            inactivity_timeout = float(self.timeout)
        except (TypeError, ValueError):
            inactivity_timeout = 300.0
        if not inactivity_timeout > 0:
            inactivity_timeout = 300.0

        def as_bytes(chunk: object) -> bytes:
            if isinstance(chunk, bytes):
                return chunk
            if isinstance(chunk, bytearray):
                return bytes(chunk)
            return str(chunk).encode("utf-8", errors="replace")

        def read_stream(name: str, stream) -> None:
            if stream is None:
                events.put((name, "eof", None))
                return
            try:
                read1 = getattr(stream, "read1", None)
                while True:
                    # BufferedReader.read1 returns available data without
                    # waiting for the complete 4096-byte request.  The
                    # fallback remains isolated in this reader thread for
                    # simple test doubles and non-buffered streams.
                    chunk = (
                        read1(4096)
                        if callable(read1)
                        else stream.read(4096)
                    )
                    if not chunk:
                        break
                    events.put((name, "data", as_bytes(chunk)))
            except Exception as exc:  # pipe implementations vary by platform
                events.put((name, "error", exc))
            finally:
                events.put((name, "eof", None))

        def write_stdin(stream) -> None:
            try:
                stream.write(prompt.encode("utf-8"))
                stream.close()
            except Exception as exc:
                events.put(("stdin", "error", exc))
            else:
                events.put(("stdin", "done", None))

        def wait_for_process() -> None:
            try:
                returncode = proc.wait(timeout=10)
            except subprocess.TimeoutExpired as exc:
                events.put(("process", "timeout", exc))
            except Exception as exc:
                events.put(("process", "error", exc))
            else:
                events.put(("process", "done", returncode))

        def close_stream(stream) -> None:
            if stream is None:
                return

            def close_in_background() -> None:
                try:
                    stream.close()
                except Exception:
                    pass

            # Pipe close can itself block on some platforms.  It is cleanup
            # only, so never let it hold the caller's timeout path hostage.
            threading.Thread(
                target=close_in_background,
                name="bach-cli-pipe-closer",
                daemon=True,
            ).start()

        def stop_process() -> None:
            """Kill once, reap with bounded waits, and unblock stdin."""
            nonlocal stopped
            if stopped or proc is None:
                return
            stopped = True
            if private_worker:
                # A bounded kill attempt is not terminal evidence. This
                # invocation owns a new POSIX session and must settle both
                # the CLI and its MCP descendants before releasing the run.
                settle_private_process_group()
                close_stream(getattr(proc, "stdin", None))
                return
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
            # A writer thread may still be blocked in write(); closing stdin
            # is best-effort and deliberately happens before the bounded reap.
            close_stream(getattr(proc, "stdin", None))
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=1)
                except Exception:
                    pass
            except Exception:
                pass

        def settle_private_process_group() -> None:
            import signal
            while True:
                group_alive = True
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    group_alive = False
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1)
                except Exception:
                    pass
                try:
                    os.killpg(proc.pid, 0)
                    group_alive = True
                except ProcessLookupError:
                    group_alive = False
                except OSError:
                    group_alive = True
                try:
                    parent_exited = proc.poll() is not None
                except Exception:
                    parent_exited = False
                if parent_exited and not group_alive:
                    return
                time.sleep(.05)

        def consume_events() -> None:
            nonlocal stdout_done, stderr_done, process_returncode
            nonlocal output_error, input_error, process_wait_error
            nonlocal stream_drain_deadline, last_activity
            while True:
                try:
                    name, kind, payload = events.get_nowait()
                except queue.Empty:
                    return
                if name == "stdout":
                    if kind == "data":
                        stdout_data.append(payload)
                        last_activity = time.monotonic()
                    elif kind == "error" and output_error is None:
                        output_error = payload
                    elif kind == "eof":
                        stdout_done = True
                elif name == "stderr":
                    if kind == "data":
                        stderr_data.append(payload)
                    elif kind == "eof":
                        stderr_done = True
                elif name == "stdin" and kind == "error" and input_error is None:
                    input_error = payload
                elif name == "process":
                    if kind == "done":
                        process_returncode = payload
                        stream_drain_deadline = time.monotonic() + 1.0
                    elif kind == "timeout" and process_wait_error is None:
                        process_wait_error = payload
                    elif kind == "error" and process_wait_error is None:
                        process_wait_error = payload

        def partial_output() -> str:
            return b"".join(stdout_data).decode("utf-8", errors="replace").strip()

        def stderr_output() -> str:
            return b"".join(stderr_data).decode("utf-8", errors="replace").strip()

        def failure(message: str) -> dict[str, str]:
            detail = stderr_output()[:1000]
            error = f"{message}. {detail}" if detail else message
            return {"content": partial_output(), "error": error}

        def error_message(prefix: str, exc: BaseException) -> str:
            if isinstance(exc, BrokenPipeError) or getattr(exc, "errno", None) == errno.EPIPE:
                return "Broken pipe"
            detail = f"{type(exc).__name__}: {exc}".rstrip(": ")
            return f"{prefix}: {detail}"

        def abort(message: str) -> dict[str, str]:
            stop_process()
            drain_deadline = time.monotonic() + 0.25
            while time.monotonic() < drain_deadline:
                consume_events()
                if stdout_done and stderr_done:
                    break
                time.sleep(0.01)
            consume_events()
            result = failure(message)
            close_stream(getattr(proc, "stdout", None))
            close_stream(getattr(proc, "stderr", None))
            for thread in reader_threads + writer_threads:
                thread.join(timeout=0.05)
            if wait_thread is not None:
                wait_thread.join(timeout=0.05)
            return result

        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env, cwd=self.cwd,
                creationflags=creation_flags,
                **({"start_new_session": True} if private_worker else {}),
            )
        except FileNotFoundError:
            return {
                "content": "",
                "error": f"CLI '{cmd[0]}' nicht gefunden. Installieren?",
            }
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}".rstrip(": ")
            return {"content": "", "error": f"CLI-Fehler: {detail}"}

        try:
            for name, stream in (
                ("stdout", getattr(proc, "stdout", None)),
                ("stderr", getattr(proc, "stderr", None)),
            ):
                thread = threading.Thread(
                    target=read_stream,
                    args=(name, stream),
                    name=f"bach-cli-{name}-reader",
                    daemon=True,
                )
                thread.start()
                reader_threads.append(thread)

            last_activity = time.monotonic()
            initial_returncode = proc.poll()
            if initial_returncode is not None:
                process_returncode = initial_returncode
                stream_drain_deadline = time.monotonic() + 1.0
            elif getattr(proc, "stdin", None) is not None:
                thread = threading.Thread(
                    target=write_stdin,
                    args=(proc.stdin,),
                    name="bach-cli-stdin-writer",
                    daemon=True,
                )
                thread.start()
                writer_threads.append(thread)

            while True:
                consume_events()
                now = time.monotonic()

                if output_error is not None:
                    return abort(error_message("CLI-Ausgabe fehlgeschlagen", output_error))
                if input_error is not None:
                    return abort(error_message("CLI-Eingabe fehlgeschlagen", input_error))
                if process_wait_error is not None:
                    if isinstance(process_wait_error, subprocess.TimeoutExpired):
                        return abort("Timeout")
                    return abort(error_message("CLI-Wait fehlgeschlagen", process_wait_error))

                if process_returncode is None:
                    observed_returncode = proc.poll()
                    if observed_returncode is not None:
                        process_returncode = observed_returncode
                        stream_drain_deadline = now + 1.0

                if (
                    stdout_done
                    and process_returncode is None
                    and not process_wait_started
                ):
                    process_wait_started = True
                    process_wait_deadline = now + 10.0
                    wait_thread = threading.Thread(
                        target=wait_for_process,
                        name="bach-cli-process-waiter",
                        daemon=True,
                    )
                    wait_thread.start()

                if process_returncode is None and not stdout_done:
                    if now - last_activity >= inactivity_timeout:
                        return abort("Inaktivitäts-Timeout")
                elif process_returncode is not None:
                    if stream_drain_deadline is None:
                        stream_drain_deadline = now + 1.0
                    if (stdout_done and stderr_done) or now >= stream_drain_deadline:
                        break
                elif process_wait_deadline is not None and now >= process_wait_deadline:
                    return abort("Timeout")

                time.sleep(0.01)

            consume_events()
            if process_returncode != 0:
                result: str | dict[str, str] = failure(
                    f"CLI exit {process_returncode}"
                )
            else:
                result_text = partial_output()
                result = result_text if result_text else failure("Leere Antwort")

            close_stream(getattr(proc, "stdin", None))
            close_stream(getattr(proc, "stdout", None))
            close_stream(getattr(proc, "stderr", None))
            for thread in reader_threads + writer_threads:
                thread.join(timeout=0.05)
            if wait_thread is not None:
                wait_thread.join(timeout=0.05)
            return result

        finally:
            if private_worker:
                settle_private_process_group()

    def list_models(self) -> list[str]:
        preset = self.KNOWN_CLIS.get(self.cli_name, {})
        return preset.get("models", [self.default_model])

    def get_default_model(self) -> str:
        return self.default_model

    def availability(
        self,
        model: str | None = None,
        timeout: float = 1.5,
    ) -> tuple[bool, str]:
        del model
        cli_path = str(self.cli_path or "").strip()
        resolved_path = cli_path if Path(cli_path).is_file() else shutil.which(cli_path)
        if not cli_path or not resolved_path:
            return False, "nicht gefunden"

        readiness_args = self.KNOWN_CLIS.get(self.cli_name, {}).get("readiness_args")
        if not readiness_args:
            return False, "Prüfung nicht unterstützt"

        try:
            probe_timeout = max(0.1, float(timeout))
        except (TypeError, ValueError):
            return False, "Prüfung fehlgeschlagen"

        creation_flags = 0x08000000 if sys.platform == "win32" else 0
        try:
            result = subprocess.run(
                [str(resolved_path), *readiness_args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=probe_timeout,
                check=False,
                creationflags=creation_flags,
            )
        except subprocess.TimeoutExpired:
            return False, "Prüfung Zeitüberschreitung"
        except OSError:
            return False, "nicht ausführbar"

        if result.returncode != 0:
            return False, "Anmeldung nicht bestätigt"
        return True, "bereit"

    def reset_session(self):
        self._session_active = False


def backend_identifier(backend: ModelBackend) -> str:
    """Stable Control-API key for a concrete backend instance."""
    if getattr(backend, "backend_id", "") == "mlx-qwen":
        from hub._services.llm.ocean_mlx_backend import OceanMLXBackend
        if isinstance(backend, OceanMLXBackend):
            return "mlx-qwen"
    if isinstance(backend, LMStudioBackend):
        return "lmstudio"
    if isinstance(backend, OpenRouterBackend):
        return "openrouter"
    if isinstance(backend, HermesBackend):
        return "hermes"
    if isinstance(backend, OllamaBackend):
        return "ollama"
    if isinstance(backend, CLIBackend):
        return backend.cli_name if backend.cli_name in {"claude", "codex"} else ""
    if isinstance(backend, AnthropicBackend):
        return "claude-api"
    if isinstance(backend, OpenAIBackend):
        return "openai"
    return ""


def create_backend(config: dict) -> ModelBackend:
    """Factory: Backend aus Config-Dict erzeugen.

    config = {
        'type': 'ollama' | 'lmstudio' | 'hermes' | 'openrouter' | 'openai' | 'anthropic' | 'claude-cli' | 'codex-cli',
        'base_url': '...',       # optional (API backends)
        'api_key': '...',        # optional (API backends)
        'cli_path': '...',       # optional (CLI backends)
        'default_model': '...',  # optional
        'permission_mode': '...',  # optional (CLI backends: restricted/full)
        'free_only': True,         # optional OpenRouter free-catalog guard
        'run_id': '...',           # optional (openrouter free: pins one free model per run)
    }
    """
    backend_type = config.get("type", "ollama").lower()

    if backend_type == "mlx-qwen":
        from hub._services.llm.ocean_mlx_backend import MODEL, OceanMLXBackend
        return OceanMLXBackend(model_store=config["model_store"], default_model=config.get("default_model", MODEL),
                               num_ctx=config.get("num_ctx", 4096), max_new_tokens=config.get("max_new_tokens", 256),
                               timeout_seconds=config.get("timeout_seconds", 600))
    if backend_type == "ollama":
        default_model = config.get("default_model", "qwen3.8:27b-mlx")
        effective_num_ctx = config.get("num_ctx")
        if effective_num_ctx is None and config.get("use_catalog_defaults"):
            from hub._services.llm.model_tuning_resolver import resolve_effective_num_ctx

            resolved = resolve_effective_num_ctx(
                default_model,
                slot_override=config.get("slot_override"),
                ollama_config_path=Path(config["ollama_config_path"]) if config.get("ollama_config_path") else None,
                reserve_policy=config.get("reserve_policy"),
                host_ram_gib=config.get("host_ram_gib"),
            )
            effective_num_ctx = resolved["num_ctx"]
        return OllamaBackend(
            base_url=config.get("base_url", "http://localhost:11434"),
            default_model=default_model,
            num_ctx=effective_num_ctx,
            request_timeout=config.get("timeout_seconds"),
        )
    elif backend_type in ("lmstudio", "lm-studio", "lm_studio"):
        return LMStudioBackend(
            base_url=config.get("base_url", "http://localhost:1234/v1"),
            api_key=config.get("api_key", "lm-studio"),
            default_model=config.get("default_model", "auto"),
        )
    elif backend_type in ("openrouter", "openrouter-api", "open-router"):
        # Older direct configs used "openrouter" as a Hermes alias. Preserve
        # that behavior unless the profile selects a free router/variant or
        # the provider preset explicitly enables free-only mode.
        default_model = config.get("default_model")
        # Dynamic worker slots persist their selected model, not the provider
        # preset's private ``free_only`` flag. Treat OpenRouter's explicit
        # ``:free`` variant as the safe backend too, while retaining the legacy
        # Hermes alias for existing model IDs and configurations.
        free_variant = (
            isinstance(default_model, str)
            and (default_model.strip() == "openrouter/free" or default_model.strip().endswith(":free"))
        )
        backend_class = (
            OpenRouterBackend
            if config.get("free_only") is True or free_variant
            else HermesBackend
        )
        if not default_model and backend_class is OpenRouterBackend:
            default_model = "openrouter/free"
        if backend_class is OpenRouterBackend:
            return OpenRouterBackend(
                base_url=config.get("base_url", "https://openrouter.ai/api/v1"),
                api_key=config.get("api_key", ""),
                default_model=default_model,
                run_id=config.get("run_id"),
            )
        return HermesBackend(
            base_url=config.get("base_url", "https://openrouter.ai/api/v1"),
            api_key=config.get("api_key", ""),
            default_model=default_model or "nousresearch/hermes-3-llama-3.1-8b",
        )
    elif backend_type in ("hermes", "hermes-agent", "nous-hermes"):
        return HermesBackend(
            base_url=config.get("base_url", "https://openrouter.ai/api/v1"),
            api_key=config.get("api_key", ""),
            default_model=config.get("default_model", "nousresearch/hermes-3-llama-3.1-8b"),
        )
    elif backend_type in ("openai", "openai_compat", "openai-api"):
        return OpenAIBackend(
            base_url=config.get("base_url", "https://api.openai.com/v1"),
            api_key=config.get("api_key", ""),
            default_model=config.get("default_model", "gpt-4o"),
        )
    elif backend_type in ("anthropic", "claude-api"):
        return AnthropicBackend(
            api_key=config.get("api_key", ""),
            default_model=config.get("default_model", "claude-sonnet-4-6"),
        )
    elif backend_type in ("claude", "claude-cli"):
        return CLIBackend(
            cli_name="claude",
            cli_path=config.get("cli_path", ""),
            default_model=config.get("default_model", "sonnet"),
            cwd=config.get("cwd", ""),
            permission_mode=config.get("permission_mode", "restricted"),
            allowed_tools=config.get("allowed_tools",
                                     "Read,Grep,Glob,Bash,WebFetch,WebSearch"),
            max_turns=int(config.get("max_turns", 30)),
        )
    elif backend_type in ("codex", "codex-cli"):
        return CLIBackend(
            cli_name="codex",
            cli_path=config.get("cli_path", ""),
            default_model=config.get("default_model", "o4-mini"),
            cwd=config.get("cwd", ""),
        )
    else:
        raise ValueError(f"Unbekannter Backend-Typ: {backend_type}")
