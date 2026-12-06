"""Mail sources (.eml, .msg) for the report document reader port; synthetic mails only."""

from __future__ import annotations

import hashlib
from email.message import EmailMessage
from pathlib import Path

import pytest

from hub._services.document.report_provider_adapter import (
    BachDocumentReaderPort,
    ReportHostPortError,
)


def _revision(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_an_eml_source_is_read_through_the_generic_pipeline(tmp_path):
    message = EmailMessage()
    message["From"] = "sender@example.invalid"
    message["To"] = "receiver@example.invalid"
    message["Subject"] = "Synthetischer Betreff"
    message["Date"] = "Mon, 01 Dec 2026 10:00:00 +0100"
    message.set_content("Synthetischer Mailtext mit Umlauten: äöü.")
    source = tmp_path / "mail.eml"
    source.write_bytes(bytes(message))

    result = BachDocumentReaderPort().extract(source, expected_revision=_revision(source), run_id="run-test")

    assert result["complete"] is True and result["media_type"] == "text/plain"
    assert "Betreff: Synthetischer Betreff" in result["content"]
    assert "Synthetischer Mailtext mit Umlauten: äöü." in result["content"]


def test_a_changed_eml_is_refused_by_its_revision(tmp_path):
    source = tmp_path / "mail.eml"
    source.write_bytes(b"Subject: x\n\nbody\n")
    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort().extract(source, expected_revision="0" * 64, run_id="run-test")
    assert error.value.reason_code == "source_revision_changed"


def test_an_msg_source_goes_through_the_extractor_and_needs_the_optional_package(tmp_path):
    source = tmp_path / "mail.msg"
    source.write_bytes(b"synthetic msg fixture")
    revision = _revision(source)

    class Extractor:
        def __init__(self, text):
            self.text = text

        def _extract_text_from_file(self, path):
            assert path.suffix == ".msg"
            return self.text

    ok = BachDocumentReaderPort(Extractor("Betreff: Synthetisch\n\nMailtext")).extract(
        source, expected_revision=revision, run_id="run-test"
    )
    assert ok["complete"] is True and ok["content"].endswith("Mailtext")

    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort(Extractor("[extract-msg nicht installiert]")).extract(
            source, expected_revision=revision, run_id="run-test"
        )
    assert error.value.reason_code == "source_extraction_incomplete"


def test_an_msg_with_an_unreadable_attachment_is_incomplete_not_silently_shortened(tmp_path):
    source = tmp_path / "mail.msg"
    source.write_bytes(b"synthetic msg fixture")

    class Extractor:
        def _extract_text_from_file(self, _path):
            return "Betreff: Synthetisch\n\nMailtext\n\n[Anhang befund.pdf: Fehler - broken]"

    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort(Extractor()).extract(source, expected_revision=_revision(source), run_id="run-test")
    assert error.value.reason_code == "source_extraction_incomplete"


@pytest.mark.parametrize("marker", [
    "[PDF-Extraktion fehlgeschlagen: pypdf, pdfplumber und PyMuPDF nicht verfuegbar]",
    "[DOCX-Fehler: broken]",
    "[python-docx nicht installiert]",
    "[OCR nicht verfuegbar - Tesseract nicht installiert]",
])
def test_an_msg_whose_attachment_extractor_failed_is_incomplete(tmp_path, marker):
    """The pipeline reads a pdf/docx attachment with the file extractors; they report failure as text."""
    source = tmp_path / "mail.msg"
    source.write_bytes(b"synthetic msg fixture")

    class Extractor:
        def _extract_text_from_file(self, _path):
            return f"Betreff: Synthetisch\n\nMailtext\n\n[Anhang: befund.pdf]\n{marker}"

    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort(Extractor()).extract(source, expected_revision=_revision(source), run_id="run-test")
    assert error.value.reason_code == "source_extraction_incomplete"


@pytest.mark.parametrize("name", ["befund.pdf", "notiz.txt", "bericht.docx"])
def test_an_msg_with_an_attachment_is_refused_whatever_its_type(tmp_path, name):
    """Attachments are read into the mail text by the pipeline: a report source is text only, so the mail is refused."""
    source = tmp_path / "mail.msg"
    source.write_bytes(b"synthetic msg fixture")

    class Extractor:
        def _extract_text_from_file(self, _path):
            return f"Betreff: Synthetisch\n\nMailtext\n\n[Anhang: {name}]\nInhalt des Anhangs"

    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort(Extractor()).extract(source, expected_revision=_revision(source), run_id="run-test")
    assert error.value.reason_code == "source_extraction_incomplete"


def test_an_eml_needs_a_text_part_and_no_attachment(tmp_path):
    def read(message):
        source = tmp_path / "mail.eml"
        source.write_bytes(bytes(message))
        return BachDocumentReaderPort().extract(source, expected_revision=_revision(source), run_id="run-test")

    base = {"From": "a@example.invalid", "To": "b@example.invalid", "Subject": "S"}
    html_only = EmailMessage()
    for key, value in base.items():
        html_only[key] = value
    html_only.set_content("<p>nur html</p>", subtype="html")
    with pytest.raises(ReportHostPortError) as error:
        read(html_only)
    assert error.value.reason_code == "source_extraction_incomplete"

    with_attachment = EmailMessage()
    for key, value in base.items():
        with_attachment[key] = value
    with_attachment.set_content("Mailtext")
    with_attachment.add_attachment(b"%PDF-synthetic", maintype="application", subtype="pdf", filename="befund.pdf")
    with pytest.raises(ReportHostPortError) as error:
        read(with_attachment)
    assert error.value.reason_code == "source_extraction_incomplete"

    both = EmailMessage()
    for key, value in base.items():
        both[key] = value
    both.set_content("Mailtext plain")
    both.add_alternative("<p>Mailtext html</p>", subtype="html")
    assert "Mailtext plain" in read(both)["content"]


def test_other_formats_stay_unsupported(tmp_path):
    source = tmp_path / "mail.mbox"
    source.write_bytes(b"x")
    with pytest.raises(ReportHostPortError) as error:
        BachDocumentReaderPort().extract(source, expected_revision=_revision(source), run_id="run-test")
    assert error.value.reason_code == "unsupported_source"
