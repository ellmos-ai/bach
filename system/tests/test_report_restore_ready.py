# SPDX-License-Identifier: MIT
"""BachDocumentAnonymizerPort.verify_restore_ready: Nachweis der Rückübersetzung vor jedem Cloud-Aufruf.

Nur erfundene Fixtures. Async-Fälle laufen über ``asyncio.run``, damit kein pytest-asyncio-Plugin nötig ist.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets

import pytest
from hub._services.document.report_provider_adapter import (
    BachDocumentAnonymizerPort,
    ReportHostPortError,
    build_report_host_ports,
)
from hub._services.document.report_provider_contract import ReportContractError

_RUN = "run-test"
_SUBJECT = "sub_" + "1" * 48
_SOURCES = ("src_" + "2" * 48, "src_" + "3" * 48)
_PROFILE = {"profile_id": "profile_" + "3" * 32, "policy_version": "policy_1"}
_FIELDS = ("verified", "coverage", "policy_version", "run_id", "source_ref", "source_revision",
           "artifact_ref", "receipt_ref", "input_sha256", "output_sha256")


class _Store:
    def __init__(self):
        self.items = {}

    def put(self, run_id, content, media_type):
        ref = "art_" + secrets.token_hex(24)
        self.items[run_id, ref] = content
        return {"artifact_ref": ref, "content_sha256": hashlib.sha256(content).hexdigest()}

    def read(self, run_id, artifact_ref):
        return self.items[run_id, artifact_ref]

    def delete(self, run_id, artifact_ref):
        return self.items.pop((run_id, artifact_ref), None) is not None


class _Receipts:
    def __init__(self):
        self.items = {}

    def issue(self, payload):
        ref = "rcpt_" + secrets.token_hex(24)
        self.items[ref] = {**payload, "receipt_ref": ref, "verified": True}
        return {key: self.items[ref][key] for key in _FIELDS}

    def verify(self, receipt_ref, expected):
        record = self.items[receipt_ref]
        return {**{key: record[key] for key in _FIELDS},
                "verified": all(record.get(key) == value for key, value in expected.items())}


def _profile(profile_id, policy_version):
    return {"profile_id": profile_id, "policy_version": policy_version, "profile": {
        "client_id": "synthetic-client", "tarnname": "Testperson", "fake_geburtsdatum": "01.01.2000",
        "mappings": {"names": {"Sample Person": "Example Person"}}, "created": "2026-10-11", "version": 1,
        "whitelist": [],
    }}


def _restore(report, receipt_refs, *, run_id):
    return json.loads(json.dumps(report).replace("Example Person", "Sample Person"))


def _config(**extra):
    return {"artifact_store": _Store(), "profile_factory": _profile, "receipt_authority": _Receipts(), **extra}


def _port(proof=lambda **binding: {**binding, "verified": True}):
    return build_report_host_ports(
        anonymizer=_config(restore_report=_restore, verify_restore_ready=proof)
    )["anonymizer"]


async def _release(port, sources=_SOURCES, read=True):
    """Derselbe Ablauf wie im Provider: anonymisieren, Beleg prüfen, Artefakt lesen."""
    revisions, receipts, artifacts = [], [], []
    for number, source_ref in enumerate(sources):
        content = f"Sample Person completed synthetic assessment {number}.".encode()
        revision = hashlib.sha256(content).hexdigest()
        result = await port.anonymize({
            "source_ref": source_ref, "source_revision": revision, "media_type": "text/plain",
            "content": content, "anonymization_profile": _PROFILE,
        }, run_id=_RUN)
        assert result["status"] == "ok"
        receipt = await port.verify_receipt(
            result["receipt_ref"], run_id=_RUN, source_ref=source_ref, source_revision=revision,
            artifact_ref=result["artifact_ref"], expected_input_sha256=revision,
        )
        assert receipt["verified"] is True
        if read:
            assert b"Sample Person" not in await port.read_artifact(result["artifact_ref"], run_id=_RUN)
        revisions.append((source_ref, revision))
        receipts.append(result["receipt_ref"])
        artifacts.append(result["artifact_ref"])
    return {"run_id": _RUN, "subject_ref": _SUBJECT, "source_revisions": tuple(revisions),
            "receipt_refs": tuple(receipts)}, artifacts


@pytest.mark.parametrize("extra", [
    {},
    {"restore_report": _restore},
    {"verify_restore_ready": lambda **binding: {**binding, "verified": True}},
])
def test_method_is_absent_unless_the_host_can_restore(extra):
    port = build_report_host_ports(anonymizer=_config(**extra))["anonymizer"]
    assert not callable(getattr(port, "verify_restore_ready", None))
    with pytest.raises(ReportHostPortError, match="anonymization_unsupported"):
        asyncio.run(BachDocumentAnonymizerPort.verify_restore_ready(
            port, run_id=_RUN, subject_ref=_SUBJECT, source_revisions=(), receipt_refs=(),
        ))


def test_proof_repeats_the_exact_binding_and_the_report_is_restored():
    async def check():
        port = _port()
        binding, _ = await _release(port)
        assert await port.verify_restore_ready(**binding) == {**binding, "verified": True}
        restored = await port.restore_report({"text": "Example Person"}, binding["receipt_refs"], run_id=_RUN)
        assert restored == {"text": "Sample Person"}
    asyncio.run(check())


def test_async_host_proof_is_awaited():
    async def proof(**binding):
        return {**binding, "verified": True}

    async def check():
        port = _port(proof)
        binding, _ = await _release(port)
        assert (await port.verify_restore_ready(**binding))["verified"] is True
    asyncio.run(check())


@pytest.mark.parametrize("change", [
    lambda b: {"receipt_refs": b["receipt_refs"][:1]},
    lambda b: {"receipt_refs": b["receipt_refs"][:1], "source_revisions": b["source_revisions"][:1]},
    lambda b: {"receipt_refs": b["receipt_refs"][::-1]},
    lambda b: {"receipt_refs": (b["receipt_refs"][0], "rcpt_" + "9" * 48)},
    lambda b: {"source_revisions": (b["source_revisions"][0], (_SOURCES[1], "0" * 64))},
    lambda b: {"source_revisions": (b["source_revisions"][0],) * 2},
    lambda b: {"run_id": "run-other"},
    lambda b: {"receipt_refs": (), "source_revisions": ()},
])
def test_binding_must_name_exactly_the_released_artifacts(change):
    asked = []

    def proof(**binding):
        asked.append(binding)
        return {**binding, "verified": True}

    async def check():
        port = _port(proof)
        binding, _ = await _release(port)
        with pytest.raises(ReportHostPortError, match="anonymization_unsupported"):
            await port.verify_restore_ready(**{**binding, **change(binding)})
    asyncio.run(check())
    assert asked == []


@pytest.mark.parametrize("change", [
    {"receipt_refs": "rcpt"}, {"source_revisions": "src"}, {"source_revisions": (("only-one",),)},
    {"subject_ref": "not opaque!"},
])
def test_malformed_binding_is_rejected(change):
    async def check():
        port = _port()
        binding, _ = await _release(port)
        with pytest.raises(ReportContractError):
            await port.verify_restore_ready(**{**binding, **change})
    asyncio.run(check())


@pytest.mark.parametrize("answer", [
    None, True, {}, {"verified": True},
    lambda b: {**b, "verified": 1},
    lambda b: {**b, "verified": False},
    lambda b: {**b, "verified": True, "subject_ref": "sub_" + "7" * 48},
    lambda b: {**b, "verified": True, "extra": "x"},
])
def test_incomplete_or_foreign_host_answer_fails_closed(answer):
    async def check():
        port = _port(lambda **binding: answer(binding) if callable(answer) else answer)
        binding, _ = await _release(port)
        with pytest.raises(ReportHostPortError, match="anonymization_unsupported"):
            await port.verify_restore_ready(**binding)
    asyncio.run(check())


def test_host_error_does_not_leak_private_details():
    def proof(**binding):
        raise RuntimeError("Sample Person")

    async def check():
        port = _port(proof)
        binding, _ = await _release(port)
        with pytest.raises(ReportHostPortError) as error:
            await port.verify_restore_ready(**binding)
        assert str(error.value) == "anonymization_unsupported" and error.value.__cause__ is None
    asyncio.run(check())


def test_unread_or_deleted_artifacts_are_not_restore_ready():
    async def check():
        port = _port()
        binding, _ = await _release(port, read=False)
        with pytest.raises(ReportHostPortError, match="anonymization_unsupported"):
            await port.verify_restore_ready(**binding)
        port = _port()
        binding, artifacts = await _release(port)
        assert (await port.delete_run_artifacts(_RUN, artifacts))["complete"] is True
        with pytest.raises(ReportHostPortError, match="anonymization_unsupported"):
            await port.verify_restore_ready(**binding)
    asyncio.run(check())


def test_installed_foerderplaner_accepts_the_proof():
    """Läuft nur, wo foerderplaner_reports installiert ist: dessen eigene Prüfung gegen den echten Anschluss."""
    provider = pytest.importorskip("foerderplaner_reports.provider")

    async def check():
        port = _port()
        binding, _ = await _release(port)
        assert provider._verified_bound(await port.verify_restore_ready(**binding), binding)
        methods = ("anonymize", "verify_receipt", "read_artifact", "verify_restore_ready", "restore_report")
        assert provider._has_methods(port, methods)
        assert not provider._has_methods(build_report_host_ports(anonymizer=_config())["anonymizer"], methods)
    asyncio.run(check())
