"""Synthetic regression tests for OCR, registry and third-party privacy gaps."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from hub._services.document import anonymizer_service as anonymizer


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

