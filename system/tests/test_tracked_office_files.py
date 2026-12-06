# SPDX-License-Identifier: MIT
"""Keine getrackten Office- oder Mail-Dateien außer der Erlaubtliste.

Berichte, Vorlagen und Mails gehören nicht ins Repo. .gitignore sperrt die Endungen;
dieser Test fängt, was per ``git add -f`` oder vor der Sperre hineinkam.
"""

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).with_name("office_mail_allowlist.txt")
EXTENSIONS = (
    "docx",
    "doc",
    "docm",
    "dotx",
    "xlsx",
    "xls",
    "xlsm",
    "pptx",
    "ppt",
    "odt",
    "ods",
    "odp",
    "pdf",
    "rtf",
    "msg",
    "eml",
)
OFFICE_OR_MAIL = re.compile(rf"\.(?:{'|'.join(EXTENSIONS)})$", re.IGNORECASE)


def _git(*args) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(REPO), *args], capture_output=True, check=False
        )
    except OSError:
        pytest.skip("git fehlt")
    if res.returncode > 1:  # 128: kein Git-Checkout (z. B. installiertes Paket)
        pytest.skip("kein Git-Checkout")
    return res.stdout.decode("utf-8")


def _allowlist() -> dict:
    entries = {}
    for line in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            path, _, reason = line.partition("|")
            entries[path.strip()] = reason.strip()
    return entries


def _tracked() -> list:
    return [p for p in _git("ls-files", "-z").split("\0") if p]


def test_no_tracked_office_or_mail_files_outside_the_allowlist():
    allowed = _allowlist()
    offenders = sorted(
        p for p in _tracked() if OFFICE_OR_MAIL.search(p) and p not in allowed
    )
    assert not offenders, (
        f"Office-/Mail-Dateien getrackt, aber nicht erlaubt: {offenders}"
    )


def test_allowlist_entries_are_tracked_justified_and_not_ignored():
    allowed = _allowlist()
    tracked = set(_tracked())
    for path, reason in allowed.items():
        assert reason, f"{path}: Begründung nach '|' fehlt"
        assert path in tracked, f"{path}: steht auf der Liste, ist aber nicht getrackt"
    if allowed:  # jede Ausnahme braucht ein !-Muster in .gitignore
        assert not _git("check-ignore", "--no-index", *allowed).strip()


def test_gitignore_blocks_every_office_and_mail_extension():
    # Auch großgeschrieben: Linux vergleicht groß/klein getrennt (core.ignorecase=false).
    probes = [
        f"system/hub/neuer-bericht.{e}"
        for ext in EXTENSIONS
        for e in (ext, ext.upper())
    ]
    # Negativkontrolle: gleicher Ort, andere Endung, darf nicht gesperrt sein.
    control = "system/hub/neuer-bericht.py"
    ignored = set(
        _git(
            "-c",
            "core.ignorecase=false",
            "check-ignore",
            "--no-index",
            *probes,
            control,
        ).splitlines()
    )
    assert ignored == set(probes)
