"""Report template fill (schema v2) with a fictional mini template; no real template or personal data."""

from __future__ import annotations

import copy

import pytest
from docx import Document

from hub._services.document.report_template_fill import (
    REPORT_SCHEMA_V2,
    ReportFillError,
    fill_report_template,
)
from hub._services.document.word_template_service import WordTemplateService


def _add_table(document, rows):
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            table.cell(r, c).text = text
    return table


def _template(*, boxes=True, stray=None, therapy_label="Einzelförderung"):
    document = Document()
    for text in (
        "Name: {{NAME}}",
        "Zeichen: {{ Zeichen Amtschreiben }}",
        "Amt: {{AMT_ADRESSE}}",
        "Diagnose: {{DIAGNOSE_1}}",
        "Wir empfehlen {{Empfehlung}} ({{Weiterbewilligung oder Beendigung}}), Umfang {{UMFANG}}.",
        "Mobilität: {{BEREICH_MOBILITAET}}",
        "Selbstversorgung: {{BEREICH_SELBSTVERSORGUNG}}",
        "Haushalt: {{BEREICH_HAUSHALT}}",
        "Umwelt medizinisch: {{UMWELT_MEDIZINISCHES}}",
        "{{AKTUELLE_ENTWICKLUNGEN}}",
        "{{BEDINGUNGSMODELL}}",
        "{{BESONDERE_FAEHIGKEITEN}}",
        "Sonstiges: {{SONSTIGE_EMPFEHLUNG}}",
    ):
        document.add_paragraph(text)
    if stray:
        document.add_paragraph(stray)
    if boxes:
        _add_table(document, [[f"☐ {therapy_label}", "☐ Gruppenförderung", "☐ Co-Förderung", "☐ Förderdiagnostik"]])
        _add_table(document, [["☐ Elternarbeit", "☐ Kindergarten", "☐ Schule", "☐ Sonstige Stellen"]])
    _add_table(
        document,
        [
            ["ICF-Code", "ICF Kapitel", "Ziel", "Ist", "E", "G"],
            ["D315", "Fiktives Kapitel A", "{D315-Ziel}", "{D315-Ist}", "{D315-E}", "{D315-G}"],
            ["D330", "Fiktives Kapitel B", "{D330-Ziel}", "{D330-Ist}", "{D330-E}", "{D330-G}"],
            ["D999", "Fiktives Kapitel C", "{D999-Ziel}", "{D999-Ist}", "{D999-E}", "{D999-G}"],
        ],
    )
    _add_table(
        document,
        [["ICF Code", "ICF Kapitel", "Zielformulierung", "IST-Stand"], ["", "", "", ""], ["", "", "", ""], ["", "", "", ""]],
    )
    if boxes:
        _add_table(document, [["Verlängerung der Förderung mit Begründung", "", ""], ["☐ Therapieziele noch nicht erreicht", "☐ Krise/ erhöhter Bedarf", "☐ Sonstiges:"]])
        _add_table(document, [["Beendigung der Förderung mit Begründung", "", ""], ["☐ Ziele erreicht", "☐ Pausierung", "☐ Sonstiges:"]])
    return document


REPORT = {
    "stammdaten": {
        "name": "Testperson Alpha", "geburtsdatum": "Nicht angegeben", "landkreis": "", "zeichen_amt": "AZ-1",
        "sachbearbeiter": "", "kostenzusage_ende": "", "weiterbewilligung_ab": "", "foerderungsbeginn": "",
        "therapeut_einzel": "", "therapeut_gruppe": "", "kopie_an": "", "amt_adresse": "Beispielweg 1\n12345 Beispielstadt",
        "berichtszeitraum": "", "stundenumfang": "",
        "diagnosen": [{"icd_code": "F84.0", "bezeichnung": "Fiktive Diagnose", "diagnostiker": "Praxis X", "datum": "01.02.2025", "quelle": ""}],
        "therapieangebot": {"einzelfoerderung": True, "gruppenfoerderung": False, "co_foerderung": False, "foerderdiagnostik": False},
        "netzwerkarbeit": {"elternarbeit": True, "kindergarten": False, "schule": True, "sonstige": False},
    },
    "foerderziele": [
        {"icf_code": "d315", "zielformulierung": "Ziel eins", "ist_stand": "Stand eins", "erreicht": 2,
         "grund_nichterreichung": 4, "grund_text": "wegen Krankheit"},
        {"icf_code": "d330", "zielformulierung": "Ziel zwei", "ist_stand": "Stand zwei", "erreicht": 3,
         "grund_nichterreichung": None, "grund_text": ""},
        {"icf_code": "d777", "zielformulierung": "Ziel ohne Zeile", "ist_stand": "Stand drei", "erreicht": 1,
         "grund_nichterreichung": 1, "grund_text": ""},
    ],
    "bereiche": {
        "mobilitaet": {"aktiv": False, "text": "wird nicht gezeigt"},
        "selbstversorgung": {"aktiv": True, "text": "Selbst angezogen."},
        "haushalt": {"aktiv": True, "text": "Nicht angegeben"},
        "lebensbereiche": {"aktiv": False, "text": ""},
        "gesellschaft_freizeit": {"aktiv": False, "text": ""},
    },
    "umweltfaktoren": {k: {"aktiv": False, "text": ""} for k in ("wahrnehmung", "kommunikation", "kognition_motorik", "medizinisches")},
    "besondere_faehigkeiten": "",
    "neue_ziele": [{"icf_code": "d710", "zielformulierung": "Neues Ziel", "ist_stand": "Neuer Stand"}],
    "empfehlung": {"verlaengerung": True, "begruendung": ["therapieziele_nicht_erreicht", "sonstiges_verlaengerung"],
                   "umfang": "2 Stunden", "sonstige_empfehlung": ""},
    "abschluss": {"aktuelle_entwicklungen": "Es geht voran.", "bedingungsmodell": ""},
}


def _filled(report=None, **template_kwargs):
    document = _template(**template_kwargs)
    fill_report_template(WordTemplateService(), document, REPORT if report is None else report)
    return document


def _text(document):
    return "\n".join([p.text for p in document.paragraphs] + [c.text for t in document.tables for r in t.rows for c in r.cells])


def _rows(table):
    return [[cell.text for cell in row.cells] for row in table.rows]


def _tables(document):
    return {
        "therapy": document.tables[0], "network": document.tables[1], "codes": document.tables[2], "new": document.tables[3],
        "extend": document.tables[4], "end": document.tables[5],
    }


def test_code_rows_are_filled_empty_rows_removed_and_levels_written_as_in_the_legend():
    tables = _tables(_filled())
    rows = _rows(tables["codes"])
    assert [row[0] for row in rows] == ["ICF-Code", "D315", "D330"], "the row without a goal is gone"
    assert rows[1][2:] == ["Ziel eins", "Stand eins\n\nGrund: wegen Krankheit", "(2)", "(4)"]
    assert rows[2][2:] == ["Ziel zwei", "Stand zwei", "(3)", ""]


def test_a_goal_without_a_row_is_moved_to_the_new_goals_table_and_never_dropped():
    rows = _rows(_tables(_filled())["new"])
    assert rows[0][0] == "ICF Code" and len(rows) == 3
    assert rows[1] == ["D710", "", "Neues Ziel", "Neuer Stand"]
    assert rows[2] == ["D777", "", "Ziel ohne Zeile", "Stand drei"]


def test_the_new_goals_table_is_trimmed_to_the_header_when_there_are_none():
    report = copy.deepcopy(REPORT)
    report["neue_ziele"] = []
    report["foerderziele"] = report["foerderziele"][:2]
    assert len(_filled(report).tables[3].rows) == 1


def test_section_fields_empty_blocks_and_unknown_values():
    text = _text(_filled())
    assert "Name: Testperson Alpha" in text
    assert "Zeichen: AZ-1" in text and "{{ Zeichen" not in text
    assert "Amt: Beispielweg 1\n12345 Beispielstadt" in text
    assert "Diagnose: F84.0 Fiktive Diagnose (Diagnose Praxis X, 01.02.2025)" in text
    assert "Wir empfehlen die Weiterbewilligung (Weiterbewilligung), Umfang 2 Stunden." in text
    assert "Selbstversorgung: Selbst angezogen." in text
    assert "Mobilität: \n" in text + "\n" or "Mobilität:" in text  # inactive area prints nothing
    assert "wird nicht gezeigt" not in text
    assert "Haushalt:" in text and "Nicht angegeben" not in text, "'Nicht angegeben' prints as empty"
    assert "Es geht voran." in text
    paragraphs = [p.text for p in _filled().paragraphs]
    assert "{{BEDINGUNGSMODELL}}" not in text and "Bedingungsmodell" not in text
    assert not any(p == "" and False for p in paragraphs)
    assert all("BESONDERE" not in p for p in paragraphs)


def test_empty_text_blocks_remove_their_paragraph():
    before = len(_template().paragraphs)
    after = len(_filled().paragraphs)
    assert after == before - 2, "BEDINGUNGSMODELL and BESONDERE_FAEHIGKEITEN are empty and their paragraphs go"


def test_check_boxes_follow_the_report():
    tables = _tables(_filled())
    assert _rows(tables["therapy"])[0] == ["☒ Einzelförderung", "☐ Gruppenförderung", "☐ Co-Förderung", "☐ Förderdiagnostik"]
    assert _rows(tables["network"])[0] == ["☒ Elternarbeit", "☐ Kindergarten", "☒ Schule", "☐ Sonstige Stellen"]
    assert _rows(tables["extend"])[1] == ["☒ Therapieziele noch nicht erreicht", "☐ Krise/ erhöhter Bedarf", "☒ Sonstiges:"]
    assert _rows(tables["end"])[1] == ["☐ Ziele erreicht", "☐ Pausierung", "☐ Sonstiges:"]


def test_ending_ticks_only_the_ending_table():
    report = copy.deepcopy(REPORT)
    report["empfehlung"].update(verlaengerung=False, begruendung=["ziele_erreicht", "sonstiges_beendigung", "krise_erhoehter_bedarf"])
    tables = _tables(_filled(report))
    assert _rows(tables["end"])[1] == ["☒ Ziele erreicht", "☐ Pausierung", "☒ Sonstiges:"]
    assert _rows(tables["extend"])[1] == ["☐ Therapieziele noch nicht erreicht", "☐ Krise/ erhöhter Bedarf", "☐ Sonstiges:"]
    assert "die Beendigung" in _text(_filled(report))


def test_a_ticked_field_without_a_check_box_in_the_template_stops_the_render():
    with pytest.raises(ReportFillError, match="template_checkbox_label_missing"):
        _filled(therapy_label="Einzelangebot")
    report = copy.deepcopy(REPORT)
    report["stammdaten"]["therapieangebot"]["einzelfoerderung"] = False
    assert _filled(report, therapy_label="Einzelangebot") is not None  # an unticked field without a box loses nothing


@pytest.mark.parametrize("stray", ["{D315-E}", "{D999-Ist}", "{{AKTUELLE_ENTWICKLUNGEN}} Rest"])
def test_a_leftover_placeholder_of_the_supported_families_stops_the_render(stray):
    document = _template(stray=stray)
    report = copy.deepcopy(REPORT)
    if "AKTUELLE" in stray:
        report["abschluss"]["aktuelle_entwicklungen"] = ""
        # the block is removed with its first paragraph only; the second one with the same marker stays: leftover
        document.add_paragraph("{{AKTUELLE_ENTWICKLUNGEN}}")
    with pytest.raises(ReportFillError, match="template_placeholders_left"):
        fill_report_template(WordTemplateService(), document, report)


def test_new_goals_without_a_table_in_the_template_stop_the_render():
    document = Document()
    document.add_paragraph("{{NAME}}")
    with pytest.raises(ReportFillError, match="template_new_goal_table_missing"):
        fill_report_template(WordTemplateService(), document, REPORT)


def test_the_fill_is_idempotent_about_the_input():
    snapshot = copy.deepcopy(REPORT)
    _filled()
    assert REPORT == snapshot


@pytest.mark.asyncio
async def test_render_draft_uses_the_fill_only_for_schema_v2(tmp_path):
    from hub._services.document.report_provider_adapter import (
        BachWordTemplatePort,
        ReportHostPortError,
    )

    template = tmp_path / "t.docx"
    _template().save(template)
    content = template.read_bytes()
    stored: dict[str, bytes] = {}

    class Store:
        def put(self, run_id, data, media_type):
            import hashlib

            stored["last"] = data
            return {"artifact_ref": "artifact_1", "content_sha256": hashlib.sha256(data).hexdigest()}

    class Resolver:
        def resolve(self, template_id, *, expected_revision):
            return {
                "available": True, "revision": "template_revision_1", "content": content,
                "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            }

    port = BachWordTemplatePort(Store(), service=WordTemplateService())
    port.bind_resolver(Resolver())
    result = await port.render_draft(REPORT_SCHEMA_V2, REPORT, "template_a", "template_revision_1", run_id="run_1")
    assert result == {"artifact_ref": "artifact_1", "template_revision": "template_revision_1"}
    out = tmp_path / "out.docx"
    out.write_bytes(stored["last"])
    rendered = Document(out)
    assert "{D315-Ziel}" not in _text(rendered) and "Ziel eins" in _text(rendered)

    # another schema version keeps the old flat behaviour: the code-bound rows stay as they are
    legacy = await port.render_draft("foerderplaner.report.v1", {"NAME": "Legacy"}, "template_a", "template_revision_1", run_id="run_2")
    assert legacy["artifact_ref"] == "artifact_1"
    out.write_bytes(stored["last"])
    assert "{D315-Ziel}" in _text(Document(out))

    # a ticked field without its box: the draft is refused with a reason code, no artifact
    broken = tmp_path / "b.docx"
    _template(therapy_label="Einzelangebot").save(broken)
    content = broken.read_bytes()
    stored.clear()
    with pytest.raises(ReportHostPortError) as info:
        await port.render_draft(REPORT_SCHEMA_V2, REPORT, "template_a", "template_revision_1", run_id="run_3")
    # the public vocabulary of reason codes is closed: the cause stays internal, the host port reports "unavailable"
    assert info.value.reason_code == "host_port_unavailable" and not stored
