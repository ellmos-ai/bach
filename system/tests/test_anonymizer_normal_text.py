"""Normale Berichtssätze bleiben ganz, private Angaben verschwinden (T-20261215-773103488).

Alle Texte und Namen sind erfunden. Die Namenserkennung ist durch eine feste Liste ersetzt, damit die
Tests ohne spaCy-Modelle laufen; Anrede+Name erkennt weiterhin der echte Code.
"""
from __future__ import annotations

import sys
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from hub._services.document import anonymizer_service as anonymizer
from hub._services.document import report_workflow_service as rws

CLIENT = ("Ben Wendlinger", "14.05.2017")


@pytest.fixture
def ner(monkeypatch):
    """Namenserkennung: echte Anrede-Regel plus die Namen aus `names`, wenn sie im Text stehen."""
    names: list[str] = []

    def detect(text, whitelist=None, **_):
        return sorted(anonymizer._detect_titled_names(text, whitelist or []) | {n for n in names if n in text})

    monkeypatch.setattr(anonymizer, "detect_person_names_ner", detect)
    monkeypatch.setattr(anonymizer, "ner_ready", lambda: (True, ""))
    return names


@pytest.fixture
def direct(tmp_path, ner):
    """Text -> (anonymisierter Text oder None, zurückübersetzter Text oder None, Profil)."""
    def run(text, name=CLIENT[0], suffix=".txt"):
        path = tmp_path / ("akte" + suffix)
        path.write_text(text, encoding="utf-8", newline="\n")
        service = anonymizer.DocumentAnonymizer()
        profile = service.create_profile(name, CLIENT[1])
        ok, _count, output = service.anonymize_file_with_output(str(path), profile)
        if not ok:
            assert output is None and not path.exists()
            return None, None, profile
        masked = output.read_text(encoding="utf-8")
        assert anonymizer.DocumentDeanonymizer().deanonymize_file(str(output), profile)[0]
        return masked, output.read_text(encoding="utf-8"), profile
    return run


@pytest.fixture
def workflow(tmp_path, ner, monkeypatch):
    """Dateien -> (Service, Session) nach Profil; Dateiinhalt als Text oder als Schreibfunktion."""
    monkeypatch.setattr(rws, "WISSENSDATENBANK", tmp_path / "kb")

    def run(files, name=CLIENT[0], parents=("Petra Wendlinger",)):
        service = rws.ReportWorkflowService(base_path=tmp_path / "Berichte")
        session = service.start_session()
        roh = service._working_dir(session, "data_roh")
        roh.mkdir(parents=True, exist_ok=True)
        for filename, content in files.items():
            if callable(content):
                content(roh / filename)
            else:
                (roh / filename).write_text(content, encoding="utf-8", newline="\n")
        service.create_cloud_profile(session, name, CLIENT[1], parent_names=list(parents))
        return service, session
    return run


def _prompt(service, session):
    return service.generate_prompt(session, include_wissensdatenbank=False, cloud=True)


# ── Normale Sätze ────────────────────────────────────────────────────────────

NORMAL_SENTENCES = (
    "Die Mutter hat am Elterngespräch teilgenommen.",
    "Die Mutter hat erzählt, dass das Kind zuhause alleine isst.",
    "Der Vater hat das Kind zur Therapie gebracht.",
    "Die Mutter hat einen Antrag nach SGB IX gestellt.",
    "Die Mutter hat Fragen zur Förderung gestellt.",
    "Die Mutter hat Autismus vermutet und Epilepsie ausgeschlossen.",
    "Die Mutter hat Schlafstörungen beschrieben.",
    "Die Mutter wurde über die Diagnose Autismus informiert.",
    "Laut Mutter wurde Autismus diagnostiziert.",
    "Mutter und Vater wünschen sich Informationen zu Autismus und Schule.",
    "Das Kind hat Autismus, die Mutter begleitet es.",
    "Der Bruder hat ein eigenes Zimmer.",
    "Die Mutter leidet unter der Situation.",
    "Die Mutter ist Ansprechpartnerin für die Schule.",
    "Der Vater ist Mitglied im Elternbeirat.",
    "Die Mutter ist Ende Mai umgezogen.",
    "Das Kind besucht die Schule, der Fachdienst begleitet es.",
    "Der Verdienst reicht nicht aus.",
    "Die Großeltern informieren sich über Alzheimer und andere Themen.",
    "Daheim isst das Kind allein, das ist kein Geheimnis.",
    "Telefon 12.03.2025: Absprache mit der Schule.",
    "Telefon am 12.03.2025 und Mobil 2025 erneut besprochen.",
    "Mobil 2025: neue Nummer noch offen.",
    "Die Gruppe ist für 6–8 Jahre ausgelegt.",
)


@pytest.mark.parametrize("sentence", NORMAL_SENTENCES)
def test_normal_sentence_stays_unchanged(direct, sentence):
    masked, _restored, _profile = direct(sentence)
    assert masked == sentence


# ── 1. Alter ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("years", [3, 6, 8, 12, 17])
def test_plain_years_become_the_matching_one_year_band(direct, years):
    for text in (f"Das Kind ist {years} Jahre alt.", f"Im Alter von {years} Jahren sprach es erste Sätze."):
        masked, restored, _profile = direct(text)
        assert f" {years}–{years + 1} Jahre [ALTER_001_ANON]" in masked
        assert restored == text


def test_neighbouring_ages_do_not_replace_inside_each_other(direct, workflow):
    text = ("Mit 7 Jahren kam das Kind in die Schule, jetzt ist es 8 Jahre alt.\n"
            "Der Bruder ist 9 Jahre alt. Die Gruppe ist für 6–8 Jahre ausgelegt, Dauer 2,5 Jahre.\n"
            "Im Alter von 5 Jahren und im Alter von 3;5 Jahren wurde getestet.\n")
    masked, restored, _profile = direct(text)
    assert restored == text
    for band in ("7–8 Jahre [", "8–9 Jahre [", "9–10 Jahre [", "5–6 Jahre [", "3–4 Jahre ["):
        assert masked.count(band) == 1
    assert "6–8 Jahre ausgelegt, Dauer 2,5 Jahre." in masked
    assert "7–8 Jahre [ALTER_" in _prompt(*workflow({"Protokoll_2025.txt": text}))


# ── 2./3. Angehörige: nur der Wert, immer rückübersetzbar ────────────────────

@pytest.mark.parametrize("sentence, value", [
    ("Der Onkel hat Epilepsie.", "Epilepsie"),
    ("Der Vater hat selbst ADHS und nimmt Medikamente.", "ADHS"),
    ("Der Vater hat F90.0.", "F90.0"),
    ("Die Schwester hat eine Angststörung.", "Angststörung"),
    ("Die Tante hat eine seltene Nierenerkrankung, die behandelt wird.", "seltene Nierenerkrankung"),
    ("Bei der Tante wurde Autismus diagnostiziert.", "Autismus"),
    ("Bens Bruder leidet an Epilepsie.", "Epilepsie"),
    ("Bens Bruder leidet an Epilepsie, Ben begleitet ihn zum Arzt.", "Epilepsie"),
    ("Vater: Depression.", "Depression"),
    ("ADHS beim Vater bekannt.", "ADHS"),
    ("Die Mutter von Ben arbeitet als Lehrerin.", "Lehrerin"),
    ("Der Vater ist Schreiner.", "Schreiner"),
])
def test_only_the_relatives_value_is_masked_and_comes_back(direct, sentence, value):
    masked, restored, profile = direct(sentence)
    assert value not in masked
    for rest in sentence.replace(value, "|").replace("Ben", "|").split("|"):
        assert rest in masked or rest.lstrip("s") in masked
    assert restored == sentence
    assert not any(key.endswith(".") for key in profile.mappings["sensitive"])


def test_the_clients_own_diagnosis_stays_readable(direct):
    text = "Ben hat die Diagnose Autismus. Der Onkel hat Autismus. Die Lehrerin lobt ihn, die Mutter arbeitet als Lehrerin."
    masked, restored, _profile = direct(text)
    assert "die Diagnose Autismus. Der Onkel hat [FAMILIENANAMNESE_001_ANON]." in masked
    assert "Die Lehrerin lobt ihn" in masked and masked.endswith("als [BERUF_ANGEHOERIGE_001_ANON].")
    assert restored == text


def test_bare_placeholders_are_always_translated_back(workflow):
    service, session = workflow({"Protokoll_2025.txt": (
        "Ben lief mit 18 Monaten. Jetzt ist Ben 8 Jahre alt. Bens Bruder leidet an Epilepsie.\n"
        "Die Mutter von Ben arbeitet als Lehrerin.\n")})
    tarn = session.profile.tarnname.split()[0]
    ages = {key: value.rsplit(" ", 1)[-1] for key, value in session.profile.mappings["sensitive"].items()
            if "[ALTER_" in value}
    reworded = (f"{tarn} lief mit {ages['18 Monaten']}. Alter: 8–9 Jahre {ages['8 Jahre']}. Beruf der Mutter: "
                f"[BERUF_ANGEHOERIGE_001_ANON]. In der Familie kommt [FAMILIENANAMNESE_001_ANON] vor.")
    assert service._deanonymize_text(reworded, session.profile) == (
        "Ben lief mit 18 Monaten. Alter: 8 Jahre. Beruf der Mutter: Lehrerin. In der Familie kommt Epilepsie vor.")


# ── 4. Wochentage und Monate ─────────────────────────────────────────────────

def _mail(day, client="Ben", date_header=True):
    header = f"Date: {day}, 15 Jan 2025 08:14:00 +0100\n" if date_header else ""
    return ("From: Petra Wendlinger <petra.wendlinger@gmx.de>\nTo: Amt <info@amt.example>\n"
            f"Subject: Terminabsage\n{header}MIME-Version: 1.0\nContent-Type: text/plain; charset=utf-8\n"
            f"Content-Transfer-Encoding: 8bit\n\nGuten Tag,\n{client} ist krank, wir kommen nicht.\n"
            f"\nOn {day}, 14 Jan 2025 schrieb das Amt:\nBis Mittwoch im April.\n")


@pytest.mark.parametrize("day", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
def test_mail_with_date_header_passes(workflow, ner, day):
    ner.extend([day, "Jan", "April", "Mittwoch"])
    service, session = workflow({"Mail_Termin.eml": _mail(day)})
    prompt = _prompt(service, session)
    assert session.warnings == []
    assert "ist krank, wir kommen nicht." in prompt and "Bis Mittwoch im April." in prompt
    assert "Person001" not in prompt and "Wendlinger" not in prompt


def test_mail_date_header_does_not_block_a_client_named_like_a_month(direct):
    masked, _restored, profile = direct(_mail("Wed", client="Jan", date_header=True).replace("14 Jan", "14.01."),
                                        name="Jan Wendlinger", suffix=".eml")
    assert masked is not None
    assert "Jan ist krank" not in masked and "Wendlinger" not in masked


@pytest.mark.parametrize("text, name, gone", [
    ("Jan spielt am 12. Jan 2025 mit Ben.", "Jan", "Jan spielt"),
    ("August und Ben bauen einen Turm, der Termin ist im August 2025.", "August", "August und"),
    ("April malt mit Ben, das Fest war im April 2025.", "April", "April malt"),
    ("Frau Sonntag kommt am Sonntag.", "Sonntag", "Frau Sonntag"),
])
@pytest.mark.parametrize("model_loaded", [False, True])
def test_people_named_like_calendar_words_stay_masked(direct, ner, monkeypatch, text, name, gone, model_loaded):
    """Auch wenn das geladene deutsche Modell in "August" nur den Monat sieht."""
    nouns = SimpleNamespace(
        pipe=lambda lines: [[SimpleNamespace(text=w, tag_="NN", ent_type_="") for w in line.split()] for line in lines],
        vocab=SimpleNamespace(has_vector=lambda _word: True))
    monkeypatch.setattr(anonymizer, "_spacy_model_cache", {"de_core_news_lg": nouns} if model_loaded else {})
    ner.append(name)
    masked, _restored, _profile = direct(text)
    assert gone not in masked and "[PERSON_" in masked


@pytest.mark.parametrize("text, name", [
    ("Ben spielte heute mit Mo in der Bauecke.\nMo gab ihm den roten Stein.", "Mo"),
    ("Mo und 3 weitere Kinder waren da.", "Mo"),
    ("Mi lacht, Ben lacht auch.\nDas Angebot findet Mi 14:00 statt.", "Mi"),
])
def test_a_short_first_name_is_not_taken_for_a_weekday(direct, ner, text, name):
    ner.append(name)
    masked, restored, _profile = direct(text)
    assert masked.count(f"{name} ") == 0 and restored == text


@pytest.mark.parametrize("text", [
    "Förderung Mo 14:00 und Mi 9–10 Uhr.", "Geöffnet Mo–Fr, 8 Uhr.", "Gruppe: Mo, Di und Do.", "| Mo | Di | Mi |",
    "Mo. 12.10. und Di. 13.10. frei.",
])
def test_weekday_abbreviations_stay(direct, ner, text):
    ner.extend(["Mo", "Di", "Mi", "Do", "Fr"])
    for word in ("Mo", "Di", "Mi", "Do", "Fr"):
        if word in text.replace(".", " ").replace(",", " ").replace("–", " ").split():
            assert anonymizer._is_common_german_word(word, text), word


def test_a_surname_that_is_also_an_institution_word_is_a_name_after_a_title():
    text = "Frau Heim ist die neue Klassenlehrerin.\nHeim berichtet von Fortschritten."
    assert not anonymizer._is_common_german_word("Heim", text)
    assert anonymizer._is_common_german_word("Heim", "Das Heim berichtet von Fortschritten.")


@pytest.mark.parametrize("parents", [
    ("Petra Wendlinger", "Thomas Wendlinger"), ("Petra Maurer", "Thomas Kromer"), ("Petra Maurer", "Thomas Maurer")])
def test_every_name_form_of_the_family_comes_back(workflow, parents):
    """Das Modell schreibt auch nur den Vornamen oder "Frau <Nachname>". Eine Instanz für viele Fälle, wie in der GUI."""
    service, session = workflow({"akte.txt": "Ben lacht."}, parents=parents)
    for _ in range(25):
        service.create_temp_profile(session, CLIENT[0], CLIENT[1], parent_names=list(parents))
        names = session.profile.mappings["names"]
        for real in (CLIENT[0], *parents):
            (first, last), (cover_first, cover_last) = real.split(), names[real].split()
            report = f"{names[real]} war da. {cover_first} lacht. Frau {cover_last} fragt."
            assert service._deanonymize_text(report, session.profile) == f"{real} war da. {first} lacht. Frau {last} fragt."


@pytest.mark.parametrize("client, parents, text", [
    ("Marco De Luca", ("Petra Maurer", "Paolo De Luca"), "Frau De Luca rief an. Paolo lacht."),
    ("De Luca, Marco", ("Paolo De Luca",), "Marco malt. Frau De Luca rief an."),
    ("Marco de Luca", ("Petra Maurer",), "Frau de Luca rief an. Marco lacht."),
    ("Lena Maria Huber", ("Anna Maria Huber",), "Frau Huber rief an. Lena lacht."),
    ("Amara Osei Boateng", ("Petra Osei Boateng",), "Frau Osei kam. Frau Osei Boateng rief an. Petra und Amara lachen."),
    ("Leonhardt Vossen, Ben", ("Petra Leonhardt",), "Frau Leonhardt rief an. Herr Leonhardt Vossen kam. Petra lacht."),
    ("Ben Elias Maurer", ("Josef Elias Maurer", "Elias Kromer"), "Elias kam. Josef rief an. Ben lacht. Herr Kromer fragt."),
    ("Ben Maurer", ("Ben Kromer",), "Ben lacht. Ben Kromer rief an. Herr Kromer fragt."),
    ("Leonhardt Vossen, Ben", ("Petra Leonhardt Vossen",), "Frau Leonhardt Vossen rief an. Petra lacht."),
    ("Ben Paul Maurer", ("Paul Maurer",), "Paul holte Ben ab. Herr Maurer rief an."),
    ("Ben Au", ("Petra Au",), "Aus Sicht der Schule ist viel los. Frau Au rief an."),
    ("Kim Da", ("Petra Da",), "Er war da. Frau Da rief an."),
])
def test_surname_with_several_words_or_like_a_word_comes_back(workflow, client, parents, text):
    service, session = workflow({"Protokoll_2025.txt": text}, name=client, parents=parents)
    _prompt(service, session)
    masked = session.bundle.core_text + session.bundle.stufe2_text
    assert text not in masked and text in service._deanonymize_text(masked, session.profile)


def test_particle_spelled_differently_in_the_document_is_not_doubled(workflow):
    service, session = workflow({"Protokoll_2025.txt": "Frau De Luca rief an."}, name="Marco de Luca", parents=())
    _prompt(service, session)
    masked = session.bundle.core_text + session.bundle.stufe2_text
    assert "Luca" not in masked
    assert "frau de luca rief an." in service._deanonymize_text(masked, session.profile).lower()


@pytest.mark.parametrize("client, text", [
    ("Marco De Luca", "Frau de Luca rief an."), ("Omar Al Hamidi", "Frau al Hamidi rief an.")])
def test_lowercase_particle_after_a_salutation_does_not_block_a_direct_run(tmp_path, ner, client, text):
    service = anonymizer.DocumentAnonymizer()
    profile = service.create_profile(client, "14.05.2017")
    path = tmp_path / "akte.txt"
    path.write_text(text, encoding="utf-8")
    ok, _count, output = service.anonymize_file_with_output(str(path), profile)
    assert ok and client.split()[-1] not in output.read_text(encoding="utf-8")


def test_relatives_in_a_direct_run_share_the_cover_surname():
    service = anonymizer.DocumentAnonymizer()
    for _ in range(25):
        names = service.create_profile(*CLIENT, weitere_namen=["Petra Wendlinger", "Uwe Kromer"]).mappings["names"]
        client, mother, other = (names[name].split() for name in (CLIENT[0], "Petra Wendlinger", "Uwe Kromer"))
        assert mother[1] == client[1] != other[1] and len({client[0], mother[0], other[0]}) == 3


# ── 5. Drittnamen, die auch Alltagswörter sind ───────────────────────────────

EVERYDAY_NAMES = (
    ("Frau Kurz hat kurz angerufen.", "kurz angerufen"),
    ("Frau Klein leitet die Gruppe, die kleinen Kinder spielen.", "die kleinen Kinder"),
    ("Herr Weiß ist da. Das Kind weiß, wo sein Platz ist.", "weiß, wo"),
    ("Herr Jung betreut die jungen Kinder.", "die jungen Kinder"),
    ("Frau Koch hilft beim Kochen, alle kochen gern.", "alle kochen gern"),
)


@pytest.mark.parametrize("text, kept", EVERYDAY_NAMES)
def test_lowercase_everyday_word_does_not_discard_the_file(direct, workflow, text, kept):
    masked, _restored, _profile = direct(text)
    assert kept in masked and text.split()[1] + " " not in masked
    service, session = workflow({"Protokoll_2025.txt": text + "\n"})
    assert kept in _prompt(service, session)
    assert session.warnings == []


@pytest.mark.parametrize("name, text, kept", [
    ("An Nguyen", "An geht mit Anna an die Tafel. Frau Nguyen holt An ab.", "an die Tafel"),
    ("Li Wagner", "Li nutzt die li. Hand. Familie Wagner kommt.", "die li. Hand"),
    ("Jo Da Silva", "Das ist Jos Heft. Als er da war, las Jo das Buch. Frau Da Silva kommt.", "das Buch"),
])
def test_two_letter_client_name_does_not_block_the_case(workflow, name, text, kept):
    service, session = workflow({"Protokoll_2025.txt": text}, name=name, parents=())
    _prompt(service, session)
    masked = session.bundle.core_text + session.bundle.stufe2_text
    assert kept in masked and not set(name.split()) & set(masked.replace(".", " ").split())
    assert session.warnings == [] and text in service._deanonymize_text(masked, session.profile)


@pytest.mark.parametrize("leftover", [
    "bo li kam", "herr li kam", "Herr li kam", "Anna li kam", "Li kam", "LI kam", "li@praxis.example"])
def test_two_letter_name_still_stops_the_prompt(leftover):
    with pytest.raises(rws.PromptPrivacyError):
        rws._assert_no_identity_terms(["Bo Li", "Bo", "Li"], "Gestern: " + leftover)
    rws._assert_no_identity_terms(["Bo Li", "Bo", "Li"], "Die li. Hand ist li. schwächer.")


@pytest.mark.parametrize("leftover", [
    "herr li kam", "Li kam", "li@praxis.example",
    "frau kurz kam", "familie kurz kam", "KURZ kam", "Kurz kam", "kurz@praxis.example", "sandra kam",
    "jonas leonhardt kam", "leonhardt kam",
])
def test_names_still_stop_the_file_gate(leftover):
    profile = anonymizer.AnonymProfile("K_TEST", "Paul Hartmann", "15.03.2016", mappings={"names": {
        "Jonas Leonhardt": "Paul Hartmann", "Jonas": "Paul", "Leonhardt": "Hartmann", "Li": "Mila",
        "Kurz": "[PERSON_001_ANON]", "Frau Kurz": "[PERSON_002_ANON]", "Sandra": "Person003",
    }})
    gate = anonymizer.DocumentAnonymizer._has_unmasked_sensitive_findings
    assert gate("Gestern: " + leftover, profile)
    assert not gate("Gestern: kurz war es so", profile)


# ── 6. Nicht lesbare Dateien ─────────────────────────────────────────────────

def _scan_pdf(path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Geheimer Arztbericht.")
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 60))
    pixmap.clear_with(200)
    doc.new_page().insert_image(fitz.Rect(50, 50, 300, 300), pixmap=pixmap)
    doc.save(str(path))
    doc.close()


def _empty_docx(path):
    anonymizer.Document().save(str(path))


def _broken_docx(path):
    path.write_bytes(b"kein gueltiges Dokument")


@pytest.mark.parametrize("filename, write, reason", [
    ("Arztbericht_Wendlinger_2022.pdf", _scan_pdf, "Bildseite"),
    ("Hilfeplan_Wendlinger_2025.docx", _empty_docx, "keinen lesbaren Text"),
    ("Hilfeplan_Wendlinger_2025.docx", _broken_docx, "beschädigt"),
])
def test_unreadable_file_is_left_out_and_reported(workflow, filename, write, reason):
    service, session = workflow({"Protokoll_2025.txt": "Ben spielt gern mit Holz.\n", filename: write})
    prompt = _prompt(service, session)
    assert "spielt gern mit Holz" in prompt
    assert "Geheimer Arztbericht" not in prompt and filename not in prompt and "Wendlinger" not in prompt
    assert len(session.warnings) == 1
    assert filename in session.warnings[0] and reason in session.warnings[0]
    outputs = [p.name for p in service._working_dir(session, "data_ano").rglob("*") if p.is_file()]
    assert len(outputs) == 1 and outputs[0].endswith(".txt")


def test_only_unreadable_files_still_abort(workflow):
    with pytest.raises(RuntimeError, match="Vorab-Scan fehlgeschlagen"):
        workflow({"Hilfeplan_2025.docx": _empty_docx, "Arztbericht_2022.pdf": _scan_pdf})


def test_folder_run_leaves_out_unreadable_files(tmp_path, ner, monkeypatch):
    source, target = tmp_path / "quelle", tmp_path / "ziel"
    source.mkdir()
    (source / "Protokoll.txt").write_text("Ben Wendlinger spielt gern.", encoding="utf-8")
    _empty_docx(source / "Hilfeplan.docx")
    monkeypatch.setattr(anonymizer, "get_key_path", lambda _client_id: tmp_path / "key.enc")
    monkeypatch.setattr(anonymizer, "encrypt_key_file", lambda *_args: None)
    service = anonymizer.DocumentAnonymizer()
    result = service.anonymize_folder(str(source), service.create_profile(*CLIENT), "CHANGE-ME-IN-PRODUCTION",
                                      str(target))
    # ganz oder gar nicht: eine unlesbare Datei, und es entsteht keine Ausgabe
    assert result.anonymized_files == 0 and result.errors
    assert not list(target.rglob("*"))

    (source / "Protokoll.txt").unlink()
    only = service.anonymize_folder(str(source), service.create_profile(*CLIENT), "CHANGE-ME-IN-PRODUCTION",
                                    str(tmp_path / "z2"))
    assert only.errors and only.anonymized_files == 0 and not list((tmp_path / "z2").rglob("*"))


def test_pipeline_names_the_file_only_outside_the_chat_steps(tmp_path, ner, monkeypatch):
    from hub._services.document.foerderbericht_pipeline import FoerderberichtPipeline

    monkeypatch.setattr(rws, "WISSENSDATENBANK", tmp_path / "kb")
    monkeypatch.setattr(FoerderberichtPipeline, "_find_onedrive_exe", staticmethod(lambda: None))
    pipeline = FoerderberichtPipeline(base_path=tmp_path / "Berichte")
    akte = tmp_path / "Berichte" / "data_roh" / "Wendlinger, Ben"
    akte.mkdir(parents=True)
    (akte / "Protokoll_2025.txt").write_text("Ben spielt gern mit Holz.\n", encoding="utf-8")
    _empty_docx(akte / "Hilfeplan_Wendlinger_2025.docx")
    result = pipeline.prepare_prompt(client_name=CLIENT[0], geburtsdatum=CLIENT[1])
    assert result.success, result.error
    # steps_completed geht im Chat-Werkzeug an das Modell, warnings nur an die lokale Ausgabe
    steps = "\n".join(result.steps_completed)
    assert "1 ausgelassen" in steps and "Wendlinger" not in steps and "Hilfeplan" not in steps
    assert any("Hilfeplan_Wendlinger_2025.docx" in warning for warning in result.warnings)

    # Nach dem Aufräumen steht die Liste neben dem Bericht, nicht in den Schritten.
    report = tmp_path / "Berichte" / "output_berichte" / "bericht.docx"

    def generate(self, session, response, auto_deanonymize=True):
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_bytes(b"x")
        return report

    monkeypatch.setattr(rws.ReportWorkflowService, "generate_report", generate)
    done = pipeline.finish_report(llm_response="{}", auto_cleanup=True)
    assert done.success, done.error
    assert not list((tmp_path / "Berichte" / "data_bundled").iterdir())
    assert (akte / "Hilfeplan_Wendlinger_2025.docx").exists(), "die nicht gelesene Datei darf nicht verloren gehen"
    assert "Hilfeplan_Wendlinger_2025.docx" in report.with_suffix(".hinweise.txt").read_text(encoding="utf-8")
    steps = "\n".join(done.steps_completed)
    assert "1 ausgelassen" in steps and "Wendlinger" not in steps


# ── 7. Daten und Jahreszahlen sind keine Telefonnummern ──────────────────────

@pytest.mark.parametrize("row", [
    ["Telefon", date(2025, 3, 12), 20], ["Telefon", "12.03.2025", "20 min"], ["Mobil", 2025, 45],
    ["Telefon", "12.03.2025 - 14.03.2025", ""], ["Telefon", "2024/2025", ""],
])
def test_contact_log_with_dates_passes(tmp_path, ner, row):
    path = tmp_path / "Kontakte.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["Kontakt", "Datum", "Dauer"])
    book.active.append(row)
    book.save(path)
    service = anonymizer.DocumentAnonymizer()
    profile = service.create_profile(*CLIENT)
    ok, _count, output = service.anonymize_file_with_output(str(path), profile)
    assert ok and output == path
    assert profile.mappings["phones"] == {}


@pytest.mark.parametrize("text, number", [
    ("Telefon: 07461 12345", "07461 12345"),
    ("Tel. 12032025", "12032025"),
    ("Telefon 12.03.2025: 07461 12345", "07461 12345"),
    ("Durchwahl 2025-114", "2025-114"),
])
def test_real_numbers_are_still_masked(direct, text, number):
    masked, restored, _profile = direct(text)
    assert masked is not None and number not in masked
    assert restored == text


# ── Word, Excel, PDF: jede Stelle mit Text, und im Prompt steht der Tarnname ──

def _nested_word(path):
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    doc = anonymizer.Document()
    doc.core_properties.author = doc.core_properties.title = "Petra Wendlinger"
    doc.sections[0].header.paragraphs[0].text = "Akte Ben Wendlinger"
    inner = doc.add_table(rows=1, cols=2).cell(0, 1).add_table(rows=1, cols=2)
    inner.cell(0, 0).text, inner.cell(0, 1).text = "Mutter", "Petra Wendlinger in der Tabelle"
    run = "<w:r><w:t>{}</w:t></w:r>"
    for wrapped in (
        "<w:sdt {ns}><w:sdtContent><w:p>" + run.format("Frau Wendlinger im Formularfeld") + "</w:p></w:sdtContent></w:sdt>",
        "<w:p {ns}><w:ins w:id='1' w:author='Petra Wendlinger'>" + run.format("Frau Wendlinger eingefügt") + "</w:ins></w:p>",
        "<w:p {ns}><w:del w:id='2' w:author='x'><w:r><w:delText>Frau Wendlinger weg</w:delText></w:r></w:del></w:p>",
        "<w:p {ns}>" + run.format("Frau Wend") + run.format("linger geteilt") + "</w:p>",
    ):
        doc.element.body.insert(0, parse_xml(wrapped.format(ns=nsdecls("w"))))
    doc.save(str(path))


def _noted_workbook(path):
    from openpyxl.comments import Comment
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Ben Wendlinger"
    sheet.oddHeader.center.text = "Akte Wendlinger"
    sheet.append(["Petra Wendlinger in der Tabelle", "Handy", 746112345])
    sheet.append(["Mitgliedsnummer", 202400123456])
    sheet.append(["Verbundene Zellen"])
    sheet.merge_cells("A3:C3")
    for row in ([], ["Name", "Telefon", "Dauer"], ["Ben Wendlinger", 7675123, 45]):
        sheet.append(row)
    sheet["A1"].comment = Comment("Frau Wendlinger fragen", "Petra Wendlinger")
    book.properties.creator = "Petra Wendlinger"
    book.save(path)


def _hyphenated_pdf(path, password=None):
    """Zwei Silbentrennungen, ein ausgefülltes Formularfeld und Dokumenteigenschaften; ohne PyMuPDF gebaut."""
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, TextStringObject
    name = NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    content = DecodedStreamObject()
    lines = ("Ben Wendlinger lacht. Frau Wend-", "linger berichtete vom Eltern-", "und Kindgespräch.")
    content.set_data(("BT /F1 11 Tf 72 770 Td 14 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET").encode("cp1252"))
    font = DictionaryObject({name("/Type"): name("/Font"), name("/Subtype"): name("/Type1"),
                             name("/BaseFont"): name("/Helvetica"), name("/Encoding"): name("/WinAnsiEncoding")})
    page[name("/Resources")] = DictionaryObject({name("/Font"): DictionaryObject({name("/F1"): font})})
    page[name("/Contents")] = writer._add_object(content)
    field = writer._add_object(DictionaryObject({
        name("/FT"): name("/Tx"), name("/T"): TextStringObject("Mutter"), name("/V"): TextStringObject("Petra Wendlinger")}))
    writer._root_object[name("/AcroForm")] = DictionaryObject({name("/Fields"): ArrayObject([field])})
    writer.add_metadata({"/Title": "Bericht Ben Wendlinger"})
    if password:
        writer.encrypt(password)
    writer.write(str(path))


@pytest.mark.parametrize("with_fitz", [False, True])
def test_pdf_with_a_password_is_named_as_such(tmp_path, monkeypatch, with_fitz):
    if with_fitz:
        pytest.importorskip("fitz")
    monkeypatch.setattr(anonymizer, "FITZ_AVAILABLE", with_fitz, raising=False)
    _hyphenated_pdf(tmp_path / "Bericht.pdf", password="geheim")
    assert anonymizer.DocumentAnonymizer().unreadable_reason(tmp_path / "Bericht.pdf") == "mit einem Passwort geschützt"


@pytest.mark.parametrize("filename, write, expected", [
    ("Hilfeplan_2025.docx", _nested_word, ["{petra} in der Tabelle", "Frau {last} im Formularfeld",
                                           "Frau {last} eingefügt", "Frau {last} geteilt"]),
    ("Kontakte_2025.xlsx", _noted_workbook, ["{petra} in der Tabelle | Handy | 030/", "Mitgliedsnummer | 202400123456",
                                             "{ben} | 030/"]),
    ("Arztbericht_2025.pdf", _hyphenated_pdf, ["{ben} lacht. Frau {last} berichtete vom Eltern-\nund Kindgespräch.",
                                               "Mutter: {petra}"]),
])
def test_every_place_with_text_reaches_the_prompt_under_its_cover_name(workflow, monkeypatch, filename, write, expected):
    monkeypatch.setattr(anonymizer, "FITZ_AVAILABLE", False, raising=False)  # wie in der laufenden Installation
    service, session = workflow({filename: write})
    service.anonymize_to_bundles(session)
    names = session.profile.mappings["names"]
    ben, petra = names[CLIENT[0]], names["Petra Wendlinger"]
    prompt = _prompt(service, session)
    for text in expected:
        assert text.format(ben=ben, petra=petra, last=ben.split()[-1]) in prompt

    [output] = [p for p in service._working_dir(session, "data_ano").rglob("*") if p.is_file()]
    if output.suffix == ".txt":
        assert output.name == "Arztbericht_2025.pdf.txt"
        content = [output.read_bytes()]
    else:
        with zipfile.ZipFile(output) as archive:
            content = [archive.read(name) for name in archive.namelist()]
    assert not [part for part in content if b"linger" in part or b"Petra" in part or b"746112345" in part or b"7675123" in part]


def test_pdf_reads_the_same_with_the_optional_library(tmp_path, monkeypatch):
    pytest.importorskip("fitz")
    _hyphenated_pdf(tmp_path / "Bericht.pdf")
    page = ["Ben Wendlinger lacht. Frau Wendlinger berichtete vom Eltern-", "und Kindgespräch."]
    read = lambda: [line for line in anonymizer._extract_pdf_text(tmp_path / "Bericht.pdf").splitlines() if line]
    monkeypatch.setattr(anonymizer, "FITZ_AVAILABLE", True)
    assert read() == page
    monkeypatch.setattr(anonymizer, "FITZ_AVAILABLE", False, raising=False)
    assert read() == [*page, "Mutter: Petra Wendlinger"]


def test_table_cells_of_a_pdf_stay_apart():
    class Page:
        def extract_text(self, extraction_mode="plain"):
            return "Mobilität      Schulweg\nFrau Muster  kam." if extraction_mode == "layout" else "Mobilität Schulweg\nFrau Muster kam."
    assert anonymizer._pypdf_page_text(Page()) == "Mobilität\nSchulweg\nFrau Muster kam."


def test_numbers_are_phone_numbers_only_under_or_beside_such_a_label():
    sheet = openpyxl.Workbook().active
    for row in (["Name", "Telefon", "Mitgliedsnummer"], ["Petra", 746112345, 123456789], [], ["Konto", 202400123456],
                ["Mobil:", 4917612345678], [100000000], ["Mobilität", 100000000], ["Fax", 12345], ["Betrag", True],
                ["Telefonkosten", 123456789], ["Hotel", 123456789], ["Diensthandy", 7675123], ["Telefon-Nr.", 345678]):
        sheet.append(row)
    short = {"B12": "7675123", "B13": "345678"}
    assert anonymizer._numeric_phones(sheet) == {"B2": "0746112345", "B5": "+4917612345678", **short}
    sheet["B5"] = "030/1234567"  # nach dem Ersetzen: Die Kontrolle danach liest die übrigen Zellen wie vorher
    sheet["B6"] = 123456789
    assert anonymizer._numeric_phones(sheet) == {"B2": "0746112345", **short}


def test_a_number_taken_for_a_phone_is_masked_wherever_it_stands(workflow):
    """„Telefon“ ist hier die Art des Kontakts. Die Aktennummer daneben steht auch ohne das Wort in Zahlenzellen."""
    def contacts(path):
        book = openpyxl.Workbook()
        for row in (["Art", "Dauer", "Aktennummer"], ["Telefon", 30, 4711234], ["Hausbesuch", 60, 4711234]):
            book.active.append(row)
        book.create_sheet("Stunden").append(["Akte", 4711234, 4711235])
        book.save(path)

    def hours(path):
        book = openpyxl.Workbook()
        book.active.append(["Akte", 4711234, "Stunden", 12])
        book.save(path)

    service, session = workflow({"Kontakte_2025.xlsx": contacts, "Stunden_2025.xlsx": hours})
    service.anonymize_to_bundles(session)
    outputs = [p for p in service._working_dir(session, "data_ano").rglob("*") if p.is_file()]
    assert len(outputs) == 2
    values = [cell.value for path in outputs for sheet in openpyxl.load_workbook(path) for row in sheet.iter_rows() for cell in row]
    cover = session.profile.mappings["phones"]["4711234"]
    assert values.count(cover) == 4 and 4711234 not in values
    assert {30, 60, 12, 4711235} <= set(values)


def test_a_known_phone_number_is_masked_in_unlabelled_number_cells(workflow):
    """Ohne „Telefon“ daneben fehlen der Zahl die führende Null oder das Plus der bekannten Nummer."""
    def contacts(path):
        book = openpyxl.Workbook()
        for row in (["Akte", 746112345], ["Mobil", 4917612345678], [], ["Notiz", 4917612345678],
                    ["Betrag", 123456789], ["Anteil", 746112345.5], ["Kontakt", "746112345"], ["Vorwahl", 49746112345],
                    ["Aktenzeichen", "AZ 746112345"], ["Eltern", "07461 12345 / 746112345"]):
            book.active.append(row)
        book.save(path)

    service, session = workflow({"Bericht_2025.txt": "Rückruf unter 07461 12345.", "Kontakte_2025.xlsx": contacts})
    service.anonymize_to_bundles(session)
    sheet = openpyxl.load_workbook(next(service._working_dir(session, "data_ano").rglob("*.xlsx"))).active
    values = [cell.value for row in sheet.iter_rows() for cell in row]
    phones = session.profile.mappings["phones"]
    assert 746112345 not in values and 4917612345678 not in values and 49746112345 not in values
    assert "746112345" not in values
    assert values.count(phones["07461 12345"]) == 3 and values.count(phones["+4917612345678"]) == 2
    assert {123456789, 746112345.5, "AZ 746112345"} <= set(values)
    assert f"{phones['07461 12345']} / {phones['07461 12345']}" in values
    index = anonymizer._phone_index({"07461 12345": "A", "+4917612345678": "B"})
    assert anonymizer._phone_cover_text("746112345 / 017612345678", index) == "A / B"
    assert anonymizer._phone_cover_text("746112345; 4917612345678, 123456", index) == "A; B, 123456"
    assert anonymizer._phone_cover_text("07461/12345", index) == "A"
    assert anonymizer._phone_cover(True, {"1": "x"}) is None and anonymizer._phone_cover(float("nan"), {}) is None
    # Vorwahl 0491 beginnt wie die Ländervorwahl 49.
    assert anonymizer._phone_cover(49112345, anonymizer._phone_index({"0491 12345": "x"})) == "x"
    assert anonymizer._phone_cover("+49 (0) 7461 12345", anonymizer._phone_index({"07461 12345": "y"})) == "y"


def test_two_phone_numbers_with_a_slash_between_do_not_block(direct):
    """Zwei Ersatznummern mit " / " dazwischen las die Ausgabekontrolle als eine unbekannte Nummer."""
    sentence = "Die Eltern sind unter +49 7461 12345 / +49 176 12345678 erreichbar, meist abends."
    masked, restored, _profile = direct(sentence)
    assert masked is not None and restored == sentence
    assert "7461 12345" not in masked and "176 12345678" not in masked


def test_the_way_back_keeps_pictures_and_document_properties(tmp_path):
    doc = anonymizer.Document()
    doc.core_properties.author = "Praxis Muster"
    paragraph = doc.add_paragraph("Tim Berger ")
    paragraph.add_run()._r.append(anonymizer.parse_xml(
        "<w:drawing xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'/>"))
    doc.save(str(tmp_path / "Bericht.docx"))
    profile = anonymizer.AnonymProfile("K_T", "Tim Berger", "01.02.2016", mappings={"names": {"Ben Wendlinger": "Tim Berger"}})
    assert anonymizer.DocumentDeanonymizer().deanonymize_file(str(tmp_path / "Bericht.docx"), profile)[0]
    back = anonymizer.Document(str(tmp_path / "Bericht.docx"))
    assert back.paragraphs[0].text == "Ben Wendlinger "
    assert back.core_properties.author == "Praxis Muster"
    assert back.element.body.findall(".//" + anonymizer.docx_qn("w:drawing"))


def test_word_file_and_its_pdf_do_not_collide(workflow):
    service, session = workflow({"Bericht_2025.txt": "Ben lacht.", "Bericht_2025.pdf": _hyphenated_pdf})
    service.anonymize_to_bundles(session)
    names = sorted(p.name for p in service._working_dir(session, "data_ano").rglob("*") if p.is_file())
    assert names == ["Bericht_2025.pdf.txt", "Bericht_2025.txt"]


# ── Mail, Domain, Anschrift, Kennung: nur der Wert, nie der Satz ─────────────

@pytest.mark.parametrize("sentence", [
    "Das Ziel ist erreicht. Info an die Schule ging raus.",
    "Er liest gern. De Haan ist sein Lieblingsautor.",
    "Kontakt zur Schule lief über info@schule-nord.de, das klappt gut.",
    "Bitte an die Schule (kontakt@schule-nord.de) schicken.",
    "Die Kontonummer fehlt seit 2024 im Antrag.",
    "Die Steuernummer bitte beim Amt erfragen.",
    "Auf dem Sportplatz 2 Runden gelaufen, auf dem Radweg 3 km gefahren.",
    "Ein Therapeut mit 12 Jahren Berufserfahrung.",
    "Er zeigt: ( ) ja ( ) nein ( ) teilweise\nText\nEr zeigt: ( ) ja ( ) nein ( ) teilweise",
    "IBAN\nDas Feld ist leer.",
])
def test_contact_words_do_not_swallow_the_sentence(direct, sentence):
    assert direct(sentence)[0] == sentence


@pytest.mark.parametrize("sentence, value", [
    ("Weitere Informationen stehen unter www.klinik-nord.de und im Flyer.", "www.klinik-nord.de"),
    # Unbekannte Endung mit Klientennamen darin: Früher blieb der Name stehen und der Vorgang war gesperrt.
    ("Die Ergotherapie steht unter www.ergo-wendlinger.example im Netz.", "www.ergo-wendlinger.example"),
    ("Termine bucht man über https://praxis-wendlinger.io/termine, das geht schnell.", "praxis-wendlinger.io"),
    ("Bericht per Mail an k o n t a k t @ klinik . d e geschickt.", "k o n t a k t @ klinik . d e"),
    ("Bitte an kontakt @ klinik-nord . de bitte schreiben.", "kontakt @ klinik-nord . de"),
    ("Der Termin fand in der Musterstr. 12 statt, wir waren zu zweit.", "Musterstr. 12"),
    ("Sie wohnt jetzt im Waldweg 7 und fährt mit dem Bus.", "Waldweg 7"),
    ("Die IBAN DE89 3704 0044 0532 0130 00 ist in der Akte hinterlegt.", "DE89 3704 0044 0532 0130 00"),
    ("Die Kontonummer bei der Bank lautet 123456789 und ist dem Amt bekannt.", "123456789"),
    ("Kto. 4711 0815 bei der Bank.", "4711 0815"),
    ("Auf dem Briefbogen steht USt-IdNr.: DE123456789", "DE123456789"),
    ("Steuernummer 12/345/67890 liegt vor.", "12/345/67890"),
])
def test_contact_values_are_masked_without_the_sentence(direct, sentence, value):
    masked, restored, _profile = direct(sentence)
    assert value not in masked and restored == sentence
    before, after = sentence.split(value)
    assert masked.startswith(before) and masked.endswith(after)


@pytest.mark.parametrize("line, kept", [
    ("Patient: Ben Wendlinger, Lindenweg 4, 79650 Schopfheim, Tel. 07761 123456, Diagnose F84.0, Medikation: Valproat 300 mg",
     ("Diagnose F84.0", "Medikation: Valproat 300 mg")),
    ("Telefon 07761 123456, Lindenweg 4: Mutter meldet Krampfanfall, Ben im Krankenhaus.", ("Krampfanfall", "im Krankenhaus")),
    ("E-Mail: p.wendlinger@post.example, Mutter berichtet Schlafprobleme, Ben verweigert Essen",
     ("Mutter berichtet Schlafprobleme", "verweigert Essen")),
    ("| Mutter | Petra Wendlinger | Lindenweg 4, 79650 Schopfheim | 07761 123456 | alleiniges Sorgerecht, Epilepsie |",
     ("alleiniges Sorgerecht, Epilepsie",)),
])
def test_notes_beside_contact_data_stay_readable(direct, line, kept):
    masked, restored, _profile = direct(line + "\nBen lacht.")
    assert restored == line + "\nBen lacht."
    assert all(part in masked for part in kept), masked
    assert not any(private in masked for private in ("Lindenweg", "123456", "endlinger", "post.example")), masked


def test_a_pure_letterhead_is_still_replaced_as_a_whole(direct):
    masked, _restored, _profile = direct("Lindenweg 4, 79650 Schopfheim, Tel. 07761 123456, info@praxis-nord.example\nBen lacht.")
    assert masked.startswith("[KONTAKTZEILE_") and "Schopfheim" not in masked


def test_mail_to_an_office_address_passes(workflow):
    """Scan und Ausgabesperre urteilen gleich: eine Amtsadresse, die stehen bleibt, sperrt die Akte nicht."""
    service, session = workflow({"Mail.eml": (
        "From: Petra Wendlinger <petra.wendlinger@gmx.de>\nTo: info@landkreis-talheim.de\nSubject: Termin\n"
        "Date: Wed, 15 Jan 2025 08:14:00 +0100\nContent-Type: text/plain; charset=utf-8\n"
        "Content-Transfer-Encoding: 8bit\n\nGuten Tag,\nBen ist krank.\nPetra Wendlinger\n"
    )})
    prompt = service.generate_prompt(session, include_wissensdatenbank=False, cloud=True)
    assert "ist krank" in prompt and "endlinger" not in prompt and "gmx.de" not in prompt


# --- Namen, die Alltagswörter sind, Einrichtungen und Krankheitsnamen ---

@pytest.mark.parametrize("surname", ["Vogel", "Bauer", "Richter", "Fischer", "Hartung", "Asperger"])
@pytest.mark.parametrize("sentence", [
    "Sehr geehrte Frau {}, anbei der Entwurf des Berichts.",
    "Der Anruf von Frau {} kam spät, danach sprach Herr {} mit Ben.",
])
def test_titled_everyday_surname_is_masked_in_both_paths(direct, workflow, sentence, surname):
    text = sentence.format(surname, surname)
    masked, restored, _ = direct(text)
    assert surname not in masked
    assert restored == text
    service, session = workflow({"akte.txt": text})
    service.anonymize_to_bundles(session)
    assert surname not in _prompt(service, session)


@pytest.mark.parametrize("sentence", [
    "Die Großmutter lebt in einem Pflegeheim.",
    "In der Vorschule Regeln geübt.",
    "Das Autismuszentrum Konzept sieht Pausen vor.",
    "Die Förderschule Klasse 5 macht einen Ausflug.",
])
def test_generic_institution_word_stays(direct, sentence):
    assert direct(sentence)[0] == sentence


@pytest.mark.parametrize("name", [
    "Pflegeheim Sankt Anna", "Therapiezentrum Sonnenhof", "Musikschule Talheim", "Pestalozzischule Talheim",
])
def test_named_institution_is_masked_as_a_whole(direct, name):
    text = f"Das Treffen war im {name} am Vormittag."
    masked, restored, _ = direct(text)
    assert not any(word in masked for word in name.split())
    assert masked.startswith("Das Treffen war im ") and masked.endswith(" am Vormittag.")
    assert restored == text


@pytest.fixture
def real_ner():
    ready, reason = anonymizer.ner_ready()
    if not ready:
        pytest.skip(reason)


REAL_NER_SENTENCES = [
    "Der Umfang der Maßnahme beträgt zwei Termine je Woche.",
    "Der Elternbeirat trifft sich im Zimmer 12.",
    "Ein Therapeut mit 12 Jahren Berufserfahrung leitet die Gruppe.",
    "Vielen Dank für das gute Gespräch am Freitag.",
    "Daheim klappt das Anziehen mit einem Bildplan.",
    "Verdacht auf Asperger Autismus nach ICD-10.",
    "Der Fachdienst Autismus begleitet die Maßnahme.",
    "Thema der Stunde war das Warten in der Leseecke.",
]


@pytest.mark.parametrize("sentence", REAL_NER_SENTENCES)
def test_real_ner_keeps_ordinary_nouns(tmp_path, real_ner, sentence):
    path = tmp_path / "akte.txt"
    path.write_text(sentence, encoding="utf-8")
    service = anonymizer.DocumentAnonymizer()
    ok, _count, output = service.anonymize_file_with_output(str(path), service.create_profile(*CLIENT))
    assert ok and output.read_text(encoding="utf-8") == sentence


@pytest.mark.parametrize("name", [
    "Kofi", "Aylin", "Svetlana", "Tannhäuser", "Ngozi", "Öztürk", "Kowalski", "Hartung", "Emil", "Dilara",
])
def test_real_ner_confirmation_keeps_names(real_ner, name):
    text = f"Ben spielt gern mit {name} im Garten."
    scan = anonymizer.DocumentAnonymizer().scan_text_for_sensitive_data
    unconfirmed = scan(text)["ner_person_names"]
    confirmed = scan(text, confirm_names=True)["ner_person_names"]
    assert any(name in hit for hit in unconfirmed) == any(name in hit for hit in confirmed)


# --- Tarnnamen ---

def test_cover_names_are_neither_childrens_names_nor_everyday_words():
    """Hieß ein Dritter wie der Tarnname, wurde der Klient verwechselt oder die Akte gesperrt."""
    common = anonymizer.DEUTSCHE_VORNAMEN_M | anonymizer.DEUTSCHE_VORNAMEN_W
    assert not common & {name.casefold() for name in anonymizer.TARN_VORNAMEN}
    assert all(name.startswith("Tarn") for name in anonymizer.TARN_NACHNAMEN)
    # Kein Name steckt am Anfang eines anderen, auch nicht über die Genitivendung.
    pool = sorted(name.casefold() for name in anonymizer.TARN_NACHNAMEN)
    assert not [(a, b) for a, b in zip(pool, pool[1:]) if b.startswith(a)]


def test_a_large_case_with_long_names_keeps_every_cover_surname_apart(workflow):
    """14 Personen mit je zwei Mittelwörtern verbrauchten 18 Tarnnachnamen; danach kam ein Mittelname als Nachname zurück."""
    letters = "ABCDEFGHIJKLMN"
    people = [f"Vor{c.lower()}na Mit{c.lower()}la Zwi{c.lower()}ra Nach{c.lower()}mann" for c in letters]
    _service, session = workflow({"akte.txt": "Alles gut."}, name=people[0], parents=people[1:])
    names = session.profile.mappings["names"]
    extra = [names[word] for person in people for word in person.split()[1:]]
    assert len(set(extra)) == len(extra)


def test_group_file_comes_back_unchanged_with_any_cover_name(direct, ner):
    ner += ["Noah", "Finn", "Paul"]
    text = "Ben spielte mit Noah, Finn und Paul. Frau Bauer kam dazu. Ben malte einen Vogel und ging in den Keller."
    for _ in range(12):
        masked, restored, _profile = direct(text)
        assert "Noah" not in masked and "Ben " not in masked
        assert restored == text


# --- Orte auf -heim ---

def test_institution_name_ends_at_the_line(direct):
    text = "Waldweg 7, 79585 Talheim\n\nVon: Sandra\nPestalozzischule Talheim\nDatum: 12.03.2025\n"
    masked, restored, _ = direct(text)
    assert "Talheim" not in masked and "\n\nVon: " in masked and "\nDatum: 12.03.2025\n" in masked
    assert restored == text


def test_allowed_domain_does_not_block_because_of_the_home_town(workflow):
    terms, part = ["Talheim", "Wendlinger"], "An: s.behrend@landkreis-talheim.de"
    rws._assert_no_identity_terms(terms, part, case_parts=(part,), allowed=["landkreis-talheim.de"])
    for leak in (part + " in Talheim", "x@talheim.de", "p.wendlinger@landkreis-talheim.de"):
        with pytest.raises(rws.PromptPrivacyError):
            rws._assert_no_identity_terms(terms, leak, case_parts=(leak,), allowed=["landkreis-talheim.de"])


def test_real_name_inside_a_relatives_phrase_still_blocks_the_prompt():
    phrase = "Die Mutter von Ben leidet an [FAMILIENANAMNESE_001_ANON]"
    with pytest.raises(rws.PromptPrivacyError):
        rws._assert_no_identity_terms(["Ben"], "Bitte ben loben", case_parts=("Bitte ben loben",),
                                      allowed=["Balduin Tarnau", phrase])


# --- Ein eingesetzter Ersatz bleibt, wie er ist ---

@pytest.fixture
def there_and_back(workflow):
    """Text (oder Dateien) -> (anonymisierte Dateien, zurückübersetzte Dateien) über den ganzen Cloud-Weg."""
    def run(files, **kwargs):
        files = files if isinstance(files, dict) else {"Protokoll_2025.txt": files}
        service, session = workflow(files, **kwargs)
        service.anonymize_to_bundles(session)
        ano = service._working_dir(session, "data_ano")
        masked = {path.name: path.read_text(encoding="utf-8") for path in sorted(ano.rglob("*")) if path.is_file()}
        prompt = _prompt(service, session)
        for text in masked.values():  # das Bundle durchläuft die Ersetzung ein zweites Mal
            assert text.strip().splitlines()[-1] in prompt
        return masked, {name: service._deanonymize_text(text, session.profile) for name, text in masked.items()}
    return run


@pytest.mark.parametrize("word, text, placeholder", [
    ("Beruf", "Beruf der Mutter: Altenpflegerin.\n", "[BERUF_ANGEHOERIGE_001_ANON]"),
    ("Familienanamnese", "Eigenanamnese unauffällig, Familienanamnese: Der Onkel leidet an Epilepsie.\n",
     "[FAMILIENANAMNESE_001_ANON]"),
    ("Kennung", "Die Kennung ist neu, IBAN DE12 5001 0517 5407 3249 31.\n", "KENNUNG_"),
    ("Alter", "Das Alter zählt, Ben ist 8 Jahre alt.\n", "[ALTER_001_ANON]"),
])
def test_a_found_name_never_rewrites_a_placeholder(direct, there_and_back, ner, word, text, placeholder):
    """Die Namenserkennung hält auch Wörter wie "Beruf" für Namen; "BERUF" steht dann im Platzhalter."""
    ner.append(word)
    masked, restored, _profile = direct(text)
    assert placeholder in masked and restored == text
    masked, restored = there_and_back(text)
    assert placeholder in masked["Protokoll_2025.txt"] and restored["Protokoll_2025.txt"] == text


def test_replacements_run_over_the_original_text_only():
    swap = [("Waldschule", "Bergschule"), ("Bergschule", "Waldschule")]
    text = "Erst Waldschule, dann Bergschules Hof."
    once, count = anonymizer._apply_replacements(text, swap)
    assert (once, count) == ("Erst Bergschule, dann Waldschules Hof.", 2)
    assert anonymizer._apply_replacements(once, swap)[0] == text
    # Der Text um einen Platzhalter stammt aus der Akte und wird weiter ersetzt.
    phrase = [("Der Vater von Ben hat Gicht", "Der Vater von Ben hat [X_001_ANON]"), ("Ben", "Adalwin")]
    assert anonymizer._apply_replacements("Der Vater von Ben hat Gicht.", phrase)[0] == (
        "Der Vater von Adalwin hat [X_001_ANON].")


# --- Einrichtungen: eindeutig, jede Schreibweise, auch in Adressen ---

TREES = ("Linden", "Eichen", "Birken", "Ahorn", "Buchen", "Tannen", "Sonnen", "Mond", "Stern", "Regen", "Bach",
         "Berg", "Wald")


def test_every_institution_gets_its_own_cover_name(direct, there_and_back):
    """Die echten Namen decken alle früheren Ersatzvorsätze ab, der Test hängt also nicht vom Zufall ab."""
    real = [tree + kind for kind in ("schule", "heim", "klinik") for tree in TREES]
    text = "".join(f"Ben kennt die {name} gut.\n" for name in real)
    masked, restored, profile = direct(text)
    covers = profile.mappings["institutions"]
    assert restored == text and not any(name in masked for name in real)
    assert len(set(covers.values())) == len(covers) and not set(covers.values()) & set(covers)
    masked, restored = there_and_back(text)
    assert restored["Protokoll_2025.txt"] == text and "Waldschule" not in masked["Protokoll_2025.txt"]


@pytest.mark.parametrize("text, gone", [
    ("68159 MANNHEIM\nDie Familie lebt in Mannheim. Der Mannheimer Arzt kennt Mannheims Schulen.\n", "mannheim"),
    ("PESTALOZZISCHULE\nSchulbericht\nBen besucht die Pestalozzischule.\n", "pestalozzi"),
    ("PESTALOZZISCHULE TALHEIM\nBen besucht die Pestalozzischule Talheim.\n", "pestalozzi"),
    ("Ben besucht die Pestalozzischule, siehe www.pestalozzischule-oberfeld.de im Netz.\n", "pestalozzi"),
    ("Die Pestalozzischule ist unter sekretariat@pestalozzischule-oberfeld.example erreichbar und antwortet schnell.\n",
     "pestalozzi"),
    ("Die Hölderlinschule schrieb von info@hoelderlinschule.example aus.\n", "lderlin"),
    ("Das Pflegeheim Sankt Anna schrieb von info@pflegeheim-sankt-anna.example aus.\n", "anna"),
])
def test_institution_disappears_in_every_spelling(direct, there_and_back, text, gone):
    masked, restored, _profile = direct(text)
    assert masked is not None and gone not in masked.casefold() and restored == text
    masked, restored = there_and_back(text)
    assert gone not in masked["Protokoll_2025.txt"].casefold() and restored["Protokoll_2025.txt"] == text


def test_mail_address_naming_the_institution_is_replaced(there_and_back):
    mail = ("From: Sekretariat <info@landkreis-oberfeld.example>\nTo: Autismuspraxis <kontakt@autismuspraxis-tal.example>\n"
            "Subject: Termin\nMIME-Version: 1.0\nContent-Type: text/plain; charset=utf-8\n\nBen kommt morgen.\n")
    masked, _restored = there_and_back({"Email_Schule.eml": mail, "Protokoll_2025.txt": "Ben malte.\n"})
    (text,) = [text for name, text in masked.items() if name.endswith(".eml")]
    assert "autismuspraxis" not in text.casefold() and "info@landkreis-oberfeld.example" in text


# --- Gewöhnliche Wörter sind weder Anschrift noch Einrichtung ---

@pytest.mark.parametrize("text", [
    "Im Quartal 2 wurden 12 Termine wahrgenommen.",
    "Im Handlungsfeld 3 und im Lernfeld 4 zeigte sich Fortschritt, das Wortfeld 2 folgt.",
    "Auf dem Spielfeld 1 wurde geübt, am Arbeitsplatz 3 gerechnet, Lösungsweg 2 half.",
    "Der Ausflug ging ins Einkaufszentrum, danach ins Bewegungszentrum.",
    "Das Sprachzentrum und die Holzwerkstatt haben geöffnet.",
])
def test_ordinary_words_are_neither_address_nor_institution(direct, text):
    masked, _restored, profile = direct(text)
    assert masked == text and not profile.mappings["addresses"] and not profile.mappings.get("institutions")


@pytest.mark.parametrize("text, private", [
    ("Die Familie wohnt im Rosenfeld 3.", "Rosenfeld 3"),
    ("Die Familie wohnt im Wiesental 7.", "Wiesental 7"),
    ("Die Familie wohnt Lindenhof 4a.", "Lindenhof 4a"),
    ("Die Familie wohnt Am Spielfeld 1, 79585 Talheim.", "Spielfeld 1, 79585 Talheim"),
    ("Die Familie wohnt in der Gartenstrasse 7.", "Gartenstrasse 7"),
    ("Ben besucht das Sprachzentrum Talheim.", "Sprachzentrum Talheim"),
    ("Ben besucht die Holzwerkstatt Sonnenberg.", "Holzwerkstatt Sonnenberg"),
])
def test_real_addresses_and_institutions_are_still_replaced(direct, text, private):
    masked, restored, _profile = direct(text)
    assert private not in masked and restored == text


# --- Was die Sperre findet, findet auch die Ersetzung ---

@pytest.mark.parametrize("text, gone", [
    ("Frau Sommer leitet die Praxis, info@praxis-sommer.example ist die Adresse.\n", "sommer"),
    ("WENDLINGER, BEN\nBen Wendlinger kam zum Gespräch.\n", "wendlinger"),
    ("KOWALSKI, KLASSENLEITUNG\nFrau Kowalski kam zum Gespräch.\n", "kowalski"),
    ("Heute kam Ben\nWendlinger mit Petra\nWendlinger und Ben  Wendlinger ging.\n", "wendlinger"),
    ("Beruf der Mutter: Altenpflegerin\nBeruf des Vaters: KFZ-Mechatroniker\nGeschwister: zwei\n", "mechatroniker"),
])
def test_names_and_professions_disappear_and_come_back(direct, there_and_back, text, gone):
    masked, restored, _profile = direct(text)
    assert masked is not None and gone not in masked.casefold() and restored == text
    masked, restored = there_and_back(text)
    assert gone not in masked["Protokoll_2025.txt"].casefold() and restored["Protokoll_2025.txt"] == text


def test_many_contacts_never_share_a_cover_value(direct):
    text = "".join(f"Kontakt wendlinger{i}@post.example, Besuch in der Lindenstraße {i}.\n" for i in range(1, 80))
    _masked, restored, profile = direct(text)
    assert restored == text
    for category in ("emails", "addresses"):
        assert len(set(profile.mappings[category].values())) == 79


@pytest.mark.parametrize("old, cover, text", [
    ("Praxis Sommer", "Tarnlindenpraxis", "Das Team der Praxis Sommers kam."),  # Tarnname endet auf s
    ("Jonas", "Adalwin", "Jonas' Mutter kam, Jonas auch."),  # Original endet auf s
])
def test_genitive_comes_back_exactly(old, cover, text):
    from hub._services.document.anonymizer_service import _apply_replacements

    masked, _count = _apply_replacements(text, [(old, cover)])
    assert old not in masked and _apply_replacements(masked, [(cover, old)])[0] == text


@pytest.mark.parametrize("text, gone", [
    ("Er wohnt im Birkenring 12 Hinterhaus.", ["Birkenring"]),
    ("Anschrift: Birkenring 12 Hinterhaus, 79541 Lörrach", ["Birkenring", "79541", "Lörrach"]),
    ("Birkenring 12 Hinterhaus 2. OG links, 79541 Lörrach", ["Birkenring", "79541", "Lörrach"]),
    ("Birkenstraße 12, Hinterhaus, 79541 Lörrach", ["Birkenstraße", "79541", "Lörrach"]),
])
def test_house_part_does_not_hide_the_address(direct, text, gone):
    masked, restored, _ = direct(text)
    assert not [value for value in gone if value in masked], masked
    assert restored == text


@pytest.mark.parametrize("text", [
    "Sportplatz 2 Runden gelaufen.", "Sportplatz 2 Hausaufgaben erledigt.", "Arbeitsplatz 3 Haus 2 ist frei.",
    "Lernfeld 4 Eingangstest", "Im Spielfeld 2 Tore geschossen.",
])
def test_counted_place_words_stay(direct, text):
    assert direct(text)[0] == text


@pytest.mark.parametrize("text", [
    "Kontakt: Mareike Sonntag, Lindenweg 4, Tel. 07621 123456, Schulbegleitung Integrationskraft Gruppe Vormittag",
    "Mareike Sonntag, Lindenweg 4, 79541 Lörrach, Tel. 07621 123456, erreichbar montags mittwochs freitags vormittags",
    "Ansprechpartnerin Mareike Sonntag, Lindenweg 4, Tel. 07621 123456, Diagnose Autismus, Therapie Logopädie",
    "Tel. 07621 123456, Petra von Sonntag, Bereichsleitung, Frühförderung, Beratung, Diagnostik",
])
def test_name_in_a_contact_line_with_other_content_is_replaced(direct, text):
    """Die Namenserkennung meldet hier nichts, die Zeile wird wegen des Inhalts nicht als Ganzes ersetzt."""
    masked, restored, _ = direct(text)
    assert "Mareike" not in masked and "Petra" not in masked and "Sonntag" not in masked
    assert text.rsplit(", ", 1)[1] in masked
    assert restored == text


def test_content_in_a_contact_line_is_no_name(direct):
    text = "Diagnose Autismus, Tel. 07621 123456, Medikation Risperidon, Therapie Logopädie, Gruppe Vormittag"
    masked, restored, _ = direct(text)
    assert masked.startswith("Diagnose Autismus, ") and masked.endswith(text.split(", ", 2)[2])
    assert restored == text
