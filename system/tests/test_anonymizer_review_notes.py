# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Feste, erfundene Trefferliste: Treffer wird ersetzt und zurückgetauscht, der Rest steht in den Hinweisen."""

import sys
from pathlib import Path
from types import SimpleNamespace

SYSTEM_ROOT = Path(__file__).parent.parent
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from hub._services.document import anonymizer_service as an
from hub._services.document.report_workflow_service import ReportWorkflowService, WorkflowSession

HIT = "Tovelin Brackwede"
UNSURE = "Quellmar"


def _fixed_hits(text, whitelist=None, **kwargs):
    if UNSURE in text and kwargs.get("rejected") is not None:
        kwargs["rejected"].add(UNSURE)
    return [HIT] if HIT in text else []


def test_hit_is_replaced_restored_and_unsure_word_is_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(an, "ner_ready", lambda: (True, ""))
    monkeypatch.setattr(an, "detect_person_names_ner", _fixed_hits)
    akte = tmp_path / "data_roh" / "Mustermann, Max"
    akte.mkdir(parents=True)
    (akte / "Protokoll_1.txt").write_text(
        f"Max spielte mit {HIT}. Am Nachmittag kam {UNSURE} dazu.\n", encoding="utf-8")
    service = ReportWorkflowService(base_path=tmp_path)
    session = service.start_session()
    # ohne scan_folder: der Treffer kommt erst beim Anonymisieren der einzelnen Datei dazu
    profile = service.create_temp_profile(session, client_name="Max Mustermann", geburtsdatum="15.03.2016")

    service.anonymize_to_bundles(session)
    bundle = service.extract_bundle_text(session)
    sent = bundle.core_text + (bundle.stufe2_text or "")

    assert HIT not in sent and "Mustermann" not in sent
    fake = profile.get_all_mappings()[HIT]  # im Sitzungsprofil, also auch im Rücktausch
    assert fake in sent
    assert service._deanonymize_json({"text": f"{fake} war dabei."}, profile) == {"text": f"{HIT} war dabei."}
    assert any(UNSURE in note and "Protokoll_1.txt" in note for note in session.notes), session.notes
    assert not any(UNSURE in warning for warning in session.warnings)


def test_likely_names_come_first_across_files():
    def entry(word, likely):
        return SimpleNamespace(word=word, likely=likely, location="Absatz 1", reason="unsicher", count=1)

    session = WorkflowSession(session_id="notes")
    for filename, word, likely in (("a.txt", "Regenbogen", False), ("b.txt", UNSURE, True)):
        ReportWorkflowService._report_review(
            session, SimpleNamespace(review_list=[entry(word, likely)]), filename)

    assert [note.split(":")[0] for note in session.notes] == ["Wahrscheinlich Name", "Vermutlich Wort"]
