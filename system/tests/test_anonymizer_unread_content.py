# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Nichts Ungelesenes darf als Erfolg durchgehen; eine abgelehnte Datei wird mit Grund genannt."""

import sys
import types
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest

SYSTEM_ROOT = Path(__file__).parent.parent
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from hub._services.document import anonymizer_service as anon  # noqa: E402

NAME = "Quirin Zwetschgenbaum"


def profile():
    return anon.AnonymProfile(client_id="K_TEST", tarnname="Adalwin Tarnau", fake_geburtsdatum="07.04.2014",
                              mappings={"names": {NAME: "Adalwin Tarnau", "Zwetschgenbaum": "Tarnau",
                                                  "Jürgen": "Balduin"}})


def service():
    return anon.DocumentAnonymizer()


def mail():
    message = EmailMessage()
    message["From"] = "stelle@amt.example"
    message["Subject"] = "Termin"
    message.set_content("Guten Tag, der Termin steht.\n")
    return message


def with_text_attachment():
    message = mail()
    message.add_attachment(f"Befund zu {NAME}".encode(), maintype="text", subtype="plain", filename="a.txt")
    return message


def with_attached_mail():
    message, inner = mail(), mail()
    inner.replace_header("Subject", NAME)
    message.add_attachment(inner)
    return message


def with_inline_image():
    message = mail()
    message.add_related(b"\x89PNG", maintype="image", subtype="png", cid="<bild>")
    return message


def refused(path: Path, word: str):
    assert word in service().unreadable_reason(path)
    assert not service().anonymize_file(str(path), profile())[0]


@pytest.mark.parametrize("build", [with_text_attachment, with_attached_mail])
def test_mail_with_attachment_is_refused(tmp_path: Path, build):
    path = tmp_path / "post.eml"
    path.write_bytes(build().as_bytes())

    refused(path, "Anhang")


def test_mail_with_inline_image_loses_it(tmp_path: Path):
    path = tmp_path / "post.eml"
    path.write_bytes(with_inline_image().as_bytes())

    success, _count, output = service().anonymize_file_with_output(str(path), profile())

    assert success and b"image/png" not in Path(output).read_bytes()


def test_msg_with_an_attachment_is_refused(tmp_path: Path, monkeypatch):
    message = types.SimpleNamespace(sender="stelle@amt.example", to="", cc="", subject="Termin", date="",
                                    body="Guten Tag", attachments=[types.SimpleNamespace(longFilename="a.pdf")],
                                    close=lambda: None)
    monkeypatch.setattr(anon, "MSG_AVAILABLE", True)
    monkeypatch.setattr(anon, "extract_msg", types.SimpleNamespace(openMsg=lambda _path: message), raising=False)
    path = tmp_path / "a.msg"
    path.write_bytes(b"msg")

    refused(path, "Anhang")


def test_pdf_with_an_embedded_file_is_refused(tmp_path: Path):
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                                NameObject("/Subtype"): NameObject("/Type1"),
                                                NameObject("/BaseFont"): NameObject("/Helvetica")}))
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject(
        {NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 100 Td (Ein ganz normaler Satz steht hier.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_attachment("anlage.txt", NAME.encode())
    path = tmp_path / "a.pdf"
    writer.write(str(path))

    refused(path, "Anhang")


def make_docx(path: Path, extra: str = ""):
    document = pytest.importorskip("docx").Document()
    document.add_paragraph("Ein Satz.")
    document.save(str(path))
    if extra:
        with zipfile.ZipFile(path, "a") as package:
            package.writestr(extra, f"<html><body>{NAME}</body></html>")


@pytest.mark.parametrize("part", ["word/afchunk.html", "word/embeddings/oleObject1.bin"])
def test_docx_with_an_unread_part_is_refused(tmp_path: Path, part):
    path = tmp_path / "a.docx"
    make_docx(path, part)

    refused(path, "nicht gelesen")


def test_docx_with_a_logo_is_processed_and_loses_its_thumbnail(tmp_path: Path):
    path = tmp_path / "a.docx"
    make_docx(path, "word/media/image1.png")

    assert service().anonymize_file(str(path), profile())[0]
    with zipfile.ZipFile(path) as package:
        assert not [name for name in package.namelist() if "thumbnail" in name]


def make_xlsx(path: Path, target: str):
    workbook = pytest.importorskip("openpyxl").Workbook()
    workbook.active["A1"] = "Akte"
    workbook.active["A1"].hyperlink = target
    workbook.save(str(path))


def test_name_in_an_xlsx_link_is_replaced(tmp_path: Path):
    path = tmp_path / "a.xlsx"
    make_xlsx(path, "https://amt.example/7/Zwetschgenbaum")

    assert service().anonymize_file(str(path), profile())[0]
    with zipfile.ZipFile(path) as package:
        assert not [n for n in package.namelist() if b"Zwetschgenbaum" in package.read(n)]


@pytest.mark.parametrize("target", [
    "https://amt.example/?n=Quirin%20Zwetschgenbaum",
    "https://amt.example/?n=Quirin+Zwetschgenbaum",
])
@pytest.mark.parametrize("suffix", [".md", ".eml", ".xlsx", ".docx"])
def test_encoded_name_in_a_link_fails_closed(tmp_path: Path, suffix, target):
    path = tmp_path / f"a{suffix}"
    only_full_name = anon.AnonymProfile(client_id="K_TEST", tarnname="Adalwin Tarnau",
                                        fake_geburtsdatum="07.04.2014",
                                        mappings={"names": {NAME: "Adalwin Tarnau"}})
    if suffix == ".md":
        path.write_text(f"[Akte]({target})", encoding="utf-8")
    elif suffix == ".eml":
        message = mail()
        message.add_alternative(f'<a href="{target}">Akte</a>', subtype="html")
        path.write_bytes(message.as_bytes())
    elif suffix == ".xlsx":
        make_xlsx(path, target)
    else:
        document = pytest.importorskip("docx").Document()
        document.add_paragraph("Akte").part.relate_to(target, "http://schemas.example/hyperlink", is_external=True)
        document.save(str(path))

    assert not service().anonymize_file(str(path), only_full_name)[0]


def test_html_entities_in_a_mail_fail_closed(tmp_path: Path):
    message = mail()
    message.add_alternative('<img alt="J&uuml;rgen" src="x.png"><p>Gruss</p>', subtype="html")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert not service().anonymize_file(str(path), profile())[0]


def test_report_names_the_refused_file_and_goes_on(tmp_path: Path):
    from hub._services.document.report_workflow_service import ReportWorkflowService, TempAnonymProfile

    case = tmp_path / "case"
    case.mkdir()
    (case / "Protokoll.txt").write_text("Der Termin fand statt.", encoding="utf-8")
    (case / "Schreiben.eml").write_bytes(with_text_attachment().as_bytes())
    workflow = ReportWorkflowService(base_path=tmp_path / "work")
    session = workflow.start_session()
    session.profile = TempAnonymProfile(tarnname="Adalwin Tarnau", fake_geburtsdatum="07.04.2014",
                                        mappings={"names": {NAME: "Adalwin Tarnau"}}, original_name=NAME)

    workflow.anonymize_to_bundles_from_folder(session, str(case), include_extended=True)

    assert any("Schreiben.eml" in w and "Anhang" in w for w in session.warnings), session.warnings
    output = [p.name for p in (workflow.base_path / "data_ano").rglob("*") if p.is_file()]
    assert "Protokoll.txt" in output and "Schreiben.eml" not in output, output


def _case(tmp_path: Path, files: dict):
    from hub._services.document.report_workflow_service import ReportWorkflowService, TempAnonymProfile

    case = tmp_path / "case"
    for name, data in files.items():
        target = case / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    workflow = ReportWorkflowService(base_path=tmp_path / "work")
    session = workflow.start_session()
    session.profile = TempAnonymProfile(tarnname="Adalwin Tarnau", fake_geburtsdatum="07.04.2014",
                                        mappings={"names": {NAME: "Adalwin Tarnau"}}, original_name=NAME)
    return case, workflow, session


@pytest.mark.parametrize("from_folder", [True, False])
def test_every_file_that_is_left_out_is_named(tmp_path: Path, from_folder: bool):
    files = {"Protokoll.txt": b"Der Termin fand statt.", "Brief.rtf": b"{}", "Foto.jpg": b"x",
             "Leer.txt": b"", "temp/Notiz.txt": b"Entwurf",
             "Anlagen/Zusatz.txt": b"Weiterer Vermerk."}
    case, workflow, session = _case(tmp_path, files)
    if from_folder:
        workflow.anonymize_to_bundles_from_folder(session, str(case), include_extended=True)
    else:
        case.rename(workflow.base_path / "data_roh")
        workflow.anonymize_to_bundles(session, include_extended=True)

    for name in ("Brief.rtf", "Foto.jpg", "Leer.txt", "Notiz.txt"):
        assert any(name in w for w in session.warnings), (name, session.warnings)
    assert not any("Protokoll.txt" in w for w in session.warnings), session.warnings


def test_no_report_when_every_file_is_refused(tmp_path: Path):
    from hub._services.document.report_workflow_service import PromptPrivacyError

    case, workflow, session = _case(tmp_path, {"Schreiben.eml": with_text_attachment().as_bytes(), "Foto.jpg": b"x"})
    workflow.anonymize_to_bundles_from_folder(session, str(case), include_extended=True)

    with pytest.raises(PromptPrivacyError) as caught:
        workflow.generate_prompt(session, cloud=False)
    assert caught.value.code == "no_readable_documents" and "Schreiben" not in str(caught.value)


def test_pipeline_aborts_and_lists_the_files_when_nothing_is_readable(tmp_path: Path):
    from hub._services.document.foerderbericht_pipeline import FoerderberichtPipeline

    folder = tmp_path / "data_roh" / "Muster, Max"
    folder.mkdir(parents=True)
    (folder / "Brief.rtf").write_bytes(b"{}")
    (folder / "Leer.txt").write_bytes(b"")

    result = FoerderberichtPipeline(base_path=tmp_path).prepare_prompt(anonymize=False, client_name="Max Muster")

    assert not result.success and "Brief.rtf" in result.error and "Leer.txt" in result.error, result.error
    assert not (tmp_path / "data_bundled" / "prompt.txt").exists()


def test_file_beside_the_client_folder_is_named_with_the_right_reason(tmp_path: Path):
    case, workflow, session = _case(tmp_path, {"Lose.txt": b"Vermerk.", "Akte/Protokoll.txt": b"Der Termin fand statt."})
    case.rename(workflow.base_path / "data_roh")
    workflow.anonymize_to_bundles(session, include_extended=True)

    assert any("Lose.txt" in w and "außerhalb" in w for w in session.warnings), session.warnings


def test_local_mode_names_files_beside_the_client_folder(tmp_path: Path):
    from hub._services.document.foerderbericht_pipeline import FoerderberichtPipeline

    folder = tmp_path / "data_roh" / "Muster, Max"
    folder.mkdir(parents=True)
    (folder / "Protokoll.txt").write_text("Der Termin fand statt.", encoding="utf-8")
    (tmp_path / "data_roh" / "Lose.txt").write_text("Vermerk.", encoding="utf-8")
    (tmp_path / "data_roh" / "Lose.jpg").write_bytes(b"x")

    result = FoerderberichtPipeline(base_path=tmp_path).prepare_prompt(anonymize=False, client_name="Max Muster")

    assert result.success, result.error
    assert all(any(name in w for w in result.warnings) for name in ("Lose.txt", "Lose.jpg")), result.warnings
