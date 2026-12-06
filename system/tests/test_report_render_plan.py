"""Generic render plan executor; neutral mini template, neutral names, no domain content."""

from __future__ import annotations

import copy
import hashlib

import pytest
from docx import Document

from hub._services.document.report_render_plan import (
    RENDER_PLAN_SCHEMA,
    RenderPlanError,
    execute_render_plan,
    validate_plan,
)
from hub._services.document.word_template_service import WordTemplateService

BOX_ON, BOX_OFF = "☒", "☐"


def _table(document, rows):
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            table.cell(r, c).text = text
    return table


def _template(*, stray=None, second_option="Option Two"):
    document = Document()
    for text in ("Title {{TITLE}}", "Owner: {{OWNER}}", "{{BLOCK_A}}", "{{BLOCK_B}}", "Note: {{NOTE}}"):
        document.add_paragraph(text)
    if stray:
        document.add_paragraph(stray)
    _table(document, [[f"{BOX_OFF} Option One", f"{BOX_OFF} {second_option}"]])
    _table(document, [["Group X", ""], [f"{BOX_OFF} Shared", f"{BOX_OFF} Own X"]])
    _table(document, [["Group Y", ""], [f"{BOX_OFF} Shared", f"{BOX_OFF} Own Y"]])
    _table(
        document,
        [
            ["Code", "Label", "One", "Two"],
            ["A1", "First", "{A1-One}", "{A1-Two}"],
            ["B2", "Second", "{B2-One}", "{B2-Two}"],
            ["C3", "Third", "{C3-One}", "{C3-Two}"],
        ],
    )
    _table(document, [["Code", "Label", "One", "Two"], ["", "", "", ""], ["", "", "", ""], ["", "", "", ""]])
    return document


PLAN = {
    "placeholders": {"{{TITLE}}": "Fictional title", "{{OWNER}}": "Owner\nsecond line", "{{BLOCK_A}}": "Block A text", "{{NOTE}}": ""},
    "remove": ["{{BLOCK_B}}"],
    "rows": {"a1": {"One": "first one", "Two": "first two"}, "C3": {"One": "third one", "Two": "third two"}},
    "checkboxes": [
        {"label": "Option One", "checked": True},
        {"label": "Option Two", "checked": False},
        {"label": "Shared", "checked": True, "scope": "Group X"},
        {"label": "Shared", "checked": False, "scope": "Group Y"},
        {"label": "Own Y", "checked": True, "scope": "Group Y"},
    ],
    "table_rows": [{"after_table_with": "{A1-One}", "rows": [["N1", "Label n1", "goal n1", "state n1"], ["N2", "", "goal n2", "state n2"]]}],
    "append_rows": [{"table_with": "{A1-One}", "rows": [["D4", "extra", "extra one", "extra two"]]}],
    "must_not_contain": ["{{", "-One}", "-Two}"],
}


def _run(plan=None, **template_kwargs):
    document = _template(**template_kwargs)
    execute_render_plan(WordTemplateService(), document, copy.deepcopy(PLAN if plan is None else plan))
    return document


def _rows(table):
    return [[cell.text for cell in row.cells] for row in table.rows]


def _text(document):
    return "\n".join([p.text for p in document.paragraphs] + [c.text for t in document.tables for r in t.rows for c in r.cells])


def test_markers_values_and_removed_blocks():
    document = _run()
    texts = [p.text for p in document.paragraphs]
    assert "Title Fictional title" in texts and "Owner: Owner\nsecond line" in texts and "Block A text" in texts
    assert "Note: " in texts
    assert not any("BLOCK_B" in t for t in texts) and len(texts) == 4, "the paragraph of a removed marker is gone"


def test_code_rows_are_filled_case_insensitively_and_unfilled_rows_are_removed():
    rows = _rows(_run().tables[3])
    assert rows == [
        ["Code", "Label", "One", "Two"],
        ["A1", "First", "first one", "first two"],
        ["C3", "Third", "third one", "third two"],
        ["D4", "extra", "extra one", "extra two"],
    ], "B2 has no values and goes; the appended row is last"


def test_checkboxes_are_scoped_to_the_table_they_belong_to():
    document = _run()
    assert _rows(document.tables[0])[0] == [f"{BOX_ON} Option One", f"{BOX_OFF} Option Two"]
    assert _rows(document.tables[1])[1] == [f"{BOX_ON} Shared", f"{BOX_OFF} Own X"]
    assert _rows(document.tables[2])[1] == [f"{BOX_OFF} Shared", f"{BOX_ON} Own Y"]


def test_the_table_after_the_anchor_table_is_resized_and_cells_not_named_are_cleared():
    rows = _rows(_run().tables[4])
    assert rows == [["Code", "Label", "One", "Two"], ["N1", "Label n1", "goal n1", "state n1"], ["N2", "", "goal n2", "state n2"]]


def test_a_table_without_data_keeps_only_its_header():
    plan = copy.deepcopy(PLAN)
    plan["table_rows"][0]["rows"] = []
    assert _rows(_run(plan).tables[4]) == [["Code", "Label", "One", "Two"]]


def test_a_ticked_box_without_its_label_stops_the_plan_an_unticked_one_does_not():
    with pytest.raises(RenderPlanError, match="template_checkbox_label_missing"):
        _run(second_option="Other", plan={"checkboxes": [{"label": "Option Two", "checked": True}]})
    assert _run(second_option="Other", plan={"checkboxes": [{"label": "Option Two", "checked": False}]}) is not None


@pytest.mark.parametrize("stray", ["{A1-One}", "{{OTHER}}", "{Z9-Zed}"])
def test_a_leftover_marker_stops_the_plan(stray):
    plan = copy.deepcopy(PLAN)
    with pytest.raises(RenderPlanError, match="template_placeholders_left"):
        execute_render_plan(WordTemplateService(), _template(stray=stray), plan)


def test_a_missing_anchor_or_too_few_columns_stops_the_plan():
    plan = copy.deepcopy(PLAN)
    plan["table_rows"][0]["after_table_with"] = "nowhere"
    with pytest.raises(RenderPlanError, match="template_anchor_missing"):
        _run(plan)
    plan = copy.deepcopy(PLAN)
    plan["append_rows"][0]["rows"] = [["1", "2", "3", "4", "5"]]
    with pytest.raises(RenderPlanError, match="template_table_columns_missing"):
        _run(plan)


@pytest.mark.parametrize(
    "bad",
    [
        {"unknown": 1},
        {"placeholders": {"{{A}}": 1}},
        {"placeholders": []},
        {"rows": {"not a code": {"One": "x"}}},
        {"rows": {"A1": ["One"]}},
        {"checkboxes": [{"label": "x", "checked": "yes"}]},
        {"checkboxes": [{"label": "x", "checked": True, "extra": 1}]},
        {"remove": [1]},
        {"remove": ["{{A}}"], "placeholders": {"{{A}}": "x"}},
        {"table_rows": [{"after_table_with": "x"}]},
        {"table_rows": [{"after_table_with": "x", "rows": [[]]}]},
        {"append_rows": [{"table_with": "x", "rows": "no"}]},
        {"must_not_contain": "no"},
        # an empty or blank marker is a substring of every text: it must stop the plan, never match the whole document
        {"placeholders": {"": "X"}},
        {"placeholders": {"   ": "X"}},
        {"rows": {"A1": {"": "x"}}},
        {"checkboxes": [{"label": "", "checked": True}]},
        {"remove": [""]},
        {"remove": [" "]},
        {"table_rows": [{"after_table_with": "", "rows": [["1", "2"]]}]},
        {"append_rows": [{"table_with": "", "rows": [["1", "2"]]}]},
        {"must_not_contain": [""]},
        [],
        None,
    ],
)
def test_a_malformed_plan_is_refused_before_anything_changes(bad):
    document = _template()
    before = _text(document)
    with pytest.raises(RenderPlanError, match="render_plan_invalid"):
        execute_render_plan(WordTemplateService(), document, bad)
    assert _text(document) == before


def test_an_empty_plan_removes_the_code_bound_rows_and_the_leftover_check_then_fires_on_markers():
    document = _template()
    execute_render_plan(WordTemplateService(), document, {})
    assert len(document.tables[3].rows) == 1, "no goal values: every code-bound row goes"


def test_the_plan_is_not_changed_by_the_run():
    plan = copy.deepcopy(PLAN)
    snapshot = copy.deepcopy(plan)
    execute_render_plan(WordTemplateService(), _template(), plan)
    assert plan == snapshot
    assert validate_plan(plan)["rows"].keys() == {"A1", "C3"}


@pytest.mark.asyncio
async def test_render_draft_executes_a_plan_and_keeps_the_flat_behaviour_for_other_schemas(tmp_path):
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
    big = copy.deepcopy(PLAN)
    big["placeholders"].update({f"{{{{X{i}}}}}": "v" for i in range(700)})  # more than the flat limit of 512 placeholders
    result = await port.render_draft(RENDER_PLAN_SCHEMA, big, "template_a", "template_revision_1", run_id="run_1")
    assert result == {"artifact_ref": "artifact_1", "template_revision": "template_revision_1"}
    out = tmp_path / "out.docx"
    out.write_bytes(stored["last"])
    assert "Fictional title" in _text(Document(out))

    stored.clear()
    other = await port.render_draft("some.other.schema", {"TITLE": "Flat"}, "template_a", "template_revision_1", run_id="run_2")
    assert other["artifact_ref"] == "artifact_1"
    out.write_bytes(stored["last"])
    assert "{A1-One}" in _text(Document(out)), "other schemas keep the flat behaviour"

    stored.clear()
    broken = copy.deepcopy(PLAN)
    broken["remove"] = []
    broken["must_not_contain"] = ["Block A text"]
    with pytest.raises(ReportHostPortError) as info:
        await port.render_draft(RENDER_PLAN_SCHEMA, broken, "template_a", "template_revision_1", run_id="run_3")
    assert info.value.reason_code == "host_port_unavailable" and not stored, "no artifact for a refused plan"
