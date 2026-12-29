"""Von weiteren Personen wird jeder Namensbestandteil erkannt, auch wenn er allein steht."""

import sys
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


def test_word_like_name_is_replaced_only_as_a_name(tmp_path: Path, capsys):
    text = "Frau Sommer kam. Der Sommer war heiß."
    profile, path, out = run(tmp_path, ["Ottilie Sommer"], text)

    assert "Frau Sommer" not in out and "Der Sommer war heiß." in out
    assert "ohne Namensbezug" in capsys.readouterr().out
    assert restore(path, profile) == text


def test_word_like_names_survive_the_key_file(tmp_path: Path):
    profile = service().create_profile("Quirin Zwetschgenbaum", "01.01.2015", weitere_namen=["Ottilie Sommer"])
    key = tmp_path / "k.enc"
    core.encrypt_key_file(profile, str(key), PHRASE)

    assert "Sommer" in core.decrypt_key_file(str(key), PHRASE).word_names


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


@pytest.mark.parametrize("title", [
    "Frau Dr.", "Dr. med.", "Herr Prof. Dr. phil.", "Dipl.-Psych.", "Frau Dipl.-Päd.", "Fr. Dr. med.",
])
def test_word_like_name_after_a_chain_of_titles(tmp_path: Path, title):
    text = f"Es kam {title} Sommer. Der Sommer war heiß."
    profile, path, out = run(tmp_path, ["Ottilie Sommer"], text)

    assert f"{title} Sommer" not in out and "Der Sommer war heiß." in out
    assert out.startswith(f"Es kam {title} "), out
    assert restore(path, profile) == text


@pytest.mark.parametrize("entry", ["Frau Dr. Ottilie Sommer", "Dipl.-Psych. Ottilie Sommer"])
def test_titles_of_an_entry_are_not_names(entry):
    names = service().create_profile("Quirin Zwetschgenbaum", "01.01.2015", weitere_namen=[entry]).mappings["names"]

    assert "Ottilie" in names and "Sommer" in names
    assert not {"Frau", "Dr.", "Dr", "Dipl.-Psych.", "Frau Dr"} & set(names)


@pytest.mark.parametrize("surname", ["Le", "Am", "An", "Neu", "Lange", "Bauer", "Ott"[:2]])
def test_short_or_word_like_surname(tmp_path: Path, surname):
    text = f"{surname} war schon da. Dann kam {surname} dazu. Frau {surname} blieb."
    profile, path, out = run(tmp_path, [f"Ottilie {surname}"], text)

    assert out.startswith(f"{surname} war")
    assert f"kam {surname}" not in out and f"Frau {surname}" not in out
    assert restore(path, profile) == text


def test_article_keeps_the_ordinary_word(tmp_path: Path):
    text = "Sie ging zum Bauer und sah den Bauer."
    _, _, out = run(tmp_path, ["Ottilie Bauer"], text)

    assert out == text


def test_skipped_officials_are_reported_without_names(capsys):
    anonymizer = service()
    anonymizer.global_whitelist["titles"] = ["Amtsrat"]

    profile = anonymizer.create_profile("Quirin Zwetschgenbaum", "01.01.2015",
                                        weitere_namen=["Amtsrat Kranewitter", "Ottilie Sommer"])

    assert profile.skipped_officials == 1
    out = capsys.readouterr().out
    assert "1 Eintr" in out and "Kranewitter" not in out
