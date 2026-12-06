# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Truthful result handling for local Ollama chat responses."""

import asyncio
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

SYSTEM_ROOT = Path(__file__).parent.parent
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from hub._services.llm.model_backend import (  # noqa: E402
    AnthropicBackend,
    CLIBackend,
    LMStudioBackend,
    HermesBackend,
    ModelBackend,
    OpenRouterBackend,
    OllamaEmptyResponseError,
    OllamaBackend,
    OllamaModelCatalogUnavailable,
    OpenAIBackend,
    backend_identifier,
    create_backend,
)
from hub import compute_lock as _staged_compute_lock  # noqa: E402
from hub._services.chat.chat_runtime import ChatRuntime as _StagedChatRuntime  # noqa: E402
from hub._services.chat.host_inference_gate import HostInferenceGate as _StagedHostInferenceGate  # noqa: E402
from hub._services.llm import model_backend as _staged_backend  # noqa: E402


class _FakeResponse:
    def __init__(self, payload, status_code=200, headers=None):
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
            response = httpx.Response(self.status_code, request=request, headers=self.headers, json=self.payload if isinstance(self.payload, dict) else None)
            raise httpx.HTTPStatusError("HTTP error", request=request, response=response)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def aiter_lines(self):
        yield json.dumps({**self.payload, "done": True})

    async def aiter_bytes(self, chunk_size=4096):
        yield json.dumps(self.payload).encode()

    def json(self):
        return self.payload


class _FakeClient:
    def __init__(self, response, requests=None):
        self.response = response
        self.requests = requests

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def stream(self, *_args, **kwargs):
        if self.requests is not None:
            self.requests.append(kwargs)
        if isinstance(self.response, list):
            return self.response.pop(0)
        return self.response

    async def post(self, *_args, **kwargs):
        if self.requests is not None:
            self.requests.append(kwargs)
        if isinstance(self.response, list):
            return self.response.pop(0)
        return self.response


class _CliPipe:
    def __init__(self, data=b"", write_error=None):
        self.data = data
        self.write_error = write_error
        self._read = False

    def write(self, data):
        if self.write_error is not None:
            raise self.write_error
        return len(data)

    def close(self):
        pass

    def read(self, _size=-1):
        if self._read:
            return b""
        self._read = True
        return self.data


class _BlockingCliPipe(_CliPipe):
    def __init__(self, data=b""):
        super().__init__(data)
        self.started = threading.Event()
        self.released = threading.Event()

    def read(self, _size=-1):
        if self.data and not self._read:
            self._read = True
            return self.data
        self.started.set()
        self.released.wait(2)
        return b""


class _CloseUnblocksCliPipe(_BlockingCliPipe):
    def __init__(self):
        super().__init__()
        self.close_started = threading.Event()

    def close(self):
        self.close_started.set()
        self.released.set()


class _BlockingCloseCliPipe(_CliPipe):
    def __init__(self, data=b""):
        super().__init__(data)
        self.close_started = threading.Event()
        self.release_close = threading.Event()

    def close(self):
        self.close_started.set()
        self.release_close.wait(2)


class _CliProcess:
    def __init__(
        self,
        *,
        returncode=0,
        stdout=b"",
        stderr=b"",
        stdin_error=None,
        wait_error=None,
    ):
        self.stdin = _CliPipe(write_error=stdin_error)
        self.stdout = _CliPipe(stdout)
        self.stderr = _CliPipe(stderr)
        self.returncode = returncode
        self.wait_error = wait_error
        self.killed = False
        self.wait_calls = []

    def poll(self):
        return None

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self.wait_error is not None:
            raise self.wait_error
        return self.returncode

    def kill(self):
        self.killed = True


class _BlockingCliProcess(_CliProcess):
    def __init__(self, stdout=b""):
        super().__init__()
        self.stdout = _BlockingCliPipe(stdout)

    def kill(self):
        super().kill()
        self.stdout.released.set()


class _ExitedWithOpenStdoutProcess(_CliProcess):
    def __init__(self):
        super().__init__(returncode=0)
        self.stdout = _CloseUnblocksCliPipe()

    def poll(self):
        return self.returncode
def _run_chat(monkeypatch, payload, status_code=200):
    response = _FakeResponse(payload, status_code)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: _FakeClient(response))
    backend = OllamaBackend(default_model="qwen3:4b")
    return asyncio.run(backend.chat([{"role": "user", "content": "Hallo"}]))


def test_ollama_chat_returns_nonempty_content(monkeypatch):
    result = _run_chat(monkeypatch, {"message": {"content": "Antwort"}})
    assert result["content"] == "Antwort"


def test_ollama_model_catalog_maps_transport_failure_to_safe_closed_reason(monkeypatch):
    def offline(*_args, **_kwargs):
        raise httpx.ConnectError("private endpoint and credential detail")

    monkeypatch.setattr(httpx, "get", offline)
    with pytest.raises(OllamaModelCatalogUnavailable) as error:
        OllamaBackend(default_model="test-model").list_models()

    assert error.value.reason_code == "provider_unavailable"
    assert str(error.value) == "Ollama ist derzeit nicht erreichbar."
    assert "private" not in str(error.value)


def test_ollama_model_catalog_keeps_a_real_empty_list_as_success(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"models": []}

    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: Response())
    assert OllamaBackend(default_model="test-model").list_models() == []


def test_ollama_chat_hides_disabled_thinking(monkeypatch):
    response = _FakeResponse({"message": {"content": "interner Text\n</think>\n\nOK"}})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: _FakeClient(response))
    backend = OllamaBackend(default_model="qwen3:4b")

    result = asyncio.run(
        backend.chat([{"role": "user", "content": "Hallo"}], think=False)
    )

    assert result["content"] == "OK"


@pytest.mark.parametrize("use_override", [False, True])
def test_glm_cloud_rejects_disabled_thinking_before_http(monkeypatch, use_override):
    def fail_client(**_kwargs):
        pytest.fail("GLM think=false must not reach Ollama")

    monkeypatch.setattr(httpx, "AsyncClient", fail_client)
    backend = OllamaBackend(
        default_model="qwen3:4b" if use_override else "glm-5.3:cloud"
    )
    selected = "glm-5.3:cloud" if use_override else None

    with pytest.raises(RuntimeError, match="benötigt think=true"):
        asyncio.run(
            backend.chat([{"role": "user", "content": "CLOUD_OK"}],
                         think=False, model=selected)
        )


@pytest.mark.parametrize("invalid_think", [0, 1, None, "invalid", "high"])
def test_glm_cloud_rejects_unverified_thinking_values_before_http(
    monkeypatch, invalid_think
):
    def fail_client(**_kwargs):
        pytest.fail("Unverified GLM think value must not reach Ollama")

    monkeypatch.setattr(httpx, "AsyncClient", fail_client)
    backend = OllamaBackend(default_model="glm-5.3:cloud")

    with pytest.raises(RuntimeError, match="think=true"):
        asyncio.run(
            backend.chat(
                [{"role": "user", "content": "CLOUD_OK"}], think=invalid_think
            )
        )


def test_glm_cloud_thinking_enabled_keeps_separate_answer(monkeypatch):
    requests = []
    response = _FakeResponse({"message": {
        "role": "assistant",
        "content": "CLOUD_OK",
        "thinking": "interner Überlegungstext",
    }})
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **_kwargs: _FakeClient(response, requests)
    )
    backend = OllamaBackend(default_model="glm-5.3:cloud")

    result = asyncio.run(
        backend.chat([{"role": "user", "content": "CLOUD_OK"}], think=True)
    )

    assert requests[0]["json"]["model"] == "glm-5.3:cloud"
    assert requests[0]["json"]["think"] is True
    assert result["content"] == "CLOUD_OK"


def test_kimi_cloud_disabled_thinking_remains_allowed(monkeypatch):
    requests = []
    response = _FakeResponse({"message": {"content": "CLOUD_OK"}})
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **_kwargs: _FakeClient(response, requests)
    )
    backend = OllamaBackend(default_model="kimi-k3:cloud")

    result = asyncio.run(
        backend.chat([{"role": "user", "content": "CLOUD_OK"}], think=False)
    )

    assert requests[0]["json"]["think"] is False
    assert result["content"] == "CLOUD_OK"


@pytest.mark.parametrize("payload", [
    {"message": {"content": ""}},
    {"status": "ok"},
])
def test_ollama_chat_rejects_empty_success(monkeypatch, payload):
    with pytest.raises(RuntimeError, match="leere Antwort"):
        _run_chat(monkeypatch, payload)


def test_ollama_load_request_returns_empty_success(monkeypatch):
    response = _FakeResponse({"message": {"role": "assistant", "content": ""},
                              "done_reason": "load"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: _FakeClient(response))
    backend = OllamaBackend(default_model="qwen3:4b")

    result = asyncio.run(backend.chat([], think=False))

    assert result["content"] == ""
    assert result["model"] == "qwen3:4b"


def test_ollama_load_reason_with_messages_stays_empty_answer(monkeypatch):
    with pytest.raises(RuntimeError, match="leere Antwort"):
        _run_chat(monkeypatch, {"message": {"content": ""}, "done_reason": "load"})


def test_ollama_completed_empty_reply_carries_typed_safe_diagnostic(monkeypatch, caplog):
    payload = {"message": {"content": ""}, "done_reason": "stop",
               "eval_count": 317, "prompt_eval_count": 82}

    with (caplog.at_level("WARNING", logger="hub._services.llm.model_backend"),
          pytest.raises(OllamaEmptyResponseError) as caught):
        _run_chat(monkeypatch, payload)

    assert str(caught.value) == "Ollama lieferte eine leere Antwort"
    assert caught.value.provider_failure == {
        "provider": "ollama", "kind": "empty_completed_reply",
        "done_reason": "stop", "eval_count": 317, "prompt_eval_count": 82,
        "thinking_present": False, "thinking_chars": 0, "chunk_count": 1,
        "num_ctx": 4096, "think_flag": True,
    }
    assert not hasattr(caught.value, "backend_error")
    assert not hasattr(caught.value, "reason_code")
    assert not hasattr(caught.value, "transient_failure")
    assert _empty_ollama_diagnostic(caplog)["done_reason"] == "stop"


def _empty_ollama_diagnostic(caplog):
    records = [record.getMessage() for record in caplog.records
               if record.getMessage().startswith("ollama_empty_response ")]
    assert len(records) == 1
    return json.loads(records[0].removeprefix("ollama_empty_response "))


def test_ollama_thinking_only_done_logs_counts_without_thoughts(monkeypatch, caplog):
    monkeypatch.delenv("OLLAMA_NUM_CTX", raising=False)
    secret = "PRIVATE_THINKING_TEXT_DO_NOT_LOG"
    payload = {"model": "gemma4:e2b", "message": {"thinking": secret},
               "done_reason": "stop", "eval_count": 317, "prompt_eval_count": 82}

    with caplog.at_level("WARNING", logger="hub._services.llm.model_backend"):
        with pytest.raises(RuntimeError, match="Ollama lieferte eine leere Antwort"):
            _run_chat(monkeypatch, payload)

    diagnostic = _empty_ollama_diagnostic(caplog)
    assert diagnostic == {"done_reason": "stop", "eval_count": 317,
                          "prompt_eval_count": 82, "thinking_present": True,
                          "thinking_chars": len(secret), "chunk_count": 1,
                          "num_ctx": 4096, "think_flag": True}
    assert secret not in caplog.text


def test_ollama_length_done_stays_empty_and_reports_bounded_reason(monkeypatch, caplog):
    payload = {"message": {"content": ""}, "done_reason": "length",
               "eval_count": 4096, "prompt_eval_count": 500}

    with caplog.at_level("WARNING", logger="hub._services.llm.model_backend"):
        with pytest.raises(RuntimeError, match="leere Antwort"):
            _run_chat(monkeypatch, payload)

    diagnostic = _empty_ollama_diagnostic(caplog)
    assert diagnostic["done_reason"] == "length"
    assert diagnostic["eval_count"] == 4096
    assert diagnostic["thinking_present"] is False
    assert diagnostic["chunk_count"] == 1


def test_ollama_empty_diagnostic_never_echoes_untrusted_metadata(monkeypatch, caplog):
    payload = {"message": {"thinking": "PRIVATE_THOUGHT_DO_NOT_LOG"},
               "done_reason": "PRIVATE_REASON_DO_NOT_LOG",
               "eval_count": "PRIVATE_COUNT_DO_NOT_LOG", "prompt_eval_count": True}

    with caplog.at_level("WARNING", logger="hub._services.llm.model_backend"):
        with pytest.raises(OllamaEmptyResponseError, match="leere Antwort") as caught:
            _run_chat(monkeypatch, payload)

    diagnostic = _empty_ollama_diagnostic(caplog)
    assert diagnostic["done_reason"] == "unknown"
    assert diagnostic["eval_count"] is None
    assert diagnostic["prompt_eval_count"] is None
    assert caught.value.provider_failure["done_reason"] == "unknown"
    assert caught.value.provider_failure["eval_count"] is None
    assert caught.value.provider_failure["prompt_eval_count"] is None
    assert all(secret not in caplog.text for secret in (
        "PRIVATE_THOUGHT_DO_NOT_LOG", "PRIVATE_REASON_DO_NOT_LOG",
        "PRIVATE_COUNT_DO_NOT_LOG"))
    assert all(secret not in repr(caught.value.provider_failure) for secret in (
        "PRIVATE_THOUGHT_DO_NOT_LOG", "PRIVATE_REASON_DO_NOT_LOG",
        "PRIVATE_COUNT_DO_NOT_LOG"))


def test_ollama_chat_propagates_api_error(monkeypatch):
    result = _run_chat(monkeypatch, {"error": "Modell fehlt PRIVATE_PROVIDER_BODY"})
    assert result["backend_error"]["kind"] == "provider_error"
    assert not result["content"]
    assert "PRIVATE_PROVIDER_BODY" not in json.dumps(result)


def test_ollama_chat_propagates_http_error(monkeypatch):
    result = _run_chat(monkeypatch, {"error": "not found"}, status_code=404)
    assert "HTTPStatusError" in result["error"]
    assert not result["content"]


def test_ollama_chat_bounds_context_in_request(monkeypatch):
    requests = []
    response = _FakeResponse({"message": {"content": "Antwort"}})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: _FakeClient(response, requests))

    backend = OllamaBackend(default_model="qwen3:4b", num_ctx=8192)
    asyncio.run(backend.chat([{"role": "user", "content": "Hallo"}]))

    assert requests[0]["json"]["options"] == {"num_ctx": 8192}
    assert requests[0]["json"]["stream"] is True


def test_ollama_context_defaults_to_bounded_environment_value(monkeypatch):
    monkeypatch.delenv("OLLAMA_NUM_CTX", raising=False)
    assert OllamaBackend().num_ctx == 4096
    assert OllamaBackend().get_context_limit() == 4096

    monkeypatch.setenv("OLLAMA_NUM_CTX", "6144")
    assert OllamaBackend().num_ctx == 6144
    assert OllamaBackend().get_context_limit() == 6144


def test_ollama_context_limit_uses_explicit_configuration():
    assert OllamaBackend(num_ctx=8192).get_context_limit() == 8192


def test_ollama_timeout_is_configurable(monkeypatch):
    monkeypatch.delenv("OLLAMA_TIMEOUT_SECONDS", raising=False)
    assert OllamaBackend().request_timeout == 600

    monkeypatch.setenv("OLLAMA_TIMEOUT_SECONDS", "45.5")
    assert OllamaBackend().request_timeout == 45.5


@pytest.mark.parametrize("num_ctx", ["kein-wert", 0, 262145])
def test_ollama_context_rejects_invalid_values(num_ctx):
    with pytest.raises(ValueError, match="num_ctx"):
        OllamaBackend(num_ctx=num_ctx)


@pytest.mark.parametrize("timeout", ["kein-wert", 0, 3601])
def test_ollama_timeout_rejects_invalid_values(timeout):
    with pytest.raises(ValueError, match="request_timeout"):
        OllamaBackend(request_timeout=timeout)


def test_ollama_timeout_has_clear_error(monkeypatch):
    class _TimeoutClient(_FakeClient):
        def stream(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: _TimeoutClient(None))
    backend = OllamaBackend(request_timeout=12)

    result = asyncio.run(backend.chat([{"role": "user", "content": "Hallo"}], think=False))
    assert "ReadTimeout" in result["error"]
    assert not result["content"]


def test_ollama_availability_requires_reachable_selected_model(monkeypatch):
    response = _FakeResponse({"models": [{"name": "qwen3:4b"}]})
    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: response)
    backend = OllamaBackend(default_model="qwen3:4b")

    assert backend.availability() == (True, "bereit")

    available, status = backend.availability(model="anderes:latest")
    assert available is False
    assert status == "Modell fehlt: anderes:latest"


def test_ollama_availability_reports_unreachable_without_raising(monkeypatch):
    request = httpx.Request("GET", "http://127.0.0.1:11434/api/tags")

    def fail(*_args, **_kwargs):
        raise httpx.ConnectError("offline", request=request)

    monkeypatch.setattr(httpx, "get", fail)

    assert OllamaBackend().availability() == (False, "nicht erreichbar")


def test_configured_api_and_cli_availability_is_truthful(monkeypatch, tmp_path):
    missing_cli = tmp_path / "nicht-installiert.exe"
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert CLIBackend(cli_name="codex", cli_path=str(missing_cli)).availability() == (
        False,
        "nicht gefunden",
    )
    assert OpenAIBackend(api_key="").availability() == (False, "Key fehlt")
    assert OpenAIBackend(api_key="   ").availability() == (False, "Key fehlt")


def _run_cli_subprocess(monkeypatch, process, *, timeout=0):
    backend = CLIBackend(
        cli_name="claude", cli_path="claude", cwd=".", timeout=timeout
    )
    monkeypatch.setattr(
        "hub._services.llm.model_backend.subprocess.Popen",
        lambda *_args, **_kwargs: process,
    )
    return backend._run_subprocess(["claude"], "Aufgabe", {}, 0)


def _assert_cli_threads_are_clean():
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        active = [
            thread.name
            for thread in threading.enumerate()
            if thread.name.startswith("bach-cli-") and thread.is_alive()
        ]
        if not active:
            return
        time.sleep(0.01)
    assert not active


def test_cli_backend_nonzero_exit_is_structured_failure(monkeypatch):
    result = _run_cli_subprocess(
        monkeypatch,
        _CliProcess(returncode=1, stdout=b"Teilantwort", stderr=b"fatal"),
    )

    assert result == {
        "content": "Teilantwort",
        "error": "CLI exit 1. fatal",
    }


def test_cli_backend_broken_pipe_is_structured_failure(monkeypatch):
    process = _CliProcess(
        stderr=b"closed by CLI",
        stdin_error=BrokenPipeError(),
    )

    result = _run_cli_subprocess(monkeypatch, process)

    assert result == {
        "content": "",
        "error": "Broken pipe. closed by CLI",
    }
    assert process.killed is True
    assert process.wait_calls


def test_cli_backend_timeout_is_structured_failure_and_keeps_partial_output(monkeypatch):
    process = _CliProcess(
        stdout=b"Teil vor Timeout",
        stderr=b"still running",
        wait_error=subprocess.TimeoutExpired("claude", 10),
    )

    result = _run_cli_subprocess(monkeypatch, process)

    assert result == {
        "content": "Teil vor Timeout",
        "error": "Timeout. still running",
    }
    assert process.killed is True
    assert process.wait_calls


def test_cli_backend_silent_process_is_bounded_and_keeps_partial_output(monkeypatch):
    process = _BlockingCliProcess(stdout=b"Teil vor Stille")
    started = time.monotonic()

    result = _run_cli_subprocess(monkeypatch, process, timeout=0.05)

    elapsed = time.monotonic() - started
    assert result == {
        "content": "Teil vor Stille",
        "error": "Inaktivitäts-Timeout",
    }
    assert process.stdout.started.is_set()
    assert process.killed is True
    assert process.wait_calls
    assert elapsed < 1.0
    _assert_cli_threads_are_clean()


def test_cli_backend_exited_process_with_open_stdout_handle_hits_drain_deadline(
    monkeypatch,
):
    process = _ExitedWithOpenStdoutProcess()
    started = time.monotonic()

    result = _run_cli_subprocess(monkeypatch, process)

    elapsed = time.monotonic() - started
    assert result == {"content": "", "error": "Leere Antwort"}
    assert process.stdout.close_started.wait(0.5)
    assert elapsed < 1.4
    _assert_cli_threads_are_clean()


def test_cli_backend_blocking_pipe_close_cannot_hold_cleanup(monkeypatch):
    process = _CliProcess(stdout=b"Normale CLI-Antwort")
    process.stdout = _BlockingCloseCliPipe(b"Normale CLI-Antwort")
    started = time.monotonic()

    try:
        result = _run_cli_subprocess(monkeypatch, process)
        elapsed = time.monotonic() - started
        assert result == "Normale CLI-Antwort"
        assert process.stdout.close_started.wait(0.5)
        assert elapsed < 0.5
    finally:
        process.stdout.release_close.set()
    _assert_cli_threads_are_clean()


def test_cli_backend_empty_zero_exit_is_structured_failure(monkeypatch):
    result = _run_cli_subprocess(monkeypatch, _CliProcess(returncode=0))

    assert result == {"content": "", "error": "Leere Antwort"}
    _assert_cli_threads_are_clean()


def test_cli_backend_normal_response_remains_plain_text(monkeypatch):
    result = _run_cli_subprocess(
        monkeypatch,
        _CliProcess(stdout=b"Normale CLI-Antwort"),
    )

    assert result == "Normale CLI-Antwort"
    _assert_cli_threads_are_clean()


def test_cli_backend_chat_exposes_structured_failure(monkeypatch):
    backend = CLIBackend(cli_name="claude", cli_path="claude", cwd=".")

    async def fake_run(_prompt, model=None):
        return {"content": "Teil", "error": "CLI exit 1"}

    monkeypatch.setattr(backend, "_run_cli", fake_run)
    result = asyncio.run(backend.chat([{"role": "user", "content": "Aufgabe"}]))

    assert result["content"] == "Teil"
    assert result["error"] == "CLI exit 1"
    assert result["raw_message"] == {"content": "Teil", "error": "CLI exit 1"}
@pytest.mark.parametrize(
    "backend",
    [
        OpenAIBackend(api_key="test-openai-key", default_model="gpt-test"),
        AnthropicBackend(api_key="test-anthropic-key", default_model="claude-test"),
    ],
)
def test_api_availability_fails_closed_when_readiness_probe_fails(
    monkeypatch,
    backend,
):
    request = httpx.Request("GET", "https://provider.invalid/v1/models")
    probe = MagicMock(side_effect=httpx.ConnectError("offline", request=request))
    monkeypatch.setattr(httpx, "get", probe)

    available, status = backend.availability(timeout=0.25)

    assert available is False
    assert status == "nicht erreichbar"
    assert backend.api_key not in status
    probe.assert_called_once()


@pytest.mark.parametrize(
    ("backend", "expected_url", "expected_header"),
    [
        (
            OpenAIBackend(api_key="test-openai-key", default_model="gpt-test"),
            "https://api.openai.com/v1/models",
            ("Authorization", "Bearer test-openai-key"),
        ),
        (
            AnthropicBackend(api_key="test-anthropic-key", default_model="claude-test"),
            "https://api.anthropic.com/v1/models",
            ("x-api-key", "test-anthropic-key"),
        ),
    ],
)
def test_api_availability_requires_successful_model_probe(
    monkeypatch,
    backend,
    expected_url,
    expected_header,
):
    probe = MagicMock(
        return_value=_FakeResponse({"data": [{"id": backend.default_model}]})
    )
    monkeypatch.setattr(httpx, "get", probe)

    assert backend.availability(timeout=0.25) == (True, "bereit")

    probe.assert_called_once()
    args, kwargs = probe.call_args
    assert args == (expected_url,)
    assert kwargs["headers"][expected_header[0]] == expected_header[1]
    assert kwargs["timeout"] == 0.25


@pytest.mark.parametrize(
    ("cli_name", "readiness_args"),
    [
        ("claude", ["auth", "status"]),
        ("codex", ["login", "status"]),
    ],
)
def test_cli_availability_requires_successful_auth_probe(
    monkeypatch,
    tmp_path,
    cli_name,
    readiness_args,
):
    cli_path = tmp_path / f"{cli_name}.exe"
    cli_path.write_text("test executable placeholder", encoding="utf-8")
    probe = MagicMock(return_value=SimpleNamespace(returncode=1))
    monkeypatch.setattr(subprocess, "run", probe)
    backend = CLIBackend(cli_name=cli_name, cli_path=str(cli_path))

    available, status = backend.availability(timeout=0.25)

    assert available is False
    assert status == "Anmeldung nicht bestätigt"
    args, kwargs = probe.call_args
    assert args[0] == [str(cli_path), *readiness_args]
    assert kwargs["timeout"] == 0.25
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.PIPE

    probe.return_value = SimpleNamespace(returncode=0)
    assert backend.availability(timeout=0.25) == (True, "bereit")


@pytest.mark.parametrize(
    ("backend", "expected"),
    [
        (LMStudioBackend(), "lmstudio"),
        (HermesBackend(), "hermes"),
        (OllamaBackend(), "ollama"),
        (CLIBackend(cli_name="claude", cli_path="claude"), "claude"),
        (CLIBackend(cli_name="codex", cli_path="codex"), "codex"),
        (OpenAIBackend(api_key="gesetzt"), "openai"),
        (AnthropicBackend(api_key="gesetzt"), "claude-api"),
    ],
)
def test_backend_identifier_matches_control_api_keys(backend, expected):
    assert backend_identifier(backend) == expected


def test_lmstudio_factory_and_defaults():
    backend = create_backend({"type": "lmstudio"})
    assert isinstance(backend, LMStudioBackend)
    assert backend.base_url == "http://localhost:1234/v1"
    assert backend.api_key == "lm-studio"
    assert backend.default_model == "auto"

    backend2 = create_backend({"type": "lm-studio", "base_url": "http://127.0.0.1:1234/v1"})
    assert isinstance(backend2, LMStudioBackend)
    assert backend2.base_url == "http://127.0.0.1:1234/v1"


def test_lmstudio_model_autodetection_and_chat(monkeypatch):
    class FakeSyncResponse:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            pass
        def json(self):
            return self._payload

    def fake_get(url, headers=None, timeout=None):
        if url.endswith("/models"):
            return FakeSyncResponse({
                "data": [
                    {"id": "qwen2.5-coder-7b", "state": "loaded"},
                    {"id": "deepseek-coder-6.7b"},
                ]
            })
        raise ValueError(f"Unexpected GET URL: {url}")

    captured_requests = []
    fake_client = _FakeClient(
        _FakeResponse({
            "choices": [{"message": {"role": "assistant", "content": "Antwort von LM Studio"}}]
        }),
        requests=captured_requests,
    )

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)

    backend = LMStudioBackend()
    models = backend.list_models()
    assert models == ["qwen2.5-coder-7b", "deepseek-coder-6.7b"]
    assert backend.get_default_model() == "qwen2.5-coder-7b"

    result = asyncio.run(backend.chat([{"role": "user", "content": "Hallo LM"}]))
    assert result["content"] == "Antwort von LM Studio"
    assert captured_requests[0]["json"]["model"] == "qwen2.5-coder-7b"


def test_lmstudio_availability(monkeypatch):
    backend = LMStudioBackend()

    # Fall 1: Bereit mit Modellen
    monkeypatch.setattr(
        httpx,
        "get",
        lambda _url, headers=None, timeout=None: _FakeResponse({
            "data": [{"id": "qwen2.5-coder-7b"}]
        }),
    )
    ok, msg = backend.availability()
    assert ok is True
    assert msg == "bereit"

    # Fall 2: Spezielles Modell fehlt
    ok, msg = backend.availability(model="llama-3")
    assert ok is False
    assert "Modell fehlt: llama-3" in msg

    # Fall 3: Keine Modelle in LM Studio
    monkeypatch.setattr(
        httpx,
        "get",
        lambda _url, headers=None, timeout=None: _FakeResponse({"data": []}),
    )
    ok, msg = backend.availability()
    assert ok is False
    assert "keine Modelle" in msg

    # Fall 4: Server nicht erreichbar
    def fake_error(_url, headers=None, timeout=None):
        raise httpx.ConnectError("LM Studio nicht erreichbar")

    monkeypatch.setattr(httpx, "get", fake_error)
    ok, msg = backend.availability()
    assert ok is False
    assert msg == "nicht erreichbar"


def test_hermes_factory_and_defaults():
    backend = create_backend({"type": "hermes", "api_key": "sk-or-test"})
    assert isinstance(backend, HermesBackend)
    assert backend.base_url == "https://openrouter.ai/api/v1"
    assert backend.default_model == "nousresearch/hermes-3-llama-3.1-8b"
    headers = backend._get_headers()
    assert headers["Authorization"] == "Bearer sk-or-test"
    assert headers["HTTP-Referer"] == "https://github.com/ellmos-ai/bach"
    assert headers["X-Title"] == "BACH Agent"


def test_openrouter_factory_keeps_hermes_compatibility_and_free_router_id(monkeypatch):
    legacy = create_backend({"type": "openrouter", "api_key": "sk-or-test"})
    assert isinstance(legacy, HermesBackend)
    assert not isinstance(legacy, OpenRouterBackend)
    assert legacy.default_model == "nousresearch/hermes-3-llama-3.1-8b"

    # Non-preset callers can persist only backend + model. An explicit free
    # selector must still choose the guarded adapter without the preset flag.
    backend = create_backend({
        "type": "openrouter", "default_model": "openrouter/free", "api_key": "sk-or-test"
    })
    assert isinstance(backend, OpenRouterBackend)
    assert backend.default_model == "openrouter/free"
    assert backend_identifier(backend) == "openrouter"

    preset_backend = create_backend({
        "type": "openrouter", "free_only": True, "api_key": "sk-or-test"
    })
    assert isinstance(preset_backend, OpenRouterBackend)

    selected_free_variant = create_backend({
        "type": "openrouter", "default_model": "vendor/model:free", "api_key": "sk-or-test"
    })
    assert isinstance(selected_free_variant, OpenRouterBackend)
    assert selected_free_variant.default_model == "vendor/model:free"

    hermes = create_backend({"type": "hermes", "api_key": "sk-or-test"})
    assert isinstance(hermes, HermesBackend)
    assert not isinstance(hermes, OpenRouterBackend)
    assert hermes.default_model == "nousresearch/hermes-3-llama-3.1-8b"

    captured = []
    fake_client = _FakeClient(
        _FakeResponse({"choices": [{"message": {"role": "assistant", "content": "ok"}}]}),
        captured,
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)
    result = asyncio.run(backend.chat([{"role": "user", "content": "test"}]))
    assert result["content"] == "ok"
    assert captured[0]["json"]["model"] == "openrouter/free"
    assert captured[0]["headers"]["Authorization"] == "Bearer sk-or-test"

    from hub._services.llm import openrouter_catalog

    def selected_catalog(*, model_id=None, **_kwargs):
        allowed = model_id == "vendor/free-model:free"
        return {
            "models": [{"id": "openrouter/free", "free": True}],
            "selection": {
                "allowed": allowed,
                "reason": None if allowed else "model_not_listed",
            },
        }

    monkeypatch.setattr(openrouter_catalog, "get_openrouter_catalog", selected_catalog)
    asyncio.run(backend.chat(
        [{"role": "user", "content": "test"}], model="vendor/free-model:free"
    ))
    assert captured[1]["json"]["model"] == "vendor/free-model:free"
    with pytest.raises(ValueError) as exc_info:
        asyncio.run(backend.chat(
            [{"role": "user", "content": "test"}], model="vendor/paid-model"
        ))
    assert exc_info.value.code == "model_not_listed"
    assert len(captured) == 2



def test_openrouter_catalog_retry_recovers_then_runs_exactly_one_inference(monkeypatch):
    from hub._services.llm import openrouter_catalog

    monkeypatch.setattr(openrouter_catalog, "_cached", None)
    monkeypatch.setattr(openrouter_catalog, "_cached_at", 0.0)
    monkeypatch.setattr(openrouter_catalog, "_cached_admission", {})
    catalog_calls = []
    responses = [
        _FakeResponse({"error": "provider-secret"}, status_code=503),
        _FakeResponse({"data": [{
            "id": "vendor/model:free",
            "name": "Confirmed Free",
            "pricing": {"prompt": "0", "completion": "0"},
        }]}),
    ]

    def fake_catalog_get(url, **kwargs):
        catalog_calls.append((url, kwargs))
        return responses.pop(0)

    monkeypatch.setattr(openrouter_catalog.httpx, "get", fake_catalog_get)
    inference_calls = []
    inference_response = _FakeResponse({
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "model": "vendor/model:free",
    })
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda: _FakeClient(inference_response, inference_calls),
    )

    backend = OpenRouterBackend(api_key="fixture", default_model="vendor/model:free")
    result = asyncio.run(backend.chat(
        [{"role": "user", "content": "test"}], model="vendor/model:free"
    ))

    assert result["content"] == "ok"
    assert len(catalog_calls) == 2
    assert len(inference_calls) == 1
    assert catalog_calls[0][1]["timeout"] == openrouter_catalog.CATALOG_REQUEST_TIMEOUT_SECONDS
    assert catalog_calls[1][1]["timeout"] == openrouter_catalog.CATALOG_REQUEST_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("payload", "model_id", "expected_code"),
    [
        ({"data": [{"id": "vendor/model:free", "pricing": {"prompt": "0", "completion": "0.2"}}]},
         "vendor/model:free", "model_price_nonzero"),
        ({"data": [{"id": "vendor/model:free", "pricing": {"prompt": "0", "completion": "0", "input_cache_read": "0.01"}}]},
         "vendor/model:free", "model_price_nonzero"),
        ({"data": [{"id": "vendor/model:free", "pricing": {"prompt": "0", "completion": "0", "input_cache_read": "NaN"}}]},
         "vendor/model:free", "model_price_invalid"),
        ({"data": [{"id": "vendor/model:free", "pricing": {"prompt": "0"}}]},
         "vendor/model:free", "model_price_missing"),
        ({"data": [{"id": "vendor/other:free", "pricing": {"prompt": "0", "completion": "0"}}]},
         "vendor/model:free", "model_not_listed"),
    ],
)
def test_openrouter_unconfirmed_or_nonfree_model_never_reaches_inference(
    monkeypatch, payload, model_id, expected_code
):
    from hub._services.llm import openrouter_catalog

    monkeypatch.setattr(openrouter_catalog, "_cached", None)
    monkeypatch.setattr(openrouter_catalog, "_cached_at", 0.0)
    monkeypatch.setattr(openrouter_catalog, "_cached_admission", {})
    monkeypatch.setattr(
        openrouter_catalog.httpx, "get", lambda *_args, **_kwargs: _FakeResponse(payload)
    )
    inference_calls = []
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda: _FakeClient(_FakeResponse({
            "choices": [{"message": {"role": "assistant", "content": "must-not-run"}}],
        }), inference_calls),
    )

    backend = OpenRouterBackend(api_key="fixture", default_model=model_id)
    with pytest.raises(ValueError) as exc_info:
        asyncio.run(backend.chat(
            [{"role": "user", "content": "test"}], model=model_id
        ))

    assert exc_info.value.code == expected_code
    assert inference_calls == []


def test_openrouter_catalog_outage_after_retry_never_reaches_inference(monkeypatch):
    from hub._services.llm import openrouter_catalog

    monkeypatch.setattr(openrouter_catalog, "_cached", None)
    monkeypatch.setattr(openrouter_catalog, "_cached_at", 0.0)
    monkeypatch.setattr(openrouter_catalog, "_cached_admission", {})
    catalog_calls = []

    def fail_catalog(*_args, **_kwargs):
        catalog_calls.append(1)
        return _FakeResponse({"error": "provider-secret"}, status_code=503)

    monkeypatch.setattr(openrouter_catalog.httpx, "get", fail_catalog)
    inference_calls = []
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda: _FakeClient(_FakeResponse({
            "choices": [{"message": {"role": "assistant", "content": "must-not-run"}}],
        }), inference_calls),
    )

    backend = OpenRouterBackend(api_key="fixture", default_model="vendor/model:free")
    with pytest.raises(ValueError) as exc_info:
        asyncio.run(backend.chat(
            [{"role": "user", "content": "test"}], model="vendor/model:free"
        ))

    assert exc_info.value.code == "catalog_http_transient"
    assert len(catalog_calls) == openrouter_catalog.CATALOG_MAX_ATTEMPTS
    assert inference_calls == []

def test_hermes_xml_tool_call_fallback(monkeypatch):
    raw_xml_reply = (
        "Ich prüfe den Status:\n"
        "<tool_call>\n"
        '{"name": "system_status", "arguments": {}}\n'
        "</tool_call>\n"
        "Ergebnis folgt."
    )
    fake_client = _FakeClient(
        _FakeResponse({
            "choices": [{"message": {"role": "assistant", "content": raw_xml_reply}}]
        })
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)

    backend = HermesBackend(api_key="test-key")
    res = asyncio.run(backend.chat([{"role": "user", "content": "status"}]))
    assert res["tool_calls"] is not None
    assert len(res["tool_calls"]) == 1
    assert res["tool_calls"][0]["function"]["name"] == "system_status"
    assert "<tool_call>" not in res["content"]
    assert "Ich prüfe den Status:" in res["content"]


def test_hermes_thought_handling(monkeypatch):
    thought_reply = (
        "<thought>\n"
        "Plan: Zuerst Information abrufen, dann zusammenfassen.\n"
        "</thought>\n"
        "Hier ist das Ergebnis."
    )
    fake_client = _FakeClient(
        _FakeResponse({
            "choices": [{"message": {"role": "assistant", "content": thought_reply}}]
        })
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)

    backend = HermesBackend(api_key="test-key")
    res = asyncio.run(backend.chat([{"role": "user", "content": "frage"}], think=False))
    assert "<thought>" not in res["content"]
    assert res["content"] == "Hier ist das Ergebnis."
    assert "Zuerst Information abrufen" in res["raw_message"]["thought"]


def test_hermes_native_tool_call_records_ids_and_response_format(monkeypatch):
    reply = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": "Rufe Tool auf",
                "tool_calls": [{
                    "id": "call_12345",
                    "type": "function",
                    "function": {"name": "get_status", "arguments": '{"query": "all"}'},
                }],
            }
        }]
    }
    fake_client = _FakeClient(_FakeResponse(reply))
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)

    backend = HermesBackend(api_key="test-key")
    res = asyncio.run(backend.chat([{"role": "user", "content": "status"}]))
    assert res["tool_calls"] == [{"id": "call_12345", "function": {"name": "get_status", "arguments": {"query": "all"}}}]
    assert backend._last_tool_call_ids == ["call_12345"]
    tool_msg = backend.tool_response_message("ok", "call_12345")
    assert tool_msg == {"role": "tool", "content": "ok", "tool_call_id": "call_12345"}


def test_model_backend_base_preserves_tool_call_id():
    class _DummyBackend(ModelBackend):
        async def chat(self, messages, tools=None, think=True, model=None):
            return {}
        def list_models(self):
            return []
        def get_default_model(self):
            return ""

    backend = _DummyBackend()
    assert backend.tool_response_message("result", "call_abc") == {
        "role": "tool",
        "content": "result",
        "tool_call_id": "call_abc",
    }
    assert backend.tool_response_message("result") == {
        "role": "tool",
        "content": "result",
    }


def test_hermes_reports_resolved_model(monkeypatch):
    reply = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": "Antwort von OpenRouter",
            }
        }],
        "model": "poolside/laguna-xs-2.1:free",
    }
    fake_client = _FakeClient(_FakeResponse(reply))
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)

    backend = HermesBackend(api_key="test-key", default_model="openrouter/free")
    res = asyncio.run(backend.chat([{"role": "user", "content": "hallo"}]))
    assert res["content"] == "Antwort von OpenRouter"
    assert res["model"] == "poolside/laguna-xs-2.1:free"
    assert backend.last_resolved_model == "poolside/laguna-xs-2.1:free"


def test_hermes_retries_on_rate_limit_429(monkeypatch):
    responses = [
        _FakeResponse({"error": {"message": "Rate limit exceeded"}}, status_code=429, headers={"retry-after": "0.1"}),
        _FakeResponse({
            "choices": [{"message": {"role": "assistant", "content": "Erfolg nach Retry"}}],
            "model": "poolside/laguna-xs-2.1:free",
        }, status_code=200),
    ]
    fake_client = _FakeClient(responses)
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)

    sleeps = []
    async def fake_sleep(duration):
        sleeps.append(duration)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    backend = HermesBackend(api_key="test-key", default_model="openrouter/free")
    res = asyncio.run(backend.chat([{"role": "user", "content": "hallo"}]))
    assert res["content"] == "Erfolg nach Retry"
    assert res["model"] == "poolside/laguna-xs-2.1:free"
    assert len(sleeps) == 1
    assert sleeps[0] == 0.1


def test_hermes_fails_after_max_retries_on_429(monkeypatch):
    responses = [
        _FakeResponse({"error": {"message": "Rate limit exceeded"}}, status_code=429),
        _FakeResponse({"error": {"message": "Rate limit exceeded"}}, status_code=429),
        _FakeResponse({"error": {"message": "Rate limit exceeded"}}, status_code=429),
        _FakeResponse({"error": {"message": "Rate limit exceeded"}}, status_code=429),
    ]
    fake_client = _FakeClient(responses)
    monkeypatch.setattr(httpx, "AsyncClient", lambda: fake_client)

    async def fake_sleep(_duration):
        pass
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    backend = HermesBackend(api_key="test-key", default_model="openrouter/free")
    with pytest.raises(RuntimeError, match="Hermes/OpenRouter Fehler \\(429\\)"):
        asyncio.run(backend.chat([{"role": "user", "content": "hallo"}]))



@pytest.mark.parametrize("exception_type,kind,error_type", [
    (httpx.ConnectTimeout, "connect_timeout", "ConnectTimeout"),
    (httpx.ReadTimeout, "read_timeout", "ReadTimeout"),
    (httpx.WriteTimeout, "write_timeout", "WriteTimeout"),
    (httpx.PoolTimeout, "pool_timeout", "PoolTimeout"),
    (httpx.TimeoutException, "transport_timeout", "TimeoutException"),
    (httpx.ConnectError, "connection_error", "ConnectError"),
    (httpx.ReadError, "transport_error", "RequestError"),
])
@pytest.mark.parametrize("message", ["", "PRIVATE_EXCEPTION_TEXT"])
def test_openrouter_transport_failure_is_typed_safe_and_retry_compatible(
        monkeypatch, caplog, exception_type, kind, error_type, message):
    from hub._services.llm.backend_errors import BackendRequestFailure
    request = httpx.Request("POST", "https://private.invalid/PRIVATE_URL")
    calls, sleeps = [], []
    class FailingClient(_FakeClient):
        async def post(self, *args, **kwargs):
            calls.append(kwargs)
            raise exception_type(message, request=request)
    async def sleep(seconds):
        sleeps.append(seconds)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: FailingClient(None))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    backend = OpenRouterBackend(api_key="PRIVATE_API_KEY", default_model="openrouter/free")
    with pytest.raises(BackendRequestFailure) as caught:
        asyncio.run(backend.chat([{"role": "user", "content": "synthetic"}]))
    assert isinstance(caught.value, RuntimeError)
    assert len(calls) == 4 and sleeps == [2.0, 4.0, 8.0]
    assert all(call["timeout"] == 120 for call in calls)
    assert all(call["json"]["model"] == "openrouter/free" for call in calls)
    detail = caught.value.backend_error
    assert detail["provider"] == "openrouter" and detail["kind"] == kind
    assert detail["error_type"] == error_type and detail["quota_exceeded"] is False
    assert "status_code" not in detail and "retry_after_seconds" not in detail
    assert error_type in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    assert "PRIVATE" not in str(caught.value) + json.dumps(detail) + caplog.text


@pytest.mark.parametrize("status", [301, 400, 401, 429, 500, 502, 503, 504, 529])
def test_hermes_http_failure_never_reads_body_or_changes_retry_statuses(
        monkeypatch, caplog, status):
    from hub._services.llm.backend_errors import BackendRequestFailure
    class UnreadableBody(httpx.Response):
        def json(self):
            raise AssertionError("error body must not be parsed")
        @property
        def text(self):
            raise AssertionError("error body must not be read")
    response = UnreadableBody(status, request=httpx.Request(
        "POST", "https://private.invalid/PRIVATE_URL"), content=b"PRIVATE_BODY",
        headers={"Retry-After": "0.25", "private-header": "PRIVATE_HEADER"})
    calls, sleeps = [], []
    async def sleep(seconds):
        sleeps.append(seconds)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _FakeClient(response, calls))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    backend = HermesBackend(api_key="PRIVATE_API_KEY", default_model="openrouter/free")
    with pytest.raises(BackendRequestFailure) as caught:
        asyncio.run(backend.chat([{"role": "user", "content": "synthetic"}]))
    retryable = status in (429, 502, 503, 529)
    assert len(calls) == (4 if retryable else 1)
    assert sleeps == ([0.25] * 3 if retryable else [])
    detail = caught.value.backend_error
    assert detail["kind"] == "http_error" and detail["error_type"] == "HTTPStatusError"
    assert detail["status_code"] == status and detail["quota_exceeded"] is False
    assert "quota_period" not in detail and "retry_after_seconds" not in detail
    assert "PRIVATE" not in str(caught.value) + json.dumps(detail) + caplog.text
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True


@pytest.mark.parametrize("base_url,provider", [
    ("https://openrouter.ai/api/v1", "openrouter"),
    ("https://OPENROUTER.AI/api/v1", "openrouter"),
    ("http://127.0.0.1:8000/v1", "hermes"),
    ("https://openrouter.ai.private.invalid/v1", "hermes"),
])
def test_hermes_error_identity_does_not_relabel_other_endpoints(base_url, provider):
    backend = HermesBackend(api_key="synthetic", base_url=base_url)
    assert backend._error_provider() == provider
    assert backend.base_url == base_url


# --- OpenRouter/Hermes tool arguments (OCEAN 14.11.: worker-fdb98a89 stopped on non-object arguments) ---

from hub._services.llm.model_backend import _decode_tool_arguments  # noqa: E402


@pytest.mark.parametrize("raw", [None, "", "   ", "null", '"null"'])
def test_tool_arguments_empty_forms_become_empty_object(raw):
    assert _decode_tool_arguments(raw) == {}


def test_tool_arguments_json_string_and_double_encoding_become_object():
    assert _decode_tool_arguments('{"id": 7}') == {"id": 7}
    assert _decode_tool_arguments('"{\\"id\\": 7}"') == {"id": 7}
    args = {"query": "x"}
    assert _decode_tool_arguments(args) is args


@pytest.mark.parametrize("raw", ['{"id": 7', "[1, 2]", "42", '"text"', [1, 2]])
def test_tool_arguments_invalid_forms_stay_non_object(raw):
    # The runtime rejects these as invalid_tool_call; nothing is guessed.
    assert not isinstance(_decode_tool_arguments(raw), dict)


# Staged LOAD_PENDING transport regressions: real runtime/gate, simulated HTTP.
_STAGED_LOAD_MODEL = "fixture:load"
_STAGED_LOAD_TARGET = {"socket_id": "fixture-socket", "binding_id": "fixture-binding",
          "agent_id": "fixture-agent", "backend": "ollama", "model": _STAGED_LOAD_MODEL}
_STAGED_LOAD_TERMINAL = {"model": _STAGED_LOAD_MODEL, "created_at": "2026-11-18T00:00:00Z",
            "message": {"role": "assistant", "content": ""},
            "done": True, "done_reason": "load"}


def _run_staged_transport(monkeypatch, tmp_path, *, failure=None, terminal=None, staged=True, keep_alive="5m",
               base_url="http://127.0.0.1:11434", permit_port=11434):
    """Only HTTP and native authority observations are simulated; ownership is real."""
    monkeypatch.setenv("BACH_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("BACH_FACKEL_PREFERENCE_PATH", str(tmp_path / "fackel.json"))
    monkeypatch.setattr(_staged_backend, "limit", lambda key: {
        "BACH_LLM_IDLE_TIMEOUT": 1, "BACH_LLM_IDLE_GRACE": 0, "BACH_LLM_TOTAL_CAP": 10,
    }[key])
    backend = OllamaBackend(base_url=base_url,
                            default_model=_STAGED_LOAD_MODEL, num_ctx=4096)
    events = []
    live = [True]
    gate = _StagedHostInferenceGate()
    final = dict(_STAGED_LOAD_TERMINAL if terminal is None else terminal)

    keep_alive_value = keep_alive
    def keep_alive(**_kwargs):
        events.append("backend-preparation")
        if failure == "revoke":
            live[0] = False
        return keep_alive_value
    monkeypatch.setattr(_staged_compute_lock, "get_effective_keep_alive", keep_alive)

    original_begin = gate.begin_dispatch
    def begin_dispatch(*args):
        handle = original_begin(*args)
        if failure == "revoke-intent":
            live[0] = False
        return handle
    monkeypatch.setattr(gate, "begin_dispatch", begin_dispatch)

    def permission(*, dispatch_handle=None):
        if dispatch_handle is not None:
            held = _StagedHostInferenceGate.current_owner()._check_owned_record()
            assert held.dispatch_handle is dispatch_handle
            assert "dispatch_pending" in held.record
        events.append("native-permission")
        if not live[0]:
            raise RuntimeError("fixture model load permission revoked")

    class ResponseStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            if failure == "cancel":
                raise asyncio.CancelledError
            if failure == "timeout":
                raise httpx.ReadTimeout("fixture missing terminal response")
            if failure == "eof":
                yield json.dumps({"model": _STAGED_LOAD_MODEL, "done": False}).encode() + b"\n"
                return
            if failure == "malformed":
                yield b"not-json\n"
            if failure == "duplicate":
                yield b'{"done":false,"done":true}\n'
            if failure == "nonobject":
                yield b'[]\n'
            if failure == "nonfinite":
                yield b'{"duration":NaN}\n'
            yield json.dumps(final).encode() + b"\n"
            if failure == "trailing":
                yield json.dumps({**final, "model": "another:model"}).encode() + b"\n"
            if failure == "timeout-after-terminal":
                raise httpx.ReadTimeout("fixture truncated terminal HTTP body")

        async def aclose(self):
            if failure == "close":
                raise httpx.ReadError("fixture stream close failed")

    async def provider(request):
        assert request.method == "POST" and request.url.path == "/api/chat"
        payload = json.loads(request.content)
        assert payload["model"] == _STAGED_LOAD_MODEL and payload["messages"] == []
        events.append(("post", gate.status()["dispatch_pending"]))
        return httpx.Response(200, stream=ResponseStream())

    original_client = httpx.AsyncClient
    def client(**kwargs):
        events.append({"client_options": dict(kwargs)})
        kwargs.pop("trust_env", None)
        return original_client(transport=httpx.MockTransport(provider),
                               trust_env=False, **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    ticket = {"permit": {"spec": {"model": _STAGED_LOAD_MODEL, "digest": "a" * 64,
                "context_tokens": 4096, "port": permit_port}}}
    grant = {"backend": backend, "model": _STAGED_LOAD_MODEL, "deadline": None, "started": False,
             "check": lambda: None, "result": None, "resource_load_ticket": ticket,
             "resource_load_check": permission}
    if not staged:
        grant.pop("resource_load_ticket")
        grant.pop("resource_load_check")

    async def scenario():
        async with gate.turn("fixture", "background", model_target=_STAGED_LOAD_TARGET):
            async def dispatch():
                if failure == "fabricated":
                    return {"content": "fixture callback returned without a transport"}
                if failure == "copied-owner":
                    return await asyncio.create_task(backend.chat([], think=False, model=_STAGED_LOAD_MODEL))
                return await backend.chat([], think=False, model=_STAGED_LOAD_MODEL)
            try:
                await _StagedChatRuntime._supervised_warmup_dispatch(
                    SimpleNamespace(), dispatch, {}, grant)
            except (asyncio.CancelledError, RuntimeError):
                pass
    asyncio.run(scenario())
    return events, gate, ticket, grant


def test_revoked_staged_grant_after_backend_preparation_never_posts(monkeypatch, tmp_path):
    events, gate, ticket, _ = _run_staged_transport(monkeypatch, tmp_path, failure="revoke")
    assert not [event for event in events if isinstance(event, tuple)]
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True


def test_staged_load_persists_intent_before_post_and_clears_only_terminal(monkeypatch, tmp_path):
    events, gate, ticket, grant = _run_staged_transport(monkeypatch, tmp_path)
    assert ("post", True) in events
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is True
    assert grant["result"]["state"] == "loaded"


@pytest.mark.parametrize("failure", ["cancel", "timeout", "eof", "malformed",
                                     "duplicate", "nonobject", "nonfinite",
                                     "trailing", "timeout-after-terminal", "close"])
def test_uncertain_staged_transport_keeps_durable_intent(monkeypatch, tmp_path, failure):
    events, gate, ticket, _ = _run_staged_transport(monkeypatch, tmp_path, failure=failure)
    assert ("post", True) in events
    assert gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True
    async def successor():
        async with _StagedHostInferenceGate().turn("cleanup", "background", model_target=_STAGED_LOAD_TARGET):
            pytest.fail("an unsettled POST must block a later cleanup owner")
    with pytest.raises(RuntimeError, match="Inferenzdispatch noch ungeklärt"):
        asyncio.run(successor())


@pytest.mark.parametrize("field,value", [
    ("done", "true"), ("done", 1), ("done_reason", "stop"),
    ("model", "different:model"), ("model", None),
])
def test_invalid_staged_terminal_never_clears_intent(monkeypatch, tmp_path, field, value):
    terminal = {**_STAGED_LOAD_TERMINAL, field: value}
    events, gate, ticket, _ = _run_staged_transport(monkeypatch, tmp_path, terminal=terminal)
    assert ("post", True) in events
    assert gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True


def test_staged_transport_disables_environment_proxies_and_redirects(monkeypatch, tmp_path):
    events, _, ticket, _ = _run_staged_transport(monkeypatch, tmp_path)
    options = next(event["client_options"] for event in events if isinstance(event, dict))
    assert options.get("trust_env") is False
    assert options.get("follow_redirects") is False
    assert ticket.get("transport_terminal") is True


@pytest.mark.parametrize("failure", ["fabricated", "copied-owner"])
def test_only_actual_owner_transport_can_confirm_staged_completion(monkeypatch, tmp_path, failure):
    events, gate, ticket, grant = _run_staged_transport(monkeypatch, tmp_path, failure=failure)
    assert not [event for event in events if isinstance(event, tuple)]
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True
    assert (grant["result"] or {}).get("state") != "loaded"


def test_ordinary_warmup_keeps_existing_transport_behavior(monkeypatch, tmp_path):
    events, gate, ticket, grant = _run_staged_transport(monkeypatch, tmp_path, staged=False)
    options = next(event["client_options"] for event in events if isinstance(event, dict))
    assert "trust_env" not in options and "follow_redirects" not in options
    assert ("post", False) in events
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True
    assert grant["result"]["state"] == "loaded"


def test_grant_revoked_while_persisting_intent_never_posts(monkeypatch, tmp_path):
    events, gate, ticket, _ = _run_staged_transport(monkeypatch, tmp_path, failure="revoke-intent")
    assert not [event for event in events if isinstance(event, tuple)]
    assert gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True


@pytest.mark.parametrize("keep_alive", [0, 0.0, False, None, "0", "0s", "0m0s", "-0s", "ambiguous"])
def test_staged_load_cannot_authorize_zero_or_ambiguous_keep_alive(monkeypatch, tmp_path, keep_alive):
    events, gate, ticket, _ = _run_staged_transport(monkeypatch, tmp_path, keep_alive=keep_alive)
    assert not [event for event in events if isinstance(event, tuple)]
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True


@pytest.mark.parametrize("keep_alive", [300, "1h30m"])
def test_staged_load_preserves_understood_positive_keep_alive(monkeypatch, tmp_path, keep_alive):
    events, gate, ticket, _ = _run_staged_transport(monkeypatch, tmp_path, keep_alive=keep_alive)
    assert ("post", True) in events
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is True


@pytest.mark.parametrize("binding", ["own", "missing", "foreign", "stale"])
def test_native_recheck_accepts_only_exact_current_dispatch_handle(monkeypatch, tmp_path, binding):
    from hub._services import ocean_resources_provider
    from hub._services.chat import local_resource_reserve, resource_load_pending
    from hub._services.chat.resource_model_port import GuardedModelPort, ModelReturnUnconfirmed

    monkeypatch.setenv("BACH_RUNTIME_DIR", str(tmp_path / "native"))
    spec = SimpleNamespace(model=_STAGED_LOAD_MODEL, digest="a" * 64, port=11434, fingerprint=lambda: "f" * 64)
    process = {"pid": 10, "created_at": 2.0, "boot_time": 1.0}
    policy = resource_load_pending.REVIEWED_POLICY_SHA256
    monkeypatch.setattr(local_resource_reserve, "read_policy", lambda: ({}, policy))
    monkeypatch.setattr(resource_load_pending, "native_model_process", lambda _: (process, 10))
    monkeypatch.setattr(ocean_resources_provider, "load_verified", lambda _: {
        "ocean_resources.model_dispatch": SimpleNamespace(require_dispatch_permission=lambda *a, **kw: None)})
    permit = {"phase": "MAY_LOAD", "workload_sha256": spec.fingerprint(), "writer_readback": {},
              "policy_sha256": policy, "deadline": 110.0, "baseline": {"process": process}}
    authority = {key: "fixture" for key in ("host_id", "authority_id", "client_id")}
    reads = []
    def provider_readback(_, path, payload):
        assert payload is None
        reads.append(path)
        return {"/api/version": {"version": "0.33.3"},
                "/api/tags": {"models": [{"name": spec.model, "digest": spec.digest}]},
                "/api/ps": {"models": []}}[path]
    port = GuardedModelPort(transport=provider_readback, clock=lambda: 100.0)
    gate = _StagedHostInferenceGate()

    async def scenario():
        async with gate.turn("fixture", "background", model_target=_STAGED_LOAD_TARGET):
            handle = gate.begin_dispatch("a" * 64, _STAGED_LOAD_TARGET)
            stale = handle
            if binding == "stale":
                gate.finish_dispatch(handle)
                handle = gate.begin_dispatch("b" * 64, _STAGED_LOAD_TARGET)
            kwargs = {} if binding == "missing" else {
                "dispatch_handle": handle if binding == "own" else stale if binding == "stale" else object()}
            if binding == "own":
                port.check_load_under_owner(spec, permit, authority=authority, **kwargs)
                assert reads == ["/api/version", "/api/tags", "/api/ps"]
            else:
                with pytest.raises(ModelReturnUnconfirmed):
                    port.check_load_under_owner(spec, permit, authority=authority, **kwargs)
                assert reads == []
            assert gate.status()["dispatch_pending"]
            gate.finish_dispatch(handle)
            with pytest.raises(ModelReturnUnconfirmed):
                port.check_load_under_owner(spec, permit, authority=authority, dispatch_handle=handle)
    asyncio.run(scenario())


def test_explicit_zero_port_cannot_match_default_port_permit(monkeypatch, tmp_path):
    events, gate, ticket, _ = _run_staged_transport(
        monkeypatch, tmp_path, base_url="http://127.0.0.1:0", permit_port=80)
    assert not [event for event in events if isinstance(event, tuple)]
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is not True


def test_omitted_port_matches_exact_http_default_permit(monkeypatch, tmp_path):
    events, gate, ticket, _ = _run_staged_transport(
        monkeypatch, tmp_path, base_url="http://127.0.0.1", permit_port=80)
    assert ("post", True) in events
    assert not gate.status()["dispatch_pending"]
    assert ticket.get("transport_terminal") is True


@pytest.mark.parametrize("stalled_phase", ["before_headers", "empty_stream", "partial", "error_body"])
def test_http_disconnect_stops_own_stalled_ollama_transport(monkeypatch, stalled_phase):
    """A private stop must end the real socket and retain already read output."""
    monkeypatch.setattr(_staged_compute_lock, "get_effective_keep_alive", lambda **kw: "5m")

    async def scenario():
        sent = asyncio.Event()
        consumed = asyncio.Event()
        disconnected = asyncio.Event()
        handlers = set()
        original_lines = httpx.Response.aiter_lines

        async def observed_lines(response):
            async for line in original_lines(response):
                yield line
                consumed.set()
        monkeypatch.setattr(httpx.Response, "aiter_lines", observed_lines)

        async def serve(reader, writer):
            current = asyncio.current_task()
            handlers.add(current)
            try:
                header = await reader.readuntil(b"\r\n\r\n")
                length = next(int(line.split(b":", 1)[1]) for line in header.split(b"\r\n")
                              if line.lower().startswith(b"content-length:"))
                await reader.readexactly(length)
                if stalled_phase != "before_headers":
                    status = b"400 Bad Request" if stalled_phase == "error_body" else b"200 OK"
                    writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Type: application/x-ndjson\r\n"
                                 b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                    if stalled_phase == "partial":
                        body = (json.dumps({"model": "m", "message": {"role": "assistant",
                            "content": "Erhaltene Teilantwort"}, "done": False}) + "\n").encode()
                        writer.write(("%x\r\n" % len(body)).encode() + body + b"\r\n")
                    await writer.drain()
                sent.set()
                assert await reader.read() == b""
                disconnected.set()
            finally:
                writer.close()
                await writer.wait_closed()
                handlers.discard(current)

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        event = asyncio.Event()
        phases = []
        backend = OllamaBackend(base_url=f"http://127.0.0.1:{port}", default_model="m")
        task = asyncio.create_task(backend.chat([{"role": "user", "content": "test"}],
            cancel_event=event, lifecycle_observer=lambda phase, **kw: phases.append((phase, kw))))
        ended = False
        result = None
        try:
            await asyncio.wait_for(sent.wait(), 2)
            if stalled_phase == "partial":
                await asyncio.wait_for(consumed.wait(), 2)
            event.set()
            done, _ = await asyncio.wait({task}, timeout=1)
            ended = task in done
            if ended:
                result = task.result()
                await asyncio.wait_for(disconnected.wait(), 1)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            server.close()
            await server.wait_closed()
            if handlers:
                await asyncio.wait_for(asyncio.gather(*tuple(handlers), return_exceptions=True), 2)
        assert ended, "private cancel_event did not terminate the actual stalled Ollama request"
        assert result["provider_request_aborted"] == "worker_stop"
        assert result.get("error")
        assert result["content"] == ("Erhaltene Teilantwort" if stalled_phase == "partial" else "")
        assert disconnected.is_set(), "the request-private TCP transport remained open"
        assert ("request_aborted", {"reason": "worker_stop"}) in phases
        assert any(phase == "client_cleanup_complete" for phase, _ in phases)
        assert not any(phase == "response_completed" for phase, _ in phases)

    asyncio.run(scenario())
