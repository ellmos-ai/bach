# SPDX-License-Identifier: MIT
"""The cloud-route attestor is a privacy gate: every bypass attempt must leave the route unverified."""
import asyncio
import json

import pytest

from hub._services.document import report_cloud_attestor as attestor
from hub._services.document.report_cloud_attestor import attest_cloud_route, cloud_attestor, cloud_model_dependency
from hub._services.llm.model_backend import (
    AnthropicBackend, HermesBackend, LMStudioBackend, OllamaBackend, OpenAIBackend, OpenRouterBackend,
)

KEY = "sk-test-secret-value"


def openai(base_url="https://api.openai.com/v1", key=KEY):
    backend = OpenAIBackend(api_key=key, default_model="gpt-4o")
    backend.base_url = base_url  # set after construction: the gate must also hold against a mutated instance
    return backend


def anthropic(base_url=None, key=KEY):
    backend = AnthropicBackend(api_key=key, default_model="claude-sonnet-4-6")
    if base_url is not None:
        backend.base_url = base_url
    return backend


def verified(result):
    return result.get("verified") is True and result.get("cloud_route") is True and result.get("fallback_disabled") is True


def test_exact_provider_endpoints_are_attested_and_never_expose_the_key():
    for backend, model in ((openai(), "gpt-4o"), (anthropic(), "claude-sonnet-4-6")):
        result = attest_cloud_route(backend, model)
        assert verified(result), result
        assert result["route_id"].startswith("cloud_") and len(result["route_id"]) == len("cloud_") + 32
        assert KEY not in json.dumps(result)
        assert attest_cloud_route(backend, model)["route_id"] == result["route_id"], "route id is stable"


@pytest.mark.parametrize("model", [
    "", None, 5, " gpt-4o", "gpt-4o ", "gpt-4o\n", "gpt 4o", "gpt-4o\t", "AUTO", "Auto", "default", "Default", "LOCAL-MODEL",
    "router", "openrouter/free", "OpenRouter/Free", "vendor/model:free", "vendor/x/free", "-gpt", "gpt\x00o", "a" * 200,
])
def test_aliases_and_inexact_model_ids_are_rejected(model):
    assert not verified(attest_cloud_route(openai(), model))


@pytest.mark.parametrize("url", [
    "http://api.openai.com/v1",                      # no TLS
    "https://user@api.openai.com/v1",                # user info
    "https://user:pw@api.openai.com/v1",
    "https://api.openai.com@evil.example/v1",        # host hidden behind user info
    "https://evil.example/v1",
    "https://api.openai.com.evil.example/v1",
    "https://evil-api.openai.com/v1",
    "https://api.openai.com./v1",                    # trailing dot
    "https://api.openai.com:8443/v1",                # other port
    "https://api.openai.com:80/v1",
    "https://104.18.6.192/v1",                       # IP instead of host
    "https://127.0.0.1/v1", "https://127.1.2.3/v1", "https://[::1]/v1", "https://[::ffff:127.0.0.1]/v1", "https://0.0.0.0/v1",
    "https://localhost/v1", "https://LOCALHOST/v1", "https://foo.localhost/v1", "https://localhost.localdomain/v1",
    "https://api.openai.com/v2", "https://api.openai.com/v1/../v2", "https://api.openai.com/other",
    "https://api.openai.com/v1?x=1", "https://api.openai.com/v1#frag", "https://api.openai.com/v1?", "https://api.openai.com/v1#",
    "https://api.openai.com?", "https://api.openai.com#",
    "https://api.openai.com\\@evil.example/v1", " https://api.openai.com/v1", "https://api.openai.com/v1 ", "", None, 7,
])
def test_endpoint_bypass_attempts_are_rejected(url):
    assert not verified(attest_cloud_route(openai(url), "gpt-4o")), url


def test_host_case_and_default_port_normalise_to_the_same_route():
    base = attest_cloud_route(openai(), "gpt-4o")["route_id"]
    for url in ("https://API.OPENAI.COM/v1", "https://api.openai.com:443/v1", "https://api.openai.com/v1/", "https://api.openai.com"):
        assert attest_cloud_route(openai(url), "gpt-4o")["route_id"] == base, url


def test_a_changed_endpoint_or_model_or_backend_changes_the_route_id(monkeypatch):
    first = attest_cloud_route(openai(), "gpt-4o")["route_id"]
    assert attest_cloud_route(openai(), "gpt-4o-mini")["route_id"] != first
    assert attest_cloud_route(anthropic(), "gpt-4o")["route_id"] != first
    monkeypatch.setitem(attestor._CLOUD_BACKENDS, "openai", ("api.example-provider.test", "/v1"))
    moved = attest_cloud_route(openai("https://api.example-provider.test/v1"), "gpt-4o")
    assert verified(moved) and moved["route_id"] != first


def test_only_the_exact_provider_classes_count_not_subclasses_or_local_backends():
    for backend in (
        LMStudioBackend(base_url="https://api.openai.com/v1", api_key=KEY, default_model="gpt-4o"),
        HermesBackend(base_url="https://api.openai.com/v1", api_key=KEY, default_model="gpt-4o"),
        OpenRouterBackend(base_url="https://api.openai.com/v1", api_key=KEY, default_model="gpt-4o"),
        OllamaBackend(base_url="http://localhost:11434", default_model="gpt-4o"),
        object(), None,
    ):
        assert not verified(attest_cloud_route(backend, "gpt-4o")), type(backend).__name__


def test_a_subclass_of_the_provider_classes_is_not_the_exact_class():
    class Sub(OpenAIBackend):
        pass

    class SubAnthropic(AnthropicBackend):
        pass

    sub = Sub(api_key=KEY, default_model="gpt-4o")
    assert sub.base_url == "https://api.openai.com/v1"  # a valid endpoint and key: only the class differs
    assert attest_cloud_route(sub, "gpt-4o")["reason_code"] == "backend_not_supported"
    sub_anthropic = SubAnthropic(api_key=KEY, default_model="claude-sonnet-4-6")
    assert attest_cloud_route(sub_anthropic, "claude-sonnet-4-6")["reason_code"] == "backend_not_supported"


def test_instance_chat_override_and_missing_credentials_are_rejected():
    backend = openai()
    backend.chat = lambda *a, **k: None  # would let a caller redirect or fan out the request
    assert attest_cloud_route(backend, "gpt-4o")["reason_code"] == "backend_chat_overridden"
    for key in ("", "   "):
        assert attest_cloud_route(openai(key=key), "gpt-4o")["reason_code"] == "credential_missing"
    assert attest_cloud_route(anthropic(key=""), "claude-sonnet-4-6")["reason_code"] in {"credential_missing"}


def test_the_port_marks_a_route_as_cloud_only_with_a_passing_attestation(monkeypatch):
    from hub._services.document import anonymizer_service
    from hub._services.document.report_provider_adapter import BachModelRoutePort

    monkeypatch.setattr(anonymizer_service, "ner_ready", lambda: (True, ""))
    good = BachModelRoutePort(openai(), "gpt-4o", "cloud", cloud_attestor=cloud_attestor)
    status = asyncio.run(good.route_status())
    assert status["available"] is True and status["cloud_route"] is True and status["fallback_disabled"] is True
    bad = BachModelRoutePort(openai("https://evil.example/v1"), "gpt-4o", "cloud", cloud_attestor=cloud_attestor)
    status = asyncio.run(bad.route_status())
    assert status["available"] is False and status["cloud_route"] is False
    # the anonymisation gate of the port still comes first
    monkeypatch.setattr(anonymizer_service, "ner_ready", lambda: (False, "x"))
    assert asyncio.run(good.route_status())["reason_code"] == "ner_unavailable"


def test_cloud_model_dependency_has_no_default_and_fails_closed(monkeypatch):
    keys = {}
    monkeypatch.setattr(attestor, "_load_key", lambda backend_id: keys.get(backend_id, ""))
    assert cloud_model_dependency("openai", "gpt-4o") is None, "no credential, no route"
    assert cloud_model_dependency("openrouter", "vendor/model") is None
    assert cloud_model_dependency("ollama", "glm-5.3:cloud") is None
    assert cloud_model_dependency("lmstudio", "gpt-4o", api_key=KEY) is None
    assert cloud_model_dependency("openai", " gpt-4o", api_key=KEY) is None
    assert cloud_model_dependency("openai", "AUTO", api_key=KEY) is None
    assert cloud_model_dependency(None, "gpt-4o", api_key=KEY) is None
    for unhashable in (["openai"], {"a": 1}, {"openai"}, 5, b"openai"):
        assert cloud_model_dependency(unhashable, "gpt-4o", api_key=KEY) is None, unhashable
    keys["openai"] = KEY
    dependency = cloud_model_dependency("openai", "gpt-4o")
    assert set(dependency) == {"backend", "model", "cloud_attestor"} and dependency["model"] == "gpt-4o"
    assert verified(asyncio.run(dependency["cloud_attestor"](dependency["backend"], dependency["model"])))
    keys["claude-api"] = KEY
    assert set(cloud_model_dependency("claude-api", "claude-sonnet-4-6")) == {"backend", "model", "cloud_attestor"}
    keys["claude-api"] = "   "
    assert cloud_model_dependency("claude-api", "claude-sonnet-4-6") is None


def test_the_key_comes_from_the_existing_bach_lookup_env_then_credentials_file(monkeypatch, tmp_path):
    """No new storage location: environment variable, else ~/.credentials/<name>_api_key (BACH's own loader)."""
    from hub._services.chat import telegram_chat

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert cloud_model_dependency("openai", "gpt-4o") is None
    (tmp_path / ".credentials").mkdir()
    (tmp_path / ".credentials" / "openai_api_key").write_text(KEY + "\n", encoding="utf-8")
    dependency = cloud_model_dependency("openai", "gpt-4o")
    assert dependency is not None and dependency["backend"].api_key == KEY
    assert telegram_chat._load_api_key("openai") == KEY
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    assert cloud_model_dependency("openai", "gpt-4o")["backend"].api_key == "sk-from-env", "environment wins, as in BACH"


def _fresh_home(monkeypatch, tmp_path):
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "BACH_API_KEY_DIRS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def _put(base, folder, name, text):
    target = base / folder
    target.mkdir(parents=True, exist_ok=True)
    (target / name).write_text(text, encoding="utf-8")


def test_extra_key_directories_are_only_read_when_a_host_configures_them(monkeypatch, tmp_path):
    from hub._services.chat import telegram_chat

    home = _fresh_home(monkeypatch, tmp_path)
    keys = home / "host-keys"
    _put(keys, "openai", "api_key", "sk-dir-openai\n")
    _put(keys, "anthropic", "api_key", "sk-dir-anthropic\n")
    # no default: a directory next to the home that nobody configured is never looked at
    assert telegram_chat._load_api_key_with_ref("openai") == ("", None)
    monkeypatch.setenv("BACH_API_KEY_DIRS", str(keys))
    assert telegram_chat._load_api_key_with_ref("openai") == ("sk-dir-openai", "dirs:openai/api_key")
    assert telegram_chat._load_api_key_with_ref("claude-api") == ("sk-dir-anthropic", "dirs:anthropic/api_key")
    assert cloud_model_dependency("claude-api", "claude-sonnet-4-6")["backend"].api_key == "sk-dir-anthropic"
    # priority: the legacy file beats the directories, the environment beats both
    _put(home, ".credentials", "openai_api_key", "sk-legacy\n")
    assert telegram_chat._load_api_key("openai") == "sk-legacy"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    assert telegram_chat._load_api_key("openai") == "sk-env"


def test_several_directories_are_tried_in_order_and_an_empty_source_falls_through(monkeypatch, tmp_path):
    import os as _os

    from hub._services.chat import telegram_chat

    home = _fresh_home(monkeypatch, tmp_path)
    first, second = home / "first", home / "second"
    _put(first, "openai", "api_key", "  \n")  # blank: does not hide the next directory
    _put(second, "openai", "api_key", "sk-second\n")
    _put(home, ".credentials", "openai_api_key", "   \n")  # an empty legacy file does not hide the directories either
    monkeypatch.setenv("BACH_API_KEY_DIRS", _os.pathsep.join([str(first), "", str(second)]))
    assert telegram_chat._load_api_key("openai") == "sk-second"
    _put(first, "openai", "api_key", "sk-first\n")
    assert telegram_chat._load_api_key("openai") == "sk-first", "the first non-empty directory wins"


def test_blank_directory_or_foreign_service_files_in_a_key_directory_are_no_key(monkeypatch, tmp_path):
    from hub._services.chat import telegram_chat

    home = _fresh_home(monkeypatch, tmp_path)
    keys = home / "host-keys"
    monkeypatch.setenv("BACH_API_KEY_DIRS", str(keys))
    _put(keys, "openai", "api_key", " \n")
    assert telegram_chat._load_api_key_with_ref("openai") == ("", None)
    (keys / "anthropic" / "api_key").mkdir(parents=True)  # a directory where the file should be
    assert telegram_chat._load_api_key_with_ref("claude-api") == ("", None)
    assert cloud_model_dependency("claude-api", "claude-sonnet-4-6") is None
    _put(keys, "anthropic", "other_key", "sk-not-the-agreed-name")  # only the agreed file name counts
    assert telegram_chat._load_api_key("claude-api") == ""
    (keys / "anthropic" / "api_key").rmdir()
    _put(keys, "anthropic", "api_key", "sk-anthropic-only")
    assert telegram_chat._load_api_key("openai") == "", "the anthropic directory never serves openai"
    monkeypatch.setenv("BACH_API_KEY_DIRS", str(keys / "missing"))  # a configured directory that does not exist
    assert telegram_chat._load_api_key("claude-api") == ""


def test_a_key_from_a_configured_directory_gets_the_controller_route_stamp(monkeypatch, tmp_path):
    from hub._services.chat import telegram_chat
    from hub._services.llm.controller_route import route_snapshot

    home = _fresh_home(monkeypatch, tmp_path)
    monkeypatch.setattr(telegram_chat, "_backends_pool", {})
    # no key anywhere: the factory still builds a backend, but it carries no controller route stamp
    for backend_id in ("openai", "claude-api"):
        assert route_snapshot(telegram_chat._get_or_create_backend(backend_id)) is None
    telegram_chat._backends_pool.clear()
    keys = home / "host-keys"
    _put(keys, "openai", "api_key", "sk-dir-openai\n")
    _put(keys, "anthropic", "api_key", "sk-dir-anthropic\n")
    monkeypatch.setenv("BACH_API_KEY_DIRS", str(keys))
    snapshots = {}
    for backend_id in ("openai", "claude-api"):
        snapshot = route_snapshot(telegram_chat._get_or_create_backend(backend_id))
        assert snapshot is not None and snapshot["backend_id"] == backend_id, backend_id
        snapshots[backend_id] = snapshot
    assert snapshots["openai"]["route_sha256"] != snapshots["claude-api"]["route_sha256"]
    assert "sk-dir" not in repr(snapshots), "the key never appears in the public snapshot"
