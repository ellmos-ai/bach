"""Von weiteren Personen wird jeder Namensbestandteil erkannt, auch wenn er allein steht."""

import re
import sys
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

import pytest

SYSTEM_ROOT = Path(__file__).parent.parent
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from hub._services.document import anonymizer_service as core  # noqa: E402

PHRASE = "nur-fuer-den-test-2024"


def service():
    return core.DocumentAnonymizer()


def run(tmp_path: Path, others, text, profile=None):
    profile = profile or service().create_profile("Quirin Zwetschgenbaum", "01.01.2015", weitere_namen=others)
    path = tmp_path / "a.txt"
    path.write_text(text, encoding="utf-8")
    assert service().anonymize_file(str(path), profile)[0]
    return profile, path, path.read_text(encoding="utf-8")


def restore(path: Path, profile):
    assert core.DocumentDeanonymizer().deanonymize_file(str(path), profile)[0]
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("others, text, gone", [
    (["Ottilie Kranewitter"], "Ottilie half ihm dabei.", "Ottilie"),
    (["Ottilie Kranewitter"], "Bei Kranewitter klappte es.", "Kranewitter"),
    (["Ottilie Kranewitter"], "Ottilies Heft und Kranewitters Rat.", "Ottilie"),
    (["Kranewitter, Ottilie"], "Ottilie kam.", "Ottilie"),
    (["Anna-Brunhild Kranewitter"], "Brunhild und Anna kamen.", "Brunhild"),
    (["Ottilie von Kranewitter"], "Kranewitter kam von der Pause.", "Kranewitter"),
    (["Frau Ottilie Kranewitter"], "Ottilie kam.", "Ottilie"),
])
def test_each_part_is_replaced_and_restored(tmp_path: Path, others, text, gone):
    profile, path, out = run(tmp_path, others, text)

    assert gone not in out
    assert "von der Pause" in out or "von der Pause" not in text
    assert restore(path, profile) == text


def test_shared_parts_stay_distinct_on_the_way_back(tmp_path: Path):
    text = "Ottilie Kranewitter, Ottilie Moosbrugger und Brunhild Kranewitter. Brunhild half Ottilie."
    profile, path, out = run(tmp_path, ["Ottilie Kranewitter", "Ottilie Moosbrugger", "Brunhild Kranewitter"], text)

    assert not any(word in out for word in ("Ottilie", "Kranewitter", "Moosbrugger", "Brunhild"))
    assert restore(path, profile) == text


@pytest.mark.parametrize("client, others, text", [
    ("Ottilie Koch", [], "KOCH"),
    ("Ottilie Koch", [], "Name: KOCH"),
    ("Ottilie Koch", [], "KOCH, Ottilie"),
    ("Ottilie Koch", [], "KOCH holt ihn ab."),
    ("Ottilie Koch", [], "Die KOCH Familie."),
    ("Ottilie Koch", [], "Ottilie KOCH"),
    ("Quirin Zwetschgenbaum", ["Frau Koch"], "KOCH, Ottilie"),
    ("Quirin Zwetschgenbaum", ["Frau Koch"], "Koch holt ihn ab."),
    ("Quirin Zwetschgenbaum", ["Frau Koch"], "Am Ende ging er. Koch blieb."),
    ("Quirin Zwetschgenbaum", ["Herr Li"], "LI, Wei"),
    ("Wei Li", [], "LI, Wei"),
])
def test_surname_that_is_also_a_word_never_stays(tmp_path: Path, client, others, text):
    profile = service().create_profile(client, "01.01.2015", weitere_namen=others)
    _, path, out = run(tmp_path, others, text, profile)

    assert not {"koch", "li"} & set(re.findall(r"\w+", out.casefold())), out
    assert restore(path, profile) == text


@pytest.mark.parametrize("link", [
    "https://amt.example/OttilieKranewitter",
    "https://amt.example/?n=ottiliekranewitter",
    "https://amt.example/?n=Ottilie%2520Kranewitter",
])
def test_joined_or_doubly_encoded_name_in_a_link_fails_closed(tmp_path: Path, link):
    profile = service().create_profile("Quirin Zwetschgenbaum", "01.01.2015", weitere_namen=["Ottilie Kranewitter"])
    path = tmp_path / "a.md"
    path.write_text(f"[Akte]({link})", encoding="utf-8")

    assert not service().anonymize_file(str(path), profile)[0]


@pytest.mark.parametrize("entry", ["Frau Dr. Ottilie Sommer", "Dipl.-Psych. Ottilie Sommer"])
def test_titles_of_an_entry_are_not_names(entry):
    names = service().create_profile("Quirin Zwetschgenbaum", "01.01.2015", weitere_namen=[entry]).mappings["names"]

    assert "Ottilie" in names and "Sommer" in names
    assert not {"Frau", "Dr.", "Dr", "Dipl.-Psych.", "Frau Dr"} & set(names)


@pytest.mark.parametrize("surname", ["Le", "Am", "An", "Neu", "Lange", "Bauer", "Ott"[:2]])
def test_short_or_word_like_surname(tmp_path: Path, surname):
    text = f"{surname} war schon da. Dann kam {surname} dazu. Frau {surname} blieb."
    profile, path, out = run(tmp_path, [f"Ottilie {surname}"], text)

    assert not out.startswith(f"{surname} war")
    assert f"kam {surname}" not in out and f"Frau {surname}" not in out
    assert restore(path, profile) == text


def test_skipped_officials_are_reported_without_names(capsys):
    anonymizer = service()
    anonymizer.global_whitelist["titles"] = ["Amtsrat"]

    profile = anonymizer.create_profile("Quirin Zwetschgenbaum", "01.01.2015",
                                        weitere_namen=["Amtsrat Kranewitter", "Ottilie Sommer"])

    assert profile.skipped_officials == 1
    out = capsys.readouterr().out
    assert "1 Eintr" in out and "Kranewitter" not in out


@pytest.mark.parametrize("name", ["Herrmann", "Herrlich", "Pdarsky", "Frauke Lindner", "Ida Frauendorf"])
def test_names_that_start_like_a_title_stay_whole(name: str):
    mappings = {"names": {"Quirin": "Adalwin"}}
    service()._add_scanned_mappings(mappings, {"ner_person_names": [f"Quirin und {name}"]})

    assert name in mappings["names"], mappings["names"]


# Nachname -> Satz mit demselben Wort in seiner gewoehnlichen Bedeutung ("" = keins)
SURNAMES = {
    "Herrmann": "", "Herrlich": "Das Wetter war herrlich.", "Herrndorf": "", "Frauendorf": "", "Frauenholz": "",
    "Frauke": "", "Drews": "", "Drechsler": "", "Profit": "Der Profit war klein.", "Profe": "", "Medick": "",
    "Meder": "", "Pdarsky": "", "Dentler": "", "Naterer": "", "Juraschek": "", "Philipp": "", "Habila": "",
    "Dorn": "Ein dorn steckte im Finger.", "Lange": "Wir warten lange.", "Neu": "Sie ist neu hier.",
    "Klein": "Das Heft ist klein.", "Kurz": "Er blieb nur kurz.", "Gut": "Das ging gut.", "Bald": "Bis bald.",
    "Sommer": "Im Sommer war es warm.", "Winter": "Der Winter kam.", "Freitag": "Am Freitag ist frei.",
    "Mai": "Im Mai blüht es.", "Engel": "Sie malte einen Engel.", "König": "Der König lacht.",
    "Vogel": "Ein Vogel sang.", "Wolf": "Der Wolf heult.", "Stein": "Er warf einen Stein.",
    "Bauer": "Der Bauer pflügt.", "Schwarz": "Die Tafel ist schwarz.", "Weiß": "Die Wand ist weiß.",
    "Stark": "Der Wind war stark.", "Koch": "Der Koch rief.", "Fuchs": "Ein Fuchs lief vorbei.",
    "Richter": "Der Richter kam.", "Frank": "Er sprach frank und frei.",
}


@pytest.mark.parametrize("surname, ordinary", SURNAMES.items())
@pytest.mark.parametrize("suffix", [".txt", ".eml"])
def test_surname_is_replaced_or_the_file_is_refused(tmp_path: Path, surname: str, ordinary: str, suffix: str):
    text = f"Frau {surname} kam heute.\nGestern hat {surname} angerufen.\n{ordinary}\n"
    profile = service().create_profile("Quirin Zwetschgenbaum", "01.01.2015", weitere_namen=[f"Ottilie {surname}"])
    path = tmp_path / f"a{suffix}"
    if suffix == ".txt":
        path.write_text(text, encoding="utf-8")
    else:
        message = EmailMessage()
        message["From"] = "stelle@amt.example"
        message.set_content(text)
        message.add_alternative("".join(f"<p>{line}</p>" for line in text.splitlines()), subtype="html")
        path.write_bytes(message.as_bytes())

    accepted = service().anonymize_file(str(path), profile)[0]
    if surname.lower() in ordinary.replace(".", "").split():  # "lange" neben Frau Lange: lieber ablehnen
        assert not accepted
        return
    assert accepted
    out = path.read_text(encoding="utf-8") if suffix == ".txt" else "".join(
        part.get_content() for part in BytesParser(policy=policy.default).parsebytes(path.read_bytes()).walk()
        if part.get_content_maintype() == "text")
    assert f"Frau {surname}" not in out and f"hat {surname} angerufen" not in out, out
