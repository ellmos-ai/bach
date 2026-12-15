"""Synthetic regression tests for OCR, registry and third-party privacy gaps."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from hub._services.document import anonymizer_service as anonymizer
from hub._services.document.report_workflow_service import ReportWorkflowService


@pytest.fixture
def scan(monkeypatch):
    monkeypatch.setattr(anonymizer, "detect_person_names_ner", lambda text, whitelist=None: [])
    service = anonymizer.DocumentAnonymizer()

    def run(text: str, *, whitelist=()):
        return service.scan_text_for_sensitive_data(text, whitelist=whitelist)

    return service, run


def test_ocr_contact_lines_domains_and_phone_fragments_are_found(scan):
    _service, run = scan
    header = "M u s t e r K l i n i k · Musterstr. 12 · Tel.: 0049 … 31"
    ocr_email = "kontakt @ klin1k . d e"
    found = run(header + "\n" + ocr_email)

    assert header in found["sensitive_lines"]
    assert ocr_email in found["sensitive_lines"]
    assert "0049 … 31" in found["phones"]
    assert ocr_email in found["ocr_emails"]
    domain = "w w w . k l i n i k . d e"
    assert domain in run(domain)["domains"]


def test_repeated_high_punctuation_ocr_signature_is_masked(scan):
    _service, run = scan
    signature = "M·u·s·t·e·r·|·S·t·r·.·12"
    found = run(signature + "\nBerichtstext.\n" + signature)
    assert signature in found["sensitive_lines"]


def test_bank_and_register_labels_are_masked_as_complete_fields(scan):
    _service, run = scan
    lines = [
        "IBAN: DE89 3704 0044 0532 0130 00",
        "BIC: GENODE61XXX",
        "Handelsregister: HRB 12345, Amtsgericht Beispielstadt",
        "Vereinsregister: VR 6789",
        "USt-IdNr.: DE123456789",
        "Steuernummer: 12/345/67890",
        "Kontonummer: 123456789",
        "BLZ: 10020030",
    ]
    found = run("\n".join(lines))
    assert set(lines).issubset(set(found["sensitive_lines"]))


def test_person_dates_are_found_but_report_period_dates_are_not(scan):
    _service, run = scan
    text = (
        "Die Schwester heiratete am 12.05.2010. "
        "Der Bruder wurde am 03.04.2009 geboren. "
        "Berichtszeitraum 01.04.2025 bis 31.03.2026."
    )
    found = run(text)
    assert "12.05.2010" in found["person_dates"]
    assert "03.04.2009" in found["person_dates"]
    assert "01.04.2025" not in found["person_dates"]
    assert "31.03.2026" not in found["person_dates"]


def test_ages_are_found_at_month_precision(scan):
    _service, run = scan
    found = run("3;7 Jahre, 43 Monate und im Alter von 3 Jahren und 7 Monaten")
    assert "3;7 Jahre" in found["ages"]
    assert "43 Monate" in found["ages"]
    assert "3 Jahren und 7 Monaten" in found["ages"]
    assert not run("Der Termin findet in 3 Monaten statt.")["ages"]


def test_hgvs_chromosome_and_karyotype_notation_are_found(scan):
    _service, run = scan
    found = run("SCN1A c.123A>G, p.Arg12His, 15q11.2, 46,XY,del(15)(q11q13)")
    values = found["genetics"]
    assert "c.123A>G" in values
    assert "p.Arg12His" in values
    assert "15q11.2" in values
    assert any(value.startswith("46,XY") for value in values)
    assert "SCN1A c.123A>G" in values
    for notation in (
        "SCN1A c.123 A>G",
        "BRCA1 c.5266 dupC",
        "TP53 p.175",
        "DMD c.(123_456)del",
    ):
        assert notation in run(notation)["genetics"]
    assert not run("siehe p. 12")["genetics"]


def test_parent_profession_requires_family_context(scan):
    _service, run = scan
    found = run("Der Vater arbeitet als Sozialpädagoge. Die Lehrerin berichtet.")
    assert "Sozialpädagoge" in found["parent_professions"]
    assert "Lehrerin" not in found["parent_professions"]


def test_family_health_is_found_and_whitelist_and_report_terms_stay_out(scan):
    _service, run = scan
    found = run(
        "Die Mutter leidet an einer erblichen Stoffwechselerkrankung. "
        "ICF d7200, § 35 SGB VIII, Berichtszeitraum 2025–2026.",
        whitelist=["Sandra Behrend"],
    )
    assert found["family_health"] == [
        "Die Mutter leidet an einer erblichen Stoffwechselerkrankung."
    ]
    assert not found["person_dates"]
    assert not found["ages"]
    assert not found["genetics"]


def test_whitelisted_official_contact_line_is_not_whole_line_masked(scan):
    _service, run = scan
    line = "Sachbearbeiterin Sandra Behrend · Tel.: 030/123456"
    found = run(line, whitelist=["Sandra Behrend"])
    assert line not in found["sensitive_lines"]
    assert "030/123456" in found["phones"]


def test_whitelist_matches_only_exact_words_and_preserves_only_that_span(scan):
    _service, run = scan
    line = "Amtmann GmbH · Handelsregister HRB 12345"
    found = run(line, whitelist=["Amt"])
    assert line in found["sensitive_lines"]


def test_excel_neighbor_cells_pair_labels_and_anonymize_person_date(tmp_path, scan):
    service, _run = scan
    path = tmp_path / "synthetische-registerdaten.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Handelsregister", "HRB 98765"])
    ws.append(["Geburtsdatum Bruder", datetime(2009, 4, 3)])
    wb.save(path)

    extracted = service.extract_text_from_file(str(path))
    assert "\nHRB 98765\n" in extracted
    assert "Handelsregister : HRB 98765" in extracted

    scanned = service.scan_files_for_sensitive_data([path])
    assert "HRB 98765" in scanned["ids"]
    assert "2009-04-03" in scanned["person_dates"]
    profile = service.create_profile("Lena Beispiel", "15.03.2016", scanned_data=scanned)
    assert "HRB 98765" in profile.mappings["misc"]
    assert "2009-04-03" in profile.mappings["sensitive"]

    success, count = service.anonymize_file(str(path), profile)
    assert success and count > 0
    result = openpyxl.load_workbook(path, data_only=True)
    assert result.active["B1"].value != "HRB 98765"
    assert result.active["B2"].value == profile.mappings["sensitive"]["2009-04-03"]
    result.close()


def test_excel_postscan_rejects_unmapped_residual(tmp_path, monkeypatch):
    profile = anonymizer.AnonymProfile(
        client_id="K_TEST",
        tarnname="Lena Beispiel",
        fake_geburtsdatum="15.03.2016",
        mappings={"misc": {"PrivateValue": "[KENNUNG_001_ANON]"}},
    )
    path = tmp_path / "synthetische-restprobe.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "PrivateValue"
    wb.save(path)
    service = anonymizer.DocumentAnonymizer()

    def residual_scan(_text, **_kwargs):
        return {"ids": ["unmapped synthetic identifier"]}

    monkeypatch.setattr(service, "scan_text_for_sensitive_data", residual_scan)
    success, _count = service._anonymize_excel(path, profile)
    assert not success


def test_temp_profile_maps_new_categories_from_all_files_independent_of_order(tmp_path, monkeypatch):
    monkeypatch.setattr(anonymizer, "detect_person_names_ner", lambda text, whitelist=None: [])
    monkeypatch.setattr(anonymizer, "ner_ready", lambda: (True, ""))
    scan_dir = tmp_path / "synthetic-input"
    scan_dir.mkdir()
    first = scan_dir / "01-synthetisch.txt"
    second = scan_dir / "02-synthetisch.txt"
    first.write_text(
        "IBAN: DE89 3704 0044 0532 0130 00\n"
        "Die Mutter leidet an Diabetes. Der Vater arbeitet als Sozialpädagoge.",
        encoding="utf-8",
    )
    second.write_text(
        "Die Schwester heiratete am 12.05.2010. 43 Monate. "
        "SCN1A c.123 A>G. Tel.: 0049 … 31\n"
        "w w w . klinik . d e\nkontakt @ klin1k . d e",
        encoding="utf-8",
    )

    scanner = anonymizer.DocumentAnonymizer()
    forward = scanner.scan_files_for_sensitive_data([first, second])
    reverse = scanner.scan_files_for_sensitive_data([second, first])
    assert forward == reverse

    workflow = ReportWorkflowService(base_path=tmp_path)
    session = workflow.start_session()
    profile = workflow.create_temp_profile(
        session, "Lena Beispiel", "15.03.2016", scan_folder=scan_dir
    )
    expected = (
        "DE89 3704 0044 0532 0130 00",
        "12.05.2010",
        "43 Monate",
        "SCN1A c.123 A>G",
        "Sozialpädagoge",
        "Die Mutter leidet an Diabetes.",
        "0049 … 31",
        "w w w . klinik . d e",
        "kontakt @ klin1k . d e",
    )
    mappings = profile.get_all_mappings()
    for value in expected:
        assert value in mappings
        assert value in profile.identity_terms


def test_anonymize_folder_enriches_profile_before_first_output(tmp_path, monkeypatch):
    monkeypatch.setattr(anonymizer, "detect_person_names_ner", lambda text, whitelist=None: [])
    source = tmp_path / "raw"
    source.mkdir()
    (source / "01-register.txt").write_text("Handelsregister: HRB 98765", encoding="utf-8")
    (source / "02-bank.txt").write_text("IBAN: DE89 3704 0044 0532 0130 00", encoding="utf-8")
    destination = tmp_path / "anonymized"
    profile = anonymizer.AnonymProfile(
        client_id="K_TEST",
        tarnname="Lena Beispiel",
        fake_geburtsdatum="15.03.2016",
        mappings={"names": {}, "dates": {}, "addresses": {}, "phones": {}, "emails": {}, "misc": {}},
    )
    service = anonymizer.DocumentAnonymizer()
    original_anonymize = service.anonymize_file_with_output
    observed = []

    def check_before_output(filepath, target_profile):
        observed.append(set(target_profile.mappings.get("misc", {})))
        return original_anonymize(filepath, target_profile)

    monkeypatch.setattr(service, "anonymize_file_with_output", check_before_output)
    monkeypatch.setattr(anonymizer, "get_key_path", lambda _client_id: tmp_path / "key.enc")
    monkeypatch.setattr(anonymizer, "encrypt_key_file", lambda *_args: None)

    result = service.anonymize_folder(str(source), profile, "synthetic-password", str(destination))

    assert result.anonymized_files == 2
    assert observed
    assert all("HRB 98765" in keys for keys in observed)
    assert all("DE89 3704 0044 0532 0130 00" in keys for keys in observed)
    assert "HRB 98765" not in (destination / "01-register.txt").read_text(encoding="utf-8")
    assert "DE89 3704 0044 0532 0130 00" not in (destination / "02-bank.txt").read_text(encoding="utf-8")


def test_new_replacements_roundtrip_through_deanonymizer(tmp_path, scan):
    service, run = scan
    original = (
        "Kontakt: Tel.: 0049 … 31; kontakt @ klin1k . d e\n"
        "IBAN: DE89 3704 0044 0532 0130 00\n"
        "Die Schwester heiratete am 12.05.2010; der Bruder ist 43 Monate alt.\n"
        "SCN1A c.123A>G und p.Arg12His, 15q11.2, 46,XY.\n"
        "Der Vater arbeitet als Sozialpädagoge. Die Mutter leidet an Diabetes."
    )
    scanned = run(original)
    profile = service.create_profile(
        "Kaya Beispiel", "01.01.2012", scanned_data=scanned
    )
    path = tmp_path / "synthetischer-bericht.txt"
    path.write_text(original, encoding="utf-8")

    success, count = service.anonymize_file(str(path), profile)
    assert success and count > 0
    anonymized = path.read_text(encoding="utf-8")
    for private_value in (
        "0049 … 31", "kontakt @ klin1k . d e", "DE89 3704 0044 0532 0130 00",
        "12.05.2010", "43 Monate", "c.123A>G", "p.Arg12His", "15q11.2",
        "46,XY", "Sozialpädagoge", "Mutter leidet an Diabetes",
    ):
        assert private_value not in anonymized
    assert "3–4 Jahre [ALTER_" in anonymized

    success, _count = anonymizer.DocumentDeanonymizer().deanonymize_file(str(path), profile)
    assert success
    assert path.read_text(encoding="utf-8") == original

