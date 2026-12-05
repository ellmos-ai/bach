"""A finish that outlives the 8 s Control request is polled to its final state; real errors still surface; the cap holds."""
import asyncio

import httpx
import pytest
from gui.api import report_provider as rp
from hub._services.document.report_provider_contract import ReportResult

RUN = "run_0123456789abcdef"
APPROVAL = {"confirmation": "x"}


def state(status, reason=None, refs=None):
    value = {"schema": rp.SCHEMA, "run_id": RUN, "status": status, "review_required": True}
    if reason:
        value["reason_code"] = reason
    if refs is not None:
        value["artifact_refs"] = refs
    return value


class Script:
    """Replaces _request: the first POST times out (or fails), later GETs answer from a list."""

    def __init__(self, first, states):
        self.first, self.states, self.calls = first, list(states), []

    async def __call__(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint))
        if method == "POST":
            if isinstance(self.first, Exception):
                raise self.first
            return self.first
        item = self.states.pop(0) if self.states else self.states_default
        if isinstance(item, Exception):
            raise item
        return item

    states_default = state("unknown", "provider_unavailable")


@pytest.fixture
def provider(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(rp.asyncio, "sleep", instant)
    return rp._ControlReportProvider("device-token-not-used")


def run(coro):
    return asyncio.run(coro)


def use(monkeypatch, provider, script):
    monkeypatch.setattr(provider, "_request", script)
    return script


def test_a_finish_that_times_out_is_polled_until_the_draft_is_final(monkeypatch, provider):
    script = use(monkeypatch, provider, Script(rp._ControlTimeout("t"), [
        state("unknown", "provider_unavailable"), state("unknown", "provider_unavailable"), state("prepared"),
        state("draft", "draft_created", ["artifact_1"]), state("draft", "draft_created", ["artifact_1"])]))
    result = run(provider.finish(RUN, APPROVAL))
    assert result["status"] == "draft" and result["effect"] == "completed" and result["reason_code"] == "draft_created"
    assert result["artifact_refs"] == ["artifact_1"], "the refs of the draft come from the status"
    assert script.calls[0] == ("POST", "reports/finish") and all(call == ("GET", "reports/status") for call in script.calls[1:])
    assert ReportResult.from_wire(result, expected_run_id=RUN).status == "draft", "valid for the adapter's result contract"


def test_a_quick_finish_is_not_polled(monkeypatch, provider):
    quick = {"schema": rp.SCHEMA, "run_id": RUN, "status": "draft", "effect": "completed", "reason_code": "draft_created",
             "artifact_refs": ["artifact_1"], "review_required": True}
    script = use(monkeypatch, provider, Script(quick, []))
    assert run(provider.finish(RUN, APPROVAL)) == quick
    assert script.calls == [("POST", "reports/finish")]


def test_a_real_error_of_the_first_request_is_not_turned_into_polling(monkeypatch, provider):
    script = use(monkeypatch, provider, Script(RuntimeError("control_report_provider_unavailable"), [state("draft"), state("draft")]))
    with pytest.raises(RuntimeError, match="unavailable"):
        run(provider.finish(RUN, APPROVAL))
    assert script.calls == [("POST", "reports/finish")], "no status polling after a real failure"


def test_a_final_blocked_state_is_reported_with_its_reason(monkeypatch, provider):
    use(monkeypatch, provider, Script(rp._ControlTimeout("t"), [state("blocked", "provider_route_unverified")] * 2))
    result = run(provider.finish(RUN, APPROVAL))
    assert (result["status"], result["effect"], result["reason_code"]) == ("blocked", "none", "provider_route_unverified")
    assert ReportResult.from_wire(result, expected_run_id=RUN).status == "blocked"
    use(monkeypatch, provider, Script(rp._ControlTimeout("t"), [state("blocked", "provider_effect_unknown")] * 2))
    result = run(provider.finish(RUN, APPROVAL))
    assert (result["status"], result["effect"]) == ("blocked", "unknown")


def test_a_final_state_must_be_read_twice_before_it_counts(monkeypatch, provider):
    # a single blocked read between busy answers (the owner's placeholder) is not the result
    script = use(monkeypatch, provider, Script(rp._ControlTimeout("t"), [
        state("blocked", "provider_effect_unknown"), state("unknown", "provider_unavailable"),
        state("draft"), state("draft")]))
    result = run(provider.finish(RUN, APPROVAL))
    assert result["status"] == "draft"
    assert len(script.calls) == 5


def test_status_errors_while_polling_are_retried(monkeypatch, provider):
    use(monkeypatch, provider, Script(rp._ControlTimeout("t"), [
        rp._ControlTimeout("slow"), RuntimeError("down"), state("draft"), state("draft")]))
    assert run(provider.finish(RUN, APPROVAL))["status"] == "draft"


def test_the_overall_cap_ends_the_wait_with_an_unknown_effect(monkeypatch, provider):
    clock = {"now": 0.0}

    async def tick(_seconds):
        clock["now"] += 100.0

    monkeypatch.setattr(rp.asyncio, "sleep", tick)
    monkeypatch.setattr(rp.time, "monotonic", lambda: clock["now"])
    monkeypatch.setenv(rp.FINISH_MAX_WAIT_ENV, "300")
    script = use(monkeypatch, provider, Script(rp._ControlTimeout("t"), []))
    result = run(provider.finish(RUN, APPROVAL))
    assert (result["status"], result["effect"], result["reason_code"]) == ("unavailable", "unknown", "provider_effect_unknown")
    assert result["artifact_refs"] == [] and result["review_required"] is True
    assert ReportResult.from_wire(result, expected_run_id=RUN).effect == "unknown"
    assert 2 <= len(script.calls) <= 5, script.calls  # bounded by the cap, not endless


def test_the_cap_setting_is_clamped_and_garbage_falls_back(monkeypatch):
    for raw, expected in (("5", 30.0), ("99999", 7200.0), ("abc", rp.FINISH_MAX_WAIT_DEFAULT), ("nan", rp.FINISH_MAX_WAIT_DEFAULT)):
        monkeypatch.setenv(rp.FINISH_MAX_WAIT_ENV, raw)
        assert rp._finish_max_wait() == expected, raw
    monkeypatch.delenv(rp.FINISH_MAX_WAIT_ENV)
    assert rp._finish_max_wait() == rp.FINISH_MAX_WAIT_DEFAULT


def test_an_httpx_timeout_becomes_a_control_timeout_other_errors_stay_unavailable(monkeypatch):
    import gui.api.worker_status_adapter as adapter_module

    monkeypatch.setattr(adapter_module, "_control_context", lambda token: ("http://control.invalid", {}, lambda payload: True))

    class Client:
        def __init__(self, failure):
            self.failure = failure

        def __call__(self, **kwargs):
            self.kwargs = kwargs
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, *args, **kwargs):
            raise self.failure

    monkeypatch.setattr(rp.httpx, "AsyncClient", Client(httpx.ReadTimeout("slow")))
    with pytest.raises(rp._ControlTimeout):
        asyncio.run(rp._ControlReportProvider("t")._request("GET", "reports/capabilities"))
    monkeypatch.setattr(rp.httpx, "AsyncClient", Client(httpx.ConnectError("down")))
    with pytest.raises(RuntimeError) as err:
        asyncio.run(rp._ControlReportProvider("t")._request("GET", "reports/capabilities"))
    assert not isinstance(err.value, rp._ControlTimeout)


class StatusProvider:
    def __init__(self, value):
        self.value = value

    async def status(self, run_id):
        return self.value


def adapter_status(value):
    from hub._services.document.report_provider_adapter import ReportProviderAdapter

    return asyncio.run(ReportProviderAdapter(StatusProvider(value)).status(RUN))


def test_the_adapter_passes_the_artifact_refs_of_a_draft_status_and_nothing_else():
    ok = adapter_status(state("draft", "draft_created", ["artifact_1", "artifact_2"]))
    assert ok["status"] == "draft" and ok["artifact_refs"] == ["artifact_1", "artifact_2"]
    assert "artifact_refs" not in adapter_status(state("draft", "draft_created"))
    for bad in (
        state("prepared", None, ["artifact_1"]),  # refs only for a draft
        state("draft", "draft_created", ["artifact_1", "artifact_1"]),  # duplicates
        state("draft", "draft_created", ["not an opaque ref!"]),
        state("draft", "draft_created", "artifact_1"),  # not a list
        dict(state("draft", "draft_created", ["artifact_1"]), private_path="x"),
    ):
        assert adapter_status(bad)["status"] == "unknown", bad


def test_a_running_run_is_visible_as_running_and_polling_waits_for_it(monkeypatch, provider):
    # the provider's run store says "running" while a finish is executing; the adapter used to turn that into unknown
    running = adapter_status(state("running", "provider_effect_unknown"))
    assert running["status"] == "running" and running["reason_code"] == "provider_effect_unknown"
    script = use(monkeypatch, provider, Script(rp._ControlTimeout("t"), [
        state("running", "provider_effect_unknown")] * 3 + [state("draft", "draft_created", ["artifact_1"])] * 2))
    result = run(provider.finish(RUN, APPROVAL))
    assert result["status"] == "draft" and result["artifact_refs"] == ["artifact_1"]
    assert len(script.calls) == 6
