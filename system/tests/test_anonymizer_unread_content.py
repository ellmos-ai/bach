# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Nichts Ungelesenes darf als Erfolg durchgehen; eine abgelehnte Datei wird mit Grund genannt."""

import shutil
import sys
import types
import zipfile
import re
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace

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
    make_docx(path, "word/media/logo.png")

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


def test_unread_headers_and_preamble_do_not_survive(tmp_path: Path):
    message = mail()
    message["X-Absender"] = NAME
    message.add_alternative("<p>Gruss</p>", subtype="html")
    message.preamble = f"Vorspann {NAME}"
    message.epilogue = f"Nachspann {NAME}"
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert service().anonymize_file(str(path), profile())[0]
    assert "Zwetschgenbaum" not in path.read_text(encoding="utf-8")


def test_name_split_by_html_tags_fails_closed(tmp_path: Path):
    message = mail()
    message.add_alternative("<p>Zwetschgen<b></b>baum</p>", subtype="html")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert not service().anonymize_file(str(path), profile())[0]


PICTURE = "logo-zwetschgenbaum.png"


def with_signature_logo(disposition="inline"):
    message = mail()
    message.set_content(f"Guten Tag {NAME}.\n[cid:{PICTURE}@kennung]\n")
    message.add_alternative(f'<p>Guten Tag {NAME}.</p><img alt="{NAME} > Logo" src="cid:{PICTURE}@kennung">'
                            f'<div style="background:url(cid:{PICTURE}@kennung)">Gruss</div>', subtype="html")
    html_part = message.get_payload()[-1]
    html_part.add_related(b"\x89PNG", maintype="image", subtype="png", cid=f"<{PICTURE}@kennung>",
                          filename=PICTURE, disposition=disposition)
    return message


@pytest.mark.parametrize("disposition", ["inline", None])
def test_signature_logo_is_removed_and_reported(tmp_path: Path, disposition, capsys):
    message = with_signature_logo(disposition or "inline")
    if disposition is None:  # nur ueber cid eingebunden
        image = [p for p in message.walk() if p.get_content_maintype() == "image"][0]
        del image["Content-Disposition"]
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())
    worker = service()

    assert worker.unreadable_reason(path) == ""
    assert worker.anonymize_file(str(path), profile())[0]

    written = anon._BytesParser(policy=anon._email_policy.default).parsebytes(path.read_bytes())
    assert not [p for p in written.walk() if p.get_content_maintype() == "image"]
    text = " ".join(p.get_content() for p in written.walk() if p.get_content_maintype() == "text")
    assert "Adalwin Tarnau" in text and "Gruss" in text
    assert "<img" not in text and "Logo" not in text
    assert "zwetschgenbaum" not in (path.read_text(encoding="utf-8") + text).casefold()
    out = capsys.readouterr().out
    assert "1 eingebettete" in out and PICTURE not in out


def test_removed_images_are_counted_in_a_folder_run(tmp_path: Path):
    source = tmp_path / "in"
    source.mkdir()
    (source / "post.eml").write_bytes(with_signature_logo().as_bytes())

    result = service().anonymize_folder(str(source), profile(), "nur-fuer-den-test-2024", str(tmp_path / "out"))

    assert result.anonymized_files == 1 and result.removed_images == 1, result.errors


def test_attached_picture_is_still_refused(tmp_path: Path):
    path = tmp_path / "post.eml"
    path.write_bytes(with_signature_logo("attachment").as_bytes())

    assert "Anhang" in service().unreadable_reason(path)
    assert not service().anonymize_file(str(path), profile())[0]


def test_picture_without_disposition_and_reference_is_refused(tmp_path: Path):
    message = mail()
    message.add_attachment(b"\x89PNG", maintype="image", subtype="png")
    del message.get_payload()[-1]["Content-Disposition"]
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert not service().anonymize_file(str(path), profile())[0]


def test_message_that_is_only_a_picture_is_refused(tmp_path: Path):
    message = EmailMessage()
    message["From"] = "stelle@amt.example"
    message.set_content(b"\x89PNG", maintype="image", subtype="png", disposition="inline")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert not service().anonymize_file(str(path), profile())[0]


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
        shutil.copytree(case, workflow.base_path / "data_roh", dirs_exist_ok=True)
        workflow.anonymize_to_bundles(session, include_extended=True)

    for name in ("Brief.rtf", "Foto.jpg", "Leer.txt", "Ordner temp (1 Datei"):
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
    shutil.copytree(case, workflow.base_path / "data_roh", dirs_exist_ok=True)
    workflow.anonymize_to_bundles(session, include_extended=True)

    assert any("Lose.txt" in w and "außerhalb" in w for w in session.warnings), session.warnings


def test_hints_list_what_was_removed_or_left_as_it_is(tmp_path: Path):
    case, workflow, session = _case(tmp_path, {"Post.eml": with_inline_image().as_bytes()})

    workflow.anonymize_to_bundles_from_folder(session, str(case), include_extended=True)

    assert any("Post.eml" in n and "1 eingebettetes Bild entfernt" in n for n in session.notes), session.notes
    assert not any("bild" in n.lower() and ".png" in n.lower() for n in session.notes)
    assert not session.warnings and session.anonymized, session.warnings


def test_hints_file_has_two_groups():
    from hub._services.document.foerderbericht_pipeline import _hints_text

    text = _hints_text(["Nicht berücksichtigt: Foto.jpg (Format .jpg wird nicht gelesen)"], ["Aus Post.eml ..."])
    assert text.index("Ausgelassene Dateien") < text.index("Foto.jpg")
    assert text.index("Verarbeitet, aber bitte prüfen") < text.index("Post.eml")
    assert "Ausgelassene" not in _hints_text([], ["x"])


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


BODY = "Das Bildungsamt prüft das Bild.\nBericht.png und Anna.png liegen bei, e wie immer.\n"
HTML = "<p>Das Bildungsamt prüft das Bild.</p>{img}<p>Bericht.png, Anna.png, cid:nur-text und [cid:x] bleiben.</p>\n"


@pytest.mark.parametrize("name", ["Bild", "e", "Bericht.png", "Anna.png"])
def test_removing_a_picture_leaves_every_other_character(tmp_path: Path, name: str):
    message = EmailMessage()
    message["From"] = "stelle@amt.example"
    message.set_content(BODY + f"[image: {name}]\n[cid:{name}@amt]\n")
    message.add_alternative(HTML.format(img=f'<img src="cid:{name}@amt" alt="{name}">'), subtype="html")
    message.get_payload()[1].add_related(b"\x89PNG", maintype="image", subtype="png", cid=f"<{name}@amt>",
                                         filename=name, disposition="inline")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert anon._strip_inline_images(path) == 1
    plain, markup = _texts(path)
    assert plain == BODY + "\n\n"
    assert markup == HTML.format(img="")


def test_data_pictures_are_removed_and_counted(tmp_path: Path):
    style = "<style>body {{ background-image: {url}; color: red }}</style>"
    text = "<p>Hallo, data:image/png steht hier nur als Text.</p>\n"
    message = EmailMessage()
    message["From"] = "stelle@amt.example"
    message.set_content(
        style.format(url="url('data:image/png;base64,AAAA')")
        + '<img src="data:image/png;base64,BBBB" alt="Logo">'
        + '<div style="background:url(data:image/gif;base64,CCCC)">x</div>'
        + '<table background="data:image/png;base64,DDDD"></table>' + text, subtype="html")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert anon._strip_inline_images(path) == 4
    (markup,) = _texts(path)
    assert not any(data in markup for data in ("AAAA", "BBBB", "CCCC", "DDDD", "Logo"))
    assert markup == (style.format(url="url()") + '<div style="background:url()">x</div>'
                      + '<table background=""></table>' + text)


def _texts(path: Path) -> list:
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    return [part.get_content() for part in message.walk() if part.get_content_maintype() == "text"]


def test_local_mode_names_an_attachment_and_skips_hidden_folders(tmp_path: Path):
    from hub._services.document.foerderbericht_pipeline import FoerderberichtPipeline

    folder = tmp_path / "data_roh" / "Muster, Max"
    (folder / ".sync").mkdir(parents=True)
    (folder / "temp").mkdir()
    (folder / "Protokoll.txt").write_text("Der Termin fand statt.", encoding="utf-8")
    (folder / "Post.eml").write_bytes(with_text_attachment().as_bytes())
    (folder / ".sync" / "status.dat").write_bytes(b"x")
    for name in ("a.txt", "b.txt", "c.jpg"):
        (folder / "temp" / name).write_text("Entwurf", encoding="utf-8")

    result = FoerderberichtPipeline(base_path=tmp_path).prepare_prompt(anonymize=False, client_name="Max Muster")

    assert result.success, result.error
    assert any("Post.eml" in n and "Anhang" in n for n in result.notes), result.notes
    assert result.warnings == ["Nicht berücksichtigt: Ordner Muster, Max/temp (3 Dateien, ausgenommener Ordner)"], result.warnings


def test_a_name_candidate_never_crosses_a_tag(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(anon, "detect_person_names_ner",
                        lambda text, **kwargs: ["Ottilie Kranewitter", "Text.</p", "span>Termin"])
    monkeypatch.setattr(anon, "_confirmed_names", lambda names, text: names)
    message = mail()
    message.add_alternative("<p>Ottilie Kranewitter steht im <span>Text.</p>\n", subtype="html")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert service().anonymize_file(str(path), profile())[0]
    markup = _texts(path)[1]
    assert "steht im <span>Text.</p>" in markup and "Kranewitter" not in markup, markup


def test_only_brackets_that_belong_to_a_removed_picture_go(tmp_path: Path):
    keep = "[image: siehe Anlage 3]\n[cid: Aktenzeichen 7]\n"
    message = EmailMessage()
    message["From"] = "stelle@amt.example"
    message.set_content(keep + "[image: logo.png]\n[cid:logo@amt]\n[image: Wappen]\n")
    message.add_alternative('<img src="cid:logo@amt" alt="Wappen">\n', subtype="html")
    message.get_payload()[1].add_related(b"\x89PNG", maintype="image", subtype="png", cid="<logo@amt>",
                                         filename="logo.png", disposition="inline")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert anon._strip_inline_images(path) == 1
    assert _texts(path)[0] == keep + "\n\n\n"


def test_data_pictures_in_object_and_wrapped_href_are_removed(tmp_path: Path):
    message = EmailMessage()
    message["From"] = "stelle@amt.example"
    message.set_content('<object data="data:image/png;base64,AAAA"></object>'
                        '<a href="\ndata:image/png;base64,BBBB">x</a>\n', subtype="html")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())

    assert anon._strip_inline_images(path) == 2
    (markup,) = _texts(path)
    assert "AAAA" not in markup and "BBBB" not in markup, markup


def test_a_refused_file_has_a_reason_without_the_name(tmp_path: Path):
    from hub._services.document.report_workflow_service import ReportWorkflowService

    person = service().create_profile("Quirin Zwetschgenbaum", "01.01.2015", weitere_namen=["Ida Reich"])
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "a.txt").write_text("Frau Reich kam. Sie ist reich.\n", encoding="utf-8")
    refused_by = service()
    assert not refused_by.anonymize_file(str(folder / "a.txt"), person)[0]
    assert "gewöhnliches Wort" in refused_by.rejection_reason
    assert "reich" not in refused_by.rejection_reason.casefold()

    session = ReportWorkflowService(base_path=tmp_path / "work").start_session()
    (folder / "a.txt").write_text("x", encoding="utf-8")
    ReportWorkflowService._report_left_out(session, refused_by, folder / "a.txt")
    assert any("gewöhnliches Wort" in w for w in session.warnings), session.warnings

def greedy_model(monkeypatch):
    """Namensmodell, das wie das echte ueber Zeilen, Zellen und Spalten hinweg liest."""
    span = re.compile(r"Ottilie Kranewitter(?:\s+(?:Logop\u00e4die|Quirin Moosgruber))?|Ottilie\s+Kranewitter")

    def model(text):
        ents = [SimpleNamespace(label_="PER", text=m.group(0), start_char=m.start(), end_char=m.end())
                for m in span.finditer(text)]
        return SimpleNamespace(ents=ents)

    model.max_length = 10**6
    monkeypatch.setattr(anon, "SPACY_AVAILABLE", True)
    monkeypatch.setattr(anon, "NER_MODELS", ("fake",))
    monkeypatch.setattr(anon, "_get_spacy_model", lambda name: model)
    monkeypatch.setattr(anon, "_spacy_model_cache", {})


def _mail_with(tmp_path: Path, markup: str):
    """Markup danach und die gelernten Namen; eine zweite Datei der Akte darf das Wort nicht verlieren."""
    message = mail()
    message.add_alternative(markup + "\n", subtype="html")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())
    anonymizer, person = service(), profile()
    assert anonymizer.anonymize_file(str(path), person)[0]
    second = tmp_path / "zweite.txt"
    second.write_text("Die Logop\u00e4die findet dienstags statt.", encoding="utf-8")
    assert anonymizer.anonymize_file(str(second), person)[0]
    assert second.read_text(encoding="utf-8") == "Die Logop\u00e4die findet dienstags statt."
    return _texts(path)[1], " ".join(person.mappings["names"])


@pytest.mark.parametrize("markup", [
    "<ul><li>{n}</li><li>{w}</li></ul>", "<table><tr><td>{n}</td><td>{w}</td></tr></table>",
    "<p>{n}</p><p>{w}</p>", "<div>{n}</div><div>{w}</div>", "<p>{n}<br>{w}</p>"])
def test_the_word_after_a_name_stays(tmp_path: Path, monkeypatch, markup):
    greedy_model(monkeypatch)
    out, learned = _mail_with(tmp_path, markup.format(n="Ottilie Kranewitter", w="Logop\u00e4die"))
    assert "Kranewitter" not in out and "Logop\u00e4die" in out, out
    assert "Logop" not in learned, learned


def test_a_name_split_by_inline_tags_is_refused_not_leaked(tmp_path: Path, monkeypatch):
    greedy_model(monkeypatch)
    message = mail()
    message.add_alternative("<p><b>Ottilie</b> <i>Kranewitter</i> kam.</p>\n", subtype="html")
    path = tmp_path / "post.eml"
    path.write_bytes(message.as_bytes())
    assert not service().anonymize_file(str(path), profile())[0]


def test_local_mode_names_an_embedded_picture(tmp_path: Path):
    from hub._services.document.foerderbericht_pipeline import FoerderberichtPipeline

    folder = tmp_path / "data_roh" / "Muster, Max"
    folder.mkdir(parents=True)
    (folder / "Post.eml").write_bytes(with_signature_logo().as_bytes())

    result = FoerderberichtPipeline(base_path=tmp_path).prepare_prompt(anonymize=False, client_name="Max Muster")

    assert result.success, result.error
    assert any("Post.eml" in note and "Bild" in note for note in result.notes), result.notes


@pytest.mark.parametrize("candidate, learned", [
    ("Ottilie Kranewitter\nLogop\u00e4die", "Ottilie Kranewitter"),
    ("Frau Kranewitter  Ergotherapie", "Frau Kranewitter"),
    ("Ottilie Kranewitter Logop\u00e4die", "Ottilie Kranewitter"),
    ("Kranewitter\nFeinmotorik", "Kranewitter"),
    ("Ottilie Kranewitter\nKiplagat", "Ottilie Kranewitter\nKiplagat"),
    ("Ottilie von\nKranewitter", "Ottilie von\nKranewitter"),
    ("Ottilie Amara  Kranewitter", "Ottilie Amara  Kranewitter"),
    # Familiennamen, die zugleich gewoehnliche Woerter sind: zwei Vornamen oder doppeltes Leerzeichen
    ("Ottilie Brunhild Freitag", "Ottilie Brunhild Freitag"),
    ("Frau Anna Maria Gut", "Frau Anna Maria Gut"),
    ("Ottilie  Freitag", "Ottilie  Freitag"),
    ("Ottilie  Ziel", "Ottilie  Ziel"),
])
def test_only_report_words_are_cut_from_a_match(candidate, learned):
    """Ein unbekanntes Wort neben dem Namen bleibt am Treffer: Es koennte selbst ein Name sein."""
    assert anon._without_report_words(candidate) == learned
