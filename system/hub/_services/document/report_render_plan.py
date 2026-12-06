# BACH Adapter: report render plan (generic DOCX template operations)
"""Generic render plan for a DOCX report template.

The caller (a report provider) turns its own report into a *render plan*: markers, values and operations only. This module
carries out the plan with the primitives of ``WordTemplateService`` and knows nothing about a particular template, field name,
label or code list. Nothing is written for a plan that cannot be carried out completely: every problem is a ``RenderPlanError``
with a reason code (never content), and the caller discards the document.

Plan (schema ``report.render-plan.v1``), every key optional::

    {
      "placeholders":     {"{{MARKER}}": "text", ...},            # replaced everywhere (body, tables, headers)
      "rows":             {"A12": {"Field": "text", ...}, ...},   # rows holding {A12-Field}; rows left unfilled are removed
      "checkboxes":       [{"label": "text", "checked": true, "scope": "first cell starts with"}],
      "remove":           ["{{MARKER}}"],                          # paragraph that holds the marker is removed
      "table_rows":       [{"after_table_with": "text", "rows": [["c1", "c2"], ...]}],
      "append_rows":      [{"table_with": "text", "rows": [["c1", "c2"], ...]}],
      "must_not_contain": ["text", ...]                            # none of them may be left in the document
    }

``table_rows`` resizes the table that follows the first table containing the marker to the header row plus the given rows
(a table without data rows keeps only its header) and fills the cells. ``append_rows`` adds rows at the end of the table that
contains the marker. Markers are found in the template as it was delivered, before any other operation.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Any

from .word_template_service import _get_full_text, _replace_in_paragraph

RENDER_PLAN_SCHEMA = "report.render-plan.v1"

_KEYS = {"placeholders", "rows", "checkboxes", "remove", "table_rows", "append_rows", "must_not_contain"}
_ROW_PLACEHOLDER = re.compile(r"\{([A-Za-z][0-9]{1,5})-([A-Za-z0-9_]{1,32})\}")
_MAX_ITEMS = 4000
_MAX_TEXT = 400_000


class RenderPlanError(ValueError):
    """The plan is malformed or the template cannot take it; ``args[0]`` is a reason code, never content."""


def _check_text(value: Any, code: str) -> str:
    if not isinstance(value, str) or len(value) > _MAX_TEXT:
        raise RenderPlanError(code)
    return value


def _check_marker(value: Any, code: str) -> str:
    """A marker, anchor or label: an empty one is a substring of every text and would match the whole document."""
    text = _check_text(value, code)
    if not text.strip():
        raise RenderPlanError(code)
    return text


def _check_rows(value: Any, code: str) -> list[list[str]]:
    if not isinstance(value, list) or len(value) > _MAX_ITEMS:
        raise RenderPlanError(code)
    rows = []
    for row in value:
        if not isinstance(row, list) or not row or len(row) > 32:
            raise RenderPlanError(code)
        rows.append([_check_text(cell, code) for cell in row])
    return rows


def validate_plan(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, Mapping) or set(plan) - _KEYS:
        raise RenderPlanError("render_plan_invalid")
    out: dict[str, Any] = {}
    placeholders = plan.get("placeholders", {})
    if not isinstance(placeholders, Mapping) or len(placeholders) > _MAX_ITEMS:
        raise RenderPlanError("render_plan_invalid")
    out["placeholders"] = {_check_marker(k, "render_plan_invalid"): _check_text(v, "render_plan_invalid") for k, v in placeholders.items()}
    rows = plan.get("rows", {})
    if not isinstance(rows, Mapping) or len(rows) > _MAX_ITEMS:
        raise RenderPlanError("render_plan_invalid")
    out["rows"] = {}
    for code, fields in rows.items():
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z][0-9]{1,5}", code) or not isinstance(fields, Mapping):
            raise RenderPlanError("render_plan_invalid")
        out["rows"][code.upper()] = {
            _check_marker(k, "render_plan_invalid"): _check_text(v, "render_plan_invalid") for k, v in fields.items()
        }
    boxes = plan.get("checkboxes", [])
    if not isinstance(boxes, list) or len(boxes) > _MAX_ITEMS:
        raise RenderPlanError("render_plan_invalid")
    out["checkboxes"] = []
    for box in boxes:
        if not isinstance(box, Mapping) or set(box) - {"label", "checked", "scope"} or type(box.get("checked")) is not bool:
            raise RenderPlanError("render_plan_invalid")
        out["checkboxes"].append(
            {
                "label": _check_marker(box.get("label"), "render_plan_invalid"),
                "checked": box["checked"],
                "scope": _check_text(box.get("scope", ""), "render_plan_invalid"),
            }
        )
    remove = plan.get("remove", [])
    if not isinstance(remove, list) or len(remove) > _MAX_ITEMS:
        raise RenderPlanError("render_plan_invalid")
    out["remove"] = [_check_marker(item, "render_plan_invalid") for item in remove]
    if set(out["remove"]) & set(out["placeholders"]):
        raise RenderPlanError("render_plan_invalid")
    for key, anchor in (("table_rows", "after_table_with"), ("append_rows", "table_with")):
        items = plan.get(key, [])
        if not isinstance(items, list) or len(items) > 64:
            raise RenderPlanError("render_plan_invalid")
        out[key] = []
        for item in items:
            if not isinstance(item, Mapping) or set(item) != {anchor, "rows"}:
                raise RenderPlanError("render_plan_invalid")
            out[key].append({anchor: _check_marker(item[anchor], "render_plan_invalid"), "rows": _check_rows(item["rows"], "render_plan_invalid")})
    must = plan.get("must_not_contain", [])
    if not isinstance(must, list) or len(must) > _MAX_ITEMS:
        raise RenderPlanError("render_plan_invalid")
    out["must_not_contain"] = [_check_marker(item, "render_plan_invalid") for item in must]
    return out


def _cell_text(cell: Any) -> str:
    return "\n".join(paragraph.text for paragraph in cell.paragraphs)


def _table_text(table: Any) -> str:
    return "\n".join(_cell_text(cell) for row in table.rows for cell in row.cells)


def _document_text(document: Any) -> str:
    parts = [paragraph.text for paragraph in document.paragraphs]
    parts.extend(_table_text(table) for table in document.tables)
    for section in document.sections:
        parts.extend(paragraph.text for paragraph in section.header.paragraphs)
        parts.extend(paragraph.text for paragraph in section.footer.paragraphs)
    return "\n".join(parts)


def _find_table(tables: list[Any], marker: str) -> int:
    for index, table in enumerate(tables):
        if marker in _table_text(table):
            return index
    raise RenderPlanError("template_anchor_missing")


def _fill_rows(document: Any, rows: dict[str, dict[str, str]]) -> None:
    """Fill ``{CODE-Field}`` placeholders from ``rows``; a row with any placeholder left unfilled is removed."""
    for table in document.tables:
        doomed = []
        for row in table.rows:
            unfilled = False
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    for match in _ROW_PLACEHOLDER.finditer(_get_full_text(paragraph)):
                        code, field = match.group(1).upper(), match.group(2)
                        if code in rows and field in rows[code]:
                            _replace_in_paragraph(paragraph, match.group(0), rows[code][field])
                        else:
                            unfilled = True
            if unfilled:
                doomed.append(row)
        for row in reversed(doomed):
            table._tbl.remove(row._tr)


def _set_cells(service: Any, table: Any, row_index: int, cells: list[str]) -> None:
    width = len(table.rows[row_index].cells)
    if len(cells) > width:
        raise RenderPlanError("template_table_columns_missing")
    for column in range(width):  # cells the plan does not name are cleared (the row may be a copy of a filled one)
        service.set_cell_text(table, row_index, column, cells[column] if column < len(cells) else "")


def _tick(service: Any, tables: list[Any], box: Mapping[str, Any]) -> None:
    scope = box["scope"].casefold()
    chosen = [t for t in tables if not scope or _cell_text(t.rows[0].cells[0]).strip().casefold().startswith(scope)]

    class _Scope:
        pass

    holder = _Scope()
    holder.tables = chosen
    changed = service.set_checkbox(holder, box["label"], box["checked"])
    if box["checked"] and changed < 1:
        raise RenderPlanError("template_checkbox_label_missing")


def execute_render_plan(service: Any, document: Any, plan: Any) -> None:
    """Carry out ``plan`` on ``document`` in place; raises ``RenderPlanError`` instead of leaving a partial result."""
    plan = validate_plan(plan)
    tables = list(document.tables)
    # Anchors are resolved on the template as delivered: filling the rows removes the markers they are found by.
    resized = [(_find_table(tables, item["after_table_with"]) + 1, item["rows"]) for item in plan["table_rows"]]
    appended = [(_find_table(tables, item["table_with"]), item["rows"]) for item in plan["append_rows"]]
    for index, _rows in resized:
        if index >= len(tables):
            raise RenderPlanError("template_anchor_missing")

    if plan["rows"] or any(_ROW_PLACEHOLDER.search(_table_text(t)) for t in tables):
        _fill_rows(document, plan["rows"])
    for marker in plan["remove"]:
        service.remove_textblock(document, marker, remove_paragraph=True)
    if plan["placeholders"]:
        service.replace_placeholders(document, plan["placeholders"])
    for box in plan["checkboxes"]:
        _tick(service, tables, box)
    for index, data in resized:
        table = tables[index]
        wanted = max(1, len(data) + 1)
        while len(table.rows) < wanted:
            table._tbl.append(copy.deepcopy(table.rows[-1]._tr))
        while len(table.rows) > wanted:
            table._tbl.remove(table.rows[-1]._tr)
        for offset, cells in enumerate(data, start=1):
            _set_cells(service, table, offset, cells)
    for index, data in appended:
        table = tables[index]
        for cells in data:
            table._tbl.append(copy.deepcopy(table.rows[-1]._tr))
            _set_cells(service, table, len(table.rows) - 1, cells)

    text = _document_text(document)
    if _ROW_PLACEHOLDER.search(text):
        raise RenderPlanError("template_placeholders_left")
    if any(marker in text for marker in plan["must_not_contain"]):
        raise RenderPlanError("template_placeholders_left")
    for index, data in resized:
        table = tables[index]
        if len(table.rows) != max(1, len(data) + 1):
            raise RenderPlanError("rendered_row_count_changed")
