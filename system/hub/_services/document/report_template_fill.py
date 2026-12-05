"""Fills a funding-report DOCX template from a ``foerderplaner.report.v2`` draft.

The host keeps the template; this module only works on the opened document. It reuses the primitives of
``WordTemplateService`` (placeholder replacement, code-bound rows, check boxes, text blocks) and knows nothing about
one particular template: it looks for what the template offers.

What a template may carry:

* ``{{NAME}}``-style section fields (names in ``_FIELD_NAMES`` / ``_AREA_FIELDS``),
* a goal table whose rows hold ``{CODE-Ziel}``, ``{CODE-Ist}``, ``{CODE-E}``, ``{CODE-G}`` (rows without a goal are removed),
* a second table (the one right after it) for goals that have no row, with columns code, chapter, goal, current state,
* check boxes labelled like the report fields (see ``_THERAPY_LABELS`` and friends).

Nothing is dropped silently: a goal without a row is moved to the new-goals table, a ticked field without a check box and
a placeholder of the supported families that is still there afterwards stop the render with a reason code.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Any

REPORT_SCHEMA_V2 = "foerderplaner.report.v2"

_GOAL_PLACEHOLDER = re.compile(r"\{([A-Za-z][0-9]{1,5})-(Ziel|Ist|E|G)\}")
_CODE_ROW_PLACEHOLDER = re.compile(r"\{([A-Za-z][0-9]{1,5})-Ziel\}")
_UNSET = "nicht angegeben"

# Section fields: placeholder -> function of the report. Names as in the report template.
_AREA_FIELDS = {
    "mobilitaet": "{{BEREICH_MOBILITAET}}",
    "selbstversorgung": "{{BEREICH_SELBSTVERSORGUNG}}",
    "haushalt": "{{BEREICH_HAUSHALT}}",
    "lebensbereiche": "{{BEREICH_LEBENSBEREICHE}}",
    "gesellschaft_freizeit": "{{BEREICH_GESELLSCHAFT_FREIZEIT}}",
}
_ENVIRONMENT_FIELDS = {
    "wahrnehmung": "{{UMWELT_WAHRNEHMUNG}}",
    "kommunikation": "{{UMWELT_KOMMUNIKATION}}",
    "kognition_motorik": "{{UMWELT_KOGNITION_MOTORIK}}",
    "medizinisches": "{{UMWELT_MEDIZINISCHES}}",
}
_MASTER_FIELDS = {
    "name": "{{NAME}}",
    "geburtsdatum": "{{GEBURTSDATUM}}",
    "sachbearbeiter": "{{SACHBEARBEITER}}",
    "kostenzusage_ende": "{{KOSTENZUSAGE_ENDE}}",
    "weiterbewilligung_ab": "{{WEITERBEWILLIGUNG_AB}}",
    "foerderungsbeginn": "{{FOERDERUNGSBEGINN}}",
    "therapeut_einzel": "{{THERAPEUT_EINZEL}}",
    "therapeut_gruppe": "{{THERAPEUT_GRUPPE}}",
    "kopie_an": "{{KOPIE_AN}}",
    "zeichen_amt": "{{Zeichen Amtschreiben}}",
    "amt_adresse": "{{AMT_ADRESSE}}",
    "landkreis": "{{LANDKREIS}}",
}
# Text blocks whose paragraph disappears when there is nothing to say.
_BLOCK_FIELDS = {
    "aktuelle_entwicklungen": "{{AKTUELLE_ENTWICKLUNGEN}}",
    "bedingungsmodell": "{{BEDINGUNGSMODELL}}",
    "besondere_faehigkeiten": "{{BESONDERE_FAEHIGKEITEN}}",
}
_KNOWN_FIELDS = (
    *_AREA_FIELDS.values(),
    *_ENVIRONMENT_FIELDS.values(),
    *_MASTER_FIELDS.values(),
    *_BLOCK_FIELDS.values(),
    "{{DIAGNOSE_1}}",
    "{{UMFANG}}",
    "{{SONSTIGE_EMPFEHLUNG}}",
    "{{Empfehlung}}",
    "{{Weiterbewilligung oder Beendigung}}",
)

_THERAPY_LABELS = {
    "einzelfoerderung": "Einzelförderung",
    "gruppenfoerderung": "Gruppenförderung",
    "co_foerderung": "Co-Förderung",
    "foerderdiagnostik": "Förderdiagnostik",
}
_NETWORK_LABELS = {
    "elternarbeit": "Elternarbeit",
    "kindergarten": "Kindergarten",
    "schule": "Schule",
    "sonstige": "Sonstige Stellen",
}
_EXTEND_REASONS = {
    "therapieziele_nicht_erreicht": "Therapieziele noch nicht erreicht",
    "uebergang_lebensbereich": "Übergang in den nächsten Lebensbereich",
    "krise_erhoehter_bedarf": "Krise",
    "sonstiges_verlaengerung": "Sonstiges",
}
_END_REASONS = {
    "ziele_erreicht": "Ziele erreicht",
    "andere_therapie_vorrangig": "andere Therapie vorrangig",
    "pausierung": "Pausierung",
    "sonstiges_beendigung": "Sonstiges",
}


class ReportFillError(ValueError):
    """The template could not take the report; ``args[0]`` is a reason code, never report content."""


def _text(value: Any) -> str:
    """Report text for a field; ``Nicht angegeben`` (the model's way to say 'unknown') prints as empty."""
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.casefold() == _UNSET else text


def _cell_text(cell: Any) -> str:
    return "\n".join(paragraph.text for paragraph in cell.paragraphs)


def _table_text(table: Any) -> str:
    return "\n".join(_cell_text(cell) for row in table.rows for cell in row.cells)


def _diagnosis_lines(diagnoses: Any) -> str:
    lines = []
    for item in diagnoses if isinstance(diagnoses, list) else []:
        if not isinstance(item, Mapping):
            continue
        line = f"{_text(item.get('icd_code'))} {_text(item.get('bezeichnung'))}".strip()
        diagnostician = _text(item.get("diagnostiker"))
        extras = [part for part in (f"Diagnose {diagnostician}" if diagnostician else "", _text(item.get("datum"))) if part]
        if extras and line:
            line += f" ({', '.join(extras)})"
        if line:
            lines.append(line)
    return "\n".join(lines)


def _goal_rows(table: Any) -> dict[str, str]:
    """code (upper case) -> label (second cell) for the rows of ``table`` that carry ``{CODE-Ziel}``."""
    rows: dict[str, str] = {}
    for row in table.rows:
        cells = row.cells
        match = _CODE_ROW_PLACEHOLDER.search("".join(_cell_text(cell) for cell in cells))
        if match:
            rows.setdefault(match.group(1).upper(), _cell_text(cells[1]).strip() if len(cells) > 1 else "")
    return rows


def _find_tables(document: Any) -> tuple[Any | None, Any | None, int]:
    for index, table in enumerate(document.tables):
        if _CODE_ROW_PLACEHOLDER.search(_table_text(table)):
            following = document.tables[index + 1] if index + 1 < len(document.tables) else None
            if following is not None and "ICF" not in _cell_text(following.rows[0].cells[0]).upper():
                following = None
            return table, following, index
    return None, None, -1


def _tick(service: Any, tables: list[Any], label: str, checked: bool) -> None:
    class _Scope:
        pass

    scope = _Scope()
    scope.tables = tables
    changed = service.set_checkbox(scope, label, checked)
    if checked and changed < 1:
        raise ReportFillError("template_checkbox_label_missing")


def _reason_tables(document: Any) -> tuple[list[Any], list[Any]]:
    extend, end = [], []
    for table in document.tables:
        head = _cell_text(table.rows[0].cells[0]).strip().casefold()
        if head.startswith("verlängerung"):
            extend.append(table)
        elif head.startswith("beendigung"):
            end.append(table)
    return extend, end


def _goal_dicts(goals: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    converted = []
    for goal in goals:
        current = _text(goal.get("ist_stand"))
        reason = _text(goal.get("grund_text"))
        if reason:
            current = f"{current}\n\nGrund: {reason}" if current else f"Grund: {reason}"
        converted.append(
            {
                "icf_code": _text(goal.get("icf_code")).upper(),
                "zielformulierung": _text(goal.get("zielformulierung")),
                "ist_stand": current,
                "erreicht": goal.get("erreicht"),
                "grund_nichterreichung": goal.get("grund_nichterreichung"),
            }
        )
    return converted


def _fill_new_goals(service: Any, table: Any, rows: list[dict[str, str]]) -> None:
    wanted = max(1, len(rows) + 1)
    while len(table.rows) < wanted:
        table._tbl.append(copy.deepcopy(table.rows[-1]._tr))
    while len(table.rows) > wanted:
        table._tbl.remove(table.rows[-1]._tr)
    for index, row in enumerate(rows, start=1):
        for column, key in enumerate(("icf_code", "kapitel", "zielformulierung", "ist_stand")):
            service.set_cell_text(table, index, column, row.get(key, ""))


def fill_report_template(service: Any, document: Any, report: Mapping[str, Any]) -> None:
    """Fill ``document`` in place from a v2 report; raises ``ReportFillError`` instead of leaving a partial report."""
    master = report.get("stammdaten") if isinstance(report.get("stammdaten"), Mapping) else {}
    recommendation = report.get("empfehlung") if isinstance(report.get("empfehlung"), Mapping) else {}
    closing = report.get("abschluss") if isinstance(report.get("abschluss"), Mapping) else {}
    extend = bool(recommendation.get("verlaengerung"))

    # 1. goal table with code-bound rows, empty rows removed; goals without a row go to the new-goals table
    code_table, new_table, _index = _find_tables(document)
    goals = [goal for goal in report.get("foerderziele") or [] if isinstance(goal, Mapping)]
    new_goals = [goal for goal in report.get("neue_ziele") or [] if isinstance(goal, Mapping)]
    labels: dict[str, str] = {}
    placed: list[dict[str, Any]] = []
    extra: list[dict[str, str]] = []
    if code_table is not None:
        labels = _goal_rows(code_table)
        for goal in _goal_dicts(goals):
            (placed if goal["icf_code"] in labels else extra).append(goal)
        service.fill_icf_placeholders_and_cleanup(code_table, placed, header_rows=1)
        for goal in extra:
            extra_row = {
                "icf_code": goal["icf_code"],
                "kapitel": "",
                "zielformulierung": goal["zielformulierung"],
                "ist_stand": goal["ist_stand"],
            }
            new_goals = [*new_goals, extra_row]
    new_rows = [
        {
            "icf_code": _text(goal.get("icf_code")).upper(),
            "kapitel": _text(goal.get("kapitel")) or labels.get(_text(goal.get("icf_code")).upper(), ""),
            "zielformulierung": _text(goal.get("zielformulierung")),
            "ist_stand": _text(goal.get("ist_stand")),
        }
        for goal in new_goals
    ]
    if new_table is not None:
        _fill_new_goals(service, new_table, new_rows)
    elif new_rows:
        raise ReportFillError("template_new_goal_table_missing")

    # 2. section fields
    values: dict[str, str] = {}
    for key, placeholder in _MASTER_FIELDS.items():
        values[placeholder] = _text(master.get(key))
    values["{{DIAGNOSE_1}}"] = _diagnosis_lines(master.get("diagnosen"))
    values["{{UMFANG}}"] = _text(recommendation.get("umfang"))
    values["{{SONSTIGE_EMPFEHLUNG}}"] = _text(recommendation.get("sonstige_empfehlung"))
    values["{{Empfehlung}}"] = "die Weiterbewilligung" if extend else "die Beendigung"
    values["{{Weiterbewilligung oder Beendigung}}"] = "Weiterbewilligung" if extend else "Beendigung"
    for source, fields in (("bereiche", _AREA_FIELDS), ("umweltfaktoren", _ENVIRONMENT_FIELDS)):
        group = report.get(source) if isinstance(report.get(source), Mapping) else {}
        for key, placeholder in fields.items():
            item = group.get(key) if isinstance(group.get(key), Mapping) else {}
            values[placeholder] = _text(item.get("text")) if item.get("aktiv") is True else ""
    blocks = {
        "{{AKTUELLE_ENTWICKLUNGEN}}": _text(closing.get("aktuelle_entwicklungen")),
        "{{BEDINGUNGSMODELL}}": _text(closing.get("bedingungsmodell")),
        "{{BESONDERE_FAEHIGKEITEN}}": _text(report.get("besondere_faehigkeiten")),
    }
    for placeholder, text in blocks.items():
        if text:
            values[placeholder] = text
        else:
            service.remove_textblock(document, placeholder, remove_paragraph=True)
    service.replace_placeholders(document, values)
    # The template writes this field with blanks inside the braces; the usual spelling is replaced above.
    service.replace_placeholders(document, {"{{ Zeichen Amtschreiben }}": values["{{Zeichen Amtschreiben}}"]})

    # 3. check boxes (only when the template has them; a ticked field without a box is an error)
    tables = list(document.tables)
    for key, label in _THERAPY_LABELS.items():
        _tick(service, tables, label, (master.get("therapieangebot") or {}).get(key) is True)
    for key, label in _NETWORK_LABELS.items():
        _tick(service, tables, label, (master.get("netzwerkarbeit") or {}).get(key) is True)
    reasons = set(recommendation.get("begruendung") or [])
    extend_tables, end_tables = _reason_tables(document)
    for key, label in _EXTEND_REASONS.items():
        _tick(service, extend_tables, label, extend and key in reasons)
    for key, label in _END_REASONS.items():
        _tick(service, end_tables, label, (not extend) and key in reasons)

    # 4. readback: nothing of the supported families may remain, and every goal must stand in its row
    body_text = "\n".join(
        [p.text for p in document.paragraphs] + [_table_text(table) for table in document.tables]
    )
    if _GOAL_PLACEHOLDER.search(body_text) or any(field in body_text for field in _KNOWN_FIELDS):
        raise ReportFillError("template_placeholders_left")
    if code_table is not None:
        filled = _table_text(code_table)
        for goal in placed:
            if goal["zielformulierung"] and goal["zielformulierung"] not in filled:
                raise ReportFillError("rendered_goal_content_changed")
    if new_table is not None and len(new_table.rows) != max(1, len(new_rows) + 1):
        raise ReportFillError("rendered_new_goal_count_changed")
