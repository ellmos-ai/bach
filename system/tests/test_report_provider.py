from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hub._services.document.report_provider_adapter import (
    BachOperatorConfirmationPort,
    BachDocumentAnonymizerPort,
    BachDocumentReaderPort,
    BachModelRoutePort,
    BachWordTemplatePort,
    OwnerExecutionProfileReader,
    ReportHostPortError,
    ReportProviderAdapter,
    build_report_host_ports,
    load_report_provider,
)
from hub._services.document.report_provider_contract import (
    PROVIDER_REASON_CODES,
    SCHEMA,
    PreparedRun,
    ProviderCapabilities,
    ReportContractError,
    ReportRequest,
    ReportResult,
    WatcherConfig,
)


_SUBJECT_REF = "sub_" + "1" * 48
_SOURCE_REF = "src_" + "2" * 48
_SOURCE_REVISION = hashlib.sha256(b"synthetic source bytes").hexdigest()
_TEMPLATE_REVISION = "template_revision_1"
_DOCX_MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_CAPABILITIES = {
    "schema": SCHEMA,
    "available": True,
    "modes": ["local"],
    "watcher_available": True,
    "mode_statuses": {
        "local": {"available": True},
        "cloud": {"available": False, "reason_code": "cloud_consent_unavailable"},
        "hybrid": {"available": False, "reason_code": "hybrid_policy_unavailable"},
    },
}


def _request_wire():
    from datetime import datetime, timedelta, timezone

    stable = {
        "schema": SCHEMA,
        "request_id": "request-opaque-1",
        "subject_ref": _SUBJECT_REF,
        "source_refs": [_SOURCE_REF],
        "period_start": "2026-01-01",
        "period_end": "2026-01-31",
        "mode": "local",
        "template_id": "template-opaque-1",
    }
    digest = hashlib.sha256(
        json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        **stable,
        "mode_consent": {
            "mode": "local",
            "consent_ref": "consent-opaque-1",
            "request_id": stable["request_id"],
            "request_digest": digest,
            "approved": True,
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        },
    }


@pytest.mark.asyncio
async def test_goal_source_binding_round_trips_and_requires_a_matching_prepared_echo():
    from datetime import datetime, timedelta, timezone

    original = _request_wire()
    request = dict(original)
    goal_source = {"source_ref": _SOURCE_REF, "source_revision": _SOURCE_REVISION}
    request["goal_source"] = goal_source
    with pytest.raises(ReportContractError, match="consent_request_digest_mismatch"):
        ReportRequest.from_wire(request)
    stable = {key: value for key, value in request.items() if key != "mode_consent"}
    digest = hashlib.sha256(
        json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    request["mode_consent"] = {**original["mode_consent"], "request_digest": digest}
    assert ReportRequest.from_wire(original).to_wire() == original
    assert ReportRequest.from_wire(request).to_wire() == request
    with pytest.raises(ReportContractError, match="invalid_goal_source"):
        ReportRequest.from_wire({**request, "goal_source": {**goal_source, "source_ref": "src_" + "a" * 48}})

    async def prepare(incoming):
        assert incoming == request
        return {
            "schema": SCHEMA, "run_id": "run_fixture", "status": "prepared", "preview_ref": "preview_fixture",
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            "request_digest": digest, "source_revision": _SOURCE_REVISION, "template_revision": _TEMPLATE_REVISION,
            "source_count": 1, "reason_code": None, **echo,
        }

    echo = {}
    adapter = ReportProviderAdapter(SimpleNamespace(prepare=prepare))
    with pytest.raises(ReportContractError, match="goal_source_preview_mismatch"):
        await adapter.prepare(request)
    echo["goal_source"] = goal_source
    assert (await adapter.prepare(request))["goal_source"] == goal_source


def _watcher_wire(*, enabled=True, subject_refs=None):
    from datetime import datetime, timedelta, timezone

    return {
        "schema": SCHEMA,
        "enabled": enabled,
        "auto_finish": False,
        "subject_refs": [_SUBJECT_REF] if subject_refs is None and enabled else (subject_refs or []),
        "mode": "local",
        "template_id": "template-opaque-1",
        "period_start": "2026-01-01",
        "period_end": "2026-01-31",
        "consent_ref": "consent-opaque-1",
        "consent_expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
    }


def test_capabilities_wire_keeps_per_mode_availability_and_neutral_reasons():
    parsed = ProviderCapabilities.from_wire(_CAPABILITIES)

    assert parsed.to_wire() == {
        **_CAPABILITIES,
        "modes": ["local"],
    }


def test_provider_reason_vocabulary_matches_the_normalized_facade_set():
    assert PROVIDER_REASON_CODES == frozenset({
        "prepared", "draft_created", "cleanup_completed", "watcher_configured",
        "watcher_state_read", "watcher_tick_completed", "provider_configured",
        "provider_not_configured", "provider_unavailable", "provider_invalid_request",
        "provider_consent_denied", "provider_consent_expired", "provider_source_unavailable",
        "provider_source_changed", "provider_template_unavailable", "provider_template_changed",
        "provider_run_store_unavailable", "provider_run_conflict", "provider_finish_denied",
        "provider_route_unverified", "provider_anonymization_unsupported",
        "provider_anonymization_receipt_invalid", "provider_hybrid_schema_invalid",
        "provider_report_schema_invalid", "provider_render_unavailable", "provider_effect_unknown",
        "provider_cleanup_denied", "provider_cleanup_unavailable", "provider_cleanup_partial",
        "provider_run_not_found", "provider_watcher_disabled", "provider_watcher_unavailable",
        "provider_watcher_consent_denied",
    })


@pytest.mark.parametrize("update", [
    {"mode_statuses": None},
    {"modes": ["local", "cloud"]},
    {"modes": ["local", "local"]},
    {"available": False},
    {"private_prompt": "must not enter public capabilities"},
    {"mode_statuses": {
        "local": {"available": True},
        "cloud": {"available": False, "reason_code": "private/path"},
        "hybrid": {"available": False, "reason_code": "hybrid_policy_unavailable"},
    }},
    {"mode_statuses": {
        "local": {"available": True},
        "cloud": {"available": False, "reason_code": "provider.source_unavailable"},
        "hybrid": {"available": False, "reason_code": "hybrid_policy_unavailable"},
    }},
])
def test_capabilities_reject_mismatched_or_private_projection(update):
    payload = {**_CAPABILITIES, **update}
    with pytest.raises(ReportContractError):
        ProviderCapabilities.from_wire(payload)


@pytest.mark.asyncio
async def test_unavailable_capabilities_preserve_reason_for_each_mode():
    result = await ReportProviderAdapter.unavailable("provider_missing").capabilities()
    parsed = ProviderCapabilities.from_wire(result)

    assert parsed.available is False
    assert parsed.modes == ()
    assert parsed.reason_code == "provider_missing"
    assert all(
        parsed.mode_statuses[mode]["reason_code"] == "provider_missing"
        for mode in ("local", "cloud", "hybrid")
    )


@pytest.mark.parametrize("subject_refs", [
    [],
    [_SUBJECT_REF, _SUBJECT_REF],
    ["private-person-name"],
    ["sub_" + "a" * 47],
    ["sub_" + format(index, "048x") for index in range(201)],
])
def test_enabled_watcher_requires_bounded_unique_opaque_subject_scope(subject_refs):
    with pytest.raises(ReportContractError):
        WatcherConfig.from_wire(_watcher_wire(subject_refs=subject_refs))


def test_disabled_watcher_can_be_configured_with_empty_subject_scope():
    config = WatcherConfig.from_wire(_watcher_wire(enabled=False, subject_refs=[]))

    assert config.enabled is False
    assert config.subject_refs == ()
    assert config.to_wire()["subject_refs"] == []
    assert config.to_wire()["schema"] == SCHEMA


def test_watcher_rejects_wrong_or_missing_schema():
    for payload in (
        {key: value for key, value in _watcher_wire().items() if key != "schema"},
        {**_watcher_wire(), "schema": "foerderplaner.report.v1"},
    ):
        with pytest.raises(ReportContractError, match="invalid_watcher_schema"):
            WatcherConfig.from_wire(payload)


def test_prepared_run_source_count_matches_request_bound():
    valid = {
        "schema": SCHEMA,
        "run_id": "run-opaque-200",
        "status": "prepared",
        "preview_ref": "preview-opaque-200",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "request_digest": hashlib.sha256(b"request").hexdigest(),
        "source_revision": hashlib.sha256(b"sources").hexdigest(),
        "template_revision": "template_revision_1",
        "source_count": 200,
        "reason_code": None,
    }
    assert PreparedRun.from_wire(valid).source_count == 200
    with pytest.raises(ReportContractError, match="invalid_source_count"):
        PreparedRun.from_wire({**valid, "source_count": 201})


def test_prepared_run_rejects_non_neutral_reason_code():
    blocked = {
        "schema": SCHEMA,
        "run_id": None,
        "status": "blocked",
        "preview_ref": None,
        "expires_at": None,
        "request_digest": hashlib.sha256(b"request").hexdigest(),
        "source_revision": None,
        "template_revision": None,
        "source_count": 0,
        "reason_code": "provider_source_unavailable",
    }
    assert PreparedRun.from_wire(blocked).reason_code == "provider_source_unavailable"
    with pytest.raises(ReportContractError, match="invalid_reason_code"):
        PreparedRun.from_wire({**blocked, "reason_code": "private_directory_name"})
    with pytest.raises(ReportContractError, match="invalid_reason_code"):
        PreparedRun.from_wire({**blocked, "reason_code": "provider.source_unavailable"})


def test_report_result_rejects_non_neutral_reason_code():
    draft = {
        "schema": SCHEMA,
        "run_id": "run-opaque-1",
        "status": "draft",
        "effect": "completed",
        "reason_code": "draft_created",
        "artifact_refs": ["artifact-opaque-1"],
        "review_required": True,
    }
    assert ReportResult.from_wire(draft).reason_code == "draft_created"
    assert ReportResult.from_wire({
        **draft,
        "reason_code": "provider_source_unavailable",
        "status": "blocked",
        "effect": "none",
        "artifact_refs": [],
    }).reason_code == "provider_source_unavailable"
    with pytest.raises(ReportContractError, match="invalid_reason_code"):
        ReportResult.from_wire({**draft, "reason_code": "private_directory_name"})
    with pytest.raises(ReportContractError, match="invalid_reason_code"):
        ReportResult.from_wire({**draft, "reason_code": "provider.source_unavailable"})
_MINIMAL_TEXT_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 100]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj
4 0 obj<</Length 54>>stream
BT /F1 12 Tf 20 50 Td (Probe Dokument Text) Tj ET
endstream
endobj
5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj
xref
0 6
trailer<</Size 6/Root 1 0 R>>
startxref
0
%%EOF
"""


class _SourceProvider:
    def __init__(self, payload):
        self.payload = payload

    async def list_sources(self, subject_ref):
        assert subject_ref == _SUBJECT_REF
        return self.payload


@pytest.mark.asyncio
async def test_list_sources_projects_only_complete_opaque_metadata():
    provider = _SourceProvider({
        "schema": SCHEMA,
        "complete": True,
        "sources": [{
            "source_ref": _SOURCE_REF,
            "source_revision": _SOURCE_REVISION,
            "media_type": "text/plain",
        }],
    })

    result = await ReportProviderAdapter(provider).list_sources(_SUBJECT_REF)

    assert result == {
        "schema": SCHEMA,
        "complete": True,
        "sources": [{
            "source_ref": _SOURCE_REF,
            "source_revision": _SOURCE_REVISION,
            "media_type": "text/plain",
        }],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"schema": SCHEMA, "complete": False, "sources": []},
    {"schema": SCHEMA, "complete": False, "sources": [{
        "source_ref": _SOURCE_REF,
        "source_revision": _SOURCE_REVISION,
        "media_type": "text/plain",
    }]},
    {"schema": SCHEMA, "complete": True, "sources": [{
        "source_ref": _SOURCE_REF,
        "source_revision": _SOURCE_REVISION,
        "media_type": "text/plain",
    }] * 201},
    {"schema": SCHEMA, "complete": True, "sources": [{
        "source_ref": "private-file-name.docx",
        "source_revision": _SOURCE_REVISION,
        "media_type": _DOCX_MEDIA,
    }]},
    {"schema": SCHEMA, "complete": True, "sources": [{
        "source_ref": _SOURCE_REF,
        "source_revision": _SOURCE_REVISION,
        "media_type": "text/plain",
        "display_name": "private name.docx",
    }]},
    {"schema": SCHEMA, "complete": True, "sources": [{
        "source_ref": _SOURCE_REF,
        "source_revision": _SOURCE_REVISION,
        "media_type": "text/plain",
        "reason_code": "private_directory_name",
    }]},
    {"schema": SCHEMA, "complete": True, "sources": [{
        "source_ref": _SOURCE_REF,
        "source_revision": "A" * 64,
        "media_type": "text/plain",
    }]},
])
async def test_list_sources_fails_closed_on_incomplete_or_unprojectable_data(payload):
    result = await ReportProviderAdapter(_SourceProvider(payload)).list_sources(_SUBJECT_REF)
    assert result == {"schema": SCHEMA, "complete": False, "sources": []}


@pytest.mark.asyncio
async def test_missing_source_listing_is_not_reported_as_an_empty_inventory():
    class NoCatalog:
        pass

    result = await ReportProviderAdapter(NoCatalog()).list_sources(_SUBJECT_REF)
    assert result == {"schema": SCHEMA, "complete": False, "sources": []}


def test_request_source_reference_bound_matches_private_catalog_bound():
    with pytest.raises(ReportContractError, match="invalid_source_refs"):
        ReportRequest.from_wire({
            "schema": SCHEMA,
            "request_id": "request-opaque-1",
            "subject_ref": _SUBJECT_REF,
            "source_refs": [_SOURCE_REF] * 201,
            "period_start": "2026-01-01",
            "period_end": "2026-01-31",
            "mode": "local",
            "template_id": "template-opaque-1",
            "mode_consent": {},
        })


class _FileArtifactStore:
    """Small persistent test store; it never reads caller-selected paths."""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _directory(self, run_id: str) -> Path:
        digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
        directory = self.root / digest
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return directory

    def put(self, run_id: str, content: bytes, media_type: str):
        artifact_ref = "art_" + secrets.token_hex(24)
        path = self._directory(run_id) / (artifact_ref + ".bin")
        path.write_bytes(content)
        return {"artifact_ref": artifact_ref, "content_sha256": hashlib.sha256(content).hexdigest()}

    def read(self, run_id: str, artifact_ref: str) -> bytes:
        return (self._directory(run_id) / (artifact_ref + ".bin")).read_bytes()

    def delete(self, run_id: str, artifact_ref: str) -> bool:
        path = self._directory(run_id) / (artifact_ref + ".bin")
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False


class _FileReceiptAuthority:
    """Durable test receipt authority with exact run/source/output bindings."""

    _PUBLIC_FIELDS = (
        "verified", "coverage", "policy_version", "run_id", "source_ref",
        "source_revision", "artifact_ref", "receipt_ref", "input_sha256",
        "output_sha256",
    )

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def issue(self, payload):
        receipt_ref = "rcpt_" + secrets.token_hex(24)
        record = {**payload, "receipt_ref": receipt_ref, "verified": True, "coverage": "complete"}
        (self.root / (receipt_ref + ".json")).write_text(
            json.dumps(record, sort_keys=True), encoding="utf-8"
        )
        return {key: record[key] for key in self._PUBLIC_FIELDS}

    def verify(self, receipt_ref, expected):
        record = json.loads((self.root / (receipt_ref + ".json")).read_text(encoding="utf-8"))
        projected = {**record, "verified": record.get("verified") is True and all(
            record.get(key) == value for key, value in expected.items()
        )}
        return {key: projected[key] for key in self._PUBLIC_FIELDS}

    def verify_report(self, report, receipt_refs):
        return {"verified": bool(receipt_refs)}


class _ProfileFactory:
    def create(self, profile_id, policy_version):
        return {
            "profile_id": profile_id,
            "policy_version": policy_version,
            "profile": {
                "client_id": "synthetic-client",
                "tarnname": "Testperson",
                "fake_geburtsdatum": "01.01.2000",
                "mappings": {"names": {"Sample Person": "Example Person"}},
                "created": "2026-10-11",
                "version": 1,
                "whitelist": [],
            },
        }


def test_document_reader_uses_generic_pipeline_and_hashes_source_revision(tmp_path):
    source = tmp_path / "synthetic.txt"
    source.write_text("Synthetic report content.", encoding="utf-8")
    revision = hashlib.sha256(source.read_bytes()).hexdigest()

    result = BachDocumentReaderPort().extract(source, expected_revision=revision, run_id="run-test")

    assert result == {
        "content": "Synthetic report content.",
        "media_type": "text/plain",
        "source_revision": revision,
        "complete": True,
    }


def test_document_reader_supports_legacy_doc_only_after_complete_generic_extraction(tmp_path):
    source = tmp_path / "synthetic.doc"
    source.write_bytes(_DOC_BYTES)
    revision = hashlib.sha256(source.read_bytes()).hexdigest()

    class CompleteExtractor:
        def __init__(self):
            self.seen = None

        def _extract_text_from_file(self, path):
            self.seen = Path(path).suffix
            return "Complete legacy Word text"

    service = CompleteExtractor()
    result = BachDocumentReaderPort(service).extract(
        source, expected_revision=revision, run_id="run-test"
    )

    assert result == {
        "content": "Complete legacy Word text",
        "media_type": "text/plain",
        "source_revision": revision,
        "complete": True,
    }
    assert service.seen == ".doc"


def test_document_reader_rejects_legacy_doc_extraction_marker(tmp_path, monkeypatch):
    _fake_tools(monkeypatch, {"antiword"}, lambda args, data: None)  # converter present but unable to read the file
    source = tmp_path / "synthetic.doc"
    source.write_bytes(_DOC_BYTES)
    revision = hashlib.sha256(source.read_bytes()).hexdigest()

    class FailedExtractor:
        def _extract_text_from_file(self, _path):
            return "[.doc-Extraktion fehlgeschlagen - converter unavailable]"

    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort(FailedExtractor()).extract(
            source, expected_revision=revision, run_id="run-test"
        )
    assert error.value.reason_code == "source_extraction_incomplete"


def test_document_reader_supports_complete_text_only_pdf(tmp_path):
    source = tmp_path / "synthetic.pdf"
    source.write_bytes(_MINIMAL_TEXT_PDF)
    revision = hashlib.sha256(source.read_bytes()).hexdigest()

    result = BachDocumentReaderPort().extract(source, expected_revision=revision, run_id="run-test")

    assert result == {
        "content": "Probe Dokument Text",
        "media_type": "text/plain",
        "source_revision": revision,
        "complete": True,
    }


def test_document_reader_rejects_partial_pdf_with_blank_page(tmp_path, monkeypatch):
    from io import BytesIO

    _fake_tools(monkeypatch, set(), lambda args, data: None)  # no tesseract: a page without text cannot be attested

    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(BytesIO(_MINIMAL_TEXT_PDF))
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    writer.add_blank_page(width=200, height=100)
    source = tmp_path / "partial.pdf"
    with source.open("wb") as target:
        writer.write(target)
    revision = hashlib.sha256(source.read_bytes()).hexdigest()

    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort().extract(source, expected_revision=revision, run_id="run-test")
    assert error.value.reason_code == "source_extraction_incomplete"


_DOC_BYTES = bytes.fromhex("d0cf11e0a1b11ae1") + b"synthetic legacy Word fixture"


def _png_bytes():
    pytest.importorskip("PIL")
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (16, 16), "white").save(buffer, "PNG")
    return buffer.getvalue()


def _fake_tools(monkeypatch, present, answer):
    """Pretend only the tools in `present` are on PATH; `answer(args, data)` stands in for every subprocess call."""
    calls = []

    def run(args, data=None, budget=None):
        calls.append((list(args), data))
        return answer(list(args), data)

    monkeypatch.setattr(
        BachDocumentReaderPort, "_tool", staticmethod(lambda name: "/fake/" + name if name in present else None)
    )
    monkeypatch.setattr(BachDocumentReaderPort, "_run", staticmethod(run))
    return calls


def _read(source, reader=None):
    revision = hashlib.sha256(source.read_bytes()).hexdigest()
    return (reader or BachDocumentReaderPort()).extract(source, expected_revision=revision, run_id="run-test")


def _refusal(source, reader=None):
    with pytest.raises(ReportHostPortError) as error:
        _read(source, reader)
    return error.value.reason_code


def _text_and_blank_pdf(path):
    from io import BytesIO

    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.add_page(PdfReader(BytesIO(_MINIMAL_TEXT_PDF)).pages[0])
    writer.add_blank_page(width=200, height=100)
    with path.open("wb") as target:
        writer.write(target)
    return path


def test_document_reader_accepts_text_pdf_with_link_annotation(tmp_path):
    from io import BytesIO

    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link

    writer = PdfWriter()
    writer.add_page(PdfReader(BytesIO(_MINIMAL_TEXT_PDF)).pages[0])
    writer.add_annotation(page_number=0, annotation=Link(rect=(0, 0, 10, 10), url="https://example.invalid"))
    source = tmp_path / "linked.pdf"
    with source.open("wb") as target:
        writer.write(target)

    assert _read(source)["content"] == "Probe Dokument Text"


def test_document_reader_ocrs_pages_without_text_over_stdin(tmp_path, monkeypatch):
    source = _text_and_blank_pdf(tmp_path / "scan.pdf")

    def answer(args, data):
        return _png_bytes() if args[0].endswith("pdftoppm") else "Erkannter Text\n".encode()

    calls = _fake_tools(monkeypatch, {"pdftoppm", "tesseract"}, answer)

    assert _read(source)["content"] == "Probe Dokument Text\nErkannter Text"
    render, ocr = calls
    assert render[0][:1] == ["/fake/pdftoppm"] and "-f" in render[0] and render[0][render[0].index("-f") + 1:][:3] == ["2", "-l", "2"] and render[0][-1] == "-"
    assert ocr[0] == ["/fake/tesseract", "stdin", "stdout", "-l", "deu+eng"] and ocr[1].startswith(_png_bytes()[:8])


def test_document_reader_refuses_scan_when_ocr_or_renderer_is_missing(tmp_path, monkeypatch):
    source = _text_and_blank_pdf(tmp_path / "scan.pdf")
    _fake_tools(monkeypatch, set(), lambda args, data: None)
    assert _refusal(source) == "source_extraction_incomplete"

    monkeypatch.setitem(sys.modules, "fitz", None)  # optional PyMuPDF absent as well
    _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"text")
    assert _refusal(source) == "ocr_render_unavailable"

    _fake_tools(monkeypatch, {"pdftoppm", "tesseract"}, lambda args, data: _png_bytes() if "pdftoppm" in args[0] else b" \n")
    assert _refusal(source) == "source_extraction_incomplete"  # OCR found nothing: still incomplete


def _image_pdf(path, with_text=False):
    """One-page PDF whose page carries a (fictional) embedded image; optionally with the text layer of _MINIMAL_TEXT_PDF."""
    from io import BytesIO

    pytest.importorskip("PIL")
    from PIL import Image
    from pypdf import PdfReader

    Image.init()
    Image.new("RGB", (40, 40), "white").save(path, "PDF")
    if not with_text:
        return path
    page = PdfReader(str(path)).pages[0]
    page.merge_page(PdfReader(BytesIO(_MINIMAL_TEXT_PDF)).pages[0])
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_page(page)
    with path.open("wb") as target:
        writer.write(target)
    return path


def test_document_reader_keeps_text_layer_when_logo_image_has_no_ocr_text(tmp_path, monkeypatch):
    source = _image_pdf(tmp_path / "logo.pdf", with_text=True)
    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"  \n")  # logo: nothing recognized

    assert _read(source)["content"] == "Probe Dokument Text"
    assert len(calls) == 1 and calls[0][0][-2:] == ["-l", "deu+eng"]  # the image was read, no page was rendered


def test_document_reader_appends_image_text_to_the_text_layer(tmp_path, monkeypatch):
    source = _image_pdf(tmp_path / "stamp.pdf", with_text=True)
    _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: "Stempeltext\n".encode())

    assert _read(source)["content"] == "Probe Dokument Text\nStempeltext"


def test_document_reader_reads_scan_page_without_text_from_its_image(tmp_path, monkeypatch):
    source = _image_pdf(tmp_path / "scan.pdf")
    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: "Scantext\n".encode())

    assert _read(source)["content"] == "Scantext"
    assert [call[0][0] for call in calls] == ["/fake/tesseract"]  # no renderer needed


def test_document_reader_refuses_pdf_images_without_tesseract(tmp_path, monkeypatch):
    for with_text in (True, False):
        source = _image_pdf(tmp_path / f"images-{with_text}.pdf", with_text=with_text)
        _fake_tools(monkeypatch, set(), lambda args, data: None)
        assert _refusal(source) == "ocr_unavailable"


def test_document_reader_refuses_scan_page_whose_image_has_no_text(tmp_path, monkeypatch):
    source = _image_pdf(tmp_path / "empty-scan.pdf")
    _fake_tools(monkeypatch, {"tesseract", "pdftoppm"}, lambda args, data: b"")
    assert _refusal(source) == "source_extraction_incomplete"


def test_document_reader_converts_unreadable_image_formats_for_tesseract():
    pytest.importorskip("PIL")
    from PIL import Image

    image = SimpleNamespace(name="x0.jp2", image=Image.new("CMYK", (4, 4)), data=b"raw")
    assert BachDocumentReaderPort._image_png(image).startswith(b"\x89PNG")
    assert BachDocumentReaderPort._image_png(SimpleNamespace(name="x0.jpg", data=b"jpeg")) == b"jpeg"


def test_ocr_never_passes_non_image_bytes_to_tesseract(monkeypatch):
    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data, budget=None: b"leaked")
    # tesseract would read these bytes as a list of file names
    for data in (b"/etc/passwd\nC:/Users/x/secret.png\n", b"", _png_bytes()[:20], b"GIF89a" + b"0" * 30):
        with pytest.raises(ReportHostPortError) as error:
            BachDocumentReaderPort._ocr(data, "ocr_unavailable")
        assert error.value.reason_code == "unsupported_source"
    assert calls == []


def test_ocr_only_hands_reencoded_png_and_bounds_pixels(monkeypatch):
    pytest.importorskip("PIL")
    from io import BytesIO

    from PIL import Image

    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data, budget=None: b"ok")
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, "TIFF")
    assert BachDocumentReaderPort._ocr(buffer.getvalue(), "ocr_unavailable") == "ok"
    assert calls[0][1].startswith(_png_bytes()[:8]) and calls[0][1] != buffer.getvalue()

    monkeypatch.setattr(BachDocumentReaderPort, "_MAX_IMAGE_PIXELS", 10)
    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort._ocr(_png_bytes(), "ocr_unavailable")
    assert error.value.reason_code == "unsupported_source" and len(calls) == 1


def test_document_reader_checks_image_magic_against_extension(tmp_path, monkeypatch):
    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data, budget=None: b"text")
    listing = tmp_path / "listing.png"
    listing.write_bytes(b"/etc/passwd\n")
    wrong_kind = tmp_path / "jpeg-as.png"
    wrong_kind.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 20)

    assert _refusal(listing) == "unsupported_source"
    assert _refusal(wrong_kind) == "unsupported_source"
    assert calls == []


def test_document_reader_requires_ole_signature_for_doc(tmp_path, monkeypatch):
    source = tmp_path / "fake.doc"
    source.write_bytes(b"-> /etc/passwd, not a Word file")
    calls = _fake_tools(monkeypatch, {"antiword", "textutil"}, lambda args, data, budget=None: b"text")

    class Pipeline:
        def _extract_text_from_file(self, _path):
            raise AssertionError("no converter may see a file without OLE signature")

    assert _refusal(source, BachDocumentReaderPort(Pipeline())) == "unsupported_source"
    assert calls == []


def test_document_reader_textutil_runs_without_loading_resources(tmp_path, monkeypatch):
    source = tmp_path / "synthetic.doc"
    source.write_bytes(_DOC_BYTES)
    calls = _fake_tools(monkeypatch, {"textutil"}, lambda args, data, budget=None: b"Text\n")

    assert _read(source)["content"] == "Text"
    assert calls[0][0][1:-1] == ["-convert", "txt", "-format", "doc", "-noload", "-stdout"]


def test_tool_budget_limits_ocr_calls_and_total_time():
    from hub._services.document.report_provider_adapter import _ToolBudget

    budget = _ToolBudget(ocr_calls=2)
    budget.charge_ocr()
    budget.charge_ocr()
    with pytest.raises(ReportHostPortError) as error:
        budget.charge_ocr()
    assert error.value.reason_code == "source_extraction_incomplete"

    assert _ToolBudget(seconds=1000, per_call=5).timeout() == 5
    assert 0 < _ToolBudget(seconds=3, per_call=120).timeout() <= 3
    with pytest.raises(ReportHostPortError):
        _ToolBudget(seconds=0).timeout()


def test_document_reader_stops_pdf_with_more_ocr_calls_than_the_budget(tmp_path, monkeypatch):
    import hub._services.document.report_provider_adapter as adapter

    from pypdf import PdfReader, PdfWriter

    one = _image_pdf(tmp_path / "one.pdf")
    writer = PdfWriter()
    for _ in range(3):
        writer.add_page(PdfReader(str(one)).pages[0])
    source = tmp_path / "three.pdf"
    with source.open("wb") as target:
        writer.write(target)
    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data, budget=None: b"Seitentext")
    assert _read(source)["content"].count("Seitentext") == 3

    real = adapter._ToolBudget
    monkeypatch.setattr(adapter, "_ToolBudget", lambda: real(ocr_calls=2))
    calls.clear()
    assert _refusal(source) == "source_extraction_incomplete"
    assert len(calls) == 2


def test_document_reader_refuses_oversized_page_before_rendering(tmp_path, monkeypatch):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=20000, height=20000)
    source = tmp_path / "huge.pdf"
    with source.open("wb") as target:
        writer.write(target)
    calls = _fake_tools(monkeypatch, {"pdftoppm", "tesseract"}, lambda args, data, budget=None: b"text")

    assert _refusal(source) == "source_extraction_incomplete"
    assert calls == []


def test_document_reader_uses_fitz_only_when_pdftoppm_is_not_installed(tmp_path, monkeypatch):
    source = _text_and_blank_pdf(tmp_path / "scan.pdf")
    used = []

    class FakeFitz:
        @staticmethod
        def open(_path):
            used.append("fitz")
            raise RuntimeError("must not be reached")

    monkeypatch.setitem(sys.modules, "fitz", FakeFitz)
    _fake_tools(monkeypatch, {"pdftoppm", "tesseract"}, lambda args, data, budget=None: None)  # pdftoppm fails
    assert _refusal(source) == "ocr_render_unavailable"
    assert used == []

    _fake_tools(monkeypatch, {"tesseract"}, lambda args, data, budget=None: b"text")
    assert _refusal(source) == "ocr_render_unavailable"  # fitz is tried now (and fails in this fake)
    assert used == ["fitz"]


def _declare_image_size(path, width=None, height=None, extra_names=()):
    """Rewrite the declared /Width x /Height of the page's image XObject (and add more names for the same image)."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, NumberObject

    writer = PdfWriter(clone_from=PdfReader(str(path)))
    xobjects = writer.pages[0]["/Resources"]["/XObject"]
    name, reference = next(iter(xobjects.items()))
    if width:
        reference.get_object()[NameObject("/Width")] = NumberObject(width)
        reference.get_object()[NameObject("/Height")] = NumberObject(height)
    for extra in extra_names:
        xobjects[NameObject(extra)] = reference
    with path.open("wb") as target:
        writer.write(target)
    return path


def _watch_decoding(monkeypatch):
    from pypdf import PageObject

    decoded = []
    monkeypatch.setattr(PageObject, "_get_image", lambda *args, **kwargs: decoded.append(args))
    return decoded


def test_document_reader_refuses_declared_image_size_over_limit_without_decoding(tmp_path, monkeypatch):
    source = _declare_image_size(_image_pdf(tmp_path / "bomb.pdf", with_text=True), 100_000, 100_000)
    decoded = _watch_decoding(monkeypatch)
    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"text")

    assert _refusal(source) == "source_extraction_incomplete"
    assert decoded == [] and calls == []


def test_document_reader_refuses_more_images_than_ocr_calls_left_without_decoding(tmp_path, monkeypatch):
    import hub._services.document.report_provider_adapter as adapter

    source = _declare_image_size(_image_pdf(tmp_path / "many.pdf"), extra_names=("/Im8", "/Im9"))
    decoded = _watch_decoding(monkeypatch)
    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"text")
    real = adapter._ToolBudget
    monkeypatch.setattr(adapter, "_ToolBudget", lambda: real(ocr_calls=2))  # the page has three image names

    assert _refusal(source) == "source_extraction_incomplete"
    assert decoded == [] and calls == []


def test_document_reader_does_not_decode_images_when_tesseract_is_missing(tmp_path, monkeypatch):
    source = _image_pdf(tmp_path / "scan.pdf", with_text=True)
    decoded = _watch_decoding(monkeypatch)
    _fake_tools(monkeypatch, set(), lambda args, data: None)

    assert _refusal(source) == "ocr_unavailable"
    assert decoded == []


def _page_stub(width, height, unit=None):
    class Page:
        mediabox = SimpleNamespace(width=width, height=height)

        @staticmethod
        def get(key, default=None):
            return default if unit is None else unit

    return Page()


def test_page_size_uses_absolute_values_user_unit_and_rejects_bad_boxes():
    size = BachDocumentReaderPort._page_size
    assert size(_page_stub(-200, -100)) == (556, 278, 1.0)
    assert size(_page_stub(200, 100, 2.0)) == (1112, 556, 2.0)  # UserUnit scales the page
    for page in (_page_stub(0, 100), _page_stub(200, float("nan")), _page_stub(float("inf"), 100),
                 _page_stub(200, 100, 0), _page_stub(200, 100, -1), _page_stub(3000, 3000, 20.0)):
        with pytest.raises(ReportHostPortError) as error:
            size(page)
        assert error.value.reason_code == "source_extraction_incomplete"


def test_document_reader_renders_with_scale_to_and_checks_fitz_page_size(tmp_path, monkeypatch):
    source = _text_and_blank_pdf(tmp_path / "scan.pdf")
    calls = _fake_tools(
        monkeypatch, {"pdftoppm", "tesseract"},
        lambda args, data: _png_bytes() if args[0].endswith("pdftoppm") else b"Text",
    )
    _read(source)
    render = calls[0][0]
    assert render[render.index("-scale-to") + 1] == "556" and "-r" not in render  # long edge of 200 x 100 pt at 200 dpi

    pixmaps = []

    class Page:
        rect = SimpleNamespace(width=20000.0, height=20000.0)  # fitz sees a page that is far too large

        @staticmethod
        def get_pixmap(**kwargs):
            pixmaps.append(kwargs)

    class Document:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __len__(self):
            return 2

        def __getitem__(self, _index):
            return Page()

    monkeypatch.setitem(sys.modules, "fitz", SimpleNamespace(open=lambda _path: Document()))
    _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"Text")
    assert _refusal(source) == "ocr_render_unavailable"
    assert pixmaps == []


def test_ocr_refuses_multi_frame_tiff_without_calling_tesseract(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    from io import BytesIO

    from PIL import Image

    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"text")
    buffer = BytesIO()
    first = Image.new("RGB", (8, 8), "white")
    first.save(buffer, "TIFF", save_all=True, append_images=[Image.new("RGB", (8, 8), "black")])

    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort._ocr(buffer.getvalue(), "ocr_unavailable")
    assert error.value.reason_code == "source_extraction_incomplete"

    tiff = tmp_path / "pages.tif"
    tiff.write_bytes(buffer.getvalue())
    assert _refusal(tiff) == "source_extraction_incomplete"
    assert calls == []


def _real_pdf(path, kind, depth=1):
    """Small real PDFs (no mocks): a text page whose image / inline image sits in a Form XObject, or a Link with /AP."""
    pytest.importorskip("PIL")
    from io import BytesIO

    from PIL import Image
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject,
                               NumberObject)

    Image.init()
    buffer = BytesIO()
    Image.new("RGB", (40, 40), "white").save(buffer, "PDF")
    image_object = next(iter(PdfReader(BytesIO(buffer.getvalue())).pages[0]["/Resources"]["/XObject"].values()))
    writer = PdfWriter()
    name_of = NameObject

    def form(resources, operations):
        stream = DecodedStreamObject()
        stream.update({
            name_of("/Type"): name_of("/XObject"), name_of("/Subtype"): name_of("/Form"),
            name_of("/BBox"): ArrayObject([FloatObject(0), FloatObject(0), FloatObject(200), FloatObject(100)]),
            name_of("/Resources"): resources,
        })
        stream.set_data(operations)
        return writer._add_object(stream)

    def xobjects(**entries):
        return DictionaryObject({name_of("/XObject"): DictionaryObject({name_of("/" + k): v for k, v in entries.items()})})

    def text_page(resources_extra, operations):
        page = writer.add_blank_page(200, 100)
        font = DictionaryObject({name_of("/Type"): name_of("/Font"), name_of("/Subtype"): name_of("/Type1"),
                                 name_of("/BaseFont"): name_of("/Helvetica")})
        resources = DictionaryObject({name_of("/Font"): DictionaryObject({name_of("/F1"): writer._add_object(font)})})
        resources.update(resources_extra)
        page[name_of("/Resources")] = resources
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 10 50 Td (Probe Text) Tj ET " + operations)
        page[name_of("/Contents")] = writer._add_object(content)
        return page

    image = writer._add_object(image_object.get_object())
    draw = b"q 40 0 0 40 0 0 cm /Im0 Do Q"
    if kind == "form_image":
        inner = form(xobjects(Im0=image), draw)
        for level in range(depth - 1):  # forms nested `depth` levels deep
            inner = form(xobjects(Fm0=inner), b"/Fm0 Do")
        text_page(xobjects(Fm0=inner), b"/Fm0 Do")
    elif kind == "form_inline":
        inner = form(DictionaryObject(), b"q 40 0 0 40 0 0 cm BI /W 2 /H 2 /CS /G /BPC 8 ID " + bytes([0, 255, 255, 0])
                     + b" EI Q")
        text_page(xobjects(Fm0=inner), b"/Fm0 Do")
    elif kind == "link_ap":
        page = text_page(DictionaryObject(), b"")
        appearance = form(xobjects(Im0=image), draw)
        link = DictionaryObject({
            name_of("/Type"): name_of("/Annot"), name_of("/Subtype"): name_of("/Link"),
            name_of("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(200), NumberObject(100)]),
            name_of("/AP"): DictionaryObject({name_of("/N"): appearance}),
        })
        page[name_of("/Annots")] = ArrayObject([writer._add_object(link)])
    with path.open("wb") as target:
        writer.write(target)
    return path


def test_document_reader_finds_images_inside_form_xobjects(tmp_path, monkeypatch):
    source = _real_pdf(tmp_path / "form_image.pdf", "form_image")

    _fake_tools(monkeypatch, set(), lambda args, data: None)  # no tesseract: the image cannot be read -> refuse
    assert _refusal(source) == "ocr_unavailable"

    _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: "Formtext\n".encode())
    assert _read(source)["content"] == "Probe Text\nFormtext"


def test_document_reader_refuses_forms_nested_deeper_than_four_levels(tmp_path, monkeypatch):
    _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"text")
    assert _read(_real_pdf(tmp_path / "deep4.pdf", "form_image", depth=4))["content"].endswith("text")
    assert _refusal(_real_pdf(tmp_path / "deep7.pdf", "form_image", depth=7)) == "source_extraction_incomplete"


def test_document_reader_refuses_inline_image_inside_a_form_on_a_text_page(tmp_path, monkeypatch):
    source = _real_pdf(tmp_path / "form_inline.pdf", "form_inline")
    for present in (set(), {"tesseract", "pdftoppm"}):
        _fake_tools(monkeypatch, present, lambda args, data: b"text")
        assert _refusal(source) == "source_extraction_incomplete"


def test_document_reader_refuses_link_annotation_with_appearance_stream(tmp_path, monkeypatch):
    source = _real_pdf(tmp_path / "link_ap.pdf", "link_ap")
    _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: b"text")
    assert _refusal(source) == "source_extraction_incomplete"


def _real_tesseract_ready():
    import shutil
    import subprocess

    exe = shutil.which("tesseract")
    if not exe:
        return False
    try:
        languages = subprocess.run([exe, "--list-langs"], capture_output=True, timeout=30).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return False
    return b"deu" in languages and b"eng" in languages


def test_document_reader_reads_generated_images_with_real_tesseract(tmp_path):
    if not _real_tesseract_ready():
        pytest.skip("tesseract with deu+eng is not installed")
    PIL = pytest.importorskip("PIL")
    from PIL import Image, ImageDraw, ImageFont

    Image.init()
    picture = Image.new("RGB", (900, 160), "white")
    ImageDraw.Draw(picture).text((20, 40), "SYNTHETIC SCAN 2026", fill="black", font=ImageFont.load_default(size=64))
    png = tmp_path / "scan.png"
    picture.save(png)
    pdf = tmp_path / "scan.pdf"
    picture.save(pdf, "PDF")

    assert "SYNTHETIC SCAN" in _read(png)["content"]
    assert "SYNTHETIC SCAN" in _read(pdf)["content"]


def test_document_reader_ocrs_image_files_and_refuses_without_tesseract(tmp_path, monkeypatch):
    source = tmp_path / "scan.png"
    source.write_bytes(_png_bytes())

    calls = _fake_tools(monkeypatch, {"tesseract"}, lambda args, data: "Bildtext\n".encode())
    assert _read(source) == {
        "content": "Bildtext",
        "media_type": "text/plain",
        "source_revision": hashlib.sha256(source.read_bytes()).hexdigest(),
        "complete": True,
    }
    assert [call[0] for call in calls] == [["/fake/tesseract", "stdin", "stdout", "-l", "deu+eng"]]
    assert calls[0][1].startswith(_png_bytes()[:8])

    _fake_tools(monkeypatch, set(), lambda args, data: None)
    assert _refusal(source) == "ocr_unavailable"


def test_document_reader_reads_legacy_doc_with_antiword_then_textutil(tmp_path, monkeypatch):
    source = tmp_path / "synthetic.doc"
    source.write_bytes(_DOC_BYTES)

    calls = _fake_tools(monkeypatch, {"antiword", "textutil"}, lambda args, data: b"Text via antiword\n")
    assert _read(source)["content"] == "Text via antiword"
    assert calls[0][0][0] == "/fake/antiword"

    calls = _fake_tools(monkeypatch, {"textutil"}, lambda args, data: b"Text via textutil\n")
    assert _read(source)["content"] == "Text via textutil"
    assert calls[0][0][:-1] == ["/fake/textutil", "-convert", "txt", "-format", "doc", "-noload", "-stdout"]


def test_document_reader_refuses_legacy_doc_without_converter(tmp_path, monkeypatch):
    source = tmp_path / "synthetic.doc"
    source.write_bytes(_DOC_BYTES)

    class NoConverter:
        def _extract_text_from_file(self, _path):
            return "[.doc-Extraktion fehlgeschlagen - antiword/LibreOffice/textract nicht verfuegbar]"

    _fake_tools(monkeypatch, set(), lambda args, data: None)
    assert _refusal(source, BachDocumentReaderPort(NoConverter())) == "doc_converter_unavailable"


def test_new_reader_refusal_codes_are_public_neutral_codes():
    from hub._services.document.report_provider_contract import is_neutral_reason_code

    for code in ("ocr_unavailable", "ocr_render_unavailable", "doc_converter_unavailable"):
        assert is_neutral_reason_code(code)
        assert ReportHostPortError(code).reason_code == code


def test_document_reader_rejects_unknown_format_and_changed_revision(tmp_path):
    unsupported = tmp_path / "synthetic.xls"
    unsupported.write_bytes(b"unsupported spreadsheet fixture")
    invalid_pdf = tmp_path / "invalid.pdf"
    invalid_pdf.write_bytes(b"%PDF invalid fixture")
    txt = tmp_path / "synthetic.txt"
    txt.write_text("Before", encoding="utf-8")

    with pytest.raises(ReportHostPortError) as unsupported_error:
        BachDocumentReaderPort().extract(
            unsupported, expected_revision=hashlib.sha256(unsupported.read_bytes()).hexdigest(), run_id="run-test"
        )
    with pytest.raises(ReportHostPortError) as invalid_pdf_error:
        BachDocumentReaderPort().extract(
            invalid_pdf, expected_revision=hashlib.sha256(invalid_pdf.read_bytes()).hexdigest(), run_id="run-test"
        )
    with pytest.raises(ReportHostPortError) as changed_error:
        BachDocumentReaderPort().extract(txt, expected_revision="0" * 64, run_id="run-test")

    assert getattr(unsupported_error.value, "reason_code", None) == "unsupported_source"
    assert getattr(invalid_pdf_error.value, "reason_code", None) == "source_extraction_incomplete"
    assert getattr(changed_error.value, "reason_code", None) == "source_revision_changed"


@pytest.mark.asyncio
async def test_local_model_route_without_runtime_and_slot_is_unavailable():
    from hub._services.llm.model_backend import OllamaBackend

    backend = OllamaBackend(default_model="report-local-fixture")
    local = BachModelRoutePort(backend, "report-local-fixture", "local")
    status = await local.route_status()
    assert status["available"] is False
    assert status["reason_code"] == "provider_route_unverified"
    assert status["mode"] == "local"
    assert status["local_only"] is True
    assert "route_ref" not in status
    pin = await local.pin_route(
        "run-route-unavailable", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is False
    assert pin.get("available") is not True


def _local_report_runtime(
    tmp_path, monkeypatch, *, reserve_states=None, metadata_states=None, backend_chat=None,
    execution_profile=None,
):
    import httpx

    from hub._services import skill_source_service
    from hub._services.chat import local_resource_reserve as reserve
    from hub._services.chat import model_sockets, slots_config
    from hub._services.chat.chat_runtime import ChatRuntime
    from hub._services.llm.model_backend import OllamaBackend

    model = "report-local-fixture:small"
    slots_path = tmp_path / "slots.json"
    slots_config.initialize_slots_config(str(slots_path))
    monkeypatch.setattr(slots_config, "DEFAULT_SLOTS_FILE", str(slots_path))
    monkeypatch.setenv("BACH_SLOTS_CONFIG_PATH", str(slots_path))
    monkeypatch.setenv("BACH_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(model_sockets.platform, "node", lambda: "report-test-host")
    monkeypatch.setattr(skill_source_service, "check_write_locks", lambda _target: None)

    config = slots_config.load_slots_config(str(slots_path), strict=True)
    profile = config["slots"]["buddha_chat"]
    profile.update({
        "enabled": True,
        "system": True,
        "backend": "ollama",
        "model": model,
        "execution_kind": "worker",
        "blueprint_id": 1,
        "blueprint_version": 1,
        "skill_refs": [],
        "model_fallbacks": [],
    })
    profile.update(execution_profile or {})
    profile.setdefault("governance_binding", {
        "effective_sha256": "d" * 64,
        "refs": [{"id": "P-SYNTHETIC", "role": "agent"}],
        "legacy": False,
    })
    slots_config.save_slots_config(config, str(slots_path))
    version = slots_config.core_system_agents_snapshot(str(slots_path))["configuration_version"]
    model_sockets.migrate_model_sockets(version, path=str(slots_path))

    backend = OllamaBackend(base_url="http://127.0.0.1:11434", default_model=model)
    runtime = ChatRuntime(backend)
    runtime.require_model_socket_config = True
    delegated = []

    async def default_chat(messages, *, tools, model, think=True):
        from hub._services.chat.host_inference_gate import HostInferenceGate

        delegated.append({
            "messages": messages,
            "tools": tools,
            "model": model,
            "think": think,
            "gate": HostInferenceGate().status(),
        })
        return {"content": "synthetic local response"}

    monkeypatch.setattr(backend, "chat", backend_chat or default_chat)
    metadata_states = iter(metadata_states or [])

    class ShowResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    def ollama_show(url, **kwargs):
        assert url == "http://127.0.0.1:11434/api/show"
        assert kwargs.get("follow_redirects") is False
        state = next(metadata_states, "local")
        payload = {
            "details": {"format": "gguf"},
            "model_info": {"general.parameter_count": 123},
        }
        if state == "remote":
            payload.update({"remote_host": "https://cloud.example.invalid", "remote_model": model})
        return ShowResponse(payload)

    monkeypatch.setattr(httpx, "post", ollama_show)
    policy_version = "c" * 64
    monkeypatch.setattr(reserve, "read_policy", lambda: ({"enabled": True}, policy_version))
    states = list(reserve_states or ["ready", "ready", "ready"])
    probe_count = []

    async def probe(_backend, probe_model):
        probe_count.append(probe_model)
        state = states.pop(0)
        if isinstance(state, dict):
            return state
        return {
            "schema": reserve.SCHEMA,
            "state": state,
            "admitted": state == "ready",
            "enforced": state != "not_configured",
            "retryable": False,
            "policy_version": policy_version,
            "model": probe_model,
            "wait_seconds": 1,
            "poll_seconds": 1,
        }

    monkeypatch.setattr(reserve, "probe", probe)
    current_profile = slots_config.get_system_slot("buddha_chat", str(slots_path))
    reader = OwnerExecutionProfileReader(
        "buddha_chat", lambda: slots_config.get_system_slot("buddha_chat", str(slots_path)),
    )
    local = BachModelRoutePort(
        backend, model, "local", runtime=runtime, agent_id="buddha_chat",
        execution_profile_reader=reader,
    )
    local._test_profile_reader = reader
    local._test_profile = current_profile
    return local, runtime, backend, delegated, probe_count, states


@pytest.mark.asyncio
@pytest.mark.parametrize("setting, expected", [({"think": False}, False), ({"think": True}, True)])
async def test_local_report_call_follows_the_agents_think_setting(tmp_path, monkeypatch, setting, expected):
    local, _runtime, _backend, delegated, _probes, _states = _local_report_runtime(
        tmp_path, monkeypatch, execution_profile=setting)
    pin = await local.pin_route(
        "run-route-think", expected_mode="local", request_mode="local", allow_fallback=False, local_only=True)
    await local.generate(
        "synthetic prompt", run_id="run-route-think", mode="local", request_mode="local",
        route_id=pin["route_id"], route_ref=pin["route_ref"], allow_fallback=False, local_only=True)
    assert [call["think"] for call in delegated] == [expected]


@pytest.mark.asyncio
async def test_local_report_dispatch_uses_runtime_gates_and_worker_priority(tmp_path, monkeypatch):
    from hub._services.chat.host_inference_gate import HostInferenceGate

    local, runtime, _backend, delegated, probes, states = _local_report_runtime(tmp_path, monkeypatch)
    status = await local.route_status()
    assert status["available"] is True
    assert status["mode"] == "local"
    assert status["local_only"] is True
    assert status["route_id"].startswith("local_")
    assert "route_ref" not in status
    pin = await local.pin_route(
        "run-route-runtime", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is True
    assert pin["available"] is True  # foerderplaner_reports._route() requires it
    response = await local.generate(
        "synthetic prompt", run_id="run-route-runtime", mode="local", request_mode="local",
        route_id=pin["route_id"], route_ref=pin["route_ref"],
        allow_fallback=False, local_only=True,
    )
    assert response["text"] == "synthetic local response"
    assert len(delegated) == 1 and delegated[0]["tools"] is None
    assert delegated[0]["gate"]["active"] is True
    assert delegated[0]["gate"]["priority"] == "background"
    assert delegated[0]["gate"]["model_target"]["agent_id"] == "buddha_chat"
    assert len(probes) == 3 and not states
    assert not runtime.sessions
    assert runtime._compute_turn_context.get() is None
    assert not runtime._session_locks and not runtime._chat_turn_gates
    assert HostInferenceGate().status()["active"] is False


@pytest.mark.parametrize("change", [
    {"execution_kind": "chat"},
    {"governance_binding": {"effective_sha256": "e" * 64, "refs": [], "legacy": True}},
    {"governance_binding": {"effective_sha256": "bad", "refs": [], "legacy": False}},
])
def test_owner_execution_profile_reader_rejects_untrusted_or_stale_profile(change):
    profile = {
        "id": "report-worker",
        "enabled": True,
        # Registered workers are eligible regardless of the system flag.
        "system": False,
        "execution_kind": "worker",
        "blueprint_id": 1,
        "blueprint_version": 1,
        "governance_binding": {
            "effective_sha256": "d" * 64,
            "refs": [{"id": "P-1", "role": "agent"}],
            "legacy": False,
        },
    }
    reader = OwnerExecutionProfileReader("report-worker", lambda: dict(profile))
    assert reader.read()["id"] == "report-worker"
    profile.update(change)
    with pytest.raises(ReportHostPortError) as error:
        reader.read()
    assert error.value.reason_code == "provider_route_unverified"


def test_owner_execution_profile_reader_accepts_registered_non_system_worker():
    profile = {
        "id": "external-report-worker",
        "enabled": True,
        "system": False,
        "execution_kind": "worker",
        "blueprint_id": 12,
        "blueprint_version": 4,
        "governance_binding": {
            "effective_sha256": "a" * 64,
            "refs": [{"id": "P-12", "role": "agent"}],
            "legacy": False,
        },
    }
    reader = OwnerExecutionProfileReader(
        "external-report-worker", lambda: dict(profile),
    )

    assert reader.read()["system"] is False


@pytest.mark.asyncio
async def test_local_report_rechecks_owner_governance_before_dispatch(tmp_path, monkeypatch):
    local, runtime, _backend, delegated, _probes, _states = _local_report_runtime(
        tmp_path, monkeypatch,
    )
    pin = await local.pin_route(
        "run-route-governance-change", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is True
    reader = local._test_profile_reader
    original_reader = reader._read_current

    def changed_governance():
        profile = original_reader()
        profile["governance_binding"] = {
            "effective_sha256": "e" * 64,
            "refs": [{"id": "P-2", "role": "agent"}],
            "legacy": False,
        }
        return profile

    reader._read_current = changed_governance
    with pytest.raises(ReportHostPortError) as error:
        await local.generate(
            "synthetic prompt", run_id="run-route-governance-change", mode="local",
            request_mode="local", route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert error.value.reason_code == "provider_route_unverified"
    assert not delegated
    assert not runtime.sessions


@pytest.mark.asyncio
async def test_local_report_rechecks_blueprint_version_before_dispatch(tmp_path, monkeypatch):
    local, runtime, _backend, delegated, _probes, _states = _local_report_runtime(
        tmp_path, monkeypatch,
    )
    pin = await local.pin_route(
        "run-route-blueprint-version-change", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is True
    reader = local._test_profile_reader
    original_reader = reader._read_current

    def changed_version():
        profile = original_reader()
        profile["blueprint_version"] += 1
        return profile

    reader._read_current = changed_version
    with pytest.raises(ReportHostPortError) as error:
        await local.generate(
            "synthetic prompt", run_id="run-route-blueprint-version-change", mode="local",
            request_mode="local", route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert error.value.reason_code == "provider_route_unverified"
    assert not delegated
    assert not runtime.sessions


@pytest.mark.asyncio
async def test_local_report_owner_reader_error_blocks_before_backend_dispatch(tmp_path, monkeypatch):
    local, runtime, _backend, delegated, _probes, _states = _local_report_runtime(
        tmp_path, monkeypatch,
    )
    pin = await local.pin_route(
        "run-route-governance-read-error", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is True
    local._test_profile_reader._read_current = lambda: (_ for _ in ()).throw(RuntimeError("private"))
    with pytest.raises(ReportHostPortError) as error:
        await local.generate(
            "synthetic prompt", run_id="run-route-governance-read-error", mode="local",
            request_mode="local", route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert error.value.reason_code == "provider_route_unverified"
    assert not delegated
    assert not runtime.sessions


@pytest.mark.asyncio
async def test_local_report_reserve_denial_cleans_session_without_backend_call(tmp_path, monkeypatch):
    local, runtime, _backend, delegated, probes, states = _local_report_runtime(
        tmp_path, monkeypatch, reserve_states=["not_configured"],
    )
    pin = await local.pin_route(
        "run-route-denied", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is True
    with pytest.raises(ReportHostPortError):
        await local.generate(
            "synthetic prompt", run_id="run-route-denied", mode="local", request_mode="local",
            route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert not delegated and len(probes) == 1 and not states
    assert not runtime.sessions and runtime._compute_turn_context.get() is None
    assert not runtime._session_locks and not runtime._chat_turn_gates


@pytest.mark.asyncio
async def test_external_target_dispatch_after_gate_release_is_rejected(tmp_path, monkeypatch):
    local, runtime, _backend, delegated, probes, states = _local_report_runtime(
        tmp_path, monkeypatch, reserve_states=["ready", "external_target"],
    )
    pin = await local.pin_route(
        "run-route-alias", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is True
    with pytest.raises(ReportHostPortError):
        await local.generate(
            "synthetic prompt", run_id="run-route-alias", mode="local", request_mode="local",
            route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert not delegated and len(probes) == 2 and not states
    assert not runtime.sessions and runtime._compute_turn_context.get() is None
    assert not runtime._session_locks and not runtime._chat_turn_gates


@pytest.mark.asyncio
async def test_local_metadata_remote_change_at_dispatch_is_rejected(tmp_path, monkeypatch):
    local, runtime, _backend, delegated, probes, states = _local_report_runtime(
        tmp_path, monkeypatch,
        metadata_states=["local"] * 4 + ["remote"],
    )
    pin = await local.pin_route(
        "run-route-remote-metadata", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    assert pin["verified"] is True
    with pytest.raises(ReportHostPortError) as error:
        await local.generate(
            "synthetic prompt", run_id="run-route-remote-metadata", mode="local", request_mode="local",
            route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert error.value.reason_code == "provider_route_unverified"
    assert not delegated and len(probes) == 3 and not states
    assert not runtime.sessions and runtime._compute_turn_context.get() is None
    assert not runtime._session_locks and not runtime._chat_turn_gates


def test_native_local_model_metadata_rejects_remote_ollama_alias(monkeypatch):
    import httpx

    from hub._services.agent_manage_service import verified_local_agent_model
    from hub._services.llm.model_backend import OllamaBackend

    backend = OllamaBackend(base_url="http://127.0.0.1:11434", default_model="alias:small")

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    payload = {
        "details": {"format": "gguf"},
        "model_info": {"general.parameter_count": 123},
        "remote_host": "https://cloud.example.invalid",
        "remote_model": "alias:small",
    }
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return Response(payload)

    monkeypatch.setattr(httpx, "post", post)
    assert verified_local_agent_model(backend, "alias:small") is False
    assert len(calls) == 1
    assert calls[0][0] == "http://127.0.0.1:11434/api/show"
    assert calls[0][1]["follow_redirects"] is False


@pytest.mark.asyncio
async def test_local_host_port_without_trusted_runtime_binding_is_unavailable():
    from hub._services.llm.model_backend import OllamaBackend

    backend = OllamaBackend(default_model="report-local-fixture:small")
    ports = build_report_host_ports(local_model={
        "backend": backend,
        "model": "report-local-fixture:small",
    })
    status = await ports["local_model"].route_status()
    assert status["available"] is False
    assert status["reason_code"] == "provider_route_unverified"
    assert status["verified_local"] is False


@pytest.mark.asyncio
async def test_local_backend_exception_cleans_ephemeral_session(tmp_path, monkeypatch):
    async def failing_chat(_messages, *, tools, model):
        assert tools is None
        raise RuntimeError("synthetic backend exception")

    local, runtime, _backend, delegated, _probes, _states = _local_report_runtime(
        tmp_path, monkeypatch, backend_chat=failing_chat,
    )
    pin = await local.pin_route(
        "run-route-exception", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    with pytest.raises(ReportHostPortError):
        await local.generate(
            "synthetic prompt", run_id="run-route-exception", mode="local", request_mode="local",
            route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert not runtime.sessions and runtime._compute_turn_context.get() is None
    assert not runtime._session_locks and not runtime._chat_turn_gates


@pytest.mark.asyncio
async def test_cloud_route_status_has_explicit_nonlocal_mode_and_no_fallback(monkeypatch):
    from hub._services.document import anonymizer_service

    # NER-Pflicht des Cloud-Wegs hat eigene Tests (test_report_gui_privacy.py)
    monkeypatch.setattr(anonymizer_service, "ner_ready", lambda: (True, ""))

    class Backend:
        async def chat(self, _messages, *, tools, model):
            assert tools is None
            return {"content": "synthetic response"}

    async def attest(_backend, _model):
        return {
            "verified": True,
            "route_id": "cloud_attested_route_1",
            "cloud_route": True,
            "fallback_disabled": True,
        }

    cloud = BachModelRoutePort(Backend(), "cloud-model", "cloud", cloud_attestor=attest)
    status = await cloud.route_status()
    assert status["available"] is True
    assert status["mode"] == "cloud"
    assert status["local_only"] is False
    assert status["fallback_disabled"] is True
    assert "route_ref" not in status


@pytest.mark.asyncio
async def test_word_template_port_uses_real_service_and_bound_resolver(tmp_path):
    from docx import Document

    from hub._services.document.word_template_service import WordTemplateService

    template_path = tmp_path / "template.docx"
    document = Document()
    document.add_paragraph("{{REPORT_TITLE}}")
    document.save(template_path)
    template_bytes = template_path.read_bytes()
    store = _FileArtifactStore(tmp_path / "artifacts")

    class Resolver:
        def resolve(self, template_id, *, expected_revision):
            assert template_id == "template-public"
            assert expected_revision == _TEMPLATE_REVISION
            return {
                "available": True,
                "revision": _TEMPLATE_REVISION,
                "media_type": _DOCX_MEDIA,
                "content": template_bytes,
            }

    port = BachWordTemplatePort(store, service=WordTemplateService())
    port.bind_resolver(Resolver())
    rendered = await port.render_draft(
        "foerderplaner.report.v1",
        {"REPORT_TITLE": "Synthetic report"},
        "template-public",
        _TEMPLATE_REVISION,
        run_id="run-test",
    )
    content = store.read("run-test", rendered["artifact_ref"])
    output_path = tmp_path / "rendered.docx"
    output_path.write_bytes(content)
    result_doc = Document(output_path)

    assert rendered["template_revision"] == _TEMPLATE_REVISION
    assert "Synthetic report" in "\n".join(paragraph.text for paragraph in result_doc.paragraphs)


@pytest.mark.asyncio
async def test_word_template_port_fills_nested_report_fields_by_dotted_path(tmp_path):
    """PB-15: Felder des geschachtelten Berichts (z. B. stammdaten.name) sind adressierbar."""
    from docx import Document

    from hub._services.document.word_template_service import WordTemplateService

    template_path = tmp_path / "template.docx"
    document = Document()
    document.add_heading("Stammdaten", 1)
    document.add_paragraph("Name: {{stammdaten.name}}")
    document.add_paragraph("Zeitraum: {{stammdaten.berichtszeitraum}}")
    document.add_paragraph("Empfehlung: {{empfehlung}}")
    document.add_paragraph("Ziele: {{foerderziele}}")
    document.save(template_path)
    template_bytes = template_path.read_bytes()
    store = _FileArtifactStore(tmp_path / "artifacts")

    class Resolver:
        def resolve(self, template_id, *, expected_revision):
            return {
                "available": True,
                "revision": _TEMPLATE_REVISION,
                "media_type": _DOCX_MEDIA,
                "content": template_bytes,
            }

    port = BachWordTemplatePort(store, service=WordTemplateService())
    port.bind_resolver(Resolver())
    rendered = await port.render_draft(
        "foerderplaner.report.v1",
        {
            "stammdaten": {"name": "Synthetic Person", "berichtszeitraum": "2026-01-01 bis 2026-06-30"},
            "empfehlung": "Weiterbewilligung",
            "foerderziele": [{"icf_code": "d315", "zielformulierung": "Sprechen", "erreicht": False}],
        },
        "template-public",
        _TEMPLATE_REVISION,
        run_id="run-test",
    )
    output_path = tmp_path / "rendered.docx"
    output_path.write_bytes(store.read("run-test", rendered["artifact_ref"]))
    body = "\n".join(p.text for p in Document(output_path).paragraphs)

    assert "Name: Synthetic Person" in body
    assert "Zeitraum: 2026-01-01 bis 2026-06-30" in body
    assert "Empfehlung: Weiterbewilligung" in body
    assert "zielformulierung: Sprechen" in body and "erreicht: Nein" in body  # Listen als Text, nicht als JSON
    assert "{{" not in body and "{" not in body


@pytest.mark.asyncio
async def test_real_document_anonymizer_requires_and_rechecks_bound_receipt(tmp_path):
    source_content = "Sample Person completed a synthetic assessment.".encode("utf-8")
    source_sha = hashlib.sha256(source_content).hexdigest()
    store = _FileArtifactStore(tmp_path / "artifacts")
    receipts = _FileReceiptAuthority(tmp_path / "receipts")
    port = BachDocumentAnonymizerPort(
        store,
        _ProfileFactory(),
        receipts,
    )

    anonymized = await port.anonymize({
        "source_ref": _SOURCE_REF,
        "source_revision": source_sha,
        "media_type": "text/plain",
        "content": source_content,
        "anonymization_profile": {
            "profile_id": "profile_" + "3" * 32,
            "policy_version": "policy_1",
        },
    }, run_id="run-test")
    assert anonymized["status"] == "ok"
    assert "Sample Person" not in store.read("run-test", anonymized["artifact_ref"]).decode("utf-8")
    assert "Example Person" in store.read("run-test", anonymized["artifact_ref"]).decode("utf-8")

    early_read = None
    with pytest.raises(ReportHostPortError) as before_receipt_error:
        await port.read_artifact(anonymized["artifact_ref"], run_id="run-test")
    early_read = getattr(before_receipt_error.value, "reason_code", None)

    input_sha = hashlib.sha256(source_content).hexdigest()
    verified = await port.verify_receipt(
        anonymized["receipt_ref"],
        run_id="run-test",
        source_ref=_SOURCE_REF,
        source_revision=source_sha,
        artifact_ref=anonymized["artifact_ref"],
        expected_input_sha256=input_sha,
    )
    readback = await port.read_artifact(anonymized["artifact_ref"], run_id="run-test")
    assert verified["verified"] is True
    assert verified["coverage"] == "complete"
    assert verified["source_ref"] == _SOURCE_REF
    assert verified["source_revision"] == source_sha
    assert verified["input_sha256"] == input_sha
    assert verified["output_sha256"] == hashlib.sha256(readback).hexdigest()
    assert early_read == "receipt_required"


@pytest.mark.asyncio
async def test_anonymizer_run_cleanup_reports_partial_failure(tmp_path):
    class PartialStore:
        async def delete(self, run_id, artifact_ref):
            return artifact_ref == "art_" + "4" * 48

    port = BachDocumentAnonymizerPort(
        PartialStore(), _ProfileFactory(), _FileReceiptAuthority(tmp_path / "receipts")
    )
    result = await port.delete_run_artifacts(
        "run-test", ["art_" + "4" * 48, "art_" + "5" * 48]
    )
    assert result == {"complete": False, "deleted_count": 1}


def test_host_port_builder_keeps_document_reader_available_and_unconfigured_models_absent():
    ports = build_report_host_ports()
    assert isinstance(ports["document_reader"], BachDocumentReaderPort)
    assert "local_model" not in ports
    assert "cloud_model" not in ports


@pytest.mark.asyncio
async def test_entry_point_boot_uses_shared_host_ports_without_installing_provider(monkeypatch):
    from hub._services.document import report_provider_adapter as module

    class Provider:
        def __init__(self, host_ports):
            self.host_ports = host_ports

        async def capabilities(self):
            return _CAPABILITIES

        async def prepare(self, request):
            raise AssertionError("boot test does not prepare a report")

        async def finish(self, run_id, approval):
            raise AssertionError("boot test does not finish a report")

        async def status(self, run_id):
            raise AssertionError("boot test does not query run status")

        async def cleanup(self, run_id, approval):
            raise AssertionError("boot test does not clean up")

        async def list_sources(self, subject_ref):
            return {"schema": SCHEMA, "complete": True, "sources": []}

    provider = Provider

    class Entry:
        name = "foerderplaner"

        def load(self):
            return lambda host_ports: provider(host_ports)

    class Entries(list):
        def select(self, *, group):
            assert group == "ellmos.report_providers"
            return self

    monkeypatch.setattr(module.importlib.metadata, "entry_points", lambda: Entries([Entry()]))
    host_ports = build_report_host_ports()
    adapter = load_report_provider(host_ports, provider_name="foerderplaner")

    assert (await adapter.capabilities())["available"] is True
    assert (await adapter.capabilities())["mode_statuses"]["cloud"]["reason_code"] == "cloud_consent_unavailable"
    assert isinstance(adapter._provider.host_ports["document_reader"], BachDocumentReaderPort)
    assert await adapter.list_sources(_SUBJECT_REF) == {
        "schema": SCHEMA,
        "complete": True,
        "sources": [],
    }


@pytest.mark.asyncio
async def test_capabilities_invalid_projection_fails_closed_without_private_details():
    class Provider:
        async def capabilities(self):
            return {
                **_CAPABILITIES,
                "mode_statuses": {
                    "local": {"available": True},
                    "cloud": {"available": False, "reason_code": "private_directory_name"},
                    "hybrid": {"available": False, "reason_code": "hybrid_policy_unavailable"},
                },
            }

    result = await ReportProviderAdapter(Provider()).capabilities()

    assert result["available"] is False
    assert result["modes"] == []
    assert result["reason_code"] == "provider_unavailable"
    assert all(not status["available"] for status in result["mode_statuses"].values())
    assert "private_directory_name" not in json.dumps(result)


@pytest.mark.asyncio
async def test_non_neutral_reason_codes_are_redacted_for_finish_status_cleanup_and_watcher():
    class Provider:
        async def finish(self, run_id, approval):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "blocked",
                "effect": "none",
                "reason_code": "private_directory_name",
                "artifact_refs": [],
                "review_required": True,
            }

        async def status(self, run_id):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "prepared",
                "review_required": True,
                "reason_code": "private_directory_name",
            }

        async def cleanup(self, run_id, approval):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "cleaned",
                "sources_retained": True,
                "reason_code": "private_directory_name",
            }

        async def watcher_status(self):
            return {
                "schema": SCHEMA,
                "status": "disabled",
                "enabled": False,
                "reason_code": "private_directory_name",
            }

    adapter = ReportProviderAdapter(Provider())
    run_id = "run-opaque-1"
    with pytest.raises(ReportContractError, match="invalid_reason_code"):
        await adapter.finish(run_id, {
            "approved": True,
            "preview_ref": "preview-opaque-1",
            "consent_ref": "consent-opaque-1",
        })
    status = await adapter.status(run_id)
    cleanup = await adapter.cleanup(run_id, {
        "run_id": run_id,
        "consent_ref": "consent-opaque-1",
        "approved": True,
        "delete_sources": False,
    })
    watcher = await adapter.watcher_status()

    assert status["reason_code"] == "provider_unavailable"
    assert cleanup["reason_code"] == "cleanup_failed"
    assert cleanup["sources_retained"] is True
    assert watcher["reason_code"] == "watcher_unavailable"
    assert "private_directory_name" not in json.dumps({"status": status, "cleanup": cleanup, "watcher": watcher})


@pytest.mark.asyncio
async def test_exact_private_facade_reason_codes_survive_each_response_projection():
    class Provider:
        async def capabilities(self):
            return {
                **_CAPABILITIES,
                "mode_statuses": {
                    "local": {"available": False, "reason_code": "provider_route_unverified"},
                    "cloud": {"available": False, "reason_code": "provider_consent_denied"},
                    "hybrid": {"available": False, "reason_code": "provider_hybrid_schema_invalid"},
                },
                "modes": [],
                "available": False,
                "reason_code": "provider_not_configured",
            }

        async def prepare(self, request):
            return {
                "schema": SCHEMA,
                "run_id": None,
                "status": "blocked",
                "preview_ref": None,
                "expires_at": None,
                "request_digest": request["mode_consent"]["request_digest"],
                "source_revision": None,
                "template_revision": None,
                "source_count": 0,
                "reason_code": "provider_source_unavailable",
            }

        async def finish(self, run_id, approval):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "blocked",
                "effect": "none",
                "reason_code": "provider_finish_denied",
                "artifact_refs": [],
                "review_required": True,
            }

        async def status(self, run_id):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "blocked",
                "review_required": True,
                "reason_code": "provider_run_not_found",
            }

        async def cleanup(self, run_id, approval):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "cleanup_failed",
                "sources_retained": True,
                "reason_code": "provider_cleanup_partial",
            }

        async def watcher_status(self):
            return {
                "schema": SCHEMA,
                "status": "disabled",
                "enabled": False,
                "reason_code": "provider_watcher_disabled",
            }

    adapter = ReportProviderAdapter(Provider())
    capabilities = await adapter.capabilities()
    assert capabilities["reason_code"] == "provider_not_configured"
    assert capabilities["mode_statuses"]["local"]["reason_code"] == "provider_route_unverified"

    prepared = await adapter.prepare(_request_wire())
    assert prepared["reason_code"] == "provider_source_unavailable"
    finished = await adapter.finish("run-opaque-1", {
        "approved": True,
        "preview_ref": "preview-opaque-1",
        "consent_ref": "consent-opaque-1",
    })
    assert finished["reason_code"] == "provider_finish_denied"
    assert (await adapter.status("run-opaque-1"))["reason_code"] == "provider_run_not_found"
    assert (await adapter.cleanup("run-opaque-1", {
        "run_id": "run-opaque-1", "consent_ref": "consent-opaque-1", "approved": True,
    }))["reason_code"] == "provider_cleanup_partial"
    assert (await adapter.watcher_status())["reason_code"] == "provider_watcher_disabled"


@pytest.mark.asyncio
async def test_watcher_config_projects_explicit_subject_scope_only():
    class Provider:
        def __init__(self):
            self.config = None

        async def watcher_configure(self, config):
            self.config = config
            return {"schema": SCHEMA, "status": "disabled", "enabled": False}

    provider = Provider()
    adapter = ReportProviderAdapter(provider)
    config = _watcher_wire(subject_refs=[_SUBJECT_REF])

    response = await adapter.watcher_configure(config)

    assert provider.config["subject_refs"] == [_SUBJECT_REF]
    assert provider.config == WatcherConfig.from_wire(config).to_wire()
    assert provider.config["schema"] == SCHEMA
    assert response == {"schema": SCHEMA, "status": "disabled", "enabled": False}


@pytest.mark.asyncio
async def test_watcher_rejects_empty_enabled_scope_before_private_call():
    class Provider:
        def __init__(self):
            self.called = False

        async def watcher_configure(self, config):
            self.called = True
            return {"schema": SCHEMA, "status": "enabled", "enabled": True}

    provider = Provider()
    with pytest.raises(ReportContractError, match="invalid_watcher_subject_refs"):
        await ReportProviderAdapter(provider).watcher_configure(
            _watcher_wire(enabled=True, subject_refs=[])
        )
    assert provider.called is False


@pytest.mark.asyncio
async def test_cleanup_source_deletion_is_blocked_before_private_effects():
    class Provider:
        def __init__(self):
            self.called = False

        async def cleanup(self, run_id, approval):
            self.called = True
            raise AssertionError("source deletion must be blocked at the public boundary")

    provider = Provider()
    result = await ReportProviderAdapter(provider).cleanup(
        "run-opaque-1",
        {
            "run_id": "run-opaque-1",
            "consent_ref": "consent-opaque-1",
            "approved": True,
            "delete_sources": True,
        },
    )

    assert result == {
        "schema": SCHEMA,
        "run_id": "run-opaque-1",
        "status": "blocked",
        "reason_code": "source_deletion_unsupported",
        "sources_retained": True,
    }
    assert provider.called is False


@pytest.mark.asyncio
async def test_cleanup_preserves_partial_failure_and_retention_status():
    class Provider:
        async def cleanup(self, run_id, approval):
            assert approval["delete_sources"] is False
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "cleanup_failed",
                "reason_code": "artifact_cleanup_partial",
                "sources_retained": False,
            }

    result = await ReportProviderAdapter(Provider()).cleanup(
        "run-opaque-2",
        {
            "run_id": "run-opaque-2",
            "consent_ref": "consent-opaque-2",
            "approved": True,
            "delete_sources": False,
        },
    )

    assert result["status"] == "cleanup_failed"
    assert result["sources_retained"] is False
    assert result["reason_code"] == "artifact_cleanup_partial"


@pytest.mark.asyncio
async def test_status_cleanup_and_watcher_reject_extra_private_fields():
    class Provider:
        async def status(self, run_id):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "prepared",
                "review_required": True,
                "private_path": "not-for-wire",
            }

        async def cleanup(self, run_id, approval):
            return {
                "schema": SCHEMA,
                "run_id": run_id,
                "status": "cleaned",
                "sources_retained": True,
                "private_template": "not-for-wire",
            }

        async def watcher_status(self):
            return {
                "schema": SCHEMA,
                "status": "disabled",
                "enabled": False,
                "private_root": "not-for-wire",
            }

    adapter = ReportProviderAdapter(Provider())
    run_id = "run-opaque-3"
    status = await adapter.status(run_id)
    cleanup = await adapter.cleanup(run_id, {
        "run_id": run_id,
        "consent_ref": "consent-opaque-3",
        "approved": True,
    })
    watcher = await adapter.watcher_status()

    assert status["status"] == "unknown"
    assert cleanup["status"] == "unknown"
    assert watcher["status"] == "unknown"
    assert "not-for-wire" not in json.dumps({"status": status, "cleanup": cleanup, "watcher": watcher})


@pytest.mark.asyncio
async def test_operator_confirmation_is_verification_only_and_binding_exact():
    import hashlib
    from datetime import datetime, timedelta, timezone

    request_expiry = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    proof_expiry = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()
    binding = {
        "action": "report.mode_consent",
        "request_id": "request-opaque-1",
        "request_digest": hashlib.sha256(b"stable request").hexdigest(),
        "subject_ref": _SUBJECT_REF,
        "mode": "local",
        "template_id": "template-opaque-1",
        "expires_at": request_expiry,
    }

    class Verifier:
        def __init__(self):
            self.calls = []

        async def verify_confirmation(self, confirmation_ref, expected_binding):
            self.calls.append((confirmation_ref, expected_binding))
            return {
                "verified": True,
                "operator_confirmed": True,
                "binding": expected_binding,
                "proof_ref": "proof-opaque-1",
                "expires_at": proof_expiry,
            }

    verifier = Verifier()
    port = BachOperatorConfirmationPort(verifier)
    proof = await port.verify_confirmation("confirmation-opaque-1", binding)

    assert proof["verified"] is True
    assert proof["operator_confirmed"] is True
    assert proof["binding"]["expires_at"].endswith("Z")
    assert proof["expires_at"].endswith("Z")
    assert verifier.calls[0][0] == "confirmation-opaque-1"
    assert not hasattr(port, "issue_consent")


@pytest.mark.asyncio
@pytest.mark.parametrize("proof_update", [
    {"operator_confirmed": False},
    {"binding": {"action": "report.finish"}},
    {"expires_at": "2099-01-01T00:00:00"},
])
async def test_operator_confirmation_rejects_untrusted_or_malformed_proofs(proof_update):
    from datetime import datetime, timedelta, timezone

    expiry = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    binding = {
        "action": "report.watcher.configure",
        "config_digest": "a" * 64,
        "expires_at": expiry,
    }

    class Verifier:
        async def verify_confirmation(self, confirmation_ref, expected_binding):
            return {
                "verified": True,
                "operator_confirmed": True,
                "binding": expected_binding,
                "proof_ref": "proof-opaque-2",
                "expires_at": expiry,
                **proof_update,
            }

    with pytest.raises(ReportHostPortError):
        await BachOperatorConfirmationPort(Verifier()).verify_confirmation("confirmation-opaque-2", binding)


@pytest.mark.asyncio
async def test_local_report_refuses_prompt_larger_than_context_window(tmp_path, monkeypatch):
    # Ollama would silently drop the front of an oversized prompt (the report
    # instructions); the host port must refuse before any model dispatch.
    local, runtime, backend, delegated, _probes, _states = _local_report_runtime(tmp_path, monkeypatch)
    backend.num_ctx = 4096
    pin = await local.pin_route(
        "run-route-context", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    with pytest.raises(ReportHostPortError) as exc:
        await local.generate(
            "x" * 20_000, run_id="run-route-context", mode="local", request_mode="local",
            route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True,
        )
    assert exc.value.reason_code == "source_extraction_incomplete"
    assert delegated == []
    assert not runtime.sessions


@pytest.mark.asyncio
async def test_local_report_counts_system_prompt_against_context_window(tmp_path, monkeypatch):
    local, _runtime, backend, delegated, _probes, _states = _local_report_runtime(tmp_path, monkeypatch)
    backend.num_ctx = 8192
    pin = await local.pin_route(
        "run-route-system", expected_mode="local", request_mode="local",
        allow_fallback=False, local_only=True,
    )
    with pytest.raises(ReportHostPortError) as exc:
        await local.generate(
            "short", run_id="run-route-system", mode="local", request_mode="local",
            route_id=pin["route_id"], route_ref=pin["route_ref"],
            allow_fallback=False, local_only=True, system_prompt="y" * 20_000,
        )
    assert exc.value.reason_code == "source_extraction_incomplete"
    assert delegated == []


# Contract with foerderplaner_reports.provider: FoerderplanerReportProvider checks route_status before prepare
# and pin_route in _route() at finish. Both repositories tested against their own fake ports, so BACH's
# pin_route answered without "available" and every local finish failed (A13, 2026-12-05). The first test
# pins the provider's conditions against BACH's real local route; the second runs the provider's own
# _route() where foerderplaner_reports is installed (the Mac BACH venv, not hosted CI).
_FOERDERPLANER_OPAQUE = re.compile(r"[A-Za-z0-9_-]{1,128}")


@pytest.mark.asyncio
async def test_real_local_route_satisfies_the_foerderplaner_provider_contract(tmp_path, monkeypatch):
    local, *_ = _local_report_runtime(tmp_path, monkeypatch)
    status = await local.route_status()
    assert (status["available"], status["mode"], status["verified_local"], status["cloud_route"],
            status["local_only"], status["fallback_disabled"]) == (True, "local", True, False, True, True)
    assert _FOERDERPLANER_OPAQUE.fullmatch(status["route_id"])
    pin = await local.pin_route(
        "run-contract", expected_mode="local", request_mode="local", allow_fallback=False, local_only=True,
    )
    assert (pin["available"], pin["run_id"], pin["mode"], pin["request_mode"], pin["fallback_disabled"],
            pin["verified_local"], pin["cloud_route"], pin["local_only"]) == (
        True, "run-contract", "local", "local", True, True, False, True)
    assert _FOERDERPLANER_OPAQUE.fullmatch(pin["route_id"]) and _FOERDERPLANER_OPAQUE.fullmatch(pin["route_ref"])


@pytest.mark.asyncio
async def test_real_local_route_passes_the_installed_foerderplaner_route_check(tmp_path, monkeypatch):
    provider = pytest.importorskip("foerderplaner_reports.provider")
    local, *_ = _local_report_runtime(tmp_path, monkeypatch)
    host = SimpleNamespace(_host={"local_model": local})
    route = await provider.FoerderplanerReportProvider._route(
        host, "local_model", expected="local", request_mode="local", run_id="run-contract",
    )
    assert route["mode"] == "local" and route["request_mode"] == "local"
    assert route["route_ref"] and route["route_id"]
