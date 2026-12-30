"""Optional entry-point adapter for neutral report-provider implementations.

This module deliberately does not import a personal report package. Providers
are discovered through ``ellmos.report_providers`` and receive only trusted
host ports supplied by their caller. All lifecycle methods are async so callers
inside BACH's chat event loop do not nest loops or create hidden worker threads.
"""
from __future__ import annotations

import asyncio

import importlib.metadata
import hashlib
import inspect
import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from .report_provider_contract import (
    SCHEMA,
    CleanupApproval,
    PreparedRun,
    ProviderCapabilities,
    ReportApproval,
    ReportContractError,
    ReportRequest,
    ReportResult,
    WatcherConfig,
    _opaque,
    _wire,
    is_neutral_reason_code,
)
from .report_render_plan import RENDER_PLAN_SCHEMA, RenderPlanError, execute_render_plan


log = logging.getLogger(__name__)
ENTRY_POINT_GROUP = "ellmos.report_providers"
_SOURCE_MEDIA_TYPES = frozenset({
    "text/plain",
    "text/markdown",
    "application/msword",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "message/rfc822",
    "application/vnd.ms-outlook",
})
_SAFE_STATES = frozenset({
    "disabled", "enabled", "queued", "prepared", "running", "draft", "blocked",
    "unavailable", "unknown", "cleaned", "cleanup_failed",
})


def _reason(value: Any, fallback: str) -> str:
    if is_neutral_reason_code(value):
        return value
    return fallback if is_neutral_reason_code(fallback) else "provider_unavailable"


async def _resolve(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class ReportHostPortError(RuntimeError):
    """Redacted failure from an explicitly configured BACH host port."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = _reason(reason_code, "host_port_unavailable")
        super().__init__(self.reason_code)


class OwnerExecutionProfileReader:
    """Fixed-identity view supplied by the real Control process owner.

    ``read_current`` must be the Control owner's execution-profile reader
    (the closure built from ``_execution_slot_reader``), which rechecks the
    worker configuration and its pinned governance on every read. This class
    validates the returned projection and never accepts an agent ID from a
    report request.
    """

    def __init__(self, agent_id: str, read_current: Any) -> None:
        if (not isinstance(agent_id, str)
                or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", agent_id) is None
                or not callable(read_current)):
            raise ReportHostPortError("provider_route_unverified")
        self.agent_id = agent_id
        self._read_current = read_current

    def read(self) -> dict[str, Any]:
        try:
            profile = _wire(self._read_current())
        except Exception:
            raise ReportHostPortError("provider_route_unverified") from None
        if (profile.get("id") != self.agent_id
                or profile.get("enabled") is not True
                or profile.get("execution_kind") != "worker"
                or type(profile.get("blueprint_id")) is not int
                or profile["blueprint_id"] <= 0
                or type(profile.get("blueprint_version")) is not int
                or profile["blueprint_version"] < 1):
            raise ReportHostPortError("provider_route_unverified")
        governance = profile.get("governance_binding")
        if (not isinstance(governance, Mapping)
                or governance.get("legacy") is not False
                or not isinstance(governance.get("effective_sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", governance["effective_sha256"]) is None
                or not isinstance(governance.get("refs"), (list, tuple))):
            raise ReportHostPortError("provider_route_unverified")
        return dict(profile)


class BachOperatorConfirmationPort:
    """Verify host-issued confirmation receipts; this port cannot issue consent."""

    _BINDINGS = {
        "report.mode_consent": {
            "action", "request_id", "request_digest", "subject_ref", "mode", "template_id", "expires_at",
        },
        "report.finish": {"action", "run_id", "preview_ref", "request_digest", "mode"},
        "report.cleanup": {"action", "run_id", "request_digest", "delete_sources"},
        "report.watcher.configure": {"action", "config_digest", "expires_at"},
    }

    def __init__(self, verifier: Any) -> None:
        self._verifier = verifier

    @staticmethod
    def _expiry(value: Any) -> str:
        if not isinstance(value, str):
            raise ReportHostPortError("operator_confirmation_invalid")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ReportHostPortError("operator_confirmation_invalid") from None
        if parsed.tzinfo is None:
            raise ReportHostPortError("operator_confirmation_invalid")
        normalized = parsed.astimezone(timezone.utc)
        if normalized <= datetime.now(timezone.utc):
            raise ReportHostPortError("operator_confirmation_expired")
        return normalized.isoformat().replace("+00:00", "Z")

    @classmethod
    def _binding(cls, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, Mapping) or any(not isinstance(k, str) for k in raw):
            raise ReportHostPortError("operator_confirmation_invalid")
        binding = dict(raw)
        action = binding.get("action")
        if not isinstance(action, str) or action not in cls._BINDINGS or set(binding) != cls._BINDINGS[action]:
            raise ReportHostPortError("operator_confirmation_invalid")
        digest_key = "config_digest" if action == "report.watcher.configure" else "request_digest"
        if not isinstance(binding.get(digest_key), str) or re.fullmatch(r"[0-9a-f]{64}", binding[digest_key]) is None:
            raise ReportHostPortError("operator_confirmation_invalid")
        if action in {"report.mode_consent", "report.finish"}:
            if binding.get("mode") not in {"local", "cloud", "hybrid"}:
                raise ReportHostPortError("operator_confirmation_invalid")
        if action == "report.mode_consent":
            if (not isinstance(binding.get("subject_ref"), str)
                    or re.fullmatch(r"sub_[0-9a-f]{48}", binding["subject_ref"]) is None):
                raise ReportHostPortError("operator_confirmation_invalid")
            _opaque(binding.get("request_id"), "request_id")
            _opaque(binding.get("template_id"), "template_id")
        if action == "report.finish":
            _opaque(binding.get("run_id"), "run_id")
            _opaque(binding.get("preview_ref"), "preview_ref")
        if action == "report.cleanup":
            _opaque(binding.get("run_id"), "run_id")
            if type(binding.get("delete_sources")) is not bool:
                raise ReportHostPortError("operator_confirmation_invalid")
        if "expires_at" in binding:
            binding["expires_at"] = cls._expiry(binding["expires_at"])
        return binding

    async def verify_confirmation(self, confirmation: str, expected_binding: Any) -> dict[str, Any]:
        confirmation_ref = _opaque(confirmation, "confirmation_ref")
        binding = self._binding(expected_binding)
        verifier = _require_port_method(self._verifier, "verify_confirmation")
        try:
            data = _wire(await _resolve(verifier(confirmation_ref, binding)))
            required = {"verified", "operator_confirmed", "binding", "proof_ref", "expires_at"}
            if set(data) != required or data.get("verified") is not True or data.get("operator_confirmed") is not True:
                raise ReportHostPortError("operator_confirmation_invalid")
            verified_binding = self._binding(data.get("binding"))
            if verified_binding != binding:
                raise ReportHostPortError("operator_confirmation_binding_mismatch")
            proof_ref = _opaque(data.get("proof_ref"), "proof_ref")
            expiry = self._expiry(data.get("expires_at"))
            if "expires_at" in binding:
                bound_expiry = datetime.fromisoformat(binding["expires_at"].replace("Z", "+00:00"))
                proof_expiry = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                if proof_expiry < bound_expiry:
                    raise ReportHostPortError("operator_confirmation_binding_mismatch")
            return {
                "verified": True,
                "operator_confirmed": True,
                "binding": binding,
                "proof_ref": proof_ref,
                "expires_at": expiry,
            }
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("operator_confirmation_unavailable") from None


def _require_port_method(port: Any, name: str) -> Any:
    method = getattr(port, name, None)
    if not callable(method):
        raise ReportHostPortError("host_port_unavailable")
    return method


def _json_value(value: Any) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ReportHostPortError("invalid_report_data") from None
    if len(encoded.encode("utf-8")) > 2_000_000:
        raise ReportHostPortError("report_data_too_large")
    return encoded


def _readable_value(value: Any) -> str:
    """Platzhaltertext fuer Word: Listen/Felder zeilenweise lesbar, nie als JSON-Block."""
    _json_value(value)  # Validierung und Groessengrenze bleiben wie bisher
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "Ja" if value else "Nein"
    if isinstance(value, Mapping):
        return "\n".join(
            f"{k}: {_readable_value(v)}" for k, v in value.items() if v not in ("", None, [], {})
        )
    if isinstance(value, (list, tuple)):
        return "\n".join(_readable_value(v) for v in value)
    return "" if value is None else str(value)


def _artifact_ref_list(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)) or len(raw) > 256:
        raise ReportContractError("invalid_artifact_refs")
    refs = tuple(_opaque(item, "artifact_ref") for item in raw)
    if len(set(refs)) != len(refs):
        raise ReportContractError("duplicate_artifact_ref")
    return refs


async def _delete_run_artifacts(store: Any, run_id: str, refs: tuple[str, ...]) -> dict[str, Any]:
    if not refs:
        return {"complete": True, "deleted_count": 0}
    delete = getattr(store, "delete", None)
    if not callable(delete):
        return {"complete": False, "deleted_count": 0}
    deleted = 0
    for ref in refs:
        try:
            result = await _resolve(delete(run_id, ref))
            if result is True or (isinstance(result, Mapping) and dict(result) == {"deleted": True}):
                deleted += 1
        except Exception:
            continue
    return {"complete": deleted == len(refs), "deleted_count": deleted}


def _receipt_projection(
    verified: bool,
    run_id: str,
    source_ref: str,
    source_revision: str,
    artifact_ref: str,
    receipt_ref: str,
    input_sha256: str | None,
    output_sha256: str | None,
    policy_version: str | None,
) -> dict[str, Any]:
    return {
        "verified": verified,
        "coverage": "complete" if verified else "unsupported",
        "policy_version": policy_version if verified and policy_version is not None else "unknown",
        "run_id": run_id,
        "source_ref": source_ref,
        "source_revision": source_revision,
        "artifact_ref": artifact_ref,
        "receipt_ref": receipt_ref,
        "input_sha256": input_sha256,
        "output_sha256": output_sha256,
    }


class BachWordTemplatePort:
    """Render a generic mapping through WordTemplateService and opaque storage.

    The private provider binds its own trusted resolver once. It returns only
    bytes, media type, and a revision; no template path crosses this adapter.
    """

    def __init__(
        self,
        artifact_store: Any,
        *,
        service: Any = None,
    ) -> None:
        if service is None:
            from hub._services.document.word_template_service import WordTemplateService

            service = WordTemplateService()
        self._service = service
        self._template_resolver = None
        self._artifact_store = artifact_store

    def bind_resolver(self, resolver: Any) -> None:
        """Bind exactly one private registry resolver; never accept a request path."""
        if self._template_resolver is not None:
            raise ReportHostPortError("template_resolver_already_bound")
        if not callable(getattr(resolver, "resolve", None)):
            raise ReportHostPortError("template_resolver_unavailable")
        self._template_resolver = resolver

    async def _template_snapshot(self, template_id: str, expected_revision: str) -> tuple[bytes, str, str]:
        if self._template_resolver is None:
            raise ReportHostPortError("template_unavailable")
        resolver = _require_port_method(self._template_resolver, "resolve")
        try:
            raw = await _resolve(resolver(template_id, expected_revision=expected_revision))
            data = _wire(raw)
            if set(data) != {"available", "content", "revision", "media_type"}:
                raise ReportHostPortError("template_unavailable")
            if data.get("available") is not True:
                raise ReportHostPortError("template_unavailable")
            revision = _opaque(data.get("revision"), "template_revision")
            content = data.get("content")
            if not isinstance(content, bytes) or not content or len(content) > 32_000_000:
                raise ReportHostPortError("template_unavailable")
            if data.get("media_type") != "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
                raise ReportHostPortError("template_unavailable")
            if revision != expected_revision:
                raise ReportHostPortError("template_revision_changed")
            return content, revision, hashlib.sha256(content).hexdigest()
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("template_unavailable") from None

    async def render_draft(
        self,
        schema_version: str,
        report: Mapping[str, Any],
        template_id: str,
        expected_revision: str,
        *,
        run_id: str,
    ) -> dict[str, str]:
        _opaque(run_id, "run_id")
        _opaque(template_id, "template_id")
        _opaque(expected_revision, "template_revision")
        if not isinstance(schema_version, str) or not schema_version or len(schema_version) > 128:
            raise ReportHostPortError("invalid_report_schema")
        if not isinstance(report, Mapping) or len(report) > 512 or any(not isinstance(k, str) for k in report):
            raise ReportHostPortError("invalid_report_data")
        content, revision, content_sha = await self._template_snapshot(template_id, expected_revision)
        placeholders: dict[str, str] = {}

        def collect(mapping: Mapping[str, Any], prefix: str) -> None:
            # Geschachtelte Felder sind zusaetzlich als {{stammdaten.name}} adressierbar.
            for key, value in mapping.items():
                if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
                    raise ReportHostPortError("invalid_report_data")
                path = prefix + key
                placeholders["{{" + path + "}}"] = _readable_value(value)
                if isinstance(value, Mapping):
                    collect(value, path + ".")
                if len(placeholders) > 512:
                    raise ReportHostPortError("invalid_report_data")

        if schema_version != RENDER_PLAN_SCHEMA:
            collect(report, "")

        try:
            with tempfile.TemporaryDirectory(prefix="bach-report-render-") as directory:
                template_copy = Path(directory) / "template.docx"
                output_path = Path(directory) / "draft.docx"
                template_copy.write_bytes(content)
                document = self._service.load_template(str(template_copy))
                if schema_version == RENDER_PLAN_SCHEMA:
                    # The provider's own render plan: markers, values and generic operations, carried out as a whole.
                    try:
                        execute_render_plan(self._service, document, report)
                    except RenderPlanError as exc:
                        raise ReportHostPortError(str(exc)) from None
                else:
                    self._service.replace_placeholders(document, placeholders)
                self._service.save(document, str(output_path))
                output = output_path.read_bytes()
            if len(output) > 32_000_000:
                raise ReportHostPortError("rendered_artifact_too_large")
            # Re-read the trusted registry and the source hash immediately before
            # storing the artifact; edits during rendering invalidate this draft.
            current_content, current_revision, current_sha = await self._template_snapshot(
                template_id, expected_revision
            )
            if (current_revision != revision or current_sha != content_sha
                    or hashlib.sha256(current_content).hexdigest() != content_sha):
                raise ReportHostPortError("template_revision_changed")
            put = _require_port_method(self._artifact_store, "put")
            output_sha = hashlib.sha256(output).hexdigest()
            stored = await _resolve(put(run_id, output, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
            result = _wire(stored)
            if set(result) != {"artifact_ref", "content_sha256"}:
                raise ReportHostPortError("artifact_store_unavailable")
            artifact_ref = _opaque(result.get("artifact_ref"), "artifact_ref")
            if result.get("content_sha256") != output_sha:
                raise ReportHostPortError("artifact_store_unavailable")
            return {"artifact_ref": artifact_ref, "template_revision": revision}
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("template_render_failed") from None

    async def delete_run_artifacts(self, run_id: str, artifact_refs: Any) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        refs = _artifact_ref_list(artifact_refs)
        return await _delete_run_artifacts(self._artifact_store, safe_run_id, refs)


class _ToolBudget:
    """Limits for all external-tool work on ONE document: number of OCR calls and a total deadline."""

    def __init__(self, ocr_calls: int = 60, seconds: float = 300.0, per_call: float = 120.0) -> None:
        self.ocr_calls_left = ocr_calls
        self.deadline = time.monotonic() + seconds
        self.per_call = per_call

    def timeout(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise ReportHostPortError("source_extraction_incomplete")
        return min(self.per_call, left)

    def check(self) -> None:
        """Raise unless there is both time and an OCR call left (asked BEFORE an image is decoded)."""
        self.timeout()
        if self.ocr_calls_left <= 0:
            raise ReportHostPortError("source_extraction_incomplete")

    def charge_ocr(self) -> None:
        self.check()
        self.ocr_calls_left -= 1


class BachDocumentReaderPort:
    """Extract supported local document formats without scanning directories.

    A private, trusted source resolver supplies the path in-process. The
    revision is the lowercase SHA-256 of the original file. The generic
    ``DocumentPipeline`` is used only for its local text extraction method;
    classification/scanning and unsupported or potentially partial formats
    are not exposed through this port.
    """

    _IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff"})
    _EXTENSIONS = frozenset({".txt", ".md", ".doc", ".docx", ".pdf", ".xlsx", ".eml", ".msg"}) | _IMAGE_EXTENSIONS
    _MAX_IMAGE_PIXELS = 50_000_000
    _MAX_FITZ_PAGES = 200
    _OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
    _IMAGE_MAGIC = {
        ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
        ".tif": (b"II*\x00", b"MM\x00*"), ".tiff": (b"II*\x00", b"MM\x00*"),
    }
    _DOC_MARKER = "[.doc-Extraktion fehlgeschlagen"
    _ERROR_PREFIXES = (
        "[FEHLER bei ", "[DOCX-Fehler:", "[python-docx nicht installiert]",
        "[openpyxl nicht installiert]", "[Nicht unterstuetztes Format:",
        "[.doc-Extraktion fehlgeschlagen", "[PDF-Extraktion fehlgeschlagen",
        "[extract-msg nicht installiert]",
    )
    # A mail attachment the pipeline could not read is reported inside the text, not as an error of the whole file.
    _ATTACHMENT_ERROR = re.compile(r"\[Anhang [^\]\n]*: Fehler - ")
    # A pdf or docx attachment is read by the same extractors as a file; their failure comes back
    # as a marker line in the middle of the mail text, where the prefix check above cannot see it.
    _EMBEDDED_ERROR = re.compile(
        r"^\[(?:FEHLER bei |DOCX-Fehler:|python-docx nicht installiert\]|PDF-Extraktion fehlgeschlagen"
        r"|OCR nicht verfuegbar|OCR Import-Fehler:|OCR-Fehler:)", re.MULTILINE)

    # A .msg attachment is read into the mail text under a "[Anhang: name]" line (and to a temporary file); a report source is
    # text only, so any such line makes the mail unusable instead of letting attachment content slip into the prompt unseen.
    _ATTACHMENT_LINE = re.compile(r"^\[Anhang", re.MULTILINE)

    def __init__(self, service: Any = None) -> None:
        self._service = service

    @staticmethod
    def _eml_is_text_only(raw: bytes) -> bool:
        """An .eml is accepted only with a text/plain body and no attachment: html-only or attached files would be cut silently."""
        from email import policy
        from email.parser import BytesParser

        message = BytesParser(policy=policy.default).parsebytes(raw)
        parts = list(message.walk())
        return any(part.get_content_type() == "text/plain" for part in parts) and not any(
            part.get_content_disposition() == "attachment" for part in parts
        )

    def extract(self, path: str | os.PathLike[str], *, expected_revision: str, run_id: str) -> dict[str, Any]:
        _opaque(run_id, "run_id")
        if not isinstance(expected_revision, str) or re.fullmatch(r"[0-9a-f]{64}", expected_revision) is None:
            raise ReportHostPortError("invalid_source_revision")
        try:
            source_path = Path(path).resolve(strict=True)
            if not source_path.is_file() or source_path.suffix.lower() not in self._EXTENSIONS:
                raise ReportHostPortError("unsupported_source")
            original = source_path.read_bytes()
            if not original or len(original) > 32_000_000:
                raise ReportHostPortError("unsupported_source")
            before_sha = hashlib.sha256(original).hexdigest()
            if before_sha != expected_revision:
                raise ReportHostPortError("source_revision_changed")
            suffix = source_path.suffix.lower()
            # Content must match the extension before any converter sees it (a .doc is an OLE container, an image has its magic).
            if suffix == ".doc" and not original.startswith(self._OLE_MAGIC):
                raise ReportHostPortError("unsupported_source")
            if suffix in self._IMAGE_EXTENSIONS and not original.startswith(self._IMAGE_MAGIC[suffix]):
                raise ReportHostPortError("unsupported_source")
            budget = _ToolBudget()
            with tempfile.TemporaryDirectory(prefix="bach-report-read-") as directory:
                copy = Path(directory) / ("source" + suffix)
                copy.write_bytes(original)
                pdf_text, ocr_used = self._validate_pdf(copy, budget) if copy.suffix == ".pdf" else (None, False)
                text = None
                if copy.suffix in self._IMAGE_EXTENSIONS:
                    text = self._ocr(original, "ocr_unavailable", budget)
                elif ocr_used:
                    text = pdf_text  # pages were read by OCR; the generic pipeline has no equivalent to compare
                elif copy.suffix == ".doc":
                    text = self._doc_text(copy, budget)
                if text is None:
                    service = self._service
                    if service is None:
                        from hub._services.document.document_pipeline import DocumentPipeline

                        service = DocumentPipeline()
                    extractor = _require_port_method(service, "_extract_text_from_file")
                    text = extractor(copy)
                    if (copy.suffix == ".doc" and isinstance(text, str) and text.startswith(self._DOC_MARKER)
                            and not (self._tool("antiword") or self._tool("textutil"))):
                        raise ReportHostPortError("doc_converter_unavailable")
            if (not isinstance(text, str) or not text or len(text.encode("utf-8")) > 8_000_000
                    or text.startswith(self._ERROR_PREFIXES)):
                raise ReportHostPortError("source_extraction_incomplete")
            if pdf_text is not None and not ocr_used and text.strip() != pdf_text:
                raise ReportHostPortError("source_extraction_incomplete")
            if source_path.suffix.lower() == ".msg" and (
                    self._ATTACHMENT_LINE.search(text) or self._ATTACHMENT_ERROR.search(text)
                    or self._EMBEDDED_ERROR.search(text)):
                raise ReportHostPortError("source_extraction_incomplete")
            if source_path.suffix.lower() == ".eml" and not self._eml_is_text_only(original):
                raise ReportHostPortError("source_extraction_incomplete")
            after_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
            if after_sha != expected_revision:
                raise ReportHostPortError("source_revision_changed")
            return {
                "content": text,
                "media_type": "text/plain",
                "source_revision": expected_revision,
                "complete": True,
            }
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("source_extraction_unavailable") from None

    @staticmethod
    def _tool(name: str) -> str | None:
        return shutil.which(name)

    @classmethod
    def _run(cls, args: list[str], data: bytes | None = None, budget: _ToolBudget | None = None) -> bytes | None:
        """Run an external converter without a shell; stdout on success, None on any failure (never its output)."""
        timeout = (budget or _ToolBudget()).timeout()
        try:
            done = subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    @classmethod
    def _clean_png(cls, data: bytes) -> bytes:
        """Re-encode an image as PNG with Pillow; tesseract only ever sees these bytes.

        tesseract reads stdin data that is not an image as a LIST OF FILE NAMES, so anything Pillow does not
        accept as a png/jpeg/tiff of bounded size is refused instead of being passed on.
        """
        from io import BytesIO

        try:
            from PIL import Image

            kinds = ["PNG", "JPEG", "TIFF"]
            with Image.open(BytesIO(data), formats=kinds) as probe:
                width, height = probe.size
                if width < 1 or height < 1 or width * height > cls._MAX_IMAGE_PIXELS:
                    raise ReportHostPortError("unsupported_source")
                if getattr(probe, "n_frames", 1) > 1:  # multi-page tiff: only the first frame would be read
                    raise ReportHostPortError("source_extraction_incomplete")
                probe.verify()
            with Image.open(BytesIO(data), formats=kinds) as picture:
                picture.load()
                if picture.mode not in ("1", "L", "RGB", "RGBA"):
                    picture = picture.convert("RGB")
                buffer = BytesIO()
                picture.save(buffer, "PNG")
                return buffer.getvalue()
        except ReportHostPortError:
            raise
        except ImportError:
            raise ReportHostPortError("ocr_unavailable") from None
        except Exception:  # not an image, damaged, or a decompression bomb
            raise ReportHostPortError("unsupported_source") from None

    @classmethod
    def _ocr(cls, image: bytes, missing: str, budget: _ToolBudget | None = None) -> str:
        """OCR image bytes with tesseract over stdin/stdout (no temp files); "" if nothing was recognized.

        `missing` is the reason if tesseract is absent; a failing tesseract run is never read as "no text".
        """
        tesseract = cls._tool("tesseract")
        if not tesseract:
            raise ReportHostPortError(missing)
        budget = budget or _ToolBudget()
        budget.charge_ocr()
        out = cls._run([tesseract, "stdin", "stdout", "-l", "deu+eng"], cls._clean_png(image), budget)
        if out is None:
            raise ReportHostPortError("source_extraction_incomplete")
        return out.decode("utf-8", "replace").strip()

    @staticmethod
    def _image_png(image: Any) -> bytes:
        """Bytes tesseract can read for a pypdf image: its own data if already png/jpeg/tiff, else converted by Pillow."""
        if str(getattr(image, "name", "")).lower().endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff")):
            return image.data
        from io import BytesIO

        picture = image.image
        if picture.mode not in ("1", "L", "RGB", "RGBA"):
            picture = picture.convert("RGB")
        buffer = BytesIO()
        picture.save(buffer, "PNG")
        return buffer.getvalue()

    @classmethod
    def _page_size(cls, page: Any) -> tuple[int, int, float]:
        """(width_px, height_px, user_unit) of a page at 200 dpi; refuses zero, non-finite and oversized pages."""
        box = page.mediabox
        unit = page.get("/UserUnit", 1.0)
        unit = unit.get_object() if hasattr(unit, "get_object") else unit
        width, height, unit = abs(float(box.width)), abs(float(box.height)), float(unit)
        if not all(math.isfinite(value) and value > 0 for value in (width, height, unit)):
            raise ReportHostPortError("source_extraction_incomplete")
        width_px, height_px = width * unit * 200 / 72, height * unit * 200 / 72
        if width_px * height_px > cls._MAX_IMAGE_PIXELS:
            raise ReportHostPortError("source_extraction_incomplete")
        return max(1, math.ceil(width_px)), max(1, math.ceil(height_px)), unit

    @classmethod
    def _render_page(cls, path: Path, number: int, budget: _ToolBudget | None = None,
                     size: tuple[int, int, float] = (1700, 2200, 1.0)) -> bytes | None:
        """PNG of one page (1-based): poppler's pdftoppm, PyMuPDF (AGPL, optional) only when pdftoppm is not installed.

        `size` comes from `_page_size`; pdftoppm gets its long edge as -scale-to, so it can never render more than that.
        """
        pdftoppm = cls._tool("pdftoppm")
        if pdftoppm:
            return cls._run(
                [pdftoppm, "-png", "-scale-to", str(max(size[0], size[1])), "-singlefile",
                 "-f", str(number), "-l", str(number), str(path), "-"],
                None, budget)
        try:
            import fitz

            with fitz.open(str(path)) as document:  # runs in this process: bounded page count and size
                if len(document) > cls._MAX_FITZ_PAGES:
                    return None
                page = document[number - 1]
                if page.rect.width * page.rect.height * (200 / 72) ** 2 * size[2] ** 2 > cls._MAX_IMAGE_PIXELS:
                    return None
                return page.get_pixmap(dpi=200).tobytes("png")
        except Exception:
            return None

    @classmethod
    def _image_refs(cls, resources: Any, budget: _ToolBudget, reader: Any = None) -> tuple[list[Any], bool]:
        """(image ids as pypdf names them, inline image seen) of a page, nested forms included, WITHOUT decoding images.

        Declared /Width x /Height above the pixel limit, more images than OCR calls left, or forms nested deeper
        than four levels refuse the page. Form contents are scanned for inline images (`reader` is needed for that).
        """
        from pypdf.generic import ContentStream

        def resolve(value: Any) -> Any:
            return value.get_object() if hasattr(value, "get_object") else value

        found: list[Any] = []
        inline = False
        seen: set[Any] = set()

        def walk(node: Any, ancestors: list[str]) -> None:
            nonlocal inline
            if len(ancestors) > 4:
                raise ReportHostPortError("source_extraction_incomplete")
            node = resolve(node)
            xobjects = resolve(node.get("/XObject")) if isinstance(node, Mapping) else None
            if not isinstance(xobjects, Mapping):
                return
            for name, reference in list(xobjects.items()):
                obj = resolve(reference)
                if not isinstance(obj, Mapping):
                    continue
                if obj.get("/Subtype") == "/Image":
                    width, height = resolve(obj.get("/Width")), resolve(obj.get("/Height"))
                    if (not isinstance(width, int) or not isinstance(height, int) or width < 1 or height < 1
                            or width * height > cls._MAX_IMAGE_PIXELS):
                        raise ReportHostPortError("source_extraction_incomplete")
                    found.append(name if not ancestors else [*ancestors, name])
                    if len(found) > budget.ocr_calls_left:
                        raise ReportHostPortError("source_extraction_incomplete")
                else:  # a form: its own /Resources hold the nested XObjects, its stream may hold inline images
                    key = getattr(reference, "idnum", id(obj))
                    if key in seen:
                        continue
                    seen.add(key)
                    budget.timeout()
                    if reader is not None and hasattr(obj, "get_data"):
                        inline = inline or any(
                            operator in {b"INLINE IMAGE", b"BI"}
                            for _operands, operator in ContentStream(obj, reader).operations)
                    walk(obj.get("/Resources"), [*ancestors, name])

        walk(resources, [])
        return found, inline

    @classmethod
    def _doc_text(cls, path: Path, budget: _ToolBudget | None = None) -> str | None:
        """Legacy .doc text via antiword, else macOS textutil; None lets the generic pipeline try its other converters.

        The caller has already required the OLE signature.
        """
        for args in (["antiword", str(path)],
                     ["textutil", "-convert", "txt", "-format", "doc", "-noload", "-stdout", str(path)]):
            tool = cls._tool(args[0])
            out = cls._run([tool, *args[1:]], None, budget) if tool else None
            if out and out.strip():
                return out.decode("utf-8", "replace").strip()
        return None

    @classmethod
    def _validate_pdf(cls, path: Path, budget: _ToolBudget | None = None) -> tuple[str, bool]:
        """Require complete page extraction before generic PDF reading; returns (text, ocr_text_added).

        The generic pipeline has partial-page fallbacks. The text layer of a page
        is always kept as it is. Embedded images are read by OCR and their text is
        appended (an image without recognizable text, e.g. a logo, is skipped);
        images without tesseract refuse the file. A page without any text layer
        is read from its extracted images, and only a page without extractable
        images is rendered and OCR'd as a fallback. A page with neither text nor
        readable image text, and any PDF with form, embedded-file or non-link
        annotation content, is refused. Without appended OCR text the result must
        still match the pipeline result exactly.
        """
        try:
            from pypdf import PdfReader
            from pypdf.generic import ContentStream

            budget = budget or _ToolBudget()
            reader = PdfReader(str(path))
            if reader.is_encrypted or not reader.pages:
                raise ReportHostPortError("source_extraction_incomplete")
            root = reader.trailer.get("/Root")
            root = root.get_object() if hasattr(root, "get_object") else root
            if not isinstance(root, Mapping):
                raise ReportHostPortError("source_extraction_incomplete")
            if root.get("/AcroForm") or root.get("/OCProperties"):
                raise ReportHostPortError("source_extraction_incomplete")
            names = root.get("/Names")
            names = names.get_object() if hasattr(names, "get_object") else names
            if isinstance(names, Mapping) and names.get("/EmbeddedFiles"):
                raise ReportHostPortError("source_extraction_incomplete")

            pages: list[str] = []
            render_pages: list[int] = []
            ocr_added = False
            for number, page in enumerate(reader.pages, start=1):
                # Link annotations (hyperref) carry no content; any other annotation does.
                annotations = page.get("/Annots")
                annotations = annotations.get_object() if hasattr(annotations, "get_object") else annotations
                for annotation in annotations or ():
                    annotation = annotation.get_object() if hasattr(annotation, "get_object") else annotation
                    # A link with an appearance stream is drawn by viewers: refuse it like any other annotation.
                    if (not isinstance(annotation, Mapping) or annotation.get("/Subtype") != "/Link"
                            or annotation.get("/AP")):
                        raise ReportHostPortError("source_extraction_incomplete")
                budget.timeout()  # deadline before the page is parsed
                resources = page.get("/Resources")
                refs, inline = cls._image_refs(resources, budget, reader)
                if refs and not cls._tool("tesseract"):  # asked before anything is decoded
                    raise ReportHostPortError("ocr_unavailable")
                contents = page.get_contents()
                inline = inline or (contents is not None and any(
                    operator in {b"INLINE IMAGE", b"BI"} for _operands, operator in ContentStream(contents, reader).operations))
                parts = [(page.extract_text() or "").strip()]
                if inline:  # no size known beforehand: never decoded; only a page without text layer can be rendered instead
                    if parts[0]:
                        raise ReportHostPortError("source_extraction_incomplete")
                    refs = []
                for ref in refs:
                    budget.check()  # time and OCR calls left, before the image is decoded
                    found = cls._ocr(cls._image_png(page.images[ref]), "ocr_unavailable", budget)
                    if found:
                        parts.append(found)
                        ocr_added = True
                parts = [part for part in parts if part]
                if not parts:
                    if refs:  # images were there but gave no text
                        raise ReportHostPortError("source_extraction_incomplete")
                    render_pages.append(number)
                pages.append("\n".join(parts))
            for number in render_pages:  # fallback: no text layer and no extractable image (inline or vector scan)
                if not cls._tool("tesseract"):
                    raise ReportHostPortError("source_extraction_incomplete")
                size = cls._page_size(reader.pages[number - 1])
                png = cls._render_page(path, number, budget, size)
                if png is None:
                    raise ReportHostPortError("ocr_render_unavailable")
                pages[number - 1] = cls._ocr(png, "source_extraction_incomplete", budget)
                if not pages[number - 1]:
                    raise ReportHostPortError("source_extraction_incomplete")
                ocr_added = True
            return "\n".join(pages), ocr_added
        except ReportHostPortError:
            raise
        except ImportError:
            raise ReportHostPortError("source_extraction_unavailable") from None
        except Exception:
            raise ReportHostPortError("source_extraction_incomplete") from None


class BachDocumentAnonymizerPort:
    """Use the generic document anonymizer only with a complete receipt authority.

    A replacement count alone is not a cloud-safety receipt. Without an
    injected verifier that attests complete coverage, this port reports the
    file as unsupported and stores no output artifact.
    """

    _SUFFIXES = {
        "text/plain": ".txt",
        "text/markdown": ".md",
        "application/pdf": ".pdf",
        "application/msword": ".doc",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "application/vnd.ms-excel": ".xls",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "message/rfc822": ".eml",
    }
    # Formats the generic anonymizer converts: the staged file is replaced by a file with another suffix.
    _CONVERTED_SUFFIXES = {".doc": ".txt"}

    def __init__(
        self,
        artifact_store: Any,
        profile_factory: Any,
        receipt_authority: Any,
        service: Any = None,
        restore_report: Any = None,
        verify_restore_ready: Any = None,
    ) -> None:
        if service is None:
            from hub._services.document.anonymizer_service import DocumentAnonymizer

            service = DocumentAnonymizer()
        self._service = service
        self._artifact_store = artifact_store
        self._profile_factory = profile_factory
        self._receipt_authority = receipt_authority
        self._restore_report = restore_report
        self._restore_proof = verify_restore_ready
        if not (callable(restore_report) and callable(verify_restore_ready)):
            # Providers probe this name before offering the cloud mode. Without a host that can really
            # restore the report, the method must be absent instead of failing late in ``finish``.
            self.verify_restore_ready = None
        self._verified_reads: dict[tuple[str, str], dict[str, str]] = {}
        # run_id -> receipt_ref -> (source_ref, source_revision) of every artifact released to the provider
        self._released_receipts: dict[str, dict[str, tuple[str, str]]] = {}

    async def anonymize(self, file: Mapping[str, Any], *, run_id: str) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        if not isinstance(file, Mapping):
            raise ReportContractError("invalid_source_file")
        if set(file) != {"source_ref", "source_revision", "media_type", "content", "anonymization_profile"}:
            raise ReportContractError("invalid_source_file")
        source_ref = _opaque(file.get("source_ref"), "source_ref")
        source_revision = _opaque(file.get("source_revision"), "source_revision")
        if re.fullmatch(r"[0-9a-f]{64}", source_revision) is None:
            raise ReportContractError("invalid_source_revision")
        media_type = file.get("media_type")
        raw_content = file.get("content")
        profile_binding = file.get("anonymization_profile")
        if not isinstance(profile_binding, Mapping) or set(profile_binding) != {"profile_id", "policy_version"}:
            raise ReportContractError("invalid_anonymization_profile")
        profile_id = _opaque(profile_binding.get("profile_id"), "profile_id")
        policy_version = _opaque(profile_binding.get("policy_version"), "policy_version")
        suffix = self._SUFFIXES.get(media_type) if isinstance(media_type, str) else None
        if isinstance(raw_content, str):
            content = raw_content.encode("utf-8")
        elif isinstance(raw_content, bytes):
            content = raw_content
        else:
            content = b""
        if suffix is None or not content or len(content) > 32_000_000:
            return {"status": "unsupported", "reason_code": "unsupported_source", "source_revision": source_revision}
        if not callable(getattr(self._receipt_authority, "issue", None)) or not callable(
            getattr(self._receipt_authority, "verify", None)
        ):
            return {"status": "unsupported", "reason_code": "receipt_unavailable", "source_revision": source_revision}
        if callable(self._profile_factory):
            profile_factory = self._profile_factory
        else:
            profile_factory = _require_port_method(self._profile_factory, "create")
        try:
            from hub._services.document.anonymizer_service import AnonymProfile

            profile_data = await _resolve(profile_factory(profile_id, policy_version))
            data = _wire(profile_data)
            if set(data) != {"profile_id", "policy_version", "profile"}:
                raise ReportHostPortError("anonymization_profile_unavailable")
            if data.get("profile_id") != profile_id or data.get("policy_version") != policy_version:
                raise ReportHostPortError("anonymization_profile_unavailable")
            data = _wire(data.get("profile"))
            required = {"client_id", "tarnname", "fake_geburtsdatum", "mappings", "created", "version", "whitelist"}
            if set(data) != required:
                raise ReportHostPortError("anonymization_profile_unavailable")
            profile = AnonymProfile(**data)
            source_sha = hashlib.sha256(content).hexdigest()
            with tempfile.TemporaryDirectory(prefix="bach-report-anonymize-") as directory:
                target = Path(directory) / ("source" + suffix)
                target.write_bytes(content)
                ok, replacement_count, produced = self._anonymize_to_output(target, suffix, profile)
                # ponytail: die Pruefliste geht hier verloren, der Port-Vertrag hat kein Feld dafuer
                if ok is not True or type(replacement_count) is not int or replacement_count < 0:
                    return {"status": "unsupported", "reason_code": "anonymization_unsupported", "source_revision": source_revision}
                # Converters (.doc -> .txt) drop the staged file: extract, scan, store and bind the file that really exists.
                actual = self._actual_output(produced, Path(directory), suffix, media_type)
                if actual is None:
                    return {"status": "unsupported", "reason_code": "anonymization_unsupported", "source_revision": source_revision}
                output_path, output_media_type = actual
                extracted = self._service.extract_text_from_file(str(output_path))
                if not isinstance(extracted, str):
                    return {"status": "unsupported", "reason_code": "coverage_unavailable", "source_revision": source_revision}
                residual = self._service.scan_text_for_sensitive_data(extracted)
                if not isinstance(residual, Mapping) or any(bool(items) for items in residual.values()):
                    return {"status": "unsupported", "reason_code": "residual_data_detected", "source_revision": source_revision}
                output = output_path.read_bytes()
            output_sha = hashlib.sha256(output).hexdigest()
            store = _require_port_method(self._artifact_store, "put")
            stored = _wire(await _resolve(store(safe_run_id, output, output_media_type)))
            if set(stored) != {"artifact_ref", "content_sha256"}:
                return {"status": "unsupported", "reason_code": "artifact_store_unavailable", "source_revision": source_revision}
            artifact_ref = _opaque(stored.get("artifact_ref"), "artifact_ref")
            if stored.get("content_sha256") != output_sha:
                await self._discard_artifact(safe_run_id, artifact_ref)
                raise ReportHostPortError("artifact_store_unavailable")
            receipt_raw = await _resolve(self._receipt_authority.issue({
                "run_id": safe_run_id,
                "source_ref": source_ref,
                "source_revision": source_revision,
                "input_sha256": source_sha,
                "output_sha256": output_sha,
                "artifact_ref": artifact_ref,
                "media_type": output_media_type,
                "profile_id": profile_id,
                "policy_version": policy_version,
                "replacement_count": replacement_count,
                "coverage": "complete",
            }))
            receipt = _wire(receipt_raw)
            receipt_keys = {
                "verified", "coverage", "receipt_ref", "policy_version", "run_id", "source_ref",
                "source_revision", "artifact_ref", "input_sha256", "output_sha256",
            }
            if (set(receipt) != receipt_keys or receipt.get("verified") is not True
                    or receipt.get("coverage") != "complete" or receipt.get("run_id") != safe_run_id
                    or receipt.get("source_ref") != source_ref
                    or receipt.get("source_revision") != source_revision
                    or receipt.get("artifact_ref") != artifact_ref
                    or receipt.get("policy_version") != policy_version
                    or receipt.get("input_sha256") != source_sha
                    or receipt.get("output_sha256") != output_sha):
                await self._discard_artifact(safe_run_id, artifact_ref)
                return {"status": "unsupported", "reason_code": "coverage_unverified", "source_revision": source_revision}
            receipt_ref = _opaque(receipt.get("receipt_ref"), "receipt_ref")
            return {
                "status": "ok", "artifact_ref": artifact_ref, "receipt_ref": receipt_ref,
                "source_revision": source_revision, "policy_version": policy_version,
            }
        except ReportHostPortError:
            raise
        except Exception:
            # Never include a source path, PII, plugin exception, or profile in the result.
            return {"status": "unsupported", "reason_code": "anonymization_unavailable", "source_revision": source_revision}

    def _anonymize_to_output(self, target: Path, suffix: str, profile: Any) -> tuple[Any, Any, Path | None]:
        """Run the anonymizer and report the file that holds the result (converters drop the staged file)."""
        with_output = getattr(self._service, "anonymize_file_with_output", None)
        if callable(with_output):
            ok, count, produced = with_output(str(target), profile, root=target.parent)
            return ok, count, Path(produced) if isinstance(produced, (str, Path)) and produced else None
        if suffix in self._CONVERTED_SUFFIXES:
            return False, 0, None  # fail-closed: this service cannot report where the converted output went
        ok, count = self._service.anonymize_file(str(target), profile)
        return ok, count, target

    def _actual_output(
        self, produced: Any, directory: Path, suffix: str, media_type: str
    ) -> tuple[Path, str] | None:
        """Path and media type of the produced file; None unless it is a plain file in the work directory."""
        if produced is None:
            return None
        try:
            if produced.is_symlink() or not produced.is_file() or produced.resolve().parent != directory.resolve():
                return None
        except OSError:
            return None
        out_suffix = produced.suffix.lower()
        if out_suffix == suffix:
            return produced, media_type
        if self._CONVERTED_SUFFIXES.get(suffix) != out_suffix:
            return None
        media_by_suffix = {known: media for media, known in self._SUFFIXES.items()}
        return (produced, media_by_suffix[out_suffix]) if out_suffix in media_by_suffix else None

    async def verify_receipt(
        self,
        receipt_ref: str,
        *,
        run_id: str,
        source_ref: str,
        source_revision: str,
        artifact_ref: str,
        expected_input_sha256: str,
    ) -> dict[str, Any]:
        safe_receipt_ref = _opaque(receipt_ref, "receipt_ref")
        safe_run_id = _opaque(run_id, "run_id")
        safe_source_ref = _opaque(source_ref, "source_ref")
        safe_artifact_ref = _opaque(artifact_ref, "artifact_ref")
        safe_source_revision = _opaque(source_revision, "source_revision")
        self._verified_reads.pop((safe_run_id, safe_artifact_ref), None)
        if re.fullmatch(r"[0-9a-f]{64}", safe_source_revision) is None:
            return _receipt_projection(
                False, safe_run_id, safe_source_ref, safe_source_revision, safe_artifact_ref,
                safe_receipt_ref, expected_input_sha256, None, None,
            )
        if not isinstance(expected_input_sha256, str) or re.fullmatch(
            r"[0-9a-f]{64}", expected_input_sha256
        ) is None:
            return _receipt_projection(
                False, safe_run_id, safe_source_ref, safe_source_revision, safe_artifact_ref,
                safe_receipt_ref, None, None, None,
            )
        try:
            raw = await _resolve(self._receipt_authority.verify(
                safe_receipt_ref,
                {
                    "run_id": safe_run_id,
                    "source_ref": safe_source_ref,
                    "source_revision": safe_source_revision,
                    "artifact_ref": safe_artifact_ref,
                    "input_sha256": expected_input_sha256,
                },
            ))
            data = _wire(raw)
            required = {
                "verified", "coverage", "policy_version", "run_id", "source_ref", "source_revision",
                "artifact_ref", "receipt_ref", "input_sha256", "output_sha256",
            }
            verified = (
                set(data) == required and data.get("verified") is True and data.get("coverage") == "complete"
                and data.get("run_id") == safe_run_id and data.get("source_ref") == safe_source_ref
                and data.get("source_revision") == safe_source_revision and data.get("artifact_ref") == safe_artifact_ref
                and data.get("receipt_ref") == safe_receipt_ref and data.get("input_sha256") == expected_input_sha256
                and isinstance(data.get("output_sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", data["output_sha256"]) is not None
                and isinstance(data.get("policy_version"), str)
                and _opaque(data["policy_version"], "policy_version") == data["policy_version"]
            )
            if verified:
                self._verified_reads[(safe_run_id, safe_artifact_ref)] = {
                    "receipt_ref": safe_receipt_ref,
                    "source_ref": safe_source_ref,
                    "source_revision": safe_source_revision,
                    "input_sha256": expected_input_sha256,
                    "output_sha256": data["output_sha256"],
                    "policy_version": data["policy_version"],
                }
                return _receipt_projection(
                    True, safe_run_id, safe_source_ref, safe_source_revision, safe_artifact_ref,
                    safe_receipt_ref, expected_input_sha256, data["output_sha256"], data["policy_version"],
                )
            return _receipt_projection(
                False, safe_run_id, safe_source_ref, safe_source_revision, safe_artifact_ref,
                safe_receipt_ref, expected_input_sha256, None, None,
            )
        except Exception:
            return _receipt_projection(
                False, safe_run_id, safe_source_ref, safe_source_revision, safe_artifact_ref,
                safe_receipt_ref, expected_input_sha256, None, None,
            )

    async def read_artifact(self, artifact_ref: str, *, run_id: str) -> bytes | str:
        safe_ref = _opaque(artifact_ref, "artifact_ref")
        safe_run_id = _opaque(run_id, "run_id")
        verified = self._verified_reads.pop((safe_run_id, safe_ref), None)
        if verified is None:
            raise ReportHostPortError("receipt_required")
        verifier = _require_port_method(self._receipt_authority, "verify")
        try:
            receipt = _wire(await _resolve(verifier(
                verified["receipt_ref"],
                {
                    "run_id": safe_run_id,
                    "source_ref": verified["source_ref"],
                    "source_revision": verified["source_revision"],
                    "artifact_ref": safe_ref,
                    "input_sha256": verified["input_sha256"],
                },
            )))
            expected_keys = {
                "verified", "coverage", "policy_version", "run_id", "source_ref", "source_revision",
                "artifact_ref", "receipt_ref", "input_sha256", "output_sha256",
            }
            if (set(receipt) != expected_keys or receipt.get("verified") is not True
                    or receipt.get("coverage") != "complete" or receipt.get("run_id") != safe_run_id
                    or receipt.get("source_ref") != verified["source_ref"]
                    or receipt.get("source_revision") != verified["source_revision"]
                    or receipt.get("artifact_ref") != safe_ref
                    or receipt.get("receipt_ref") != verified["receipt_ref"]
                    or receipt.get("input_sha256") != verified["input_sha256"]
                    or receipt.get("output_sha256") != verified["output_sha256"]
                    or receipt.get("policy_version") != verified["policy_version"]):
                raise ReportHostPortError("coverage_unverified")
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("coverage_unverified") from None
        reader = _require_port_method(self._artifact_store, "read")
        try:
            content = await _resolve(reader(safe_run_id, safe_ref))
            if not isinstance(content, (bytes, str)):
                raise ReportHostPortError("artifact_unavailable")
            content_bytes = content.encode("utf-8") if isinstance(content, str) else content
            if hashlib.sha256(content_bytes).hexdigest() != verified["output_sha256"]:
                raise ReportHostPortError("artifact_integrity_failed")
            self._released_receipts.setdefault(safe_run_id, {})[verified["receipt_ref"]] = (
                verified["source_ref"], verified["source_revision"],
            )
            return content
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("artifact_unavailable") from None

    async def verify_report(self, report: Mapping[str, Any], receipt_refs: Any) -> dict[str, Any]:
        verifier = getattr(self._receipt_authority, "verify_report", None)
        if not callable(verifier):
            return {"verified": False, "reason_code": "coverage_unverified"}
        try:
            data = _wire(await _resolve(verifier(report, receipt_refs)))
            return {"verified": data.get("verified") is True}
        except Exception:
            return {"verified": False, "reason_code": "coverage_unverified"}

    async def verify_restore_ready(
        self, *, run_id: str, subject_ref: str, source_revisions: Any, receipt_refs: Any
    ) -> dict[str, Any]:
        """Prove before any cloud call that this run's pseudonyms can be translated back.

        The port checks that the binding names exactly the artifacts it released for this run. Whether
        the local inverse mapping exists and is unambiguous is answered by the host; its answer must
        repeat the binding. Anything else fails closed without private details.
        """
        if not (callable(self._restore_report) and callable(self._restore_proof)):
            raise ReportHostPortError("anonymization_unsupported")
        safe_run_id = _opaque(run_id, "run_id")
        safe_subject_ref = _opaque(subject_ref, "subject_ref")
        receipts = _artifact_ref_list(receipt_refs)
        if not isinstance(source_revisions, (list, tuple)) or any(
            not isinstance(item, (list, tuple)) or len(item) != 2 for item in source_revisions
        ):
            raise ReportContractError("invalid_source_revisions")
        sources = tuple(
            (_opaque(ref, "source_ref"), _opaque(revision, "source_revision"))
            for ref, revision in source_revisions
        )
        if (not receipts or len(receipts) != len(sources)
                or len({ref for ref, _ in sources}) != len(sources)
                or dict(zip(receipts, sources)) != self._released_receipts.get(safe_run_id)):
            raise ReportHostPortError("anonymization_unsupported")
        binding = {
            "run_id": safe_run_id,
            "subject_ref": safe_subject_ref,
            "source_revisions": sources,
            "receipt_refs": receipts,
        }
        try:
            proof = _wire(await _resolve(self._restore_proof(**binding)))
        except Exception:
            raise ReportHostPortError("anonymization_unsupported") from None
        if proof.get("verified") is not True or proof != {**binding, "verified": True}:
            raise ReportHostPortError("anonymization_unsupported")
        return {**binding, "verified": True}

    async def restore_report(self, report: Mapping[str, Any], receipt_refs: Any, *, run_id: str) -> Any:
        if not callable(self._restore_report):
            raise ReportHostPortError("restore_unavailable")
        return await _resolve(self._restore_report(report, receipt_refs, run_id=run_id))

    async def _discard_artifact(self, run_id: str, artifact_ref: str) -> None:
        delete = getattr(self._artifact_store, "delete", None)
        if callable(delete):
            try:
                await _resolve(delete(run_id, artifact_ref))
            except Exception:
                pass

    async def delete_run_artifacts(self, run_id: str, artifact_refs: Any) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        refs = _artifact_ref_list(artifact_refs)
        self._released_receipts.pop(safe_run_id, None)
        return await _delete_run_artifacts(self._artifact_store, safe_run_id, refs)


class BachModelRoutePort:
    """Run-pinned model port with native admission for local inference."""

    def __init__(
        self,
        backend: Any,
        model: str,
        mode: str,
        *,
        cloud_attestor: Any = None,
        runtime: Any = None,
        agent_id: str | None = None,
        execution_profile_reader: OwnerExecutionProfileReader | None = None,
    ) -> None:
        if mode not in {"local", "cloud"} or not isinstance(model, str) or not model:
            raise ValueError("invalid report model route configuration")
        self._backend = backend
        self._model = model
        self._mode = mode
        self._cloud_attestor = cloud_attestor
        self._runtime = runtime
        self._agent_id = agent_id
        self._execution_profile_reader = execution_profile_reader
        self._pins: dict[tuple[str, str, str], tuple] = {}

    def _local_route_snapshot(self) -> dict[str, Any] | None:
        """Bind one configured slot, local model and real BACH dispatcher."""
        if (self._mode != "local" or not isinstance(self._agent_id, str)
                or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", self._agent_id) is None
                or self._model.lower().endswith(":cloud")):
            return None
        try:
            from hub._services.agent_manage_service import verified_local_agent_model
            from hub._services.chat import model_sockets, slots_config
            from hub._services.chat.chat_runtime import ChatRuntime
            from hub._services.llm.model_backend import (
                LMStudioBackend,
                OllamaBackend,
                backend_identifier,
            )

            if (type(self._runtime) is not ChatRuntime
                    or type(self._backend) not in {OllamaBackend, LMStudioBackend}
                    or self._runtime.backend is not self._backend
                    or getattr(self._runtime, "require_model_socket_config", None) is not True
                    or not callable(getattr(self._runtime, "prepare_inference_call", None))
                    or not callable(getattr(self._runtime, "_chat_with_compute_turn", None))):
                return None
            reader = self._execution_profile_reader
            if (type(reader) is not OwnerExecutionProfileReader
                    or reader.agent_id != self._agent_id):
                return None

            identifier = backend_identifier(self._backend)
            base_url = getattr(self._backend, "base_url", None)
            if identifier not in {"ollama", "lmstudio"} or not isinstance(base_url, str):
                return None
            endpoint = urlsplit(base_url)
            if (endpoint.scheme not in {"http", "https"}
                    or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}
                    or endpoint.username is not None or endpoint.password is not None
                    or endpoint.query or endpoint.fragment):
                return None
            if (not isinstance(self._model, str) or not self._model.strip()
                    or self._model.lower() in {"auto", "default", "local-model"}):
                return None

            profile = reader.read()
            if (not isinstance(profile, dict) or profile.get("id") != self._agent_id
                    or profile.get("enabled") is not True
                    or profile.get("execution_kind") != "worker"
                    or profile.get("backend") != identifier
                    or profile.get("model") != self._model):
                return None
            binding = model_sockets.model_binding_for_call(
                f"report-local-{secrets.token_hex(16)}",
                identifier,
                self._model,
                agent_id=self._agent_id,
                require_config=True,
            )
            required = {"agent_id": self._agent_id, "backend": identifier, "model": self._model}
            if (not isinstance(binding, dict)
                    or any(binding.get(key) != value for key, value in required.items())
                    or binding.get("priority") not in {"foreground", "background"}
                    or not isinstance(binding.get("configuration_version"), str)
                    or re.fullmatch(r"[0-9a-f]{64}", binding["configuration_version"]) is None):
                return None
            if verified_local_agent_model(self._backend, self._model) is not True:
                return None

            binding_fingerprint = "\0".join((
                self._agent_id, binding["socket_id"], binding["binding_id"],
                binding["configuration_version"], binding["priority"],
                str(profile["blueprint_id"]), str(profile["blueprint_version"]),
                profile["governance_binding"]["effective_sha256"],
            ))
            return {
                "binding": dict(binding),
                "profile": dict(profile),
                "route_id": _route_id("local", identifier, f"{self._model}\0{binding_fingerprint}"),
            }
        except Exception:
            # Do not project native configuration, metadata, or runtime errors.
            return None

    def _structured_target(self, snapshot):
        """The target uses the SAME configured reserve budget and backend context."""
        from hub._services.chat.local_resource_reserve import read_policy
        from hub._services.llm.model_backend import OllamaBackend
        try:
            policy, version = read_policy()
            budget = policy["models"][self._model]
            if (snapshot is None or type(self._backend) is not OllamaBackend
                    or policy["enabled"] is not True
                    or type(version) is not str or not re.fullmatch(r"[0-9a-f]{64}", version)
                    or type(budget["num_ctx"]) is not int or budget["num_ctx"] != self._backend.num_ctx
                    or not re.fullmatch(r"[0-9a-f]{64}", budget["digest"])):
                return None
            return {"backend": "ollama", "base_url": self._backend.base_url,
                    "model": self._model, "model_digest": budget["digest"],
                    "num_ctx": self._backend.num_ctx, **{key: snapshot["binding"][key]
                    for key in ("socket_id", "binding_id", "agent_id", "priority")}}
        except (KeyError, TypeError, ValueError, OSError):
            return None

    async def _structured_server_confirmed(self, target):
        """Same server version and digest check as the dispatch; returns the verified server version or None."""
        from hub._services.llm.model_backend import STRUCTURED_VERIFIED_SERVER_VERSIONS

        try:
            metadata = await self._backend.structured_metadata(self._model)
        except Exception:  # noqa: BLE001 -- unverifiable server: no announcement, the plain route stays
            return None
        version = metadata.get("server_version")
        if version in STRUCTURED_VERIFIED_SERVER_VERSIONS and metadata.get("digest") == target["model_digest"]:
            return version
        return None

    def _signature(self) -> tuple[str, str, str]:
        from hub._services.llm.model_backend import backend_identifier

        identifier = backend_identifier(self._backend)
        base_url = str(getattr(self._backend, "base_url", ""))
        base_digest = hashlib.sha256(base_url.encode("utf-8")).hexdigest()
        return identifier, self._model, base_digest

    async def route_status(self) -> dict[str, Any]:
        identifier, model, _base_digest = self._signature()
        if self._mode == "local":
            snapshot = self._local_route_snapshot()
            local = snapshot is not None
            target = self._structured_target(snapshot) if local else None
            server_version = await self._structured_server_confirmed(target) if target is not None else None
            if target is not None and server_version is None:
                target = None  # announce only what the dispatch check will accept
            return {
                "available": local,
                "mode": "local",
                "verified_local": local,
                **({"structured_contract": "bach.report-structured-local.v1", "target": target,
                    "structured_server_version": server_version}
                   if target is not None else {}),
                "cloud_route": False,
                "local_only": True,
                "fallback_disabled": True,
                "route_id": (snapshot["route_id"] if snapshot is not None
                             else _route_id("local", identifier, model)),
                **({} if local else {"reason_code": "provider_route_unverified"}),
            }
        if not callable(self._cloud_attestor):
            return {"available": False, "cloud_route": False, "fallback_disabled": True}
        # Gleiche NER-Pflicht wie Pipeline und GUI/API: ohne Namenserkennung ist die
        # Pseudonymisierung unvollstaendig, also kein Cloud-Weg (pin_route und generate pruefen hier).
        from hub._services.document import anonymizer_service

        if not anonymizer_service.ner_ready()[0]:
            return {"available": False, "mode": "cloud", "cloud_route": False, "local_only": False,
                    "fallback_disabled": True, "reason_code": "ner_unavailable"}
        try:
            raw = await _resolve(self._cloud_attestor(self._backend, model))
            data = _wire(raw)
            route_id = _opaque(data.get("route_id"), "route_id")
            ok = (data.get("verified") is True and data.get("cloud_route") is True
                  and data.get("fallback_disabled") is True)
            return {
                "available": ok,
                "mode": "cloud",
                "verified": ok,
                "cloud_route": ok,
                "local_only": False,
                "fallback_disabled": ok,
                "route_id": route_id,
            }
        except Exception:
            return {"available": False, "mode": "cloud", "cloud_route": False,
                    "local_only": False, "fallback_disabled": True}

    async def pin_route(
        self,
        run_id: str,
        *,
        expected_mode: str,
        request_mode: str | None = None,
        allow_fallback: bool = False,
        local_only: bool | None = None,
    ) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        request_mode = request_mode or expected_mode
        if (expected_mode != self._mode or request_mode not in {"local", "cloud", "hybrid"}
                or allow_fallback is not False or type(local_only) is not bool
                or local_only is not (self._mode == "local")):
            return {"verified": False, "reason_code": "route_policy_mismatch"}
        status = await self.route_status()
        signature = self._signature()
        route_id = status.get("route_id")
        if (status.get("available") is not True or not isinstance(route_id, str)
                or status.get("mode") != self._mode
                or status.get("local_only") is not (self._mode == "local")
                or status.get("fallback_disabled") is not True):
            return {"verified": False, "reason_code": "route_unavailable"}
        if self._mode == "local":
            if (status.get("verified_local") is not True or status.get("cloud_route") is not False
                    or status.get("local_only") is not True or local_only is not True):
                return {"verified": False, "reason_code": "provider_route_unverified"}
            local_flag = True
            local_snapshot = self._local_route_snapshot()
            if local_snapshot is None or local_snapshot.get("route_id") != route_id:
                return {"verified": False, "reason_code": "provider_route_unverified"}
            local_binding = local_snapshot["binding"]
            if await self._cold_start_local_model(route_id, local_binding) is not None:
                # Fail closed before any report effect; the caller sees a blocked run at once.
                return {"verified": False, "reason_code": "local_model_cold_start_failed"}
        else:
            if status.get("cloud_route") is not True or local_only is not False:
                return {"verified": False, "reason_code": "cloud_route_unverified"}
            local_flag = False
            local_binding = None
        route_ref = secrets.token_urlsafe(24).replace("-", "x").replace("_", "y")
        self._pins[(safe_run_id, self._mode, request_mode)] = (
            route_id, route_ref, signature[2], local_binding, status.get("target"),
        )
        return {
            "verified": True,
            # foerderplaner_reports checks pin_route like route_status: "available" must be True.
            "available": True,
            "run_id": safe_run_id,
            "mode": self._mode,
            "request_mode": request_mode,
            "route_id": route_id,
            "route_ref": route_ref,
            "verified_local": self._mode == "local",
            "cloud_route": self._mode == "cloud",
            "local_only": local_flag,
            "fallback_disabled": True,
            **({"structured_contract": status["structured_contract"], "target": dict(status["target"]),
                "structured_server_version": status["structured_server_version"]}
               if "structured_contract" in status else {}),
        }

    async def generate(
        self,
        prompt: str,
        *,
        run_id: str,
        mode: str,
        request_mode: str,
        route_id: str,
        route_ref: str,
        allow_fallback: bool = False,
        local_only: bool = False,
        purpose: str = "report",
        system_prompt: str | None = None,
    ) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        safe_route_id = _opaque(route_id, "route_id")
        safe_route_ref = _opaque(route_ref, "route_ref")
        if request_mode not in {"local", "cloud", "hybrid"}:
            raise ReportHostPortError("route_pin_mismatch")
        key = (safe_run_id, self._mode, request_mode)
        pin = self._pins.get(key)
        signature = self._signature()
        if (mode != self._mode or allow_fallback is not False or type(local_only) is not bool
                or local_only != (self._mode == "local") or pin is None
                or pin[:3] != (safe_route_id, safe_route_ref, signature[2]) or not isinstance(prompt, str)
                or len(prompt.encode("utf-8")) > 2_000_000
                or (system_prompt is not None and (not isinstance(system_prompt, str)
                    or len(system_prompt.encode("utf-8")) > 256_000))):
            raise ReportHostPortError("route_pin_mismatch")
        current = await self.route_status()
        if (current.get("available") is not True or current.get("mode") != self._mode
                or current.get("local_only") is not (self._mode == "local")
                or current.get("route_id") != safe_route_id
                or current.get("fallback_disabled") is not True
                or (self._mode == "local" and (
                    current.get("verified_local") is not True or current.get("cloud_route") is not False
                    or current.get("local_only") is not True
                ))
                or (self._mode == "cloud" and current.get("cloud_route") is not True)):
            raise ReportHostPortError("provider_route_unverified")
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        try:
            if self._mode == "local":
                if not isinstance(pin[3], dict):
                    raise ReportHostPortError("provider_route_unverified")
                _require_local_context_fit(self._runtime, self._backend, self._model, messages)
                result = await self._generate_local(
                    messages,
                    expected_route_id=safe_route_id,
                    expected_binding=pin[3],
                )
            else:
                result = await self._backend.chat(messages, tools=None, model=self._model)
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("model_call_failed") from None
        if isinstance(result, str):
            text = result
        elif isinstance(result, Mapping) and isinstance(result.get("content"), str):
            if result.get("error"):
                raise ReportHostPortError("model_call_failed")
            text = result["content"]
        else:
            raise ReportHostPortError("invalid_model_response")
        if len(text.encode("utf-8")) > 2_000_000:
            raise ReportHostPortError("model_response_too_large")
        return {
            "text": text,
            "run_id": safe_run_id,
            "mode": self._mode,
            "request_mode": request_mode,
            "route_id": safe_route_id,
            "route_ref": safe_route_ref,
        }

    async def generate_structured(self, request, *, run_id, request_mode, route_id,
                                  route_ref, expected_model_digest, required_server_version):
        """Use the existing native dispatcher; never fall back to direct HTTP."""
        from hub._services.llm.model_backend import OllamaBackend
        if request_mode != "local":
            raise ReportHostPortError("structured_route_unverified")
        key = (_opaque(run_id, "run_id"), self._mode, request_mode)
        pin = self._pins.get(key)
        # Pin checks first: route_status now asks the server, a wrong pin must fail before network.
        if (self._mode != "local" or pin is None or len(pin) != 5
                or pin[:3] != (route_id, route_ref, self._signature()[2])):
            raise ReportHostPortError("structured_route_unverified")
        status = await self.route_status()
        if (status.get("available") is not True
                or status.get("structured_contract") != "bach.report-structured-local.v1"
                or status.get("target") != pin[4] or status.get("route_id") != route_id
                or pin[4]["model_digest"] != expected_model_digest
                or required_server_version != status.get("structured_server_version")
                or type(self._backend) is not OllamaBackend):
            raise ReportHostPortError("structured_route_unverified")
        try:
            payload, digest = self._backend.structured_request(request, model=self._model,
                                                                num_ctx=self._backend.num_ctx)
        except (TypeError, ValueError, RecursionError):
            raise ReportHostPortError("invalid_structured_request") from None
        # Consume one pin before scheduling; concurrent callers cannot replay it.
        if self._pins.pop(key, None) is not pin:
            raise ReportHostPortError("structured_route_unverified")
        operation = asyncio.create_task(self._generate_local(
            [{"role": "user", "content": payload["prompt"]}], expected_route_id=route_id,
            expected_binding=pin[3], structured_request=payload, structured_target=pin[4],
            structured_version=required_server_version))
        cancelled = False
        while True:
            try:
                completion = await asyncio.shield(operation)
                break
            except asyncio.CancelledError:
                if operation.done():
                    if not operation.cancelled():
                        operation.exception()
                    raise
                cancelled = True
            except Exception:
                if cancelled:
                    raise asyncio.CancelledError() from None
                raise
        if cancelled:
            raise asyncio.CancelledError()
        return {"contract": "bach.report-structured-local.v1", "run_id": run_id,
                "request_mode": "local", "mode": "local", "route_id": route_id,
                "route_ref": route_ref, "request_sha256": digest,
                "server_version": required_server_version, "target": dict(pin[4]),
                "completion": completion}

    async def _cold_start_local_model(self, route_id: str, binding: dict[str, Any]) -> str | None:
        """Supervised cold start before a report pins its local route (A13).

        A report is started on purpose, like a foreground chat turn. A model that is
        not resident and misses the static reserve budget loads here under the
        reviewed, monitored cold-start gate (as opted-in workers do since #878),
        instead of the report call waiting out the reserve and then failing.
        Without an enabled cold-start policy, or when the model is admitted anyway,
        nothing changes. Returns None when the route may be pinned, else the state.
        """
        from hub._services.chat import local_resource_reserve as reserve
        from hub._services.llm.model_backend import OllamaBackend

        if type(self._backend) is not OllamaBackend:
            return None
        try:
            policy, _version = reserve.read_policy()
            if (policy.get("cold_start") or {}).get("enabled") is not True:
                return None
            receipt = await reserve.probe(self._backend, self._model)
        except Exception:  # noqa: BLE001 -- the report call's own admission stays fail-closed
            return None
        if receipt.get("admitted") is True or receipt.get("state") != "waiting_memory_reserve":
            return None
        try:
            result = await self._generate_local(
                [], expected_route_id=route_id, expected_binding=binding, warmup=True)
        except ReportHostPortError as exc:
            result = {"state": exc.reason_code}
        state = result.get("state") if isinstance(result, dict) else None
        if state in {"loaded", "resident"}:
            return None
        log.warning("Bericht: überwachter Kaltstart für %s gescheitert (%s)", self._model, state)
        return state if isinstance(state, str) else "model_wait"

    async def _generate_local(
        self,
        messages: list[dict[str, str]],
        *,
        expected_route_id: str,
        expected_binding: dict[str, Any],
        structured_request: dict | None = None,
        structured_target: dict | None = None,
        structured_version: str | None = None,
        warmup: bool = False,
    ) -> Any:
        """Use the owning ChatRuntime gates and re-attest at backend dispatch.

        warmup=True sends no prompt: the same gates admit an empty load under the
        runtime's supervised cold start and the result is the warmup state.
        """
        from hub._services.chat import slots_config
        from hub._services.chat.chat_runtime import ChatRuntime, ChatSession

        runtime = self._runtime
        if type(runtime) is not ChatRuntime:
            raise ReportHostPortError("provider_route_unverified")
        snapshot = self._local_route_snapshot()
        if (snapshot is None or snapshot.get("route_id") != expected_route_id
                or snapshot.get("binding") != expected_binding):
            raise ReportHostPortError("provider_route_unverified")

        chat_id = f"report-local-{secrets.token_hex(16)}"
        profile = snapshot["profile"]
        session = ChatSession()
        session.chat_id = chat_id
        session.backend = self._backend
        session.model = self._model
        session.resolved_model = self._model
        session.system_slot_id = self._agent_id
        reader = self._execution_profile_reader
        if type(reader) is not OwnerExecutionProfileReader or reader.agent_id != self._agent_id:
            raise ReportHostPortError("provider_route_unverified")
        session.system_slot_reader = reader.read
        session.system_slot_configuration = {
            key: profile.get(key)
            for key in slots_config.CORE_EDITABLE_FIELDS
            if key != "enabled"
        }
        session.allow_tools = False
        session.allowed_tools = []
        session._trusted_memory_hook_opt_in = False
        if chat_id in runtime.sessions:
            raise ReportHostPortError("provider_route_unverified")
        runtime.sessions[chat_id] = session

        async def dispatch(*args: Any, **kwargs: Any) -> Any:
            if (len(args) != 1 or not isinstance(args[0], list)
                    or kwargs.get("model") != self._model
                    or kwargs.get("tools") is not None):
                raise ReportHostPortError("provider_route_unverified")
            try:
                from hub._services.chat.host_inference_gate import HostInferenceGate

                owner = HostInferenceGate().status()
                target = owner.get("model_target") if isinstance(owner, dict) else None
                with runtime._compute_turn_gate.condition:
                    compute_owned = (
                        runtime._compute_turn_gate.active is True
                        and runtime._compute_turn_gate.chat_id == chat_id
                        and runtime._compute_turn_gate.priority == expected_binding["priority"]
                    )
                if (owner.get("active") is not True
                        or owner.get("chat_id") != chat_id
                        or owner.get("priority") != expected_binding["priority"]
                        or not isinstance(target, dict)
                        or any(target.get(key) != expected_binding.get(key) for key in (
                            "socket_id", "binding_id", "agent_id", "backend", "model",
                        ))
                        or not compute_owned):
                    raise ReportHostPortError("provider_route_unverified")
            except ReportHostPortError:
                raise
            except Exception:
                raise ReportHostPortError("provider_route_unverified") from None
            if structured_request is not None:
                from hub._services.chat.local_resource_reserve import read_policy
                expected_policy_version = read_policy()[1]
                metadata = await self._backend.structured_metadata(self._model)
                if (metadata.get("server_version") != structured_version
                        or metadata.get("digest") != structured_target["model_digest"]):
                    raise ReportHostPortError("structured_metadata_changed")
            try:
                receipt, binding = await runtime.prepare_inference_call(
                    guarded_backend,
                    self._model,
                    chat_id=chat_id,
                )
            except Exception:
                raise ReportHostPortError("provider_route_unverified") from None
            if (not isinstance(receipt, dict)
                    or receipt.get("state") != "ready"
                    or receipt.get("admitted") is not True
                    or receipt.get("enforced") is not True
                    or receipt.get("retryable") is not False
                    or binding != expected_binding):
                raise ReportHostPortError("provider_route_unverified")

            # This checks the effective slot/socket and model metadata at the
            # final backend boundary. It cannot prevent a server-side target
            # change after the metadata request has returned.
            current = self._local_route_snapshot()
            if (current is None or current.get("route_id") != expected_route_id
                    or current.get("binding") != expected_binding):
                raise ReportHostPortError("provider_route_unverified")
            if structured_request is not None:
                if (self._structured_target(current) != structured_target
                        or receipt.get("policy_version") != expected_policy_version
                        or read_policy()[1] != expected_policy_version):
                    raise ReportHostPortError("structured_target_changed")
                return await self._backend.generate_structured(structured_request, target=structured_target)
            return await self._backend.chat(*args, **kwargs)

        guarded_backend = _make_guarded_backend(self._backend, dispatch)

        def warmup_check():
            # Cheap and local: the load monitor polls this; dispatch re-attests in full.
            try:
                current = reader.read()
            except Exception:  # noqa: BLE001
                return "slot_unverified"
            keys = ("id", "enabled", "backend", "model", "execution_kind")
            if not isinstance(current, dict) or any(current.get(k) != profile.get(k) for k in keys):
                return "slot_changed"
            return None

        token = runtime._compute_turn_context.set((chat_id, expected_binding["priority"]))
        try:
            if warmup:
                return await runtime._warm_ollama_model(
                    guarded_backend, self._model, chat_id=chat_id, check=warmup_check)
            return await runtime._chat_with_compute_turn(
                guarded_backend,
                messages,
                tools=None,
                model=self._model,
                # The agent's own setting decides; the backend default (thinking on) used to apply here, so a model that was
                # set to answer without thinking still spent its output budget on reasoning (and could leak it into the text).
                think=profile.get("think") is True,
            )
        except ReportHostPortError:
            raise
        except Exception:
            raise ReportHostPortError("provider_route_unverified") from None
        finally:
            runtime._compute_turn_context.reset(token)
            if runtime.sessions.get(chat_id) is session:
                runtime.sessions.pop(chat_id, None)
            runtime._session_locks.pop(chat_id, None)
            with runtime._chat_turn_gates_lock:
                runtime._chat_turn_gates.pop(chat_id, None)
            with runtime._local_resource_waiters_lock:
                runtime._local_resource_waiters.pop(chat_id, None)
            with runtime._task_completion_receipts_lock:
                runtime._task_completion_receipts.pop(chat_id, None)


# Conservative estimate for German report text, so a borderline prompt is
# refused rather than truncated.
_LOCAL_CHARS_PER_TOKEN = 3
_LOCAL_RESPONSE_RESERVE_TOKENS = 4096


def _require_local_context_fit(runtime: Any, backend: Any, model: str,
                               messages: list[dict[str, str]]) -> None:
    """Refuse a local call whose prompt cannot fit the backend context window.

    Ollama keeps only the newest tokens of an oversized prompt and does not
    report an error, so the model would silently lose the report instructions
    and parts of the source. The limit is the same value the runtime sends as
    ``num_ctx``; part of it stays reserved for the answer.
    """
    try:
        limit = int(runtime._context_limit_for_backend(backend, model))
    except Exception:
        raise ReportHostPortError("local_route_unverified") from None
    if limit <= 0:
        raise ReportHostPortError("local_route_unverified")
    chars = sum(len(message.get("content", "")) for message in messages)
    reserve = min(_LOCAL_RESPONSE_RESERVE_TOKENS, limit // 4)
    if math.ceil(chars / _LOCAL_CHARS_PER_TOKEN) + reserve > limit:
        raise ReportHostPortError("source_extraction_incomplete")


class _GuardedBackend:
    """Recognized backend proxy that gates the actual chat call."""

    def __init__(self, delegate: Any, dispatch: Any) -> None:
        self._delegate = delegate
        self._dispatch = dispatch

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)

    async def chat(self, *args: Any, **kwargs: Any) -> Any:
        return await self._dispatch(*args, **kwargs)


def _make_guarded_backend(delegate: Any, dispatch: Any) -> Any:
    """Return only a proxy recognized by one of BACH's two local backends."""
    from hub._services.llm.model_backend import LMStudioBackend, OllamaBackend

    if type(delegate) is OllamaBackend:
        backend_type = OllamaBackend
        name = "_ReportGuardedOllamaBackend"
    elif type(delegate) is LMStudioBackend:
        backend_type = LMStudioBackend
        name = "_ReportGuardedLMStudioBackend"
    else:
        raise ReportHostPortError("provider_route_unverified")
    proxy_type = type(name, (_GuardedBackend, backend_type), {})
    return proxy_type(delegate, dispatch)


def _route_id(mode: str, backend: str, model: str) -> str:
    digest = hashlib.sha256(f"{mode}\0{backend}\0{model}".encode("utf-8")).hexdigest()
    return f"{mode}_{digest[:32]}"


def _trusted_config(raw: Any, allowed: set[str], field: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or any(not isinstance(key, str) for key in raw):
        raise ReportHostPortError(f"invalid_{field}_configuration")
    data = dict(raw)
    if not set(data) <= allowed:
        raise ReportHostPortError(f"invalid_{field}_configuration")
    return data


def build_report_host_ports(
    *,
    word_template: Mapping[str, Any] | None = None,
    anonymizer: Mapping[str, Any] | None = None,
    document_reader: Mapping[str, Any] | None = None,
    operator_confirmation: Any = None,
    local_model: Mapping[str, Any] | None = None,
    cloud_model: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build explicitly configured generic ports from trusted host settings.

    The mappings are supplied by the application host, never from request
    fields. Missing ports stay absent, so an installed provider can report
    ``unavailable`` without guessing a path, model, endpoint, or consent.
    """
    ports: dict[str, Any] = {}
    word = _trusted_config(
        word_template,
        {"artifact_store", "service"},
        "word_template",
    )
    if word is not None:
        if "artifact_store" not in word:
            raise ReportHostPortError("incomplete_word_template_configuration")
        _require_port_method(word["artifact_store"], "put")
        ports["word_template"] = BachWordTemplatePort(
            word["artifact_store"], service=word.get("service"),
        )

    reader = _trusted_config(document_reader, {"service"}, "document_reader")
    ports["document_reader"] = BachDocumentReaderPort(
        service=reader.get("service") if reader is not None else None
    )

    anon = _trusted_config(
        anonymizer,
        {"artifact_store", "profile_factory", "receipt_authority", "service", "restore_report",
         "verify_restore_ready"},
        "anonymizer",
    )
    if anon is not None:
        if not {"artifact_store", "profile_factory", "receipt_authority"} <= set(anon):
            raise ReportHostPortError("incomplete_anonymizer_configuration")
        _require_port_method(anon["artifact_store"], "put")
        _require_port_method(anon["artifact_store"], "read")
        _require_port_method(anon["receipt_authority"], "issue")
        _require_port_method(anon["receipt_authority"], "verify")
        ports["anonymizer"] = BachDocumentAnonymizerPort(
            anon["artifact_store"], anon["profile_factory"], anon["receipt_authority"],
            service=anon.get("service"), restore_report=anon.get("restore_report"),
            verify_restore_ready=anon.get("verify_restore_ready"),
        )

    if operator_confirmation is not None:
        if not callable(getattr(operator_confirmation, "verify_confirmation", None)):
            raise ReportHostPortError("operator_confirmation_unavailable")
        ports["operator_confirmation"] = BachOperatorConfirmationPort(operator_confirmation)

    local = _trusted_config(
        local_model,
        {"backend", "model", "runtime", "agent_id", "execution_profile_reader"},
        "local_model",
    )
    if local is not None:
        if not {"backend", "model"} <= set(local):
            raise ReportHostPortError("incomplete_local_model_configuration")
        ports["local_model"] = BachModelRoutePort(
            local["backend"],
            local["model"],
            "local",
            runtime=local.get("runtime"),
            agent_id=local.get("agent_id"),
            execution_profile_reader=local.get("execution_profile_reader"),
        )

    cloud = _trusted_config(cloud_model, {"backend", "model", "cloud_attestor"}, "cloud_model")
    if cloud is not None:
        if set(cloud) != {"backend", "model", "cloud_attestor"}:
            raise ReportHostPortError("incomplete_cloud_model_configuration")
        ports["cloud_model"] = BachModelRoutePort(
            cloud["backend"], cloud["model"], "cloud", cloud_attestor=cloud["cloud_attestor"]
        )
    return ports


class UnavailableReportProvider:
    """Safe result when no uniquely selected private provider is installed."""

    def __init__(self, reason_code: str = "provider_missing") -> None:
        self._reason_code = _reason(reason_code, "provider_missing")

    async def capabilities(self) -> dict[str, Any]:
        mode_statuses = {
            mode: {"available": False, "reason_code": self._reason_code}
            for mode in ("local", "cloud", "hybrid")
        }
        return {
            "schema": SCHEMA,
            "available": False,
            "modes": [],
            "watcher_available": False,
            "mode_statuses": mode_statuses,
            "reason_code": self._reason_code,
        }

    async def prepare(self, request: Mapping[str, Any]) -> dict[str, Any]:
        parsed = ReportRequest.from_wire(request)
        return PreparedRun(
            run_id=None,
            status="unavailable",
            preview_ref=None,
            expires_at=None,
            request_digest=parsed.digest,
            source_revision=None,
            template_revision=None,
            source_count=0,
            reason_code=self._reason_code,
        ).to_wire()

    async def finish(self, run_id: str, approval: Mapping[str, Any]) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        return ReportResult(
            safe_run_id, "unavailable", "none", self._reason_code, ()
        ).to_wire()

    async def status(self, run_id: str) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        return {
            "schema": SCHEMA,
            "run_id": safe_run_id,
            "status": "unavailable",
            "reason_code": self._reason_code,
            "review_required": True,
        }

    async def cleanup(self, run_id: str, approval: Mapping[str, Any]) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        return {
            "schema": SCHEMA,
            "run_id": safe_run_id,
            "status": "unavailable",
            "reason_code": self._reason_code,
            "sources_retained": True,
        }

    async def watcher_status(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "status": "disabled", "enabled": False}


class ReportProviderAdapter:
    """Validate and privacy-project calls to a structurally compatible provider."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider

    @classmethod
    def unavailable(cls, reason_code: str) -> "ReportProviderAdapter":
        return cls(UnavailableReportProvider(reason_code))

    async def capabilities(self) -> dict[str, Any]:
        try:
            raw = await _resolve(self._provider.capabilities())
            return ProviderCapabilities.from_wire(raw).to_wire()
        except Exception:
            return await UnavailableReportProvider("provider_unavailable").capabilities()

    async def list_sources(self, subject_ref: str) -> dict[str, Any]:
        """Project a complete private catalog into opaque metadata only."""
        safe_subject_ref = _opaque(subject_ref, "subject_ref")
        unavailable = {"schema": SCHEMA, "complete": False, "sources": []}
        if re.fullmatch(r"sub_[0-9a-f]{48}", safe_subject_ref) is None:
            raise ReportContractError("invalid_subject_ref")
        method = getattr(self._provider, "list_sources", None)
        if not callable(method):
            return unavailable
        try:
            data = _wire(await _resolve(method(safe_subject_ref)))
            if (set(data) != {"schema", "complete", "sources"} or data.get("schema") != SCHEMA
                    or type(data.get("complete")) is not bool):
                return unavailable
            raw_sources = data.get("sources")
            if not isinstance(raw_sources, (list, tuple)) or len(raw_sources) > 200:
                return unavailable
            if data["complete"] is False:
                # A partial result must not look like an empty inventory.
                return unavailable
            sources: list[dict[str, str]] = []
            seen_refs: set[str] = set()
            for raw_source in raw_sources:
                source = _wire(raw_source)
                if set(source) != {"source_ref", "source_revision", "media_type"}:
                    return unavailable
                source_ref = _opaque(source.get("source_ref"), "source_ref")
                if re.fullmatch(r"src_[0-9a-f]{48}", source_ref) is None or source_ref in seen_refs:
                    return unavailable
                revision = source.get("source_revision")
                media_type = source.get("media_type")
                if (not isinstance(revision, str) or re.fullmatch(r"[0-9a-f]{64}", revision) is None
                        or not isinstance(media_type, str) or media_type not in _SOURCE_MEDIA_TYPES):
                    return unavailable
                seen_refs.add(source_ref)
                sources.append({
                    "source_ref": source_ref,
                    "source_revision": revision,
                    "media_type": media_type,
                })
            return {"schema": SCHEMA, "complete": True, "sources": sources}
        except Exception:
            return unavailable

    async def prepare(self, request: Any) -> dict[str, Any]:
        parsed = ReportRequest.from_wire(request)
        try:
            raw = await _resolve(self._provider.prepare(parsed.to_wire()))
            prepared = PreparedRun.from_wire(raw, expected_digest=parsed.digest)
            if prepared.status == "prepared" and prepared.goal_source != parsed.goal_source:
                raise ReportContractError("goal_source_preview_mismatch")
            return prepared.to_wire()
        except ReportContractError:
            raise
        except Exception:
            return PreparedRun(
                run_id=None,
                status="unavailable",
                preview_ref=None,
                expires_at=None,
                request_digest=parsed.digest,
                source_revision=None,
                template_revision=None,
                source_count=0,
                reason_code="provider_unavailable",
            ).to_wire()

    async def finish(self, run_id: str, approval: Any) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        parsed_approval = ReportApproval.from_wire(approval)
        try:
            raw = await _resolve(self._provider.finish(safe_run_id, parsed_approval.to_wire()))
            return ReportResult.from_wire(raw, expected_run_id=safe_run_id).to_wire()
        except ReportContractError:
            raise
        except Exception:
            return ReportResult(
                safe_run_id, "unavailable", "unknown", "provider_unavailable", ()
            ).to_wire()

    async def status(self, run_id: str) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        try:
            data = _wire(await _resolve(self._provider.status(safe_run_id)))
            required = {"schema", "run_id", "status", "review_required"}
            # artifact_refs (opaque refs of the finished draft) are allowed only for a draft: a client that lost the finish answer
            # (timeout) reads them from here.
            allowed = required | {"reason_code"} | ({"artifact_refs"} if data.get("status") == "draft" else set())
            if not required <= set(data) <= allowed:
                raise ReportContractError("invalid_status_shape")
            if (data.get("schema") != SCHEMA or data.get("run_id") != safe_run_id
                    or data.get("review_required") is not True):
                raise ReportContractError("invalid_status")
            status = data.get("status")
            if status not in _SAFE_STATES:
                raise ReportContractError("invalid_status")
            if "reason_code" in data and (
                not is_neutral_reason_code(data["reason_code"])
            ):
                raise ReportContractError("invalid_status_reason")
            result: dict[str, Any] = {
                "schema": SCHEMA,
                "run_id": safe_run_id,
                "status": status,
                "review_required": True,
            }
            if "reason_code" in data:
                result["reason_code"] = _reason(data["reason_code"], "provider_unavailable")
            if "artifact_refs" in data:
                result["artifact_refs"] = list(_artifact_ref_list(data["artifact_refs"]))
            return result
        except Exception:
            return {
                "schema": SCHEMA,
                "run_id": safe_run_id,
                "status": "unknown",
                "reason_code": "provider_unavailable",
                "review_required": True,
            }

    async def cleanup(self, run_id: str, approval: Any) -> dict[str, Any]:
        safe_run_id = _opaque(run_id, "run_id")
        consent = CleanupApproval.from_wire(approval, expected_run_id=safe_run_id)
        if consent.delete_sources:
            # Source deletion is intentionally unsupported until the neutral
            # result can represent partial or unknown retention honestly.
            return {
                "schema": SCHEMA,
                "run_id": safe_run_id,
                "status": "blocked",
                "reason_code": "source_deletion_unsupported",
                "sources_retained": True,
            }
        try:
            data = _wire(await _resolve(self._provider.cleanup(safe_run_id, consent.to_wire())))
            required = {"schema", "run_id", "status", "sources_retained"}
            if frozenset(data) not in {frozenset(required), frozenset(required | {"reason_code"})}:
                raise ReportContractError("invalid_cleanup_shape")
            if data.get("schema") != SCHEMA or data.get("run_id") != safe_run_id:
                raise ReportContractError("invalid_cleanup")
            status = data.get("status")
            if status not in {"cleaned", "blocked", "cleanup_failed", "unavailable", "unknown"}:
                raise ReportContractError("invalid_cleanup")
            retained = data.get("sources_retained")
            if type(retained) is not bool:
                raise ReportContractError("invalid_cleanup")
            if "reason_code" in data and (
                not is_neutral_reason_code(data["reason_code"])
            ):
                raise ReportContractError("invalid_cleanup_reason")
            result = {
                "schema": SCHEMA,
                "run_id": safe_run_id,
                "status": status,
                "sources_retained": retained,
            }
            if "reason_code" in data:
                result["reason_code"] = _reason(data["reason_code"], "cleanup_failed")
            return result
        except Exception:
            return {
                "schema": SCHEMA,
                "run_id": safe_run_id,
                "status": "unknown",
                "reason_code": "cleanup_failed",
                "sources_retained": True,
            }

    async def watcher_configure(self, config: Any) -> dict[str, Any]:
        parsed = WatcherConfig.from_wire(config)
        return await self._watcher_call("watcher_configure", parsed.to_wire())

    async def watcher_status(self) -> dict[str, Any]:
        if not callable(getattr(self._provider, "watcher_status", None)):
            return {"schema": SCHEMA, "status": "disabled", "enabled": False}
        return await self._watcher_call("watcher_status")

    async def watcher_tick(self, now: str | None = None) -> dict[str, Any]:
        return await self._watcher_call("watcher_tick", now)

    async def _watcher_call(self, method_name: str, *args: Any) -> dict[str, Any]:
        method = getattr(self._provider, method_name, None)
        if not callable(method):
            return {"schema": SCHEMA, "status": "disabled", "enabled": False}
        try:
            raw = await _resolve(method(*args))
            data = _wire(raw)
            required = {"schema", "status", "enabled"}
            if frozenset(data) not in {frozenset(required), frozenset(required | {"reason_code"})}:
                raise ReportContractError("invalid_watcher_response_shape")
            status = data.get("status")
            enabled = data.get("enabled")
            if data.get("schema") != SCHEMA or status not in _SAFE_STATES or type(enabled) is not bool:
                raise ReportContractError("invalid_watcher_response")
            if "reason_code" in data and (
                not is_neutral_reason_code(data["reason_code"])
            ):
                raise ReportContractError("invalid_watcher_reason")
            result = {"schema": SCHEMA, "status": status, "enabled": enabled}
            if "reason_code" in data:
                result["reason_code"] = _reason(data["reason_code"], "watcher_unavailable")
            return result
        except Exception:
            return {
                "schema": SCHEMA,
                "status": "unknown",
                "enabled": False,
                "reason_code": "watcher_unavailable",
            }


def load_report_provider(
    host_ports: Mapping[str, Any] | None = None,
    *,
    provider_name: str | None = None,
) -> ReportProviderAdapter:
    """Load one optional installed entry point without installing or starting it.

    ``provider_name`` is trusted application configuration, never request data.
    Ambiguous registries fail closed rather than selecting an arbitrary provider.
    """
    try:
        discovered = importlib.metadata.entry_points()
        if hasattr(discovered, "select"):
            entries = list(discovered.select(group=ENTRY_POINT_GROUP))
        else:  # pragma: no cover - compatibility with old Python packaging APIs
            entries = list(discovered.get(ENTRY_POINT_GROUP, ()))
        if provider_name is not None:
            entries = [entry for entry in entries if entry.name == provider_name]
        if not entries:
            return ReportProviderAdapter.unavailable("provider_missing")
        if len(entries) != 1:
            return ReportProviderAdapter.unavailable("provider_ambiguous")
        factory = entries[0].load()
        if not callable(factory):
            return ReportProviderAdapter.unavailable("provider_invalid")
        provider = factory(dict(host_ports or {}))
        if not all(callable(getattr(provider, name, None)) for name in ("capabilities", "prepare", "finish", "status", "cleanup")):
            return ReportProviderAdapter.unavailable("provider_invalid")
        return ReportProviderAdapter(provider)
    except Exception:
        return ReportProviderAdapter.unavailable("provider_unavailable")


def report_result_for_error(run_id: str, reason_code: str, *, effect: str = "none") -> dict[str, Any]:
    """Create a safe, content-free failure result for callers."""
    safe_run_id = _opaque(run_id, "run_id")
    if effect not in {"none", "unknown"}:
        effect = "none"
    return ReportResult(
        safe_run_id, "blocked", effect, _reason(reason_code, "request_blocked"), ()
    ).to_wire()
