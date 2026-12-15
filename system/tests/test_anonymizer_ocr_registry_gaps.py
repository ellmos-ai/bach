"""Synthetic regression tests for OCR, registry and third-party privacy gaps."""
from __future__ import annotations

import sys
import time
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


def test_phone_fragment_labels_include_telefonnr_and_private_tel(scan):
    _service, run = scan
    found = run("Telefonnr.: 030 123456; Tel. privat: 0049 … 31")
    assert "030 123456" in found["phones"]
    assert "0049 … 31" in found["phones"]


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
    assert {"HRB 12345", "VR 6789"}.issubset(set(found["ids"]))
    assert "Das Amtsgericht hat die Vormundschaft geregelt." not in found["sensitive_lines"]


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
    found = run("im Alter von 3;7 Jahren, das Kind ist 43 Monate alt und Lebensalter 5;2")
    assert "3;7 Jahren" in found["ages"]
    assert "43 Monate" in found["ages"]
    assert "5;2" in found["ages"]
    assert not run("Berichtszeitraum: 12 Monate; alle 6 Monate; Termin in 3 Monaten.")["ages"]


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
    assert any("Sozialpädagoge" in value for value in found["parent_professions"])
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


def test_family_health_open_relation_patterns_keep_the_surrounding_sentence(scan):
    service, run = scan
    cases = (
        "Großmutter mütterlicherseits: Chorea Huntington",
        "Der Onkel hat ADHS",
        "Bei der Tante wurde Autismus diagnostiziert",
        "Großvater litt an Depression",
    )
    for text in cases:
        found = run(text)
        assert found["family_health"] == [text]
        profile = service.create_profile("Lena Beispiel", "15.03.2016", scanned_data=found)
        mapping = profile.mappings["sensitive"][text]
        assert "[FAMILIENANAMNESE_" in mapping
        assert mapping.replace(mapping[mapping.index("[FAMILIENANAMNESE_"):mapping.index("]") + 1], "") == text.replace(
            next(pattern.search(text).group("value") for pattern in anonymizer._FAMILY_HEALTH_VALUE_PATTERNS
                 if pattern.search(text)), ""
        )


def test_whitelisted_official_contact_line_is_not_whole_line_masked(scan):
    _service, run = scan
    line = "Sachbearbeiterin Sandra Behrend · Tel.: 030/123456"
    found = run(line, whitelist=["Sandra Behrend"])
    assert line not in found["sensitive_lines"]
    assert "030/123456" in found["phones"]


def test_registry_words_and_repeated_markdown_headers_are_not_contact_lines(scan):
    _service, run = scan
    text = (
        "Das Amtsgericht hat die Vormundschaft geregelt.\n"
        "In der Ergotherapie steht die VR-Brille bereit.\n"
        "| Name | Geburtsdatum | Anschrift | Telefonnummer |\n"
        "| Name | Geburtsdatum | Anschrift | Telefonnummer |"
    )
    found = run(text)
    assert not found["sensitive_lines"]
    assert not found["ids"]


def test_register_codes_are_found_without_masking_the_label(scan):
    _service, run = scan
    found = run("Handelsregister: HRB 12345, Amtsgericht Beispielstadt; Vereinsregister VR 6789")
    assert {"HRB 12345", "VR 6789"}.issubset(set(found["ids"]))
    assert not found["sensitive_lines"]


def test_date_fragments_without_full_calendar_date_are_not_person_dates(scan):
    _service, run = scan
    found = run("Die Schwester hat Geburtstag am 2-3, 7.5 und 31.02.2010.")
    assert not found["person_dates"]


def test_age_context_supports_decimal_years_and_bare_lifespan_value(scan):
    _service, run = scan
    found = run("Lebensalter 3,7 Jahre; mit 4;2 Jahren.")
    assert {"3,7 Jahre", "4;2 Jahren"}.issubset(set(found["ages"]))


def test_each_original_age_gets_its_own_placeholder(scan):
    service, run = scan
    found = run("im Alter von 43 Monaten und mit 5;2 Jahren")
    profile = service.create_profile("Lena Beispiel", "15.03.2016", scanned_data=found)
    age_values = [profile.mappings["sensitive"][value] for value in found["ages"]]
    placeholders = [value.rsplit(" ", 1)[-1] for value in age_values]
    assert len(age_values) == 2
    assert len(set(placeholders)) == 2


def test_profession_patterns_are_contextual_and_replace_only_the_job(tmp_path, scan):
    service, _run = scan
    original = (
        "Vater ist Schreiner. Die Mutter ist Lehrerin. Beruf der Mutter: Bäckerin. "
        "Die Erzieherin der Kita berichtet über den Termin."
    )
    scanned = service.scan_text_for_sensitive_data(original)
    assert len(scanned["parent_professions"]) == 3
    profile = service.create_profile("Lena Beispiel", "15.03.2016", scanned_data=scanned)
    path = tmp_path / "synthetische-berufe.txt"
    path.write_text(original, encoding="utf-8")

    success, count = service.anonymize_file(str(path), profile)
    masked = path.read_text(encoding="utf-8")
    assert success and count >= 3
    assert all(word not in masked for word in ("Schreiner", "Lehrerin", "Bäckerin"))
    assert "Die Erzieherin der Kita berichtet über den Termin." in masked
    assert "Vater ist [BERUF_ANGEHOERIGE_" in masked


def test_whitelisted_institution_and_generic_institution_words_survive(tmp_path, scan):
    service, run = scan
    text = "Sonnenschule Musterdorf berichtet. Grundschule und Kinderklinik bleiben Gattungswörter."
    found = run(text, whitelist=["Sonnenschule Musterdorf"])
    assert "Sonnenschule Musterdorf" not in found["institutions"]
    assert "Grundschule" not in found["institutions"]
    assert "Kinderklinik" not in found["institutions"]
    profile = service.create_profile("Lena Beispiel", "15.03.2016", whitelist=["Sonnenschule Musterdorf"])
    path = tmp_path / "synthetische-einrichtung.txt"
    path.write_text(text, encoding="utf-8")
    success, _count = service.anonymize_file(str(path), profile)
    result = path.read_text(encoding="utf-8")
    assert success
    assert "Sonnenschule Musterdorf berichtet." in result
    assert "Grundschule" in result and "Kinderklinik" in result


def test_ocr_domain_pattern_is_bounded_for_long_input():
    text = "a " * 25_000
    started = time.perf_counter()
    matches = list(anonymizer.OCR_DOMAIN_PATTERN.finditer(text))
    assert time.perf_counter() - started < 1.0
    assert not matches


def test_whitelist_matches_only_exact_words_and_preserves_only_that_span(scan):
    _service, run = scan
    line = "Amtmann GmbH · Handelsregister HRB 12345"
    found = run(line, whitelist=["Amt"])
    assert line not in found["sensitive_lines"]
    assert "HRB 12345" in found["ids"]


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


def test_excel_postscan_uses_real_scanner_and_rejects_residual(tmp_path):
    profile = anonymizer.AnonymProfile(
        client_id="K_TEST",
        tarnname="Lena Beispiel",
        fake_geburtsdatum="15.03.2016",
        mappings={},
    )
    path = tmp_path / "synthetische-restprobe.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "private@example.org"
    wb.save(path)
    service = anonymizer.DocumentAnonymizer()

    success, _count = service._anonymize_excel(path, profile)
    assert not success
    assert not path.exists()


def test_scanned_third_party_names_get_unique_reversible_mappings():
    mappings = {"names": {}, "misc": {}}
    anonymizer.DocumentAnonymizer._add_scanned_mappings(
        mappings,
        {"ner_person_names": ["Erika Beispiel"], "table_row_names": ["Nora Muster"]},
    )
    assert mappings["names"]["Erika Beispiel"] != mappings["names"]["Nora Muster"]
    assert set(mappings["names"].values()) == {"[PERSON_001_ANON]", "[PERSON_002_ANON]"}

    protected = {"names": {}, "misc": {}}
    anonymizer.DocumentAnonymizer._add_scanned_mappings(
        protected,
        {"ner_person_names": ["Erika Beispiel"], "table_row_names": ["Nora Muster"]},
        whitelist=["Nora Muster"],
    )
    assert "Erika Beispiel" in protected["names"]
    assert "Nora Muster" not in protected["names"]


def test_noisy_scanned_name_span_does_not_override_a_known_mapping():
    mappings = {"names": {"Max Mustermann": "Felix Bergmann"}}
    anonymizer.DocumentAnonymizer._add_scanned_mappings(
        mappings,
        {"ner_person_names": ["Aktendeckblatt Max Mustermann"]},
    )
    assert mappings["names"] == {"Max Mustermann": "Felix Bergmann"}


def test_noisy_scanned_name_span_keeps_additional_people():
    mappings = {"names": {"Max Mustermann": "Felix Bergmann"}}
    anonymizer.DocumentAnonymizer._add_scanned_mappings(
        mappings,
        {"ner_person_names": ["Max Mustermann und Erika Beispiel"]},
    )
    assert mappings["names"]["Max Mustermann"] == "Felix Bergmann"
    assert mappings["names"]["Erika Beispiel"] == "[PERSON_001_ANON]"


def test_contextual_date_does_not_override_an_explicit_profile_mapping():
    mappings = {"dates": {"12.05.2010": "14.05.2010"}}
    anonymizer.DocumentAnonymizer._add_contextual_mappings(
        mappings, {"person_dates": ["12.05.2010"]}
    )
    assert mappings["dates"]["12.05.2010"] == "14.05.2010"
    assert "12.05.2010" not in mappings.get("sensitive", {})


def test_excel_adjacent_cells_do_not_form_a_cross_cell_address(tmp_path, scan):
    service, _run = scan
    path = tmp_path / "synthetischer-tabellenkontext.xlsx"
    wb = openpyxl.Workbook()
    wb.active.append(["Soziales Umfeld", "2"])
    wb.save(path)

    extracted = service.extract_text_from_file(str(path))
    assert not anonymizer.STREET_PATTERN.search(extracted)
    found = service.scan_files_for_sensitive_data([path])
    assert not found["addresses"]
    success, _count, output = service.anonymize_file_with_output(
        str(path), anonymizer.AnonymProfile("K_TEST", "Lena Beispiel", "15.03.2016", mappings={})
    )
    assert success and output == path and path.exists()


def test_empty_excel_workbook_still_anonymizes_successfully(tmp_path, scan):
    path = tmp_path / "synthetisch-leer.xlsx"
    openpyxl.Workbook().save(path)
    profile = anonymizer.AnonymProfile("K_TEST", "Lena Beispiel", "15.03.2016", mappings={})
    service, _run = scan
    success, count, output = service.anonymize_file_with_output(str(path), profile)
    assert success and count == 0 and output == path and path.exists()


def test_iban_variants_are_scanned_as_complete_ids(scan):
    _service, run = scan
    values = (
        "DE89-3704-0044-0532-0130-00",
        "Bankverbindung DE89 3704 0044 0532 0130 00",
    )
    for text in values:
        found = run(text)
        assert text[text.index("DE89"): ] in found["ids"]


def test_direct_file_scan_uses_the_same_id_detection_as_shared_scan(tmp_path, scan):
    service, run = scan
    original = "Bankverbindung DE89-3704-0044-0532-0130-00"
    shared = run(original)
    path = tmp_path / "synthetische-iban.txt"
    path.write_text(original, encoding="utf-8")
    profile = anonymizer.AnonymProfile("K_TEST", "Lena Beispiel", "15.03.2016", mappings={})
    success, _count, _output = service.anonymize_file_with_output(str(path), profile)
    assert success
    identifier = "DE89-3704-0044-0532-0130-00"
    assert identifier in shared["ids"]
    assert identifier in profile.mappings["misc"]
    assert identifier not in path.read_text(encoding="utf-8")


def test_xlsx_formulas_are_scanned_replaced_and_checked(tmp_path, scan):
    path = tmp_path / "synthetische-formel.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = '=HYPERLINK("mailto:private@example.org","Kontakt")'
    ws["A2"] = '="Tel. "&A3'
    ws["A3"] = "030/123456"
    wb.save(path)

    service, _run = scan
    extracted = service.extract_text_from_file(str(path))
    assert 'HYPERLINK("mailto:private@example.org"' in extracted
    profile = anonymizer.AnonymProfile("K_TEST", "Lena Beispiel", "15.03.2016", mappings={})
    success, _count, output = service.anonymize_file_with_output(str(path), profile)
    assert success and output == path
    result = openpyxl.load_workbook(path, data_only=False)
    formula = result.active["A1"].value
    assert isinstance(formula, str) and formula.startswith("=HYPERLINK(")
    assert "private@example.org" not in formula
    assert profile.mappings["emails"]["private@example.org"] in formula
    assert "030/123456" not in result.active["A3"].value
    result.close()


@pytest.mark.parametrize("suffix", [".txt", ".docx", ".xlsx", ".eml"])
def test_shared_postscan_rejects_residuals_for_output_formats(tmp_path, suffix):
    original = "private@example.org"
    path = tmp_path / ("synthetische-restprobe" + suffix)
    if suffix == ".txt":
        path.write_text(original, encoding="utf-8")
    elif suffix == ".docx":
        doc = anonymizer.Document()
        doc.add_paragraph(original)
        doc.save(path)
    elif suffix == ".xlsx":
        wb = openpyxl.Workbook()
        wb.active["A1"] = original
        wb.save(path)
    else:
        from email.message import EmailMessage
        message = EmailMessage()
        message.set_content(original)
        path.write_bytes(message.as_bytes())

    profile = anonymizer.AnonymProfile(
        "K_TEST", "Lena Beispiel", "15.03.2016", mappings={"misc": {original: original}}
    )
    service = anonymizer.DocumentAnonymizer()
    success, _count, output = service.anonymize_file_with_output(str(path), profile)
    assert not success and output is None and not path.exists()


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
        "Die Schwester heiratete am 12.05.2010. Die Schwester ist 43 Monate alt. "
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
        "Der Vater arbeitet als Sozialpädagoge",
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



def test_anonymizer_module_imports_and_profession_pattern_is_case_sensitive():
    """Befund 11/P: Modul laedt; Beruf nur als grossgeschriebenes Substantiv."""
    import importlib

    mod = importlib.import_module("hub._services.document.anonymizer_service")
    found = [m.group("value") for m in mod._PARENT_PROFESSION_SIMPLE_PATTERN.finditer(
        "Der Vater ist Schreiner. Die Mutter ist sehr engagiert. Der Vater war beim Gespraech anwesend.")]
    assert found == ["Schreiner"]
