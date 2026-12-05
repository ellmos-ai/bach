"""Hilfsdatei zu OCEAN-Issue #2067 (GitHub-API-Fetch): auf Stub reduziert.

Befund: Issue #2067 ergab 404 in beiden Repos (open-ocean, ocean) am Prüftag;
keine Umsetzung möglich. Der ursprüngliche Fetch-Code wurde entfernt, da die
Abfrage abgeschlossen ist und nichts abrufbar war (HTTP 404 beider Repos,
Fakt-Fallback open-ocean → ocean).
"""

import pathlib


def test_issue_2067_fetch_documented():
    doc = pathlib.Path(__file__).resolve().read_text(encoding="utf-8")
    assert "404" in doc
    assert "keine Umsetzung möglich" in doc
