#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""
Copyright (c) 2026 BACH Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

"""
Document Anonymizer Service
============================

Pseudonymisierung und De-Anonymisierung von Dokumenten.
Ersetzt personenbezogene Daten durch konsistente Tarnnamen.
Schluessel wird AES-256 verschluesselt gespeichert.

Nutzt bestehende DokuZentrum-Komponenten:
  - RedactionDetector (core/redaction/detector.py)
  - OCREngine (core/ocr/engine.py)
  - PDFProcessor (core/pdf/processor.py)

Abhaengigkeiten:
  pip install python-docx cryptography openpyxl

Version: 1.3.0 (Excel-Support + Dateinamen-Anonymisierung + E-Mail-Support .eml/.msg)
Erstellt: 2026-01-27
"""

import html
import itertools
import io
import json
import os
import re
import secrets
import string
import unicodedata
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, unquote_plus

# AES-Verschluesselung
try:
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    import base64
    CRYPTO_AVAILABLE = True
except ImportError:
    CRYPTO_AVAILABLE = False

# Word-Dokumente
try:
    from docx import Document
    from docx.opc.oxml import serialize_part_xml
    from docx.oxml import parse_xml
    from docx.oxml.ns import qn as docx_qn
    DOCX_AVAILABLE = True
except ImportError:
    DOCX_AVAILABLE = False

# PDF-Text: pypdf (MIT) gehört zur Installation, PyMuPDF (AGPL) ist optional
try:
    import fitz
    FITZ_AVAILABLE = True
except ImportError:
    FITZ_AVAILABLE = False
try:
    from pypdf import PdfReader
    PDF_AVAILABLE = True
except ImportError:
    PDF_AVAILABLE = False

# Excel-Verarbeitung (openpyxl)
try:
    import openpyxl
    EXCEL_AVAILABLE = True
except ImportError:
    EXCEL_AVAILABLE = False

# E-Mail-Dateien: .eml (RFC 822, reines Stdlib-`email`-Modul, immer verfuegbar)
from email import policy as _email_policy
from email.parser import BytesParser as _BytesParser

# Outlook-.msg (binaeres OLE-Format) -- optionale Abhaengigkeit extract-msg
# (GPLv3, nur lokal als Runtime-Dep genutzt, keine Code-Weitergabe). Ohne die
# Bibliothek wird .msg fail-closed behandelt (s. _anonymize_msg / Task #802):
# Extraktion liefert "" => die Kopie wird aus dem Output-Ordner entfernt,
# statt unanonymisiert liegenzubleiben (gleiche Philosophie wie .doc).
try:
    import extract_msg
    MSG_AVAILABLE = True
except ImportError:
    MSG_AVAILABLE = False

# Personennamen-Erkennung (spaCy NER, DE+EN) -- generische Erkennung von
# Personennamen im Fliesstext, unabhaengig von Schreibweise/Sprache/Herkunft.
# Robuster als Regex-Heuristiken, da PERSON von Fachbegriffen/Orten/Institutionen
# unterschieden wird (im Deutschen wird sonst JEDES Substantiv grossgeschrieben).
#
# WICHTIG: spaCy importiert transitiv `cProfile` -> `import profile` (Stdlib).
# BACH hat ein EIGENES Modul `hub/profile.py` -- landet dessen Ordner (statt
# nur `system/`) auf sys.path (z.B. durch Test-Sammlung anderer Dateien),
# verschattet es die Stdlib und `cProfile` bricht mit AttributeError ab
# (nicht ImportError!). Fix: das ECHTE Stdlib-`profile`-Modul vorab explizit
# laden und in sys.modules cachen, BEVOR spaCy/cProfile es importieren --
# das gewinnt garantiert gegen jede sys.path-Reihenfolge.
try:
    import sys as _sys
    if "profile" not in _sys.modules:
        import importlib.util as _importlib_util
        import sysconfig as _sysconfig
        _stdlib_profile_path = os.path.join(_sysconfig.get_path("stdlib"), "profile.py")
        if os.path.exists(_stdlib_profile_path):
            _spec = _importlib_util.spec_from_file_location("profile", _stdlib_profile_path)
            _stdlib_profile_mod = _importlib_util.module_from_spec(_spec)
            _spec.loader.exec_module(_stdlib_profile_mod)
            _sys.modules["profile"] = _stdlib_profile_mod

    import spacy
    SPACY_AVAILABLE = True
except Exception as _spacy_import_error:
    SPACY_AVAILABLE = False
    print(f"[WARN] spaCy nicht verfuegbar ({_spacy_import_error}) -- NER-Namenserkennung deaktiviert")


# ═══════════════════════════════════════════════════════════════
# Datenklassen
# ═══════════════════════════════════════════════════════════════

@dataclass
class AnonymProfile:
    """Anonymisierungsprofil fuer einen Klienten."""
    client_id: str                          # z.B. "K_0042"
    tarnname: str                           # z.B. "Felix Bergmann"
    fake_geburtsdatum: str                  # z.B. "22.07.2016" (gleiches Alter)
    mappings: Dict[str, Dict[str, str]] = field(default_factory=dict)
    # mappings = {
    #   "names": {"Max Mustermann": "Felix Bergmann", "Dr. Meyer": "Dr. Lindner"},
    #   "dates": {"15.03.2016": "22.07.2016"},
    #   "addresses": {"Musterstr. 5": "Waldweg 12"},
    #   "phones": {"030 23125005": "030/23125987"}
    # }
    created: str = ""
    version: int = 1
    # Whitelist fuer Amtspersonen/Sachbearbeiter (Task #801): Namen, die
    # NICHT anonymisiert werden duerfen. Wird im Profil mitgefuehrt, damit
    # die Schluessel-Datei (.schluessel.enc) sie ueber Sitzungen hinweg
    # erhaelt und spaetere Anonymisierungen mit demselben Schluessel
    # konsistent bleiben.
    whitelist: List[str] = field(default_factory=list)
    # Ephemeral identities from the pre-scan. These are used only by the
    # strict output gate and are deliberately not persisted in the key file.
    identity_terms: List[str] = field(default_factory=list)
    word_names: List[str] = field(default_factory=list)  # wortgleiche Teilnamen, nur als Name ersetzen
    skipped_officials: int = 0  # von der Titel-Ausnahme uebersprungene Eintraege; nur beim Anlegen gesetzt


@dataclass
class AnonymResult:
    """Ergebnis einer Anonymisierung."""
    processed_files: int = 0
    anonymized_files: int = 0
    skipped_files: int = 0
    errors: List[str] = field(default_factory=list)
    replacements_total: int = 0
    removed_images: int = 0  # entfernte eingebettete Bilder (Logo, Signatur)


@dataclass
class ProgressInfo:
    """Fortschrittsinfo fuer GUI."""
    total_files: int = 0
    processed_files: int = 0
    current_file: str = ""
    status: str = "idle"  # idle, scanning, anonymizing, done, error

    @property
    def percent(self) -> float:
        if self.total_files == 0:
            return 0.0
        return (self.processed_files / self.total_files) * 100.0


# ═══════════════════════════════════════════════════════════════
# Tarnnamen-Generator
# ═══════════════════════════════════════════════════════════════

# Tarnnamen kommen in Akten praktisch nicht vor (wie Tarnweg und Tarnort unten). Fruehere Listen enthielten
# haeufige Kindernamen (Noah, Finn) und Alltagswoerter (Vogel, Keller): Hiess ein anderes Kind der Gruppe so,
# wurde der Klient verwechselt oder die Akte gesperrt, und "in den Keller" kam als Nachname zurueck.
# Getrennt nach Geschlecht fuer konsistente Pronomen
TARN_VORNAMEN_M = [
    "Adalwin", "Balduin", "Dankwart", "Eginhard", "Friedmund", "Giselher", "Hartwin", "Isfried",
    "Kunibert", "Leberecht", "Notker", "Ortwin", "Radulf", "Siegbert", "Volkwin", "Wunibald"
]

TARN_VORNAMEN_W = [
    "Adelgund", "Balduina", "Dietlind", "Edelgard", "Friedegund", "Hadwig", "Irmtrud", "Kunigunde",
    "Luitgard", "Mechthild", "Notburga", "Ortrud", "Richmut", "Sieglind", "Walburga", "Wiltrud"
]

# Kombinierte Liste fuer Rueckwaertskompatibilitaet
TARN_VORNAMEN = TARN_VORNAMEN_M + TARN_VORNAMEN_W

# Haeufige deutsche Vornamen fuer Gender-Erkennung
DEUTSCHE_VORNAMEN_M = {
    "max", "paul", "leon", "jonas", "felix", "lukas", "elias", "ben", "noah",
    "tim", "david", "jan", "finn", "niklas", "moritz", "julian", "erik", "tom", "luca",
    "michael", "thomas", "peter", "hans", "klaus", "christian", "andreas", "stefan",
    "markus", "daniel", "tobias", "sebastian", "florian", "matthias", "alexander",
    "johannes", "philipp", "simon", "marco", "oliver", "martin", "frank", "wolfgang",
    "karl", "josef", "heinrich", "werner", "günter", "jürgen", "horst", "dieter",
    "harald", "helmut", "manfred", "bernhard", "gerhard", "rainer", "rolf", "walter",
    # Zusätzliche Namen für bessere Erkennung
    "kevin", "justin", "jason", "brandon", "tyler", "ryan", "kyle",
    "pascal", "dennis", "sven", "lars", "nils", "björn", "jens", "uwe", "kai"
}

DEUTSCHE_VORNAMEN_W = {
    "marie", "sophie", "emma", "lena", "hannah", "mia", "clara", "lina", "lea", "anna",
    "laura", "sarah", "julia", "lisa", "emily", "nina", "amelie", "leonie", "johanna",
    "maria", "sabine", "petra", "susanne", "monika", "karin", "ursula", "renate",
    "brigitte", "helga", "ingrid", "gisela", "erika", "christa", "hildegard", "gertrud",
    "elisabeth", "christine", "andrea", "claudia", "martina", "nicole", "katrin",
    "birgit", "silke", "heike", "anja", "melanie", "stefanie", "sandra", "jennifer"
}

TARN_NACHNAMEN = [
    "Tarnau", "Tarnbeck", "Tarnberger", "Tarndorf", "Tarnegger", "Tarnfeldt",
    "Tarngruber", "Tarnhofer", "Tarnkamp", "Tarnleitner", "Tarnmoser", "Tarnreuter",
    "Tarnrieder", "Tarnsen", "Tarnstedt", "Tarntaler", "Tarnwalder", "Tarnwieser",
    "Tarnbichler", "Tarnbrunner", "Tarndahlke", "Tarndinger", "Tarneckart",
    "Tarnehmke", "Tarnfahrner", "Tarnfink", "Tarnforster", "Tarngasser",
    "Tarnglaser", "Tarngrabner", "Tarnhagen", "Tarnhainer", "Tarnheimer", "Tarnhellwig",
    "Tarnhilbert", "Tarnhorner", "Tarnjansen", "Tarnkessler", "Tarnkirchner", "Tarnkofler",
    "Tarnkreuter", "Tarnlechner", "Tarnlindner", "Tarnmarkert", "Tarnmeissner", "Tarnnagel",
    "Tarnobermann", "Tarnpichler", "Tarnrainer", "Tarnreisinger", "Tarnritter", "Tarnsander",
    "Tarnschuster", "Tarnseidel", "Tarnsteiner", "Tarnulmer", "Tarnvollmer",
    "Tarnwagner", "Tarnweidner", "Tarnwimmer", "Tarnzeller"
]

# Tarnadressen sind bewusst KEINE echten Orte (PB-15, Zweitpruefung O2): Frueher standen hier
# echte Orte des Landkreises Waldshut; wohnte ein Klient dort, blieb sein Ort mit 1/6 stehen.
# PLZ 00xxx gibt es in Deutschland nicht, "Tarn..." ist als Pseudonym erkennbar.
TARN_STRASSEN = [
    "Tarnweg", "Tarnallee", "Tarnstraße", "Tarnring", "Tarnpfad", "Tarngasse",
]

TARN_STAEDTE = [f"{101 + i:05d} Tarnort {chr(65 + i)}" for i in range(12)]

_MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
           "September", "Oktober", "November", "Dezember")
# Schreibweisen eines Datums (d, m, y als int); gleiche Formatfunktion fuer echt und Tarn,
# damit die Rueckuebersetzung die Schreibweise erhaelt.
_DATE_FORMATS = (
    lambda d, m, y: f"{d:02d}.{m:02d}.{y}",
    lambda d, m, y: f"{d}.{m}.{y}",
    lambda d, m, y: f"{d}.{m:02d}.{y}",
    lambda d, m, y: f"{d:02d}.{m}.{y}",
    lambda d, m, y: f"{d:02d}.{m:02d}.{y % 100:02d}",
    lambda d, m, y: f"{d}.{m}.{y % 100:02d}",
    lambda d, m, y: f"{d}. {_MONATE[m - 1]} {y}",
    lambda d, m, y: f"{d:02d}. {_MONATE[m - 1]} {y}",
    lambda d, m, y: f"{d}.{_MONATE[m - 1]} {y}",
    lambda d, m, y: f"{d}. {_MONATE[m - 1].replace('ä', 'ae')} {y}",
    lambda d, m, y: f"{y}-{m:02d}-{d:02d}",
)


# Kurzformen je Monat (Mai hat keine); Stil der echten Form bestimmt die Tarn-Schreibweise.
_MONAT_KURZ = (("Jan",), ("Feb",), ("Mär", "Mrz", "Mar"), ("Apr",), (), ("Jun",), ("Jul",), ("Aug",),
               ("Sep", "Sept"), ("Okt",), ("Nov",), ("Dez",))
# Englische Monatsnamen (R7-F6: "July 3, 2014" in englischen Befunden)
_MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December")


def _month_forms(m: int) -> List[Tuple[str, str]]:
    """(Stil, Schreibweise) eines Monatsnamens: voll, mit ae, Kuerzel mit und ohne Punkt, englisch, auch klein
    ("14 mai 2017"; zwischen Ziffern ist das unbedenklich, anders als bei Namen)."""
    full = _MONATE[m - 1]
    forms = [("full", full)] + ([("full_ae", full.replace("ä", "ae"))] if "ä" in full else [])
    for short in _MONAT_KURZ[m - 1]:
        forms += [("short_dot", short + "."), ("short", short)]
    en = _MONTHS_EN[m - 1]
    forms += [("en", en), ("en_short_dot", en[:3] + "."), ("en_short", en[:3])]
    return forms + [(style, name.lower()) for style, name in forms]


def _month_in_style(m: int, style: str) -> str:
    full = _MONATE[m - 1]
    short = _MONAT_KURZ[m - 1][0] if _MONAT_KURZ[m - 1] else full
    en = _MONTHS_EN[m - 1]
    return {"full": full, "full_ae": full.replace("ä", "ae"), "short": short,
            "short_dot": short + "." if _MONAT_KURZ[m - 1] else full,
            "en": en, "en_short": en[:3], "en_short_dot": en[:3] + "."}[style]


_MONTH_BY_NAME = {name.rstrip(".").casefold(): m for m in range(1, 13) for _, name in _month_forms(m)}
_MONTH_BY_NAME.update({"marz": 3, "maerz": 3})
_WEEKDAYS_DE = ("montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag")
_WEEKDAYS_EN = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_CALENDAR_WORDS = frozenset(
    {*_MONTH_BY_NAME, *_WEEKDAYS_DE, *_WEEKDAYS_EN, "sonnabend", "tues", "thur", "thurs"}
    | {day[:2] for day in _WEEKDAYS_DE} | {day[:3] for day in _WEEKDAYS_EN}
)
# Monatsnamen, die auch Vornamen sind: nur im Datum ein Monat, sonst ein Name.
_CALENDAR_FIRST_NAMES = frozenset({"jan", "april", "may", "mai", "june", "jun", "juni", "juli", "jul", "august"})
_DSEP = r"(?:\s*[./\-]\s*|\s+)"
_ORD = r"(?:st|nd|rd|th)?"
_DATE_INPUTS = (  # (Regex, Reihenfolge der Gruppen): Tag/Monat/Jahr; Monat als Zahl oder Name
    (re.compile(rf"(\d{{4}}){_DSEP}(\d{{1,2}}){_DSEP}(\d{{1,2}})"), "ymd"),
    (re.compile(rf"(\d{{1,2}}){_DSEP}(\d{{1,2}}){_DSEP}'?(\d{{4}}|\d{{2}})"), "dmy"),
    (re.compile(r"(\d{2})(\d{2})(\d{4}|\d{2})"), "dmy"),
    (re.compile(r"(\d{4})(\d{2})(\d{2})"), "ymd"),
    (re.compile(rf"(\d{{1,2}}){_ORD}\.?\s*([^\W\d_]+)\.?,?\s*'?(\d{{4}}|\d{{2}})"), "dmy"),
    # (?!\d): "Juli 2014" ist Monat+Jahr, nie "Juli 20 14" (erfundener Tag im Geburtsdatum, R8-a)
    (re.compile(rf"([^\W\d_]+)\.?\s*(\d{{1,2}})(?!\d){_ORD}\.?,?\s*'?(\d{{4}}|\d{{2}})"), "mdy"),
)


def _parse_date(value: str) -> Optional[Tuple[int, int, int]]:
    """(Tag, Monat, Jahr) aus jeder gaengigen Eingabeform (R7-F1): 03.07.2014, 3.7.14, 2014-07-03, 03/07/2014,
    03072014, 20140703, 3. Juli 2014, July 3, 2014, 3.7.'14. Nicht lesbar oder kein gueltiges Datum: None.

    Zweistellige Jahre: bis zum laufenden Jahr 20xx, sonst 19xx (Geburtsdaten). Zahlenformen gelten als
    Tag vor Monat (deutsche Akten).
    """
    text = unicodedata.normalize("NFC", str(value or "")).strip().rstrip(".").strip()
    for regex, order in _DATE_INPUTS:
        match = regex.fullmatch(text)
        if not match:
            continue
        a, b, c = match.groups()
        d, m, y = {"dmy": (a, b, c), "ymd": (c, b, a), "mdy": (b, a, c)}[order]
        m = int(m) if m.isdigit() else _MONTH_BY_NAME.get(m.casefold())
        if m is None:
            continue
        year = int(y)
        if len(y) == 2:
            year += 2000 if 2000 + year <= datetime.now().year else 1900
        try:
            dt = datetime(year, m, int(d))
        except ValueError:
            continue
        if 1900 <= dt.year <= 2100:
            return dt.day, dt.month, dt.year
    return None


def normalize_date(value: str) -> str:
    """Datum in der Hauptform TT.MM.JJJJ, oder "" wenn nicht lesbar."""
    parsed = _parse_date(value)
    return f"{parsed[0]:02d}.{parsed[1]:02d}.{parsed[2]}" if parsed else ""


def _generated_date_forms(r, f):
    """Systematische Schreibweisen (R6-2): Trenner . / - Leerzeichen, fuehrende Null, Jahr 4/2-stellig,
    Reihenfolge TMJ, JMT und (nur eindeutig, Tag > 12) MTJ, Monatsname und -kuerzel."""
    (rd, rm, ry), (fd, fm, fy) = r, f
    days = (lambda d: f"{d:02d}", str)
    years = (str, lambda y: f"{y % 100:02d}")
    for sep in (".", "/", "-", " ", ". ", " / ", " - "):
        for D in days:
            for M in days:
                for Y in years:
                    yield f"{D(rd)}{sep}{M(rm)}{sep}{Y(ry)}", f"{D(fd)}{sep}{M(fm)}{sep}{Y(fy)}"
                    if rd > 12 and sep in ("/", "-"):
                        yield f"{M(rm)}{sep}{D(rd)}{sep}{Y(ry)}", f"{M(fm)}{sep}{D(fd)}{sep}{Y(fy)}"
    for sep in ("-", "/", "."):
        for M in days:
            for D in days:
                yield f"{ry}{sep}{M(rm)}{sep}{D(rd)}", f"{fy}{sep}{M(fm)}{sep}{D(fd)}"
    for style, name in _month_forms(rm):
        fake_name = _month_in_style(fm, style)
        for D in days:
            for dsep in (". ", " ", "."):
                for ysep in (" ", "."):
                    if ysep == "." and name.endswith("."):
                        continue
                    for Y in years:
                        yield (f"{D(rd)}{dsep}{name}{ysep}{Y(ry)}",
                               f"{D(fd)}{dsep}{fake_name}{ysep if not fake_name.endswith('.') else ' '}{Y(fy)}")
            # Monat vorn ("July 3, 2014", "Juli 3 2014") und englische Ordnungszahl ("3rd July 2014", R7-F6)
            for ysep in (", ", " "):
                yield f"{name} {D(rd)}{ysep}{ry}", f"{fake_name} {D(fd)}{ysep}{fy}"
                yield (f"{name} {D(rd)}{_ordinal(rd)}{ysep}{ry}", f"{fake_name} {D(fd)}{_ordinal(fd)}{ysep}{fy}")
            yield f"{D(rd)}{_ordinal(rd)} {name} {ry}", f"{D(fd)}{_ordinal(fd)} {fake_name} {fy}"
    # Ohne Trenner (030714, 03072014, 20140703) und Jahr mit Apostroph (3.7.'14), R7-F6
    yield f"{rd:02d}{rm:02d}{ry % 100:02d}", f"{fd:02d}{fm:02d}{fy % 100:02d}"
    yield f"{rd:02d}{rm:02d}{ry}", f"{fd:02d}{fm:02d}{fy}"
    yield f"{ry}{rm:02d}{rd:02d}", f"{fy}{fm:02d}{fd:02d}"
    for sep in (".", "/", "-"):
        for D in days:
            for M in days:
                yield f"{D(rd)}{sep}{M(rm)}{sep}'{ry % 100:02d}", f"{D(fd)}{sep}{M(fm)}{sep}'{fy % 100:02d}"


def _ordinal(d: int) -> str:
    return "th" if 10 <= d % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(d % 10, "th")


def _date_variant_pairs(real: str, fake: str) -> List[Tuple[str, str]]:
    """(echte Schreibweise, Tarn-Schreibweise) fuer alle Formen; leer, wenn kein dd.mm.yyyy.

    Zuerst die bisherigen _DATE_FORMATS (Reihenfolge bestimmt bei gleicher Tarnform die Rueckuebersetzung),
    dann die systematisch erzeugten. Was keine Form trifft, faengt date_pattern() in der Sperre.
    """
    r, f = _parse_date(real), _parse_date(fake)
    if not (r and f):
        return []
    pairs: Dict[str, str] = {}
    for fmt in _DATE_FORMATS:
        pairs.setdefault(fmt(*r), fmt(*f))
    for real_form, fake_form in _generated_date_forms(r, f):
        pairs.setdefault(real_form, fake_form)
    return list(pairs.items())


@lru_cache(maxsize=64)
def date_pattern(value: str) -> Optional["re.Pattern"]:
    """Regex fuer ein Datum (dd.mm.yyyy) in jeder Schreibweise, fuer die Datenschutz-Sperre (R6-2).

    Beliebige Trenner (. / -, Leerzeichen, auch gemischt), fuehrende Null, Jahr vier- oder zweistellig,
    Reihenfolge TMJ und JMT, MTJ nur wenn eindeutig (Tag > 12), Monatsname oder -kuerzel davor/danach.
    """
    parsed = _parse_date(value)
    if not parsed:
        return None
    d, m, y = parsed
    day, mon, year = rf"0?{d}{_ORD}", rf"0?{m}", rf"(?:{y}|'?{y % 100:02d})"
    name = "(?:" + "|".join(re.escape(n.rstrip(".")) for _, n in _month_forms(m)) + r")\.?"
    sep = r"(?:\s*[./\-]\s*|\s+)"
    parts = [rf"{day}{sep}{mon}{sep}{year}", rf"{y}{sep}{mon}{sep}{day}",
             rf"{day}\.?\s*{name}\s*[.,]?\s*{year}", rf"{name}\s*{day}\.?,?\s*{year}",
             # ohne Trenner (R7-F6): 030714, 03072014, 20140703
             rf"{d:02d}{m:02d}(?:{y}|{y % 100:02d})", rf"{y}{m:02d}{d:02d}"]
    if d > 12:
        parts.append(rf"{mon}{sep}{day}{sep}{year}")
    return re.compile(r"(?<!\d)(?:" + "|".join(parts) + r")(?!\d)", re.IGNORECASE)


def _detect_gender(vorname: str) -> str:
    """
    Erkennt das Geschlecht anhand des Vornamens.

    Returns:
        'm' fuer maennlich, 'w' fuer weiblich, 'u' fuer unbekannt
    """
    vorname_lower = vorname.lower().strip()

    if vorname_lower in DEUTSCHE_VORNAMEN_M:
        return 'm'
    if vorname_lower in DEUTSCHE_VORNAMEN_W:
        return 'w'

    # Heuristiken fuer unbekannte Namen
    # Viele weibliche Namen enden auf -a, -e, -ie, -ine
    if vorname_lower.endswith(('a', 'ie', 'ine', 'ette', 'ella', 'ina')):
        return 'w'
    # Viele maennliche Namen enden auf Konsonanten oder -o, -us, -er
    if vorname_lower.endswith(('us', 'er', 'o', 'ian', 'en')):
        return 'm'

    return 'u'


def _generate_tarnname(
    used_names: set = None,
    gender: str = None,
    original_vorname: str = None,
    excluded_name_parts: Optional[Iterable[str]] = None,
    case_names: Iterable[str] = (),
) -> str:
    """
    Generiert einen zufaelligen Tarnnamen.

    Args:
        used_names: Set bereits verwendeter Namen (Kollisionsvermeidung)
        gender: 'm' fuer maennlich, 'w' fuer weiblich, None fuer auto-detect
        original_vorname: Echter Vorname fuer Gender-Erkennung
        excluded_name_parts: Echte Namen oder Namensbestandteile, die in keinem
                             Tarnnamen wiederverwendet werden duerfen
        case_names: Tarnnamen, die in diesem Fall schon vergeben sind. Weder ihr Vor- noch
                    ihr Nachname wird noch einmal benutzt, solange der Vorrat reicht.

    Returns:
        Tarnname im Format "Vorname Nachname"
    """
    used_names = {*(used_names or ()), *case_names}

    # Gender automatisch erkennen wenn nicht angegeben
    if gender is None and original_vorname:
        gender = _detect_gender(original_vorname)

    # Passende Vornamenliste waehlen
    if gender == 'm':
        vornamen_pool = TARN_VORNAMEN_M
    elif gender == 'w':
        vornamen_pool = TARN_VORNAMEN_W
    else:
        vornamen_pool = TARN_VORNAMEN  # Fallback: alle

    excluded_parts = set()
    for value in excluded_name_parts or ():
        excluded_parts.update(
            part.strip(" ,.;:").casefold()
            for part in value.split()
            if part.strip(" ,.;:")
        )
    if original_vorname:
        excluded_parts.update(
            part.strip(" ,.;:").casefold()
            for part in original_vorname.split()
            if part.strip(" ,.;:")
        )

    vornamen_pool = [name for name in vornamen_pool if name.casefold() not in excluded_parts]
    nachnamen_pool = [name for name in TARN_NACHNAMEN if name.casefold() not in excluded_parts]
    # Im Bericht steht oft nur der Vorname oder "Frau <Nachname>": Teilen ihn sich zwei Personen, kommt der
    # falsche Name zurueck. ponytail: 16 Vornamen je Geschlecht, 61 Nachnamen; danach ist nur der volle Name eindeutig.
    taken = {part.casefold() for name in case_names for part in name.split()}
    vornamen_pool = [name for name in vornamen_pool if name.casefold() not in taken] or vornamen_pool
    nachnamen_pool = [name for name in nachnamen_pool if name.casefold() not in taken] or nachnamen_pool
    if not vornamen_pool or not nachnamen_pool:
        return f"Person_{secrets.token_hex(4)}"

    for _ in range(100):
        name = f"{secrets.choice(vornamen_pool)} {secrets.choice(nachnamen_pool)}"
        if name not in used_names:
            return name
    return f"Person_{secrets.token_hex(4)}"


NAME_PARTICLES = frozenset("al da de del della den der di do dos du el la le ten ter van von zu zum zur".split())


def split_full_name(name: str) -> Tuple[List[str], List[str]]:
    """("Petra", "De Luca"): Der Nachname beginnt beim ersten Namenszusatz, sonst ist er das letzte Wort.

    Ob ein Wort davor Vor- oder Nachname ist ("Osei Boateng", "Maria Huber"), bleibt offen: map_extra_name_words
    gibt ihm einen eigenen Tarnnamen.
    """
    parts = name.split()
    start = next((i for i in range(1, len(parts)) if parts[i].casefold() in NAME_PARTICLES), len(parts) - 1)
    return parts[:start], parts[start:]


def surname_forms(words: List[str]) -> List[str]:
    """"De Luca", "de Luca", "Von der Heide", "Luca", nie der Zusatz allein. Ein Nachname, der nur so aussieht ("Le"), bleibt ganz.

    Vordere Teile ("Leonhardt" in "Leonhardt Vossen") gehören nicht dazu, siehe map_extra_name_words.
    """
    if all(w.casefold() in NAME_PARTICLES for w in words):
        return [" ".join(words)]
    lower = " ".join(w.lower() if w.casefold() in NAME_PARTICLES else w for w in words)
    upper = " ".join(w.capitalize() if w.casefold() in NAME_PARTICLES else w for w in words)
    return list(dict.fromkeys([" ".join(words), lower, lower[:1].upper() + lower[1:], upper,
                               *(w for w in words[-1:] if w.casefold() not in NAME_PARTICLES)]))


def map_extra_name_words(names: Dict[str, str], words: Iterable[str], excluded_name_parts: Iterable[str] = ()) -> None:
    """Weitere Vornamen und vordere Nachnamensteile bekommen je einen eigenen Tarnnamen.

    Teilen sie sich den Ersatz eines anderen Worts, wird aus "Frau Osei" im Bericht "Frau Petra". Erst nach den
    Haupt- und Rufnamen aller Personen aufrufen, denn die gehen vor.
    """
    for word in words:
        if word in names or word.casefold() in NAME_PARTICLES:
            continue
        fake = _generate_tarnname(case_names=names.values(), excluded_name_parts=excluded_name_parts).split()[-1]
        names[word] = fake
        names.setdefault(word.upper(), fake.upper())


def add_person_parts(names: Dict[str, str], name: str, fake: str, skip: Iterable[str] = ()) -> List[str]:
    """Vor- und Nachname einer weiteren Person einzeln zuordnen.

    Liefert die uebrigen Bestandteile (weitere Vornamen, vordere Nachnamensteile, Haelften von Doppelnamen),
    die ueber map_extra_name_words einen eigenen Tarnnamen bekommen.
    """
    words = re.sub(rf"^{_TITLE_CHAIN}", "", name).split()  # Titel sind keine Namen
    tarn = fake.split()
    if len(words) < 2 or len(tarn) < 2:
        return []
    given, surname = split_full_name(" ".join(words))
    if given[0].casefold() in NAME_PARTICLES:  # "von Kranewitter": kein Vorname
        given, surname = [], words
    # "von Kranewitter" behaelt seinen Zusatz, sonst kaeme "Kranewitter" allein als "von Kranewitter" zurueck.
    forms = [(w, " ".join([*w.split()[:-1], tarn[-1]])) for w in surname_forms(surname)]
    for word, part in [*((w, tarn[0]) for w in given[:1]), *forms]:
        if word not in skip:
            names.setdefault(word, part)
            names.setdefault(word.upper(), part.upper())
    halves = [half for word in words if "-" in word for half in word.split("-") if len(half) > 1]
    return [word for word in (*given[1:], *surname[:-1], *halves) if word not in skip]


# Namen, die auch gewoehnliche Woerter sind. ponytail: feste Liste; fehlt ein Wort, wird der Name ueberall ersetzt.
_WORD_NAMES = frozenset("""alt april august bach berg braun busch ernst fest fischer frank frei freitag frieden froh
    am an bauer lange müller neu schneider weber frühling fuchs gross groß gut hahn herbst horn jung juni juli kaiser klein koch könig kraft kurz lang liebe
    bald dorn engel herrlich profit richter
    mai mann may montag roth sauer schwarz sommer sonne sonntag stark stein stern vogel weiss weiß winter wolf""".split())
# Anreden und Titel, auch hintereinander ("Frau Dr. med.", "Dipl.-Psych.").
_TITLE_START = (r"(?:Frau(?!\w)|Herrn?(?!\w)|Fr\.|Hr\.|Dr\.(?:-Ing\.)?|Prof\.|PD(?!\w)"
                r"|Dipl\.-[A-ZÄÖÜ][a-zäöü]+\.?(?:-[A-ZÄÖÜa-zäöü]+\.?)?)")
_TITLE = rf"(?:{_TITLE_START}|(?:med|phil|jur|dent|rer|nat|habil)\.)"
_TITLE_CHAIN = rf"(?:{_TITLE}\s+)+"
_PERSON_TITLES = frozenset("frau herr herrn fr hr dr prof pd familie fam med phil jur dent nat habil dr.-ing".split())
# Nach diesen Woertern ist ein wortgleicher Name das gewoehnliche Wort ("der Bauer", "im Sommer").
_DETERMINERS = frozenset("""der die das den dem des ein eine einen einem einer eines kein keine keinen keinem im am
    zum zur beim vom ins ans dieser diese dieses diesen diesem jeder jede jedes jeden jedem sein seine seinen seinem
    ihr ihre ihren ihrem mein meine meinen meinem unser unsere unseren unserem""".split())


def _is_word_name(word: str) -> bool:
    return len(word) <= 2 or word.casefold() in _WORD_NAMES


class _WordName(str):
    """Suchbegriff, der nicht am Satzanfang und nicht nach einem Artikel als Name zaehlt, ausser nach einer Anrede."""


def _names_a_person(match: "re.Match") -> bool:
    previous = re.search(r"([^\s<>]+)[ \t]+$", match.string[max(0, match.start() - 40):match.start()])
    word = previous.group(1).lstrip("([\"'„“") if previous else ""
    word = re.sub(r"^.*[.!?](?=[A-ZÄÖÜ])", "", word)  # "angerufen.Der": HTML-Lesart ohne Tags
    title = word.casefold().rstrip(".")
    if title in _PERSON_TITLES or title.startswith("dipl.-"):
        return True
    # Im Zweifel ersetzen: mitten im Satz und ohne Artikel davor.
    return bool(word) and (word[-1].isalpha() or word[-1] in ",)") and title not in _DETERMINERS


def _generate_relative_tarnname(name: str, names: Dict[str, str], **options) -> str:
    """Tarnname fuer eine weitere Person des Falls. ``names``: echte -> Tarnnamen, die schon vergeben sind.

    Traegt sie einen Ruf- oder Nachnamen, der schon einen Ersatz hat, bekommt sie denselben: Aus
    "Frau <Tarnnachname>" wird sonst nicht wieder der Nachname der Mutter.
    """
    fake = _generate_tarnname(case_names=names.values(), **options)
    words = name.split()
    if len(words) >= 2:
        first, last = fake.split()[0], fake.split()[-1]
        fake = f"{names.get(words[0], first).split()[0]} {names.get(words[-1], last).split()[-1]}"
    return fake


def _shift_date(date_str: str, days_offset: int) -> str:
    """
    Verschiebt ein Datum um eine feste Anzahl Tage.
    Akzeptiert jede Eingabeform von _parse_date, liefert TT.MM.JJJJ.
    """
    parsed = _parse_date(date_str)
    if not parsed:
        return date_str
    shifted = datetime(parsed[2], parsed[1], parsed[0]) + timedelta(days=days_offset)
    return shifted.strftime("%d.%m.%Y")


def _generate_fake_date_same_age(real_date: str) -> Tuple[str, int]:
    """
    Generiert ein falsches Geburtsdatum mit demselben Alter.
    Returns: (fake_date, days_offset)
    """
    # -150 bis -1 oder +1 bis +150 Tage. Ein Versatz von 0 wuerde das echte
    # Datum (und alle damit verschobenen Daten) unveraendert durchreichen.
    offset = (secrets.randbelow(150) + 1) * secrets.choice((-1, 1))
    fake = _shift_date(real_date, offset)
    return fake, offset


# Ersatz-Telefonnummern aus dem Bereich, den die Bundesnetzagentur fuer Medienproduktionen
# bereitstellt ("Drama Numbers", 030 23125 000-999): dauerhaft niemandem zugeteilt. Frueher echte
# Vorwahlen des Landkreises Waldshut mit Zufallsziffern -> konnte die Nummer einer realen Person sein.
TARN_TELEFON = [f"030/23125{i:03d}" for i in range(1000)]


def _generate_fake_phone(taken=()) -> str:
    """Erfundene, nie vergebene Telefonnummer. ``taken``: echte Nummern des Falls und schon vergebene
    Ersatznummern; verglichen werden die letzten acht Ziffern, also ueber alle Schreibweisen hinweg."""
    used = {re.sub(r"\D", "", number)[-8:] for number in taken}
    free = [number for number in TARN_TELEFON if number[-8:] not in used]
    if not free:
        raise ValueError("keine freie Ersatz-Telefonnummer mehr")
    return secrets.choice(free)


def _generate_fake_email(original: str = None, excluded_name_parts: Optional[Iterable[str]] = None) -> str:
    """Generiert eine falsche E-Mail-Adresse ohne echte Namensteile (sonst traefe die Sperre den Tarnwert)."""
    banned = {w.casefold() for part in (excluded_name_parts or []) for w in str(part).split()}
    vorname = secrets.choice([v for v in TARN_VORNAMEN if v.casefold() not in banned] or ["tarn"]).lower()
    nachname = secrets.choice([n for n in TARN_NACHNAMEN if n.casefold() not in banned] or ["person"]).lower()
    domain = secrets.choice(["beispiel.de", "muster.org", "test-mail.de", "privat.net"])
    return f"{vorname}.{nachname}@{domain}"


def _unused(make, taken) -> str:
    """Ein Ersatzwert, den noch kein anderer Wert hat; sonst käme der falsche Wert zurück."""
    for _ in range(1000):
        value = make()
        if value not in taken:
            break
    return value


def _generate_fake_address() -> str:
    """Generiert eine falsche Adresse."""
    strasse = secrets.choice(TARN_STRASSEN)
    nr = secrets.randbelow(50) + 1
    stadt = secrets.choice(TARN_STAEDTE)
    return f"{strasse} {nr}, {stadt}"


_TARN_INSTITUTION_PREFIXES = [
    "Linden", "Eichen", "Birken", "Ahorn", "Buchen", "Tannen",
    "Sonnen", "Mond", "Stern", "Regen", "Bach", "Berg", "Wald",
]

def _generate_fake_institution(original: str, taken=()) -> str:
    """Erfundener, in ``taken`` noch nicht vergebener Name der gleichen Art: "Tarnlindenschule".

    "Tarn…" kommt in echten Namen nicht vor ("Lindenschule" schon), und ein einziges Wort bleibt auch
    gebeugt erkennbar ("Mannheimer" -> "Tarnlindenheimer").
    """
    # Suffix extrahieren (schule, klinik, heim, etc.)
    suffixes = ["schule", "klinik", "heim", "werkstatt", "zentrum", "praxis",
                "kindergarten", "kita", "hort", "internat", "wohnheim",
                "wohngruppe", "tagesstaette", "foerderzentrum"]
    found_suffix = ""
    for s in suffixes:
        if s in original.lower():
            found_suffix = s
            break
    if not found_suffix:
        found_suffix = "schule"
    for size in itertools.count(1):
        for parts in itertools.product(_TARN_INSTITUTION_PREFIXES, repeat=size):
            cover = f"Tarn{''.join(parts).lower()}{found_suffix}"
            if cover not in taken:
                return cover


def _add_institution(mappings: Dict[str, Dict[str, str]], institution: str) -> None:
    """Einrichtung in jeder Schreibweise abbilden, die die Ausgabesperre findet ("PESTALOZZISCHULE", Webadresse)."""
    covers = mappings.setdefault("institutions", {})
    cover = _generate_fake_institution(institution, set(covers.values()))
    for form in (str, str.upper, str.lower):
        covers.setdefault(form(institution), form(cover))


# Beugungsendungen hinter Namen und Orten: Genitiv/Plural (-s, -es, -n, -en, -ns), weibliche Form
# (-in, -innen), Herkunft (-er, -ern, -ers: "Freiburger", -erin: "Freiburgerin"), Ableitung (-sche: "die
# Berghofersche Villa", R7-F3). Gross/klein egal ("MUELLERS"). Komposita ("Berghoferhaus") ersetzt die
# Ersetzung bewusst nicht ("Kleinkind" bei Familie Klein); die Sperre faengt sie als Wortanfang.
INFLECTION_SUFFIX = r"(?i:erinnen|erin|innen|ern|ers|es|en|er|in|ns|s|n|sche[nmrs]?)"

_UMLAUT_AE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})
_UMLAUT_PLAIN = str.maketrans({"ä": "a", "ö": "o", "ü": "u", "Ä": "A", "Ö": "O", "Ü": "U", "ß": "ss"})


# Formate, die anonymize_file_with_output an einer Arbeitskopie bearbeitet.
_WORKING_COPY_SUFFIXES = frozenset(
    {".docx", ".doc", ".txt", ".md", ".pdf", ".xlsx", ".xls", ".eml", ".msg"}
)


def not_inside_range(term: str) -> str:
    """Regex-Vorspann für Altersangaben: "8 Jahre" ist kein Treffer in "6–8 Jahre", "2,5 Jahre" oder im
    vergröberten Tarnwert "7–8 Jahre"."""
    return r"(?<!\d[–,;.-])(?<!\d bis )" if re.match(r"(?i)\d{1,3}\s*(?:Jahr|Monat)", term) else ""


# Wörter, die aussehen wie ein gebeugter Name mit zwei Buchstaben ("Al" + "s", "Da" + "s", "De" + "n").
_SHORT_WORDS = r"(?<![^\W_])(?i:als|ans|aus|bin|bis|das|dein|den|des|dies|din|las|los|ein|eis|hin|ihn|ins|man|obs|ums|uns|von|was|wen)(?![^\W_])"


@lru_cache(maxsize=8192)
def _term_pattern(old: str, *, ignore_case: bool = True) -> "re.Pattern":
    """Fundstellen mit Wortgrenzen, flexiblen Abständen und Beugungsendung."""
    value = old.strip()
    if not value:
        return re.compile(r"(?!)")
    left = not_inside_range(value) + (r"(?<![^\W_])" if re.match(r"\w", value[0]) else "")
    right = r"(?![^\W_])" if re.match(r"\w", value[-1]) else ""
    sfx = f"(?P<sfx>{INFLECTION_SUFFIX})?" if value[-1].isalpha() and len(value) >= 3 else "(?P<sfx>)"
    if len(value) == 2 and value.isalpha():
        left, sfx = left + f"(?!{_SHORT_WORDS})", "(?P<sfx>s)?"
    body = r"([\s_]+)".join(re.escape(part) for part in re.split(r"\s+", value))
    return re.compile(left + body + sfx + right, re.IGNORECASE if ignore_case else 0)


def _spelling_variants(term: str) -> List[str]:
    """Andere Schreibweisen desselben Begriffs (R6-3): ae/oe/ue/ss, ohne Umlautpunkte, zerlegte Umlaute (NFD)."""
    if term.isascii():
        return []
    ae = term.translate(_UMLAUT_AE)
    out = {ae.upper() if term.isupper() else ae, term.translate(_UMLAUT_PLAIN),
           unicodedata.normalize("NFD", term), unicodedata.normalize("NFC", term)}
    out.discard(term)
    return sorted(out)


def _replace_word_boundary(text: str, old: str, new: str, hold=str) -> Tuple[str, int]:
    """
    Ersetzt `old` in `text` NUR an Wortgrenzen (nicht als blinder Teilstring).

    Verhindert kaputte Fragmente wie "Person026sbesonderheiten" statt
    "Wahrnehmungsbesonderheiten": Ein NER-erkannter Einzelwort-Name kann
    zufaellig Praefix eines laengeren deutschen Kompositums sein -- an DER
    Fundstelle greift die Wortgrenzen-Pruefung bei der Erkennung, aber die
    anschliessende Ersetzung ist global (jedes Vorkommen im Dokument), auch
    an Stellen, wo derselbe Teilstring OHNE Wortgrenze auftaucht.

    Python-`\\b` behandelt deutsche Umlaute/ß korrekt als Wortzeichen.
    "_" trennt dabei Woerter (Dateinamen wie "Bericht_Mueller_2025"), und gebeugte Formen
    ("Muellers", "Muellerin", "Freiburger") werden mit ersetzt; die Endung bleibt erhalten (R6-1/R6-3).
    `hold` siehe _replace_each_once.
    """
    if not old:
        return text, 0
    # Keep replacements case-sensitive. The output gate is deliberately
    # case-insensitive and rejects any spelling that the replacement missed.
    # This preserves the API contract that an unreviewed case variant blocks
    # cloud use instead of silently turning into an accepted replacement.
    pattern = _term_pattern(old, ignore_case=False)
    # Addresses are replaced as whole identities. Replacing a name component
    # inside an allowed address corrupts it and can break the reverse mapping.
    email_spans = ([m.span("email") for m in EMAIL_PATTERN.finditer(text)]
                   if "@" in text and "@" not in old else [])
    count = 0

    def replace(match):
        nonlocal count
        if isinstance(old, _WordName) and not _names_a_person(match):
            return match.group(0)
        if any(start <= match.start() and match.end() <= end for start, end in email_spans):
            return match.group(0)
        count += 1
        # Zeilenumbruch oder "_" zwischen den Wörtern bleibt: "Ben_Muster" -> "Adalwin_Tarnau"
        *gaps, sfx = match.groups(default="")
        gap = iter(gaps)
        value = re.sub(" ", lambda _space: next(gap, " "), new)
        if sfx == "s" and new[-1:].lower() in ("s", "ß", "x", "z") and not new.lower().startswith("tarn"):
            sfx = "'"  # Rückweg: "Tarnaus Mutter" -> "Jonas' Mutter"; nicht auf dem Hinweg zur "Tarnlindenpraxis"
        return hold(value + sfx)

    text = pattern.sub(replace, text)
    return text, count


# ═══════════════════════════════════════════════════════════════
# RegEx-Patterns fuer automatische Erkennung
# ═══════════════════════════════════════════════════════════════

# Telefonnummern (deutsch): 07761/123456, +49 7761 123456, 0049-7761-123456, 0761 12345678,
# 07627-92 44 123 (Rufnummernblock durch Leerzeichen gruppiert), +49 (0)761 1234567, (0761) 1234567 (R7-F2)
PHONE_PATTERN = re.compile(
    r'(?<!\w)(?:'
    r'(?:\+49|0049)(?:[ \t]*/[ \t]*|[ \t\-/]{1,3})\d{2,4}(?:(?:[ \t]*/[ \t]*|[ \t\-/]{0,3})\d{2,4}){1,3}|'
    r'(?:\+49|0049)[ \t]*\((?:0|\d{2,5})\)[ \t\-/]*\d{2,4}(?:(?:[ \t]*/[ \t]*|[ \t\-/]{0,3})\d{2,4}){0,3}|'
    r'0\d{2,4}(?:[ \t]*/[ \t]*|[ \t\-/]{0,3})\d{2,4}(?:(?:[ \t]*/[ \t]*|[ \t\-/]{0,3})\d{2,4}){0,2}|'
    r'\(0\d{2,4}\)[ \t\-/]*\d{2,4}(?:(?:[ \t]*/[ \t]*|[ \t\-/]{0,3})\d{2,4}){0,2}'
    r')(?!\w)',
    re.IGNORECASE
)

# Konto- und Kennnummern (R7-F2): IBAN kompakt oder in Vierergruppen, BIC (DE/AT/CH), Steuer-
# Identifikationsnummer, Krankenversicherten- und Rentenversicherungsnummer. Ersatz: KENNUNG_nn.
ID_PATTERNS = (
    # IBANs may be written compactly or grouped with spaces/hyphens. Keep the
    # groups bounded so a nearby word cannot be swallowed into the identifier.
    re.compile(r'(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]{4}){2,7}(?:[ -]?[A-Z0-9]{1,4})?(?![A-Za-z0-9])'),
    re.compile(r'(?<![A-Za-z0-9])[A-Z]{4}(?:DE|AT|CH)[A-Z0-9]{2}(?:[A-Z0-9]{3})?(?![A-Za-z0-9])'),
    re.compile(r'(?<!\d)[1-9]\d(?: ?\d{3}){3}(?!\d)'),
    re.compile(r'(?<![A-Za-z0-9])[A-Z]\d{9}(?![A-Za-z0-9])'),
    re.compile(r'(?<!\d)\d{2} ?\d{6} ?[A-Z] ?\d{3}(?!\d)'),
)
OCR_IBAN_PATTERN = re.compile(
    r'(?<![A-Z0-9])(?P<value>D[ \t\r\n]*E[ \t\r\n]*[0-9OIL]{2}'
    # Nur Ziffern und als Ziffer verlesbare Buchstaben, sonst gehörte der Satz dahinter zur Nummer.
    r'(?:(?:[ \t\r\n-]*[0-9OIL]){8,30}|(?:[ \t\r\n-]*[0-9OIL]){4,30}[ \t]*(?:\.{3}|…))'
    r')(?![A-Z0-9])',
    re.IGNORECASE,
)
# Was die Sperre in der Akte zusaetzlich als Muster sucht (Treffer, die kein Tarnwert sind, sperren).
CASE_NUMBER_PATTERNS = (PHONE_PATTERN, *ID_PATTERNS)

# E-Mail-Adressen
EMAIL_PATTERN = re.compile(
    # Consume the token boundary; only the named capture is the email identity.
    r'(?:^|[^a-zA-Z0-9._%+-])'
    r'(?P<email>[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})',
    re.IGNORECASE
)
_OFFICIAL_EMAIL_DOMAIN_LABELS = frozenset({"amt", "jugendamt", "firma"})

# OCR-Fehler in Briefköpfen/-füßen: getrennte Zeichen und Zeilenumbrüche in
# E-Mail-Adressen. Die Fundstelle bleibt im Originalformat als Mapping-Key,
# damit die De-Anonymisierung exakt zurückersetzen kann.
# Ein Namensteil ist ein Wort oder eine Folge einzelner Zeichen ("k l i n i k"), nie eine Folge von Wörtern; ein
# Trennpunkt hat auf beiden Seiten Abstand oder auf keiner. Sonst gehörte der Satz davor oder danach zum Treffer.
_OCR_TOKEN = r'(?:[A-Z0-9_%+-](?:[ \t]+[A-Z0-9_%+-]){1,63}(?![A-Z0-9_%+-])|[A-Z0-9_%+-]{1,64})'
_OCR_DOT = r'(?:[ \t]+\.[ \t]+|\.)'
OCR_EMAIL_PATTERN = re.compile(
    r'(?<![A-Z0-9._%+-])'
    r'(?P<email>' + _OCR_TOKEN + r'(?:' + _OCR_DOT + _OCR_TOKEN + r'){0,4}'
    r'\s*@\s*' + _OCR_TOKEN + r'(?:' + _OCR_DOT + _OCR_TOKEN + r'){1,4})',
    re.IGNORECASE
)

LABELED_PHONE_FRAGMENT_PATTERN = re.compile(
    r'(?ix)\b(?:tel(?:efon)?(?:\s*(?:nr\.?|nummer))?|fax|mobil|telefax|durchwahl|phone)\.?'
    r'(?:\s+(?:privat|dienstlich|geschäftlich))?\s*[:#]?\s*'
    r'(?P<value>[+0-9OIl()./ \t\-…]{3,32})'
)
# "Telefon 12.03.2025", "Telefon | 2025-03-12", "Mobil 2024/25", "Telefon 12.03., 14.30 Uhr"
_DATE_OR_TIME_PATTERN = re.compile(
    r'(?<!\d)(?:(?:0?[1-9]|[12]\d|3[01])\s?[./-]\s?(?:0?[1-9]|1[0-2])\s?[./-]\s?(?:19|20)\d{2}|'
    r'(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01]))(?!\d)|'
    r'(?<![\d./-])(?:(?:19|20)\d{2}(?:/(?:(?:19|20)?\d{2}))?|'
    r'(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])(?:\.\d{2})?|'
    r'(?:[01]?\d|2[0-3])\.[0-5]\d)(?![./-]?\d)'
)


def _labeled_phones(text: str, min_digits: int = 3) -> List[str]:
    """Nummern und Nummernreste hinter Telefon, Fax, Mobil, ...; Daten, Jahre und Uhrzeiten zählen nicht."""
    values = []
    for match in LABELED_PHONE_FRAGMENT_PATTERN.finditer(text):
        value = match.group("value").strip().rstrip(".,;:")
        digits = len(re.findall(r"\d", _DATE_OR_TIME_PATTERN.sub(" ", value)))
        if digits >= min_digits or (min_digits <= 3 and "…" in value):
            values.append(value)
    return values


_SENSITIVE_ID_LABEL_SOURCE = (
    r'[i1l]\s*[b8]\s*a\s*n|b\s*[i1l]\s*c|'
    r'u\s*s\s*t(?:\s*[- ]?\s*id(?:nr)?\.?)?|'
    r'steuer(?:nummer|\s*[- ]?\s*nr\.?)|'
    r'blz|bankleitzahl|konto(?:nummer|\s*[- ]?\s*nr\.?)|kto\.?'
)
SENSITIVE_ID_LABEL_PATTERN = re.compile(r'(?ix)\b(?:' + _SENSITIVE_ID_LABEL_SOURCE + r')\b')
SENSITIVE_ID_VALUE_PATTERN = re.compile(
    r'(?ix)(?P<label>\b(?:' + _SENSITIVE_ID_LABEL_SOURCE + r')\b)\.?'
    r'(?:\s*[:#=]\s*|\s+)'
    r'(?P<value>(?:(?!\s+(?:' + _SENSITIVE_ID_LABEL_SOURCE + r')\b)[^\r\n,;|]){2,80})'
)
REGISTER_ID_VALUE_PATTERN = re.compile(
    r'(?ix)(?<![A-Z0-9])(?P<value>(?:HRB|HRA|VR)\s*[:#]?\s*\d{1,8}(?:[-/]\d{1,8})?)(?![A-Z0-9])'
)
REGISTER_CONTEXT_LABEL_PATTERN = re.compile(r'(?i)\b(?:handelsregister|vereinsregister|amtsgericht)\b')

SENSITIVE_CONTACT_LABEL_PATTERN = re.compile(
    r'(?ix)\b(?:tel(?:efon)?(?:\s*(?:nr\.?|nummer))?|fax|mobil|telefax|durchwahl|e\s*[- ]?mail|'
    r'www|https?\s*[:/]|kontakt|bankverbindung)\b'
)
SENSITIVE_PERSON_LABEL_PATTERN = re.compile(
    r'(?i)\b(?:name|person|anschrift|adresse|geburtsdatum|geburtstag|geboren)\b'
)
# Endung klein oder ganz groß: "erreicht.Info an die Schule" ist ein Satzende ohne Leerzeichen.
OCR_DOMAIN_PATTERN = re.compile(
    r'(?i)(?<![\w@.-])(?P<domain>(?:' + _OCR_TOKEN + _OCR_DOT + r'){1,6}(?-i:'
    + '|'.join(r'[ \t]*'.join(map(re.escape, tld)) for low in (
        "de", "com", "net", "org.uk", "org", "eu", "info", "biz", "clinic", "health", "care", "co.uk"
    ) for tld in (low, low.upper()))
    + r'))(?![\w-])'
)

# Mit www. oder http(s):// davor ist es eine Webadresse, auch mit einer Endung, die die Liste oben nicht kennt.
URL_DOMAIN_PATTERN = re.compile(
    r"(?i)(?<![\w@.-])(?:https?://(?P<host>(?:[a-z0-9äöüß-]+\.)+[a-z]{2,24})|(?P<www>www\.(?:[a-z0-9äöüß-]+\.)+[a-z]{2,24}))"
    r"(?![\w-])"
)

_PERSON_DATE_CONTEXT_PATTERN = re.compile(
    r'(?i)\b(?:geboren|geb\.?|geburtsdatum|geburtstag|heirat|heiratete|'
    r'eheschließung|eheschliessung|trauung|verheiratet|'
    r'mutter|vater|eltern|bruder|schwester|geschwister|'
    r'großmutter|grossmutter|großvater|grossvater|tante|onkel|'
    r'ehefrau|ehemann|angehörige|angehoerige)\b'
)
_REPORT_PERIOD_CONTEXT_PATTERN = re.compile(
    r'(?i)\b(?:berichtszeitraum|leistungszeitraum|förderzeitraum|'
    r'foerderzeitraum|fallzeitraum|zeitraum)\b'
)
_PERSONAL_DATE_VALUE_PATTERN = re.compile(
    r'(?i)(?<!\d)(?:'
    r'\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|'
    r'\d{4}-\d{1,2}-\d{1,2}|'
    r'\d{1,2}\.\s*(?:jan(?:uar)?|feb(?:ruar)?|märz|maerz|apr(?:il)?|'
    r'mai|jun(?:i)?|jul(?:i)?|aug(?:ust)?|sep(?:tember)?|okt(?:ober)?|'
    r'nov(?:ember)?|dez(?:ember)?)\s+\d{4}'
    r')(?!\d)'
)
_AGE_VALUE_PATTERN = re.compile(
    r'(?i)(?<!\w)(?:'
    r'\d{1,2}\s*Jahren?\s+\d{1,2}\s*Monaten?|'
    r'\d{1,2}\s*[;,]\s*\d{1,2}(?:\s*Jahren?)?|'
    r'\d{1,2}\s*Jahren?\s+und\s+\d{1,2}\s*Monaten?|'
    r'\d{1,2}\s*Jahren?|'
    r'\d{1,3}\s*Monaten?'
    r')(?!\w)'
)
_AGE_CONTEXT_PATTERN = re.compile(
    r'(?i)\b(?:im\s+alter\s+von|alter|lebensalter)\b'
)
_AGE_TRAILING_CONTEXT_PATTERN = re.compile(r'(?i)\balt\b')
_AGE_QUANTITY_CONTEXT_PATTERN = re.compile(
    r'(?i)\b(?:stunden?|minuten?|einheiten?|sitzungen?)\b'
)
_GENETIC_PATTERNS = (
    # Gen-verankerte HGVS-Angaben müssen vollständig erfasst werden. Das
    # absichtlich case-sensitive Symbol verhindert Treffer wie "siehe p. 12".
    re.compile(r'(?<!\w)[A-Z][A-Z0-9]{1,10}\s+(?:c|p)\.\s*\(?\*?[-+]?\d+(?:[+-]\d+)?(?:_\*?[-+]?\d+(?:[+-]\d+)?)?\)?(?:\s*(?:[ACGT]+\s*>\s*[ACGT]+|(?:del|dup|ins|inv)[ACGT]*))?(?!\w)'),
    re.compile(r'(?i)(?<![A-Z0-9])(?:c|p)\.\s*\(?\*?[-+]?\d+(?:[+-]\d+)?(?:_\*?[-+]?\d+(?:[+-]\d+)?)?(?:[A-Z]{1,3}|\([^)]{2,24}\)|\?|=|>|del|dup|ins|inv)[A-Z0-9>*?=().-]*(?![A-Z0-9])'),
    re.compile(r'(?i)(?<!\w)p\.\(?[A-Z][a-z]{2}\d+(?:[A-Z][a-z]{2}|Ter|\*)?\)?'),
    re.compile(r'(?i)(?<!\w)\d{1,2}[pq]\d{1,2}(?:\.\d+)?(?!\w)'),
    re.compile(r'(?i)(?<!\w)(?:45|46|47|48|49|69),\s*(?:XX|XY|X{1,3}Y?)(?:,[A-Z0-9()]+)*'),
)
_PARENT_PROFESSION_PATTERN = re.compile(
    r'(?i:\b(?:der\s+|die\s+)?(?:vater|mutter|eltern|bruder|schwester|'
    r'angehörige|angehoerige)\b[^.!?;\n]{0,60}?\b(?:arbeitet|arbeitete)\s+als\s+)'
    r'(?P<value>(?:[a-zäöüß]+(?:e|er|en|es)\s+){0,2}[A-ZÄÖÜ][\wäöüß-]*(?:\s+[A-ZÄÖÜ][\wäöüß-]*)?)'
)
# Angehörige als Satzsubjekt. "der Mutter"/"dem Vater" (Genitiv, Dativ) ist keins: "Das Kind der Mutter hat ...".
_KIN_F = r'(?:mutter|schwester|großmutter|grossmutter|tante|ehefrau|geschwister|angehörige|angehoerige)'
_KIN_M = r'(?:vater|bruder|großvater|grossvater|onkel|ehemann)'
_KIN_SIDE = r'(?:[ \t]+(?:mütter|muetter|väter|vaeter)licherseits)?'
_KIN = (
    r'(?i:(?<!\w)(?:(?<!er )(?:die[ \t]+)?' + _KIN_F
    + r'|(?<!en )(?<![eiou]m )(?:der[ \t]+)?' + _KIN_M + r')(?!\w)' + _KIN_SIDE + r')'
)
_KIN_ANY_CASE = r'(?:' + _KIN_F + r'|' + _KIN_M + r's?)(?!\w)' + _KIN_SIDE
# "Die Mutter von Ben ...", "Bruder Emil (geb. 2012) ..."
_KIN_ATTRIBUTE = (
    r'(?:[ \t]+(?:von|vom|des|der)(?:[ \t]+[\w-]+){1,3}?|(?:[ \t]+[A-ZÄÖÜ][\w-]+){1,2}?)?'
    r'(?:[ \t]*\([^)\r\n]{1,40}\))?'
)
# Hinter dem Wert endet die Aussage. Folgt noch etwas ("hat Autismus vermutet", "ist Mitglied im Elternbeirat"),
# ist der Satz keine Angabe über den Angehörigen und bleibt stehen.
_STATEMENT_END = (
    r'(?=[ \t]*(?:$|[.;:!?()\r\n])|,[ \t]+[a-zäöüß]|[ \t]+(?:und|oder|sowie|aber)[ \t]+[a-zäöüß]|'
    r'[ \t]+(?:seit|von[ \t]+Beruf|diagnostiziert)\b)'
)
_PARENT_PROFESSION_SIMPLE_PATTERN = re.compile(
    _KIN + _KIN_ATTRIBUTE + r'[ \t]+(?i:ist|war)[ \t]+(?P<job>(?i:von[ \t]+beruf)[ \t]+)?'
    r'(?P<value>(?:[a-zäöüß]+(?:e|er|en|es)[ \t]+){0,2}[A-ZÄÖÜ][\w-]*(?:[ \t]+[A-ZÄÖÜ][\w-]*)?)'
    r'(?(job)|' + _STATEMENT_END + r')', re.MULTILINE
)
_PARENT_PROFESSION_LABEL_PATTERN = re.compile(
    r'(?i:\bberuf[ \t]+(?:der[ \t]+|des[ \t]+)?(?:mutter|vaters?|eltern|angehörigen|angehoerigen)[ \t]*[:=][ \t]*)'
    r'(?P<value>(?:[a-zäöüß]+(?:e|er|en|es)[ \t]+){0,2}[A-ZÄÖÜ][\wäöüß-]*(?:[ \t]+[A-ZÄÖÜ][\wäöüß-]*)?)'
)
_PARENT_PROFESSION_PATTERNS = (
    _PARENT_PROFESSION_PATTERN,
    _PARENT_PROFESSION_SIMPLE_PATTERN,
    _PARENT_PROFESSION_LABEL_PATTERN,
)
_ARTICLE = r'(?:(?i:k?ein(?:e[nmrs]?)?|die|der|dem|den|das)[ \t]+)?'
_ADJECTIVES = (
    r'(?:(?!(?:wegen|gegen|neben|ohne|zwischen|über|unter|hinter|aber|oder|immer|wieder)\b)'
    r'[a-zäöüß-]+e[nmrs]?[ \t]+){0,3}'
)
_ICD_CODE = r'(?:ICD[ \t-]*(?:10|11)?[ \t:-]*)?[A-Z]\d{2}\.\d{1,2}'
# Bekannte Diagnose, ICD-Code oder eindeutige Krankheitsendung
_DISEASE = _ADJECTIVES + (
    r'(?:' + _ICD_CODE + r'|'
    r'(?:ADHS|ADS|Autismus|Epilepsie|Asthma|Depression|Chorea(?:[ \t]+Huntington)?|Huntington|Schizophrenie|'
    r'Diabetes(?:[ \t]+mellitus)?(?:[ \t]+Typ[ \t]+\w+)?|Migräne|Krebs|Herzfehler|'
    r'Alzheimer|Demenz|Parkinson)(?:en|s)?|'
    r'(?:[A-ZÄÖÜ][\w-]*)?(?:[Ee]rkrankung|[Ss]törung|[Kk]rankheit|[Ss]yndrom)(?:en|e|s)?|'
    r'[A-ZÄÖÜ][\w-]+(?:itis|krebs))(?![\w-])'
)
_LIST_SEPARATOR = r'(?:[ \t]*,[ \t]*|[ \t]+(?:und|oder|sowie)[ \t]+)' + _ARTICLE
_DISEASES = _DISEASE + r'(?:' + _LIST_SEPARATOR + _DISEASE + r')*(?!' + _LIST_SEPARATOR + _DISEASE + r')'
_CONDITION = _ADJECTIVES + r'(?:' + _ICD_CODE + r'|[A-ZÄÖÜ][\w-]*(?:[ \t]+[A-ZÄÖÜ][\w-]*)?)'
_CONDITIONS = (
    r'(?:' + _CONDITION + r'(?:' + _LIST_SEPARATOR + _CONDITION + r')+' + _STATEMENT_END + r'|' + _CONDITION + r')'
)
_SUFFER = r'[ \t]+(?i:leidet|litt|leiden|litten|erkrankte?n?)(?:[ \t]+[^.,;:!?\r\n]{1,40}?)?[ \t]+'
# Nur Satzmuster, die selbst sagen, dass der Angehörige erkrankt ist. Der Treffer reicht vom Angehörigen bis zum
# Wert; ersetzt wird nur `value`. "hat" steht auch in jedem Perfektsatz und zählt deshalb nur vor einer Krankheit,
# mit der die Aussage endet.
_FAMILY_HEALTH_PATTERNS = tuple(re.compile(pattern, re.MULTILINE) for pattern in (
    _KIN + _KIN_ATTRIBUTE + _SUFFER + r'an[ \t]+' + _ARTICLE + r'(?P<value>' + _CONDITIONS + r')',
    _KIN + _KIN_ATTRIBUTE + _SUFFER + r'unter[ \t]+' + _ARTICLE + r'(?P<value>' + _DISEASES + r')',
    _KIN + _KIN_ATTRIBUTE + r'[ \t]+(?i:hat|hatte|haben|hatten)[ \t]+(?:(?:auch|selbst|ebenfalls|vermutlich)[ \t]+)?'
    + _ARTICLE + r'(?P<value>' + _DISEASES + r')' + _STATEMENT_END,
    _KIN + _KIN_ATTRIBUTE + r'[ \t]+(?i:ist|war|starb)[ \t]+an[ \t]+' + _ARTICLE + r'(?P<value>' + _DISEASES + r')',
    r'(?i:\bbei(?:m|[ \t]+(?:der|dem|den))?[ \t]+' + _KIN_ANY_CASE + r')' + _KIN_ATTRIBUTE
    + r'[ \t]+(?:wurden?|ist|war|sind)[ \t]+(?:(?:im[ \t]+Jahr[ \t]+)?\d{4}[ \t]+)?' + _ARTICLE
    + r'(?P<value>' + _CONDITIONS + r')[ \t]+diagnostiziert\b',
    r'(?i:\bdiagnose[ \t]+(?:beim|bei[ \t]+der|bei[ \t]+dem|des|der)[ \t]+' + _KIN_ANY_CASE + r')' + _KIN_ATTRIBUTE
    + r'[ \t]*[:=][ \t]*' + _ARTICLE + r'(?P<value>' + _CONDITIONS + r')',
    r'(?i:(?<!\w)(?:(?:der|die)[ \t]+)?' + _KIN_ANY_CASE + r')' + _KIN_ATTRIBUTE + r'[ \t]*[:=][ \t]*' + _ARTICLE
    + r'(?P<value>' + _DISEASES + r')' + _STATEMENT_END,
    r'(?<![\w-])(?P<value>' + _DISEASES + r')[ \t]+(?i:beim|bei[ \t]+(?:der|dem|den))[ \t]+(?i:' + _KIN_ANY_CASE + r')',
))


def _append_unique(target: List[str], value: str) -> None:
    value = value.strip()
    if value and value not in target:
        target.append(value)


def _whitelist_patterns(whitelist: Iterable[str]) -> List["re.Pattern"]:
    """Compile whitelist values without dropping a supplied professional title."""
    patterns = []
    for value in whitelist:
        value = value.strip()
        if not value:
            continue
        title_prefix = ""
        name = value
        salutation = re.match(r"(?i)^(Frau|Herr|Fr\.|Hr\.)\s+", name)
        if salutation:
            name = name[salutation.end():]
            title_prefix = r"(?:(?:Frau|Herr|Fr\.|Hr\.)\s+)?"

        degree = r"(?:med|phil|jur|dent)\.|rer\.\s*nat\."
        academic = re.match(rf"(?i)^(Prof\.)\s+(Dr\.(?:\s+(?:{degree}))?)\s+", name)
        doctor = re.match(rf"(?i)^(Dr\.(?:\s+(?:{degree}))?)\s+", name)
        professor = re.match(r"(?i)^(Prof\.)\s+", name) if not academic else None
        if academic:
            name = name[academic.end():]
            title_prefix += r"(?:(?:Frau|Herr|Fr\.|Hr\.)\s+)?Prof\.\s+Dr\.(?:\s+(?:med|rer\.?\s*nat|phil|jur|dent)\.)?\s+"
        elif doctor:
            name = name[doctor.end():]
            title_prefix += r"(?:(?:Frau|Herr|Fr\.|Hr\.)\s+)?Dr\.(?:\s+(?:med|rer\.?\s*nat|phil|jur|dent)\.)?\s+"
        elif professor:
            name = name[professor.end():]
            title_prefix += r"(?:(?:Frau|Herr|Fr\.|Hr\.)\s+)?Prof\.(?:\s+Dr\.)?\s+"

        if (not title_prefix and _looks_like_person_name(name)
                and not _is_non_person_ner_candidate(name)):
            # A bare full-name entry also protects its salutation form. A
            # professional-title entry keeps its title mandatory above.
            title_prefix = r"(?:(?:Frau|Herr|Fr\.|Hr\.)\s+)?"

        escaped = r"\s+".join(re.escape(part) for part in re.split(r"\s+", name))
        if "@" in value:
            left, right = r"(?<![\w.%+-])", r"(?![\w.-])"
        elif "." in name and " " not in name:
            left, right = r"(?<![\w.-])", r"(?![\w.-])"
        else:
            left, right = r"(?<!\w)", r"(?!\w)"
        patterns.append(re.compile(left + title_prefix + escaped + right, re.IGNORECASE))
    return patterns


def _is_fully_whitelisted(value: str, whitelist: Iterable[str]) -> bool:
    candidate = value.strip().strip("\t\r\n ,;:!?")
    return bool(candidate and any(pattern.fullmatch(candidate) for pattern in _whitelist_patterns(whitelist)))


def _whitelist_spans(text: str, whitelist: Iterable[str]) -> List[Tuple[int, int]]:
    return [match.span() for pattern in _whitelist_patterns(whitelist) for match in pattern.finditer(text)]


def _unprotected_segments(text: str, protected_spans: Iterable[Tuple[int, int]]) -> List[str]:
    """Split text around protected tokens so only the exact whitelist value survives."""
    merged = []
    for start, end in sorted(protected_spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    segments = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            segments.append(text[cursor:start])
        cursor = max(cursor, end)
    if cursor < len(text):
        segments.append(text[cursor:])
    result = []
    for segment in segments:
        residual = SENSITIVE_ID_LABEL_PATTERN.sub("", segment)
        residual = SENSITIVE_CONTACT_LABEL_PATTERN.sub("", residual)
        residual = SENSITIVE_PERSON_LABEL_PATTERN.sub("", residual)
        if re.search(r"[\w@]", residual):
            result.append(segment)
    return result


def _extract_labeled_id_values(text: str, whitelist: Iterable[str] = ()) -> List[str]:
    """Extract the value after a bank/register label as a separate reversible key."""
    values = []
    allowed_patterns = _whitelist_patterns(whitelist)
    for match in SENSITIVE_ID_VALUE_PATTERN.finditer(text):
        # "Steuernummer 12/345/67890 liegt vor": die Kennung endet vor dem ersten klein geschriebenen Wort.
        # "Kontonummer bei der Bank: 123456789": sonst zählt die Nummer dahinter. "... fehlt seit 2024" hat keine.
        value = re.split(r"(?:^|\s+)[a-zäöüß]{2,}(?!\w)", match.group("value"))[0]
        value = value.strip(" \t:#=-–").rstrip(" .")
        if "…" not in value and len(re.findall(r"\d", _DATE_OR_TIME_PATTERN.sub(" ", value))) < 4:
            number = re.search(r"\d(?:[ ./-]?\d){5,}", _DATE_OR_TIME_PATTERN.sub(" ", match.group("value")))
            value = number.group(0) if number else ""
        if value and not any(pattern.fullmatch(value) for pattern in allowed_patterns):
            _append_unique(values, value)
    for match in REGISTER_ID_VALUE_PATTERN.finditer(text):
        value = match.group("value").strip()
        if not any(pattern.fullmatch(value) for pattern in allowed_patterns):
            _append_unique(values, value)
    return values


def _valid_personal_date(value: str) -> bool:
    """Reject date-shaped fragments that cannot denote a calendar date."""
    numeric_formats = ("%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%d/%m/%y",
                       "%d-%m-%Y", "%d-%m-%y", "%Y-%m-%d")
    for fmt in numeric_formats:
        try:
            datetime.strptime(value, fmt)
            return True
        except ValueError:
            pass
    month_names = {
        "jan": 1, "januar": 1, "feb": 2, "februar": 2,
        "märz": 3, "maerz": 3, "apr": 4, "april": 4, "mai": 5,
        "jun": 6, "juni": 6, "jul": 7, "juli": 7,
        "aug": 8, "august": 8, "sep": 9, "september": 9,
        "okt": 10, "oktober": 10, "nov": 11, "november": 11,
        "dez": 12, "dezember": 12,
    }
    match = re.fullmatch(r"(?i)(\d{1,2})\.\s*([a-zäöü]+)\s+(\d{4})", value.strip())
    if not match:
        return False
    month = month_names.get(match.group(2).casefold())
    if not month:
        return False
    try:
        datetime(int(match.group(3)), month, int(match.group(1)))
        return True
    except ValueError:
        return False


def _family_health_matches(text: str) -> List["re.Match"]:
    """Aussagen über Erkrankungen Angehöriger; je Wert (`value`) ein Treffer."""
    matches = []
    for pattern in _FAMILY_HEALTH_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span("value")
            if not any(start < other.end("value") and other.start("value") < end for other in matches):
                matches.append(match)
    return sorted(matches, key=lambda match: match.start())


def _family_health_value_match(text: str):
    """Erster Treffer aus `_family_health_matches` oder None."""
    return next(iter(_family_health_matches(text)), None)


def _is_markdown_table_header_or_separator(line: str) -> bool:
    """Keep repeated Markdown table structure out of OCR-signature masking."""
    stripped = line.strip()
    if not (stripped.startswith("|") and stripped.endswith("|")):
        return False
    cells = [cell.strip() for cell in stripped.strip("|").split("|")]
    if len(cells) < 2:
        return False
    if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells):
        return True
    header_terms = {
        "name", "vorname", "nachname", "geburtsdatum", "datum", "adresse",
        "anschrift", "telefon", "telefonnummer", "kontakt", "status",
        "bereich", "thema", "maßnahme", "massnahme", "zeitraum",
    }
    normalized = {re.sub(r"[^a-zäöüß]", "", cell.casefold()) for cell in cells}
    return bool(normalized & header_terms) and all(
        cell and not re.search(r"\d|@", cell) for cell in cells
    )


def _coarse_age_range(value: str) -> str:
    """Reduce ages (years, months or both) to a reversible, coarse one-year band."""
    match = re.search(r'(?i)(\d{1,2})\s*[;,]\s*\d{1,2}(?:\s*Jahren?)?', value)
    if not match:
        match = re.search(r'(?i)(\d{1,2})\s*Jahren?', value)
    if match:
        years = int(match.group(1))
    else:
        months = re.search(r'(?i)(\d{1,3})\s*Monaten?', value)
        years = int(months.group(1)) // 12 if months else 0
    return f"{years}–{years + 1} Jahre"


def _contextual_sensitive_values(text: str, whitelist: Iterable[str] = ()) -> Dict[str, List[str]]:
    """Find privacy-sensitive values whose meaning depends on nearby wording."""
    found = {key: [] for key in (
        "person_dates", "ages", "genetics", "parent_professions", "family_health",
        "sensitive_lines",
    )}

    sentence_boundary = re.compile(r'(?<=[!?;])\s+|(?<!\d)\.\s+(?=[A-ZÄÖÜ])|[\r\n]+')
    for clause in sentence_boundary.split(text):
        for match in _PERSONAL_DATE_VALUE_PATTERN.finditer(clause):
            context = clause[max(0, match.start() - 48):min(len(clause), match.end() + 24)]
            if (_valid_personal_date(match.group(0))
                    and _PERSON_DATE_CONTEXT_PATTERN.search(context)
                    and not _REPORT_PERIOD_CONTEXT_PATTERN.search(context)):
                _append_unique(found["person_dates"], match.group(0))

    for match in _AGE_VALUE_PATTERN.finditer(text):
        value = match.group(0)
        preceding = text[max(0, match.start() - 40):match.start()]
        following = text[match.end():min(len(text), match.end() + 12)]
        context_match = re.search(
            r'(?i)\b(?P<context>im\s+alter\s+von|alter|lebensalter|mit)\s*[:=]?\s*$', preceding
        )
        has_leading_age_context = bool(context_match)
        if context_match and context_match.group("context").casefold() == "mit":
            has_explicit_age_unit = bool(re.search(r'(?i)\b(?:Jahren?|Monaten?)\b', value))
            same_clause_tail = re.split(r'[.!?;\n]', text[match.end():], maxsplit=1)[0][:48]
            has_quantity_context = bool(_AGE_QUANTITY_CONTEXT_PATTERN.search(same_clause_tail))
            # "mit 12 Jahren Berufserfahrung" ist eine Dauer.
            has_leading_age_context = (has_explicit_age_unit and not has_quantity_context
                                       and not re.match(r"[ ][A-ZÄÖÜ]", following))
        if has_leading_age_context or _AGE_TRAILING_CONTEXT_PATTERN.search(following):
            _append_unique(found["ages"], value)

    for pattern in _GENETIC_PATTERNS:
        for match in pattern.finditer(text):
            _append_unique(found["genetics"], match.group(0))
            prefix = text[max(0, match.start() - 20):match.start()]
            gene = re.search(r'(?i)(?<!\w)([A-Z][A-Z0-9]{1,10})\s+$', prefix)
            if gene:
                _append_unique(found["genetics"], gene.group(1) + " " + match.group(0))

    for pattern in _PARENT_PROFESSION_PATTERNS:
        for match in pattern.finditer(text):
            _append_unique(found["parent_professions"], match.group(0).strip())

    for match in _family_health_matches(text):
        _append_unique(found["family_health"], match.group(0))

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    line_counts: Dict[str, int] = {}
    for line in lines:
        line_counts[line] = line_counts.get(line, 0) + 1
    contact_marker = SENSITIVE_CONTACT_LABEL_PATTERN
    allowed = [value.casefold() for value in whitelist if value]
    for line in lines:
        has_email = bool(EMAIL_PATTERN.search(line) or ("@" in line and OCR_EMAIL_PATTERN.search(line)))
        has_phone = bool(PHONE_PATTERN.search(line) or _labeled_phones(line))
        has_street = bool(_find_street_addresses(line))
        has_domain = bool(OCR_DOMAIN_PATTERN.search(line))
        # Kennungen hinter IBAN, Steuernummer, ... ersetzt `_extract_labeled_id_values` einzeln.
        signals = sum((has_email, has_phone, has_street, has_domain, bool(_extract_labeled_id_values(line))))
        nonspace = [char for char in line if not char.isspace()]
        special_ratio = (sum(not char.isalnum() for char in nonspace) / len(nonspace)) if nonspace else 0
        repeated_ocr_signature = (
            not _is_markdown_table_header_or_separator(line)
            and line_counts[line] > 1 and len(nonspace) >= 14
            and re.search(r"(?:[^\W\d_][^\w\s]){4}", line)
        )
        protected_spans = _whitelist_spans(line, allowed)
        official_domains = _OFFICIAL_EMAIL_DOMAIN_LABELS
        allowed_values = {value.casefold().strip() for value in allowed if value.strip()}
        for pattern in (EMAIL_PATTERN, OCR_EMAIL_PATTERN):
            for match in pattern.finditer(line):
                email = match.groupdict().get("email") or match.group(0)
                compact = re.sub(r"\s+", "", email).casefold()
                domain = compact.rsplit("@", 1)[-1] if "@" in compact else ""
                if (domain.split(".", 1)[0] in official_domains
                        or compact in allowed_values or domain in allowed_values):
                    protected_spans.append(match.span("email") if "email" in match.groupdict() else match.span())
        starts_contact_field = bool(re.match(
            r'(?i)^\s*(?:kontakt|e\s*[- ]?mail|email|tel(?:efon)?|fax|mobil|telefax|durchwahl)\s*[:.@]', line
        ))
        contact_value = has_email or has_phone or has_street or has_domain
        marked_contact_line = bool(contact_marker.search(line)) and (
            (has_street and contact_value)
            or (starts_contact_field and (has_email or has_domain))
        )
        multi_signal_line = has_street and signals >= 2 and special_ratio >= 0.08
        # In einem Satz ("Der Termin fand in der Musterstr. 12 statt, ...") werden Anschrift, Nummer und Kennung
        # einzeln ersetzt, nicht die Zeile.
        is_sentence = bool(re.search(r"(?:(?<!\S)[a-zäöüß]{2,},?[ \t]+){3}", line))
        if (((marked_contact_line or multi_signal_line) and not is_sentence and not _has_content_beside_contact(line))
                or repeated_ocr_signature):
            for segment in _unprotected_segments(line, protected_spans):
                _append_unique(found["sensitive_lines"], segment)
        ocr_email_spans = ([match.span("email") for match in OCR_EMAIL_PATTERN.finditer(line)]
                           if "@" in line else [])
        for match in OCR_DOMAIN_PATTERN.finditer(line):
            if any(start <= match.start("domain") and match.end("domain") <= end
                   for start, end in ocr_email_spans):
                continue
            domain = match.group("domain")
            if domain.split(".", 1)[0].casefold() in _OFFICIAL_EMAIL_DOMAIN_LABELS:
                continue
            if any(domain.casefold() == value.casefold() or domain.casefold().endswith("." + value.casefold())
                   for value in allowed):
                continue
            _append_unique(found.setdefault("domains", []), domain)
        for match in URL_DOMAIN_PATTERN.finditer(line):
            domain = match.group("host") or match.group("www")
            label = domain.removeprefix("www.").removeprefix("WWW.").split(".", 1)[0].casefold()
            if label in _OFFICIAL_EMAIL_DOMAIN_LABELS or any(
                    domain.casefold() == value.casefold() or domain.casefold().endswith("." + value.casefold())
                    for value in allowed):
                continue
            _append_unique(found.setdefault("domains", []), domain)

    for value in _labeled_phones(text):
        _append_unique(found.setdefault("phones", []), value)

    for match in OCR_EMAIL_PATTERN.finditer(text) if "@" in text else ():
        value = match.group("email").strip()
        compact = re.sub(r"\s+", "", value)
        domain = compact.rsplit("@", 1)[-1].casefold() if "@" in compact else ""
        distorted = bool(re.search(r"\s|[01]", value))
        whitelisted = any(
            compact.casefold() == item.casefold() or domain == item.casefold()
            for item in allowed
        )
        official = domain.split(".", 1)[0] in _OFFICIAL_EMAIL_DOMAIN_LABELS
        if "@" in value and distorted and not whitelisted and not official:
            # OCR-spaced addresses are handled by exact-span mapping rather than
            # guessed identity inference, which requires a normal email token.
            _append_unique(found.setdefault("ocr_emails", []), value)

    return found

# Straßenadressen: "Musterstr. 5", "Hauptstraße 123a", "Am Waldweg 7 b",
# optional gefolgt von ", PLZ Ort" (z.B. aus Tabellenzellen "Sonnenstr. 4, 79585 Steinen").
# HINWEIS: Deckt NICHT den Fall zweier direkt aneinandergereihter PLZ/Ort-Angaben
# in einer Zelle ab (OCR-Artefakt bei zusammengefuehrten Tabellenspalten) --
# dort bleibt nur die erste Ort-Angabe erfasst, siehe workflow_foerderbericht.md.
# "Birkenring 12 Hinterhaus, 79541 Lörrach": gehört zur Anschrift, anders als "Sportplatz 2 Runden".
_HOUSE_PART = (
    r'(?:(?:hinter|vorder|seiten|garten|neben|quer|rück)(?:haus|gebäude|flügel|eingang)|(?:erd|ober|unter|dach)geschoss|'
    r'souterrain|aufgang|eingang|wohnung|whg\.?|haus|(?:\d{1,2}\.[ \t]*)?(?:og|ug|eg|dg|stock|etage))(?![\wäöüß])'
)
STREET_PATTERN = re.compile(
    r'(?<!\w)(?:'
    # Hausnummer + opt. Zusatz; "Musterstr. 12 statt" endet nach der 12. "Sportplatz 2 Runden" und
    # "Radweg 3 km" sind keine Anschriften, "str.", "straße", "gasse" und "allee" sind eindeutig.
    r'[A-ZÄÖÜ][a-zäöüß]{0,59}(?:(?:str\.|stra(?:ß|ss)e|gasse|allee)[ \t]*\d{1,4}(?:[ \t]?[a-z](?![a-zäöüß]))?(?![\da-zäöüß])|'
    r'(?:weg|platz|ring|damm|ufer|berg|tal|hof|feld|wiese|grund|rain|steig|pfad)[ \t]*'
    r'\d{1,4}(?:[ \t]?[a-z](?![a-zäöüß]))?(?![\da-zäöüß])(?![ \t]*(?:(?:km|mal|min|x)\b|(?!' + _HOUSE_PART + r')(?-i:[A-ZÄÖÜ][a-zäöüß]))))'
    r'(?:(?:[ \t]*,?[ \t]*' + _HOUSE_PART + r'(?:[ \t]+(?:links|rechts|mitte|\d{1,3}|[a-z])(?![\wäöüß]))?){0,3}[ \t]*,[ \t]*\d{5}[ \t]+[A-ZÄÖÜ][a-zäöüß]+(?:[ \t\-](?-i:[A-ZÄÖÜ])[a-zäöüß]+)?)?'  # optional ", PLZ Ort"
    r')',
    re.IGNORECASE
)


# Enden wie eine Straße, zählen mit einer Zahl dahinter aber etwas ab: "Quartal 2", "Lernfeld 4", "Arbeitsplatz 3".
# Nur mit Postleitzahl und Ort dahinter sind auch sie eine Anschrift.
_COUNTED_WORD_PATTERN = re.compile(
    r"(?:quar|digi|to|men|den|fron|horizon|kapi|hospi)tal|"
    r"(?:handlungs|lern|wort|spiel|arbeits|entwicklungs|förder|aufgaben|themen|tätigkeits|berufs|bildungs|einsatz|"
    r"beobachtungs|kompetenz|sprach|bild|such|text|eingabe|antwort|daten|zahlen|test|um|blick|problem)feld|"
    r"(?:arbeits|sitz|steh|steck|stell|park|therapie|warte|start|listen|tabellen|gruppen)platz|"
    r"(?:lösungs|rechen|lern|denk|therapie|förder|um|aus|flucht)weg|lernpfad|"
    r"(?:hinter|vorder|unter|beweg)grund|terrain|monitoring", re.IGNORECASE)


def _has_content_beside_contact(line: str) -> bool:
    """True, wenn neben Anschrift, Mail und Telefon noch Inhalt steht ("..., Diagnose F84.0, Medikation: ...").

    Dann werden die Kontaktdaten einzeln ersetzt, sonst ginge der Inhalt ohne Hinweis verloren.
    """
    for address in _find_street_addresses(line):
        line = line.replace(address, " ")
    for pattern in (EMAIL_PATTERN, OCR_EMAIL_PATTERN, PHONE_PATTERN, OCR_DOMAIN_PATTERN, SENSITIVE_CONTACT_LABEL_PATTERN):
        line = pattern.sub(" ", line)
    return len(re.findall(r"[^\W\d_]{4,}", line)) >= 4


def _find_street_addresses(text: str) -> List[str]:
    """Search address-sized windows so a long OCR token cannot trigger quadratic backtracking."""
    values = []
    seen = set()
    window, overlap = 512, 160
    for line in text.splitlines() or [text]:
        if len(line) <= window:
            chunks = (line,)
        else:
            step = window - overlap
            chunks = (line[start:start + window] for start in range(0, len(line), step))
        for chunk in chunks:
            for match in STREET_PATTERN.finditer(chunk):
                value = match.group(0).strip()
                if "," not in value and _COUNTED_WORD_PATTERN.fullmatch(re.split(r"[\s\d]", value)[0]):
                    continue
                if value and value not in seen:
                    seen.add(value)
                    values.append(value)
    return values

# Institutionsnamen (Schulen, Kliniken, Einrichtungen) + Ortsnamen
# Erkennt z.B. "Wiesentalschule Maulburg", "Pestalozzischule Loerrach", "Rehaklinik Bad Saeckingen"
INSTITUTION_PATTERN = re.compile(
    # Das Wort endet nach der Einrichtung, höchstens mit Beugung ("Alzheimer" ist kein Heim), und davor steht
    # mehr als eine Vorsilbe ("Daheim", "Geheimnis").
    r'(?:[A-ZÄÖÜ][a-zäöüß]{2,}(?:schule|klinik|heim|werkstatt|zentrum|praxis|kindergarten|kita|hort|internat|wohnheim|wohngruppe|tagesstaette|foerderzentrum))(?=(?:s|es|en|n)?(?![a-zäöüß]))'
    r'(?:[ \t]+[A-ZÄÖÜ][a-zäöüß]+){0,2}',  # Optionale Ortsnamen derselben Zeile, keine nachfolgenden Verben
    re.UNICODE
)
_GENERIC_INSTITUTION_LABELS = {
    "grundschule", "hauptschule", "realschule", "gesamtschule", "berufsschule",
    "kinderklinik", "klinik", "kindergarten", "kita", "hort", "heim",
    "werkstatt", "zentrum", "praxis", "internat", "wohnheim", "wohngruppe",
    "arztpraxis", "ergotherapiepraxis", "pflegedienst", "förderzentrum",
    "sozialpädiatrisches zentrum", "vorschule",
}
# Allein stehend ein Gattungswort, mit Eigennamen dahinter eine bestimmte Einrichtung ("Pflegeheim Sankt Anna")
_BARE_INSTITUTION_WORDS = {
    "förderschule", "gemeinschaftsschule", "werkrealschule", "musikschule", "tagesklinik",
    "pflegeheim", "kinderheim", "autismuszentrum", "therapiezentrum",
    "einkaufszentrum", "bewegungszentrum", "sprachzentrum", "jugendzentrum", "familienzentrum", "stadtzentrum",
    "gemeindezentrum", "gesundheitszentrum", "beratungszentrum", "lernzentrum", "sportzentrum", "rechenzentrum",
    "holzwerkstatt", "lernwerkstatt", "schreibwerkstatt", "fahrradwerkstatt", "autowerkstatt",
    "hausarztpraxis", "kinderarztpraxis", "zahnarztpraxis", "facharztpraxis", "logopädiepraxis",
    "augenklinik", "fachklinik", "rehaklinik", "uniklinik", "universitätsklinik",
    "hochschule", "volkshochschule", "fahrschule", "sonderschule", "mittelschule", "privatschule", "regelschule",
    "schwimmschule", "tanzschule", "sprachschule", "ganztagsschule", "seniorenheim", "altenheim", "altersheim",
    "tierheim", "eigenheim", "waldkindergarten", "schulkindergarten", "regelkindergarten", "schülerhort",
}


def _is_generic_institution(value: str) -> bool:
    word = value.casefold().strip()
    return word in _GENERIC_INSTITUTION_LABELS


def _institution_name_end(value: str) -> str:
    """Trim common nouns accidentally swallowed after an institution anchor."""
    words = value.split()
    if not words:
        return ""
    anchor, tail = words[0], words[1:]
    if _is_generic_institution(anchor):
        return ""
    if not tail or _is_common_german_word(tail[0]):
        return "" if anchor.casefold() in _BARE_INSTITUTION_WORDS else anchor
    if tail[0].casefold() in {"bad", "sankt"} and len(tail) > 1:
        return " ".join((anchor, *tail[:2]))
    return " ".join((anchor, tail[0]))

# Personennamen in Tabellenzeilen (Teilnehmerlisten, Gruppen-Protokolle):
# Faengt Zeilen wie "Timon Ackerknecht | Teilt seine technische Expertise..."
# oder "Amara Wanjiru Osei Boateng | Sehr fixiert auf Essen...".
# Eng verankert (Zeilenanfang + 2-4 grossgeschriebene Woerter + unmittelbar
# gefolgt von einem Tabellen-Trennzeichen), um Falsch-Positive bei normaler
# (grossschreibungsreicher) deutscher Fliesstext-Prosa zu vermeiden.
# Erfasst KEINE explizit uebergebenen Namen (Klient/Eltern) -- das ist die
# einzige automatische Erkennung fuer unbekannte Drittpersonen (z.B. andere
# Kinder in Gruppenprotokollen), die sonst nirgends erfasst werden.
TABLE_ROW_NAME_PATTERN = re.compile(
    r'^([A-ZÄÖÜ][a-zäöüß]+(?:[\s\-][A-ZÄÖÜ][a-zäöüß]+){1,3})\s*[|\t]',
    re.MULTILINE
)

_CONTACT_PERSON_LABEL = re.compile(
    r"(?i)^(?:(?:notfall)?kontakt(?:person)?|ansprechpartner(?:in)?|ansprechperson|bezugsperson|name|(?:kindes)?(?:mutter|vater)|"
    r"eltern(?:teil)?|sorgeberechtigte[rn]?|betreuer(?:in)?|leitung)(?![\wäöüß])[ \t]*:?[ \t]*"
)
_FULL_NAME = re.compile(
    r"[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?"
    r"(?:[ \t]+(?:(?:von|van|der|den|de|zu|zur|zum|da|di|del|al|el|la|le)[ \t]+){0,2}[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?){1,3}"
)


def _contact_line_names(text: str) -> List[str]:
    """Vor- und Nachname in einer Kontaktzeile, auch wenn die Namenserkennung sie übersieht.

    "Kontakt: Mareike Sonntag, Lindenweg 4, Tel. ..., Schulbegleitung ...": Steht viel Inhalt daneben, wird nicht die
    ganze Zeile ersetzt, und der Name bliebe stehen. Gesucht wird nur hinter einer Beschriftung, im ersten Feld der
    Zeile oder mit bekanntem Vornamen; "Tel. ..., Diagnose Autismus" bleibt.
    """
    names: List[str] = []
    for line in text.splitlines():
        if not (PHONE_PATTERN.search(line) or EMAIL_PATTERN.search(line) or _labeled_phones(line)
                or _find_street_addresses(line)):
            continue
        for index, field in enumerate(re.split(r"[,;]", line)):
            field = field.strip()
            value = _CONTACT_PERSON_LABEL.sub("", field)
            if not _FULL_NAME.fullmatch(value) or _find_street_addresses(value):
                continue
            words = value.split()
            # "Diagnose Autismus", "Praxis Ergotherapie" sind keine Namen, "Mareike Sonntag" schon.
            common = any(_is_common_german_word(word, text) and word.casefold() not in _CALENDAR_WORDS for word in words)
            if (words[0].casefold() in DEUTSCHE_VORNAMEN_M | DEUTSCHE_VORNAMEN_W
                    or (index == 0 or value != field) and not common):
                _append_unique(names, value)
    return names


# Private E-Mail-Domains (nicht-berufliche)
_PRIVATE_EMAIL_DOMAINS = {
    "gmail.com", "gmx.de", "gmx.net", "web.de", "yahoo.de", "yahoo.com",
    "hotmail.com", "hotmail.de", "outlook.com", "outlook.de", "live.de",
    "live.com", "t-online.de", "freenet.de", "arcor.de", "aol.com",
    "icloud.com", "me.com", "mail.de", "email.de", "posteo.de",
    "kabelbw.de", "kabelmail.de", "vodafone.de", "o2online.de",
    "unitymedia.de", "1und1.de", "ionos.de",
    "example.org", "example.com", "invalid", "test",
}


def _is_private_email_domain(domain: str) -> bool:
    """True if the domain itself or any of its subdomains is a known private domain."""
    return domain in _PRIVATE_EMAIL_DOMAINS or any(
        domain.endswith("." + d) for d in _PRIVATE_EMAIL_DOMAINS
    )


# ═══════════════════════════════════════════════════════════════
# Personennamen-Erkennung (spaCy NER, mehrsprachig)
# ═══════════════════════════════════════════════════════════════

# DE- und EN-Modell kombiniert: Klienten/Familien in diesem Kontext haben oft
# nicht-deutsche Namen (frankophon, afrikanisch, etc.), die ein rein deutsches
# NER-Modell seltener zuverlaessig als PERSON erkennt.
NER_MODELS = ("de_core_news_lg", "en_core_web_lg")
_NER_PERSON_LABELS = {"PER", "PERSON"}
_NER_KEEP_COMPONENTS = {"tok2vec", "tagger", "ner"}  # tagger: siehe _confirmed_names

# Sicherheits-Obergrenze: Ein einzelnes klientenbezogenes Dokument (Protokoll,
# Hilfeplan, Gruppenprotokoll) erwaehnt realistisch nur eine Handvoll Personen.
# Weit mehr Treffer deuten auf generisches Referenzmaterial (Fachbuch, Spiele-
# sammlung mit zitierten Autoren) oder fehlerhafte Text-Extraktion hin -- in
# dem Fall NICHT blind Dutzende/Hunderte Fake-Namen erzeugen (Korruptions-
# risiko bei ueberlappenden Ersetzungen), sondern das Dokument ueberspringen.
_NER_MAX_NAMES_PER_CHUNK = 60

# Deutsche Fuellwoerter/Praepositionen -- tauchen sie MITTEN in einem erkannten
# "Namen" auf, ist die Entitaetsgrenze falsch (typisches Symptom bei fehl-
# uebertragenen NER-Modellen, z.B. englisches Modell auf deutschem Fliesstext).
_NER_MID_SPAN_STOPWORDS = {
    "der", "die", "das", "des", "dem", "den", "und", "oder", "im", "am",
    "zu", "zur", "zum", "auf", "in", "an", "bei", "mit", "von", "vom",
    "fuer", "für", "ueber", "über", "unter", "durch", "ohne", "gegen", "um",
    "ist", "sind", "war", "hat", "eine", "einen", "einer",
}

# Generische Rollenbegriffe (Klient/Patient/Angehoerige) -- werden von NER
# gelegentlich als PERSON erkannt, sind aber KEINE identifizierenden Namen,
# sondern gewoehnliche deutsche Substantive. Client-unabhaengig, gilt fuer
# jeden Foerderbericht.
_NER_GENERIC_ROLE_NOUNS = {
    "klient", "klienten", "klientin", "klientinnen",
    "patient", "patienten", "patientin", "patientinnen",
    "kind", "kinder", "junge", "jungen", "mädchen",
    "schüler", "schülerin", "schülerinnen",
    "mutter", "vater", "eltern", "bruder", "schwester", "geschwister",
    "therapeut", "therapeutin", "betreuer", "betreuerin",
    "lehrer", "lehrerin", "mitarbeiter", "mitarbeiterin",
}


def _looks_like_person_name(name: str) -> bool:
    """
    Grobe Plausibilitaetsprüfung fuer einen von NER erkannten "Personennamen".

    Faengt falsche Entitaetsgrenzen ab (z.B. wenn ein Modell eine ganze
    mehrzeilige Phrase oder einen zusammengesetzten Fachbegriff faelschlich
    als EIN Name erkennt) -- typisches Symptom, wenn das englische Modell
    auf deutschem Fliesstext angewendet wird.
    """
    name = name.strip()
    if not name or len(name) > 40 or "\n" in name or "\t" in name:
        return False
    words = name.split()
    if not (1 <= len(words) <= 4):
        return False
    for word in words:
        cleaned = word.strip(".,;:!?()[]{}\"'-")
        if not cleaned:
            return False
        if cleaned.lower() in _NER_MID_SPAN_STOPWORDS:
            return False
        if not cleaned[0].isupper():
            return False
    if len(words) == 1 and words[0].lower() in _NER_GENERIC_ROLE_NOUNS:
        return False
    return True


# Rollenbegriffe, die NER gern als Namensbestandteil mitnimmt ("Freund Tim",
# "Mutter Erika"): fuehrend abschneiden, der Rest ist der eigentliche Name.
_NER_LEADING_ROLE_NOUNS = _NER_GENERIC_ROLE_NOUNS | {
    "freund", "freundin", "onkel", "tante", "oma", "opa", "nachbar", "nachbarin",
    "cousin", "cousine", "kollege", "kollegin", "sohn", "tochter",
}

# Gewoehnliche deutsche Woerter, die NER (v. a. das EN-Modell auf deutschem
# Fliesstext) als PERSON markiert. Ersetzung zerstoert den Satz ("Im Person008
# sagte ...") ohne Datenschutzgewinn. Gilt nur fuer EINZELWORT-Treffer ohne
# Anrede; erweiterbar.
_NER_COMMON_WORDS = {
    "alltag", "anziehen", "ausziehen", "daheim", "zuständig", "zustaendig", "situationen",
    "freizeit", "verhalten", "essen", "spielen", "lernen", "schlafen", "waschen",
    "wahrnehmung", "kommunikation", "sprache", "schule", "kindergarten", "beispiele",
    "anlage", "aktendeckblatt", "arztbrief", "familie",
    # Fachbegriffe aus Foerderberichten (PB-15): sonst werden sie zu "Person00X" und das Cloud-Modell
    # bekommt kaum Fachinhalt
    "fortschritte", "feinmotorik", "grobmotorik", "motorik", "sozialverhalten",
    "ziele", "lesen", "schreiben", "üben", "grundschule", "jugendamt", "klasse", "konzept", "termine",
    "alzheimer", "asperger", "autismus", "parkinson", "tourette",
}
# Endungen/Kopfwoerter typischer Gattungsbegriffe aus Foerderberichten. Bewusst
# KEIN "-lich"/"-ig" (Nachnamen wie Ehrlich, Hennig).
_NER_COMMON_SUFFIXES = ("ung", "ungen", "heit", "keit", "schaft", "tion", "tionen", "ismus", "tät")
_NER_COMMON_HEADS = (
    "bericht", "protokoll", "gespräch", "plan", "zeitraum", "therapie",
    "diagnostik", "gutachten", "bescheid", "antrag", "verlauf",
    "gespraech", "situation", "situationen",
)

# Anrede/Titel + Name: deterministisch, unabhaengig vom NER-Modell (NER verfehlt
# Nachnamen, die auch Gattungsbegriffe sind, z. B. "Frau Beispiel").
_TITLED_NAME_RE = re.compile(
    rf"(?<!\w)(?P<title>{_TITLE_START}(?:\s+{_TITLE})*)"
    r"\s+(?!(?:Frau|Herrn?|Dr|Prof|PD|Dipl)\b)(?P<n1>[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?)"
    r"(?:[ \t]+(?P<n2>[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?))?"
)


# Artikel/Praepositionen, die ein Substantiv einleiten. Eine Endung wie "-ung" allein belegt kein
# Substantiv (Nachname "Hartung"); erst ein Vorkommen MIT solchem Vorwort ("bei der Begruessung").
_NOUN_CONTEXT_RE = (
    r"(?:der|die|das|dem|den|des|ein|eine|einer|einen|einem|im|am|zum|zur|beim|vom|ins|"
    r"bei|mit|nach|von|durch|fuer|für|ohne|unsere|unser|seine|sein|ihre|ihr|diese|dieser|dieses)"
)


def _has_noun_context(word: str, text: str) -> bool:
    """True, wenn `word` irgendwo im Text direkt nach einem Artikel/Vorwort steht."""
    if not text:
        return False
    pat = r"(?<!\w)" + _NOUN_CONTEXT_RE + r"\s+" + re.escape(word) + r"(?!\w)"
    return re.search(pat, text, flags=re.IGNORECASE) is not None


def _follows_title(word: str, text: str) -> bool:
    """True, wenn im Text irgendwo "Frau <word>", "Dr. <word>" o. ae. steht."""
    return bool(text) and re.search(
        r"(?:Frau|Herrn?|Familie|Fr\.|Hr\.|Dr\.|Prof\.)\s+" + re.escape(word) + r"(?!\w)", text) is not None


# "Mo 14:00", "Mo–Fr", "Mo, Di und Mi": nur so ist ein zweibuchstabiges Kuerzel ein Wochentag, sonst kann es ein
# Rufname sein. Im Zweifel ersetzen, das ist umkehrbar.
_WEEKDAY_SHORT = r"(?:Mo|Di|Mi|Do|Fr|Sa|So)\b\.?"
_WEEKDAY_JOIN = r"\s*(?:[-–/+|,]|bis\b|und\b|oder\b)\s*"


def _is_calendar_word(word: str, text: str) -> bool:
    """True, wenn `word` in `text` ein Wochentag oder Monat ist (auch Kürzel, auch englisch).

    "Frau Sonntag" bleibt ein Name; "Jan" oder "August" ist nur dann ein Monat, wenn jede Fundstelle in einem
    Datum steht. Ohne Text (Namensteile aus Mailadressen) wird nichts ausgeschlossen.
    """
    folded = word.casefold()
    if not text or folded not in _CALENDAR_WORDS:
        return False
    here = r"(?<!\w)" + re.escape(word) + r"(?!\w)"
    if _follows_title(word, text):
        return False
    if len(folded) == 2:
        in_week = (here + r"(?:\.?,?\s*\d{1,2}\s*(?:[.:–-]|Uhr\b|h\b)|\.?" + _WEEKDAY_JOIN + _WEEKDAY_SHORT + r")|"
                   + r"(?<!\w)" + _WEEKDAY_SHORT + _WEEKDAY_JOIN + here)
        return len(re.findall(here, text)) == len(re.findall(in_week, text))
    if folded not in _CALENDAR_FIRST_NAMES:
        return True
    in_date = (r"(?:\d{1,2}\.?\s*|\b(?:[Ii]m|Anfang|Mitte|Ende|Monat)\s+)" + re.escape(word) + r"(?!\w)|"
               + here + r"\.?\s+(?:\d{1,2},?\s+)?\d{4}(?!\d)")
    return len(re.findall(here, text)) == len(re.findall(in_date, text))


def _is_common_german_word(name: str, text: str = "") -> bool:
    """True, wenn ein Einzelwort-Treffer ein Gattungsbegriff und kein Name ist.

    - feste Wortliste und Kopfwoerter (-bericht, -protokoll, ...): immer
    - Endungen (-ung, -heit, ...): NUR mit Substantiv-Kontext im Text (`text`), sonst koennte es
      ein Nachname sein (Hartung, Rosenheit)
    """
    words = name.split()
    if len(words) != 1:
        return False
    bare = words[0].strip(".,;:!?()[]{}\"'-")
    w = bare.lower()
    if w in _NER_COMMON_WORDS or _is_calendar_word(bare, text):
        return True
    if w in _GENERIC_INSTITUTION_LABELS | _BARE_INSTITUTION_WORDS:
        return not _follows_title(bare, text)  # "Frau Heim"
    if re.fullmatch(r"(?:SGB|BGB)\s*(?:[IVX]+)?", name, re.IGNORECASE):
        return True
    if any(w.endswith(h) and len(w) > len(h) for h in _NER_COMMON_HEADS):
        return True
    if len(w) > 6 and w.endswith(_NER_COMMON_SUFFIXES):
        return _has_noun_context(words[0].strip(".,;:!?()[]{}\"'-"), text)
    return False


def _is_non_person_ner_candidate(name: str, text: str = "") -> bool:
    """Reject law codes and generic German labels even if a model says PERSON."""
    if re.search(r"(?i)(?:§|\bSGB\b|\bBGB\b)", name):
        return True
    if re.fullmatch(rf"{_TITLE}(?:\s+{_TITLE})*", name.strip()):
        return True
    if _TITLED_NAME_RE.fullmatch(name.strip()):
        return False  # "Frau Vogel", "Herr Hartung"
    words = name.split()
    return bool(words) and all(_is_common_german_word(word, text) for word in words)


def _strip_whitelisted_spans(name: str, whitelist: Iterable[str]) -> str:
    spans = _whitelist_spans(name, whitelist)
    if not spans:
        return name
    pieces = []
    cursor = 0
    for start, end in sorted(spans):
        if start > cursor:
            pieces.append(name[cursor:start])
        cursor = max(cursor, end)
    pieces.append(name[cursor:])
    return " ".join(" ".join(pieces).split())


def _strip_leading_role_noun(name: str) -> str:
    """'Freund Tim' -> 'Tim'; 'Mutter' bleibt unveraendert (wird anderweitig verworfen)."""
    if "\n" in name or "\t" in name:
        return name  # mehrzeilige Treffer weiter von _looks_like_person_name verwerfen lassen
    words = name.split()
    stripped = False
    while len(words) > 1 and words[0].lower() in _NER_LEADING_ROLE_NOUNS:
        words = words[1:]
        stripped = True
    return " ".join(words) if stripped else name


def _detect_titled_names(text: str, whitelist: Iterable[str]) -> set:
    """Namen mit Anrede/Titel ('Frau Beispiel', 'Dr. med. Weber', 'Herr Anna Kaiser').

    Liefert Anrede+Nachname sowie, falls ein zweites grossgeschriebenes Wort folgt,
    Anrede+beide Woerter (beide Formen, damit spaetere Kurzformen nicht lecken).
    Folgt auf den ersten Namen ein bekannter Vorname, kommt der Nachname einzeln dazu.
    Die Kandidaten behalten die EXAKTE Quell-Schreibweise (Mehrfach-Leerzeichen, Tab, Zeilenumbruch),
    weil die Ersetzung exakt matcht; zusaetzlich die normalisierte Einzelleerzeichen-Form. Bei
    Tab/Zeilenumbruch zwischen Anrede und Name steht der Nachname auch einzeln in der Liste (Absatz-
    und Zellgrenzen in DOCX/XLSX trennen die Teile).
    """
    found = set()
    for m in _TITLED_NAME_RE.finditer(text):
        title = re.sub(r"\s+", " ", m.group("title"))
        n1, n2 = m.group("n1"), m.group("n2")
        if n1.lower() in _NER_GENERIC_ROLE_NOUNS:
            continue
        start = m.start("title")
        full_name = text[start:(m.end("n2") if n2 else m.end("n1"))]
        if _is_fully_whitelisted(full_name, whitelist):
            continue
        candidates = [text[start:m.end("n1")], f"{title} {n1}", n1]
        # Nach einer Anrede steht der Nachname auch einzeln in der Liste ("Frau Beispiel
        # kommt." -> "Beispiel"), damit Kurzformen nicht lecken. Echte Gattungsbegriffe
        # ("Frau Alltag", "Frau Hilfeplanzeitraum") bleiben aussen vor: der Titel-Kontext
        # allein ist kein Beleg, `_is_common_german_word` entscheidet.
        if n2 and n2.lower() not in _NER_GENERIC_ROLE_NOUNS:
            candidates.extend((text[start:m.end("n2")], f"{title} {n1} {n2}"))
            if n1.lower() in DEUTSCHE_VORNAMEN_M or n1.lower() in DEUTSCHE_VORNAMEN_W:
                candidates.append(n2)
        if any(ch in text[start:m.end("n1")] for ch in "\n\t") or "  " in text[start:m.end("n1")]:
            candidates.append(n1)
        for candidate in candidates:
            # A partial whitelist overlap protects only its own span. Remove
            # that span from a larger entity and keep the remaining name.
            c = _strip_whitelisted_spans(candidate, whitelist).strip()
            if (not c or _is_fully_whitelisted(candidate, whitelist)
                    or _is_common_german_word(c, text)):
                continue
            found.add(c)
    return found


_spacy_model_cache: Dict[str, "object"] = {}


def _get_spacy_model(model_name: str):
    """Laedt ein spaCy-Modell einmalig (teuer, ~5s) und cached es pro Prozess.

    Unnoetige Pipeline-Komponenten (Parser/Tagger/Lemmatizer/...) werden beim
    Laden ausgeschlossen -- nur tok2vec (Wortvektoren), tagger und ner werden
    fuer die Personennamen-Erkennung gebraucht.
    """
    if model_name in _spacy_model_cache:
        return _spacy_model_cache[model_name]
    if not SPACY_AVAILABLE:
        return None
    try:
        full_meta = spacy.load(model_name, exclude=[])
        exclude = [name for name in full_meta.pipe_names if name not in _NER_KEEP_COMPONENTS]
        nlp = spacy.load(model_name, exclude=exclude) if exclude else full_meta
    except Exception as e:
        # Modell nicht installiert (OSError) oder sonstiger Ladefehler --
        # NER ist optional, darf nie den restlichen Anonymisierungs-Ablauf stoppen.
        print(f"[WARN] spaCy-Modell '{model_name}' konnte nicht geladen werden: {e}")
        nlp = None
    _spacy_model_cache[model_name] = nlp
    return nlp


def ner_ready() -> Tuple[bool, str]:
    """(True, "") nur wenn spaCy und ALLE NER_MODELS laden; sonst (False, Grund).

    Voraussetzung fuer den Cloud-Modus: ohne NER bleiben Namen Dritter, Strassen und Orte im
    Freitext stehen, ohne dass es jemand merkt (PB-15, Zweitpruefung O2).
    """
    if not SPACY_AVAILABLE:
        return False, "spaCy ist nicht installiert"
    missing = [name for name in NER_MODELS if _get_spacy_model(name) is None]
    if missing:
        return False, "spaCy-Modelle fehlen: " + ", ".join(missing)
    return True, ""


# Uebliche Woerter aus Foerderberichten; nur sie werden neben einem Namen nie mitgelernt
_REPORT_WORDS = frozenset("""
anamnese beobachtung bericht danke diagnose diagnostik einzelförderung elterngespräch empfehlung entwicklungsbericht
ergotherapie fazit feinmotorik förderziel förderziele frühförderung grobmotorik gruppe gut heilpädagogik hilfeplan
kindergarten kommunikation konzentration logopädie motorik pause physiotherapie schule selbstständigkeit sprache
sprachverständnis teilhabe unterricht verhalten verlauf wahrnehmung ziel
montag dienstag mittwoch donnerstag freitag samstag sonntag
""".split())


def _without_report_words(candidate: str) -> str:
    """Schneidet Berichtswoerter von den Raendern eines Treffers ("Ottilie Kranewitter  Logopaedie").

    Alles andere bleibt: Zu viel Ersetztes holt der Ruecktausch zurueck, ein stehen gebliebener Name bleibt
    unbemerkt. Steht nur ein Wort daneben und nur ein Leerzeichen dazwischen ("Anna Gut"), kann es der
    Nachname sein und bleibt.
    """
    tokens = re.split(r"(\s+)", candidate.strip())
    names = [i for i in range(0, len(tokens), 2)
             if tokens[i].strip(".,;:!?()[]{}\"'-").lower() not in _REPORT_WORDS]
    if not names:
        return candidate.strip()
    first, last = names[0], names[-1]
    apart = all(len(gap) > 1 or gap != " " for gap in (tokens[first - 1:first] + tokens[last + 1:last + 2]))
    if first == last and not apart:
        return candidate.strip()
    return "".join(tokens[first:last + 1])


def detect_person_names_ner(text: str, whitelist: Optional[List[str]] = None) -> List[str]:
    """
    Erkennt Personennamen im Text via spaCy-NER (DE+EN kombiniert).

    Im Unterschied zu Regex-Heuristiken kann NER PERSON von Fachbegriffen,
    Orten und Institutionen unterscheiden -- wichtig im Deutschen, wo JEDES
    Substantiv grossgeschrieben wird. Erkennt auch unbekannte Namen und
    Schreibvarianten, die keine manuell gepflegte Liste je abdecken koennte.

    Args:
        text: Zu scannender Text
        whitelist: Namen, die trotz Erkennung NICHT zurueckgegeben werden
                   (z.B. Therapeut/Amtspersonen)

    Returns:
        Sortierte Liste eindeutiger erkannter Personennamen
    """
    if not text.strip():
        return []

    whitelist_values = whitelist or []
    wl_lower = {w.lower() for w in whitelist_values}
    # Anrede+Name unabhaengig von spaCy (fail-closed auch ohne NER-Modelle)
    found = _detect_titled_names(text, whitelist_values)
    if not SPACY_AVAILABLE:
        return sorted(found)

    for model_name in NER_MODELS:
        nlp = _get_spacy_model(model_name)
        if nlp is None:
            continue
        # spaCy-Modelle haben ein Zeichenlimit (Default 1_000_000) -- bei sehr
        # langen Bundles in Bloecken verarbeiten, um Fehler zu vermeiden.
        max_len = nlp.max_length
        for offset in range(0, len(text), max_len):
            chunk = text[offset:offset + max_len]
            doc = nlp(chunk)
            chunk_names = set()
            allowed_spans = _whitelist_spans(chunk, whitelist_values)
            for ent in doc.ents:
                if ent.label_ not in _NER_PERSON_LABELS:
                    continue
                name = _without_report_words(ent.text)
                if not name or any(ch.isdigit() for ch in name):
                    continue
                if name.lower() in wl_lower or any(
                    start <= ent.start_char and end >= ent.end_char
                    for start, end in allowed_spans
                ):
                    continue
                name = _strip_leading_role_noun(name)
                if (not _looks_like_person_name(name)
                        or _is_common_german_word(name, chunk)
                        or _is_non_person_ner_candidate(name, chunk)):
                    continue
                # Wortgrenzen-Check: folgt direkt (ohne Trennzeichen) ein
                # Kleinbuchstabe, ist die Entitaet nur der ANFANG eines
                # zusammengesetzten deutschen Wortes (z.B. NER erkennt
                # "Wahrnehmung" als Namensbeginn von "Wahrnehmungsbesonder-
                # heiten") -- Ersetzung wuerde ein Wortfragment hinterlassen.
                next_char = chunk[ent.end_char:ent.end_char + 1]
                if next_char and next_char.isalpha() and next_char.islower():
                    continue
                chunk_names.add(name)

            if len(chunk_names) > _NER_MAX_NAMES_PER_CHUNK:
                print(
                    f"[WARN] NER ({model_name}): {len(chunk_names)} Personennamen in einem "
                    f"Textabschnitt gefunden (> {_NER_MAX_NAMES_PER_CHUNK}) -- vermutlich "
                    f"generisches Referenzmaterial statt Klientendaten, Abschnitt wird "
                    f"NICHT automatisch anonymisiert (Korruptionsrisiko)."
                )
                continue
            found.update(chunk_names)

    return sorted(found)


def _confirmed_names(names: List[str], text: str) -> List[str]:
    """`names` ohne Treffer, in denen das deutsche Modell weder Person noch Eigennamen sieht.

    Das englische Modell hält in deutschen Sätzen auch "Umfang", "Termin" oder "Ein Therapeut" für Personen.
    Namen mit Anrede und bekannte Vornamen bleiben immer, auch "August" oder "April": Wörter, die nur in
    Datumsangaben stehen, hat `_is_calendar_word` vorher schon verworfen.
    """
    nlp = _spacy_model_cache.get("de_core_news_lg")
    if nlp is None or not names:
        return names
    words = lambda value: set(re.findall(r"[^\W\d_]+", value))
    confirmed = {word.capitalize() for word in DEUTSCHE_VORNAMEN_M | DEUTSCHE_VORNAMEN_W | _CALENDAR_FIRST_NAMES}
    for name in _detect_titled_names(text, []):
        confirmed |= words(name)
    for doc in nlp.pipe(dict.fromkeys(line for line in text.splitlines() if any(name in line for name in names))):
        for token in doc:
            if token.tag_ == "NE" or token.ent_type_ in _NER_PERSON_LABELS:
                confirmed |= words(token.text)
    return [name for name in names if words(name) & confirmed]


def _find_sensitive_emails(text: str, known_names: Iterable[str], whitelist: Iterable[str],
                           manual_terms: Iterable[str] = (), *, trusted_names: Iterable[str] = ()) -> list[str]:
    """Private providers or evidenced identity parts, never a guessed domain policy."""
    normalize = lambda value: value.casefold().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    allowed = {value.strip().casefold() for value in whitelist if value.strip()}
    name_parts = set()
    full_names = set()
    # Explicit profile identities are authoritative, including short names and
    # names that also happen to be ordinary words. NER candidates remain filtered.
    trusted_parts = set()
    trusted_compounds = set()
    for name in trusted_names:
        if name.casefold() not in allowed:
            parts = [normalize(word) for word in re.findall(r"[^\W\d_]+", name)]
            trusted_parts.update(parts)
            if len(parts) > 1:
                trusted_compounds.add("".join(parts))
    excluded = _NER_LEADING_ROLE_NOUNS | _NER_MID_SPAN_STOPWORDS | {"frau", "herr", "dr", "prof", "med"}
    for name in known_names:
        if name.casefold() in allowed:
            continue
        parts = [normalize(word) for word in re.findall(r"[^\W\d_]+", name)
                 if len(word) >= 3 and word.casefold() not in excluded and not _is_common_german_word(word)]
        name_parts.update(parts)
        if len(parts) > 1:
            full_names.add("".join(parts))
    found = []
    # Dieselbe Suche wie die Ausgabesperre, dazu Bindestrich und Punkt als Trenner ("info@pflegeheim-sankt-anna.de").
    manual_patterns = [_term_pattern(variant) for term in manual_terms
                       if term.strip() and not _is_fully_whitelisted(term, whitelist)
                       for variant in (term, *_spelling_variants(term))]
    for match in EMAIL_PATTERN.finditer(text):
        email = match.group("email")
        local, domain = email.casefold().rsplit("@", 1)
        if email.casefold() in allowed or domain in allowed:
            continue
        # Institutionsadresse: Das erste DNS-Label der Domain bezeichnet die
        # Einrichtung ("amt", "jugendamt", "firma"), nicht eine Person. Ein
        # Namensvergleich im Lokalteil ("max.mustermann@amt.example") wuerde
        # hier fälschlich eine Person vermuten -- die Adresse bleibt erhalten.
        first_domain_label = domain.split(".")[0]
        if first_domain_label in _OFFICIAL_EMAIL_DOMAIN_LABELS:
            continue
        local_parts = re.findall(r"[a-z]+", normalize(local))
        compact = "".join(local_parts)
        # A terminal domain label is not evidence of a profile identity.
        domain_identity = domain.rpartition(".")[0]
        address_parts = set(re.findall(r"[a-z]+", normalize(local + " " + domain_identity)))
        if (email not in found and (_is_private_email_domain(domain) or name_parts.intersection(local_parts)
                or trusted_parts.intersection(address_parts)
                or trusted_compounds.intersection(address_parts)
                or any(name in compact for name in full_names)
                or any(pattern.search(form) for pattern in manual_patterns
                       for form in (email, re.sub(r"[.-]", " ", email.rpartition(".")[0]))))):
            found.append(email)  # exact spelling is needed for replacement and roundtrip
    return found


def _terms_in_addresses(manual_terms: Iterable[str], found: Dict[str, List[str]]) -> List[str]:
    """Was eine Mailadresse verrät: Begriffsliste, gefundene Namen und Einrichtungen, auch ohne deren Ort."""
    anchors = [_institution_name_end(name.split()[0]) for name in found["institutions"]]
    return [*manual_terms, *found["ner_person_names"], *found["table_row_names"], *found["institutions"],
            *filter(None, anchors)]


# ═══════════════════════════════════════════════════════════════
# Lokaler Schluessel-Speicher (NICHT in OneDrive)
# ═══════════════════════════════════════════════════════════════

def get_local_keys_dir() -> Path:
    """
    Gibt den lokalen Schluessel-Ordner zurueck (ausserhalb OneDrive).

    Schluessel-Dateien (.schluessel.enc) duerfen NICHT ueber Cloud-Dienste
    synchronisiert werden. Dieser Ordner liegt unter %LOCALAPPDATA%\\BACH\\keys\\
    und wird bei Bedarf automatisch erstellt.

    Returns:
        Path zum lokalen keys-Ordner
    """
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")))
    else:
        base = Path.home() / ".local" / "share"
    keys_dir = base / "BACH" / "keys"
    keys_dir.mkdir(parents=True, exist_ok=True)
    return keys_dir


def get_key_path(client_id: str) -> Path:
    """
    Gibt den sicheren Pfad fuer eine Schluessel-Datei zurueck.

    Args:
        client_id: Klienten-ID (z.B. 'K_0042')

    Returns:
        Path zur .schluessel.enc Datei im lokalen Speicher
    """
    return get_local_keys_dir() / f"{client_id}.schluessel.enc"


def _clear_hidden_attribute(filepath: Path):
    """Entfernt das Windows Hidden-Attribut (noetig vor Ueberschreiben)."""
    if os.name == "nt" and filepath.exists():
        try:
            import ctypes
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(filepath))
            if attrs != -1 and (attrs & 0x02):
                ctypes.windll.kernel32.SetFileAttributesW(str(filepath), attrs & ~0x02)
        except Exception:
            pass


def _set_hidden_attribute(filepath: Path):
    """Setzt das Windows Hidden-Attribut auf eine Datei (nur Windows)."""
    if os.name == "nt":
        try:
            import ctypes
            FILE_ATTRIBUTE_HIDDEN = 0x02
            ctypes.windll.kernel32.SetFileAttributesW(str(filepath), FILE_ATTRIBUTE_HIDDEN)
        except Exception:
            pass  # Nicht kritisch


# ═══════════════════════════════════════════════════════════════
# AES-Verschluesselung fuer Schluessel
# ═══════════════════════════════════════════════════════════════

def _derive_key(password: str, salt: bytes) -> bytes:
    """Leitet AES-Schluessel aus Passwort ab (PBKDF2)."""
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("cryptography-Paket nicht installiert: pip install cryptography")

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=480000,
    )
    return base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))


def encrypt_key_file(profile: AnonymProfile, output_path: str, password: str) -> Path:
    """
    Speichert das AnonymProfile AES-256 verschluesselt.

    Args:
        profile: Das Anonymisierungsprofil mit allen Mappings
        output_path: Pfad fuer die verschluesselte Datei (.schluessel.enc)
        password: Passwort fuer die Verschluesselung
    """
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("cryptography-Paket nicht installiert: pip install cryptography")

    # Profil als JSON serialisieren
    data = {
        "version": profile.version,
        "client_id": profile.client_id,
        "tarnname": profile.tarnname,
        "fake_geburtsdatum": profile.fake_geburtsdatum,
        "mappings": profile.mappings,
        "word_names": profile.word_names,
        "created": profile.created or datetime.now().isoformat(),
        # Task #801: Amtspersonen-Whitelist mitspeichern, damit Decrypt +
        # spaetere Anonymisierungen mit demselben Schluessel sie kennen.
        "whitelist": profile.whitelist or []
    }
    plaintext = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")

    # Verschluesseln
    salt = os.urandom(16)
    key = _derive_key(password, salt)
    fernet = Fernet(key)
    encrypted = fernet.encrypt(plaintext)

    # Speichern: Salt (16 Bytes fest) + verschluesselte Daten
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _clear_hidden_attribute(path)  # Falls Datei existiert und Hidden ist
    with open(path, "wb") as f:
        f.write(salt)  # genau 16 Bytes
        f.write(encrypted)

    # Hidden-Attribut setzen (Schutz vor versehentlichem Zugriff)
    _set_hidden_attribute(path)

    return path


def decrypt_key_file(key_path: str, password: str) -> AnonymProfile:
    """
    Laedt und entschluesselt ein AnonymProfile.

    Args:
        key_path: Pfad zur .schluessel.enc Datei
        password: Passwort fuer die Entschluesselung
    """
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("cryptography-Paket nicht installiert: pip install cryptography")

    path = Path(key_path)
    with open(path, "rb") as f:
        content = f.read()

    # Salt (erste 16 Bytes) und verschluesselte Daten trennen
    salt = content[:16]
    encrypted = content[16:]

    # Entschluesseln
    key = _derive_key(password, salt)
    fernet = Fernet(key)
    plaintext = fernet.decrypt(encrypted)

    # JSON parsen
    data = json.loads(plaintext.decode("utf-8"))

    return AnonymProfile(
        client_id=data["client_id"],
        tarnname=data["tarnname"],
        fake_geburtsdatum=data["fake_geburtsdatum"],
        mappings=data.get("mappings", {}),
        created=data.get("created", ""),
        version=data.get("version", 1),
        whitelist=data.get("whitelist", []),
        word_names=data.get("word_names", []),
    )


def _extract_legacy_doc_text(filepath: str) -> str:
    """
    Extrahiert Text aus altem Word-Binaerformat (.doc) via antiword oder
    LibreOffice (soffice). Spiegelt dieselbe Fallback-Kette wie
    document_pipeline.py::_extract_doc(), damit Sensible-Daten-Scan und
    LLM-Prompt-Buendelung denselben Dokumenteninhalt sehen.
    """
    import subprocess
    import shutil

    if shutil.which("antiword"):
        try:
            result = subprocess.run(
                ["antiword", filepath],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
        except Exception:
            pass

    if shutil.which("soffice"):
        try:
            import tempfile
            with tempfile.TemporaryDirectory() as tmpdir:
                result = subprocess.run(
                    ["soffice", "--headless", "--convert-to", "txt:Text",
                     "--outdir", tmpdir, filepath],
                    capture_output=True, timeout=60
                )
                if result.returncode == 0:
                    txt_file = Path(tmpdir) / (Path(filepath).stem + ".txt")
                    if txt_file.exists():
                        return txt_file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass

    return ""


# ═══════════════════════════════════════════════════════════════
# E-Mail-Extraktion (.eml via Stdlib email, .msg via extract-msg)
# ═══════════════════════════════════════════════════════════════

# Header, deren Werte personenbezogene Daten tragen koennen (fuer .eml)
_EML_SENSITIVE_HEADERS = (
    "from", "to", "cc", "bcc", "reply-to", "sender", "subject",
    "resent-from", "resent-to", "resent-cc", "return-path",
)
_EML_KEPT_HEADERS = frozenset(_EML_SENSITIVE_HEADERS) | {
    "date", "mime-version", "content-type", "content-transfer-encoding", "content-disposition"}
# Header, deren Vorhandensein eine "echte" E-Mail belegt (Fail-closed-Kriterium:
# unlesbarer Muelleingang duerfe nicht als "erfolgreich anonymisiert" durchgehen)
_EML_VALIDITY_HEADERS = (
    "from", "to", "cc", "bcc", "subject", "date", "message-id",
    "received", "reply-to", "return-path", "delivered-to", "sender",
)


def eml_date(value) -> str:
    """Kopfzeile Date in Zahlen; "Wed, 15 Jan 2025" enthielte sonst scheinbar Namen ("Jan")."""
    moment = getattr(value, "datetime", None)
    return moment.strftime("%d.%m.%Y %H:%M") if moment else str(value)


_EML_CONTAINERS = ("multipart/mixed", "multipart/alternative", "multipart/related")


def _html_readings(markup: str) -> List[str]:
    """Der sichtbare Text eines HTML-Teils, mit und ohne Wortgrenze an den Tags."""
    return [html.unescape(re.sub(r"<[^>]+>", gap, markup)) for gap in ("", " ")]


def _eml_html_readings(path: Path) -> List[str]:
    message = _BytesParser(policy=_email_policy.default).parsebytes(path.read_bytes())
    return [reading for part in message.walk() if part.get_content_type() == "text/html"
            for reading in _html_readings(part.get_content())]


_IMAGE_TAG = re.compile(r"""<(?:img|v:imagedata)\b(?:"[^"]*"|'[^']*'|[^'">])*>""", re.IGNORECASE)


def _inline_images(message) -> list:
    """Eingebettete Bilder (Logo, Signatur): inline oder per cid im HTML eingebunden, nie ein Anhang."""
    cids = {unquote(cid) for part in message.walk() if part.get_content_type() == "text/html"
            for cid in re.findall(r"""(?i)cid:([^"'\s>)]+)""", part.get_content())}
    return [part for part in message.walk()
            if part is not message and part.get_content_maintype() == "image"
            and part.get_content_disposition() != "attachment"
            and (part.get_content_disposition() == "inline" or str(part.get("Content-ID", "")).strip("<> ") in cids)]


_CSS_DATA_IMAGE = re.compile(
    r"""url\(\s*(?:"\s*data:image/[^"]*"|'\s*data:image/[^']*'|(?:&quot;|&#3[49];)?data:image/[^)\s]*)\s*\)""",
    re.IGNORECASE)
_ATTR_DATA_IMAGE = re.compile(
    r"""(\s(?:src|srcset|background|poster|data|href|xlink:href)\s*=\s*)"""
    r"""(?:"\s*data:image/[^"]*"|'\s*data:image/[^']*'|data:image/[^\s>]*)""",
    re.IGNORECASE)


def _rejection_category(text: str, profile) -> str:
    """Grund einer Ablehnung durch die Rest-Pruefung, als Kategorie ohne den Namen."""
    names = (name for name in profile.mappings.get("names", {}) if name[:1].isupper() and " " not in name)
    if any(re.search(rf"(?<!\w){re.escape(name.lower())}(?!\w)", text) for name in names):
        return "Ein Namensteil kommt auch als gewöhnliches Wort vor"
    return "Rest-Prüfung hat noch einen Namen oder eine Kennung gefunden"


def _strip_html_images(markup: str, alts: set) -> Tuple[str, int]:
    """Entfernt cid- und data:-Bilder aus dem Markup, nie Fliesstext; liefert die Zahl der data:-Bilder."""
    count = 0

    def image(match):
        nonlocal count
        tag = match.group(0).lower()
        if "data:image/" not in tag and "cid:" not in tag:
            return match.group(0)
        alt = re.search(r"""(?i)\salt\s*=\s*(?:"([^"]*)"|'([^']*)')""", match.group(0))
        if alt:
            alts.add(html.unescape(alt.group(1) or alt.group(2) or "").strip().casefold())
        count += "data:image/" in tag
        return ""

    def attributes(match):
        nonlocal count
        tag, found = _ATTR_DATA_IMAGE.subn(r'\1""', match.group(0))
        count += found
        return tag

    def cid(match):  # die Kennung traegt oft den Dateinamen
        return re.sub(r"""(?i)cid:[^"'\s>)\]]+""", "cid:", match.group(0))

    markup, found = _CSS_DATA_IMAGE.subn("url()", _IMAGE_TAG.sub(image, markup))
    count += found
    markup = re.sub(r"<[^>]*>", attributes, markup)
    return re.sub(r"(?i)<[^>]*>|url\([^)]*\)", cid, markup), count


def _strip_inline_images(path: Path) -> int:
    """Entfernt eingebettete Bilder samt Verweis, auch data:-Bilder; liefert ihre Anzahl.

    Fliesstext bleibt Zeichen fuer Zeichen erhalten: Ein Bild heisst schnell "Bild" oder wie eine Person.
    """
    message = _BytesParser(policy=_email_policy.default).parsebytes(path.read_bytes())
    images = _inline_images(message)
    count, changed = len(images), bool(images)
    # Woran ein Platzhalter im Textteil sein Bild erkennt: Dateiname, cid, alt-Text.
    known = {str(value).strip("<> ").casefold()
             for image in images for value in (image.get_filename(), image.get("Content-ID")) if value}
    plain = []
    for part in message.walk():
        if part.is_multipart():
            part.set_payload([child for child in part.get_payload() if child not in images])
        elif part.get_content_maintype() == "text" and part.get_content_disposition() != "attachment":
            text = part.get_content()
            if part.get_content_subtype() != "html":
                plain.append(part)  # erst nach dem HTML: dort stehen die alt-Texte
                continue
            new, found = _strip_html_images(text, known)
            count += found
            if new != text:
                changed = True
                part.set_content(new, subtype=part.get_content_subtype())
    known.discard("")
    for part in plain:  # Platzhalter der Mailprogramme fuer ein entferntes Bild
        text = part.get_content()
        new = re.sub(r"(?i)\[(?:cid|image):([^\]\r\n]*)\]",
                     lambda m: "" if m.group(1).strip().casefold() in known else m.group(0), text)
        if new != text:
            changed = True
            part.set_content(new, subtype=part.get_content_subtype())
    if changed:
        path.write_bytes(message.as_bytes(policy=_email_policy.default))
    return count


def _inline_picture_reason(path: Path) -> str:
    """Hinweis fuer den lokalen Weg: Ein eingebettetes Bild liest dort niemand."""
    if path.suffix.lower() != ".eml":
        return ""
    message = _BytesParser(policy=_email_policy.default).parsebytes(path.read_bytes())
    return "eingebettetes Bild" if _inline_images(message) else ""


def _unread_content_reason(path: Path) -> str:
    """Grund, falls die Datei Teile enthaelt, die weder gelesen noch ersetzt werden; sonst ""."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".eml":
            message = _BytesParser(policy=_email_policy.default).parsebytes(path.read_bytes())
            images = _inline_images(message)  # werden vor dem Lesen entfernt
            for part in message.walk():
                if (part.get_content_type() in _EML_CONTAINERS and part.is_multipart()) or part in images:
                    continue
                if (part.get_content_type() not in ("text/plain", "text/html")
                        or part.get_content_disposition() == "attachment" or part.get_filename() is not None):
                    return ("E-Mail mit Anhang, eingebettetem Bild oder angehängter Mail; "
                            "Anhänge werden noch nicht verarbeitet")
                part.get_content()
        elif suffix == ".msg" and MSG_AVAILABLE:
            message = extract_msg.openMsg(str(path))
            try:
                if getattr(message, "attachments", None):
                    return "E-Mail mit Anhang; Anhänge werden noch nicht verarbeitet"
            finally:
                message.close()
        elif suffix == ".pdf" and PDF_AVAILABLE:
            with path.open("rb") as handle:
                reader = PdfReader(handle)
                annotations = (ref.get_object() for page in reader.pages for ref in page.get("/Annots") or [])
                if reader.attachments or any(a.get("/Subtype") == "/FileAttachment" for a in annotations):
                    return "PDF mit Anhang; Anhänge werden noch nicht verarbeitet"
        elif suffix in (".docx", ".xlsx"):
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    name = info.filename.casefold()
                    # Bilder (Logos) bleiben zulaessig; das Vorschaubild wird beim Schreiben entfernt.
                    if (info.is_dir() or name.endswith((".xml", ".rels", ".vml"))
                            or name.startswith(("word/media/", "xl/media/", "docprops/thumbnail"))
                            or "/fonts/" in name or (suffix == ".xlsx" and "/printersettings/" in name)):
                        continue
                    return "enthält einen Teil, der nicht gelesen wird, z. B. eine eingebettete Datei"
    except Exception:
        return "nicht prüfbar, ob die Datei ungelesene Teile enthält"
    return ""


def _external_link_targets(path: Path) -> str:
    """Linkziele aus allen .rels, auch neben den Tabellenblaettern; sie stehen in keinem Fliesstext."""
    targets = []
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name.endswith(".rels"):
                for tag in re.findall(r"<(?:\w+:)?Relationship\b[^>]*>", archive.read(name).decode("utf-8", "replace")):
                    if 'TargetMode="External"' in tag:
                        targets += re.findall(r'\bTarget="([^"]*)"', tag)
    return "\n".join(targets)


def _extract_eml_text(filepath: str) -> str:
    """
    Extrahiert Kopfzeilen + Textkoerper aus einer .eml-Datei.

    Nutzung fuer die sensible-Daten-Suche (extract_text_from_file);
    liefert "" bei nicht lesbarer Datei (Aufrufer behandeln fail-closed).
    """
    try:
        msg = _BytesParser(policy=_email_policy.default).parsebytes(Path(filepath).read_bytes())
    except Exception:
        return ""

    lines = []
    for header in ("From", "To", "Cc", "Bcc", "Reply-To", "Subject", "Date"):
        value = msg.get(header)
        if value:
            lines.append(f"{header}: {eml_date(value) if header == 'Date' else value}")

    for part in msg.walk():
        fn = part.get_filename()
        if fn:
            lines.append(f"Anlage: {fn}")
            continue
        if part.get_content_maintype() == "text":
            try:
                payload = part.get_content()
            except Exception:
                continue
            if isinstance(payload, str):
                lines.append(payload)
                if part.get_content_subtype() == "html":
                    lines.append(_html_readings(payload)[1])

    return "\n".join(lines)


def _extract_msg_text(filepath: str) -> str:
    """
    Extrahiert Kopfzeilen + Textkoerper aus einer Outlook-.msg-Datei.

    Benoetigt die optionale Bibliothek extract-msg (MSG_AVAILABLE);
    liefert "" wenn sie fehlt oder die Datei nicht gelesen werden kann
    -- die Aufrufer behandeln das fail-closed (kein unanonymisiertes
    Original im Output-Ordner belassen, gleiche Philosophie wie .doc).
    """
    if not MSG_AVAILABLE:
        return ""

    try:
        m = extract_msg.openMsg(filepath)
    except Exception:
        return ""

    lines = []
    try:
        for label, value in (
            ("From", m.sender), ("To", m.to), ("Cc", m.cc),
            ("Subject", m.subject), ("Date", m.date),
        ):
            if value:
                lines.append(f"{label}: {value}")
        body = getattr(m, "body", None)
        if body:
            lines.append(str(body))
        for att in getattr(m, "attachments", None) or []:
            fn = getattr(att, "longFilename", None) or getattr(att, "shortFilename", None)
            if fn:
                lines.append(f"Anlage: {fn}")
    finally:
        try:
            m.close()
        except Exception:
            pass

    return "\n".join(lines)


_TWO_LETTER_WORDS = frozenset("ab al am an da de di du el er es im in ja la ob so um wo zu".split())


def _is_plain_lowercase_word(match: "re.Match", term: str) -> bool:
    """True, wenn der Treffer ein freistehendes, klein geschriebenes Wort ohne Anrede oder Vornamen davor ist.

    "an", "da", "de" sind auch dahinter Wörter: "Ben geht mit Anna an die Tafel", "Frau de Luca".
    """
    if not match.group(0).islower() or not term.isalpha():
        return False
    before, after = match.string[:match.start()], match.string[match.end():]
    if re.search(r"[@_/\\]$|\w[.-]$", before[-2:]) or re.match(r"[@_/\\]|[.-]\w", after[:2]):
        return False
    previous = re.search(r"([^\W\d_]+\.?)\s+$", before[-40:])
    title = previous.group(1) if previous else ""
    if term.casefold() in _TWO_LETTER_WORDS:
        return True
    if len(term) <= 2:
        title = title.casefold()  # "Herr li"
    return title not in DEUTSCHE_VORNAMEN_M | DEUTSCHE_VORNAMEN_W | {
        "frau", "herr", "herrn", "fr.", "hr.", "dr.", "prof.", "familie", "fam."}


def _without_short_words(text: str, term: str) -> str:
    """Text ohne die Stellen, an denen ein Zwei-Buchstaben-Name nur ein Wort ist ("an der Tafel", "li. Hand")."""
    return _term_pattern(term).sub(
        lambda m: " " if _is_plain_lowercase_word(m, term) else m.group(0), re.sub(_SHORT_WORDS, " ", text))


def _is_everyday_word(match: "re.Match", term: str, profile: "AnonymProfile") -> bool:
    """True, wenn ein klein geschriebener Treffer ein Alltagswort und kein Name ist.

    "Frau Kurz hat kurz angerufen": Namen von Dritten werden in ihrer Schreibweise ersetzt, "kurz" bleibt. Das gilt
    nur für einzelne, freistehende Wörter. Vornamen, klein geschriebene Anreden davor ("familie kurz"),
    Mail-/Dateinamen und alle Namen des Falls (Klient, Eltern) zählen weiter als Fund. Ausnahme: Namen mit zwei
    Buchstaben ("An Nguyen", "Li Wagner"), sonst sperrt jedes "an der Tafel" und "li. Hand" den ganzen Fall.
    """
    if not _is_plain_lowercase_word(match, term):
        return False
    if len(term) <= 2:
        return True
    replacement = profile.mappings.get("names", {}).get(term, "")
    if (not re.fullmatch(r"\[PERSON_\d+_ANON\]|(?i:person)\d{3,}", replacement)
            or term.casefold() in DEUTSCHE_VORNAMEN_M | DEUTSCHE_VORNAMEN_W):
        return False
    # Ein Wort, das auch das geladene deutsche Modell nicht kennt ("tannhäuser"), ist kein Alltagswort.
    nlp = _spacy_model_cache.get("de_core_news_lg")
    return nlp is None or nlp.vocab.has_vector(match.group(0))


# Eingesetzte Platzhalter: "[BERUF_ANGEHOERIGE_001_ANON]", im Workflow auch "BEGRIFF_01" und "KENNUNG_01"
PLACEHOLDER_PATTERN = re.compile(r"\[[A-Z0-9_ -]{1,80}_ANON\]|(?<![^\W_])(?:BEGRIFF|KENNUNG)_\d{2,}(?!\d)")


def _replace_each_once(text: str, sorted_replacements: List[Tuple[str, str]], replace) -> Tuple[str, int]:
    """Ein eingesetzter Ersatz ist fertig: Kein weiterer Begriff ändert ihn.

    Sonst wird aus "[BERUF_ANGEHOERIGE_001_ANON]" ein "[PERSON001_ANGEHOERIGE_001_ANON]", sobald "Beruf" als Name
    gilt, und niemand kann es zurückübersetzen. Bis zum Schluss steht deshalb je Ersatz ein Zeichen aus dem privaten
    Unicode-Bereich im Text. Das gilt auch für Platzhalter, die schon da sind: Das Bundle wird aus bereits
    anonymisierten Dateien gebaut. Der Text um einen Platzhalter stammt aus der Akte und wird weiter ersetzt.
    """
    held: Dict[str, str] = {}

    def slot(value: str) -> str:
        return held.setdefault(value, chr(0xF0000 + len(held)))

    def hold(value: str) -> str:
        if PLACEHOLDER_PATTERN.search(value):
            return PLACEHOLDER_PATTERN.sub(lambda match: slot(match.group(0)), value)
        return slot(value)

    olds = "\n".join(old for old, _new in sorted_replacements)  # Rückweg: hier sind die Platzhalter die Suchbegriffe
    text = re.sub("[\U000F0000-\U0010FFFF]", lambda match: slot(match.group(0)), text)
    text = PLACEHOLDER_PATTERN.sub(
        lambda match: match.group(0) if match.group(0) in olds else slot(match.group(0)), text)
    count = 0
    for old, new in sorted_replacements:
        text, occurrences = replace(text, old, new, hold)
        count += occurrences
    values = {char: value for value, char in held.items()}
    return re.sub("[\U000F0000-\U0010FFFF]", lambda match: values[match.group(0)], text), count


def _apply_replacements(text: str, sorted_replacements: List[Tuple[str, str]]) -> Tuple[str, int]:
    """Wendet laengstens-zuerst sortierte Ersetzungen an Wortgrenzen an."""
    return _replace_each_once(text, sorted_replacements, _replace_word_boundary)


def _replace_in_filename(name: str, sorted_replacements: List[Tuple[str, str]]) -> Tuple[str, int]:
    """
    Ersetzt Mapping-Begriffe in einem Datei-/Anlagennamen (Teilstring-Ersetzung).

    Neben der Original-Schreibweise werden Unterstrich- und Zusammenschreib-
    Varianten geprueft ("Max Mustermann" -> "Max_Mustermann" / "MaxMustermann"),
    weil Dateinamen Leerzeichen haeufig ersetzen -- Wortgrenzen-Regex (\b)
    greift dort NICHT, da "_" ein Wortzeichen ist und somit keine Wortgrenze
    vor "Max" in "Bericht_Max_Mustermann.pdf" existiert.
    """
    def replace(name, old, new, hold):
        count = 0
        new = re.sub(r'[\\/:*?"<>|]', "-", new)  # Tarnwerte wie "030/23125123" bringen keine Pfadzeichen hinein
        for old_v, new_v in (
            (old, new),
            (old.replace(" ", "_"), new.replace(" ", "_")),
            (old.replace(" ", ""), new.replace(" ", "")),
        ):
            if old_v and old_v in name:
                count += name.count(old_v)
                name = name.replace(old_v, hold(new_v))
        return name, count

    return _replace_each_once(name, sorted_replacements, replace)


# ═══════════════════════════════════════════════════════════════
# Anonymisierer
# ═══════════════════════════════════════════════════════════════

def converted_output_name(path: Path) -> Path:
    """.doc/.msg -> <name>.txt, .pdf -> <name>.pdf.txt: Ein Bericht liegt oft als Word-Datei und als PDF in der Akte."""
    if path.suffix.lower() == ".pdf":
        return path.with_name(path.name + ".txt")
    return path.with_suffix(".txt") if path.suffix.lower() in (".doc", ".msg") else path


def claim_output_name(claimed: Dict[str, str], target: Path, source: Path, check_disk: bool = False) -> Path:
    """
    Reserviert den ENDGUELTIGEN Ausgabenamen fuer genau eine Quelle (VOR dem Kopieren).

    .doc/.msg werden zu <name>.txt konvertiert; zwei Quellen mit gleichem
    Basisnamen (Akte.doc + Akte.txt, in beliebiger Reihenfolge, oder gleicher Name
    aus Unterordnern) wuerden sonst still ueberschreiben. Mit check_disk wird
    zusaetzlich ein bereits vorhandener fremder Ausgabepfad abgelehnt (bleibt
    unveraendert). Wirft FileExistsError mit beiden Quellnamen.
    """
    final = converted_output_name(target)
    key = str(final).casefold()
    if key in claimed:
        raise FileExistsError(
            f"Ausgabename bereits belegt: {final.name} (Quellen: {claimed[key]} / {source.name})"
        )
    if check_disk:
        # Rohkopie-Ziel UND endgueltiger Pfad muessen frei sein; sonst gehoert die Datei nicht
        # diesem Aufruf (z.B. Ausgabeordner == Quellordner) und wird nie angefasst oder aufgeraeumt.
        for existing in (target, final):
            if existing.exists():
                raise FileExistsError(
                    f"Ausgabepfad existiert bereits (vorhandene Datei bleibt unveraendert): {existing.name}"
                )
    claimed[key] = source.name
    return final


class ArtifactCleanupError(RuntimeError):
    """Eigene, ggf. unmaskierte oder klarnamige Ausgaben liessen sich nicht entfernen.

    Sicherheitsfehler: Der Lauf darf NICHT als anonymisiert gelten. Die Meldung enthaelt
    bewusst nur eine Anzahl, keine Datei- oder Personennamen.
    """


def _file_identity(st) -> Tuple[int, int]:
    return (st.st_dev, st.st_ino)


def discard_own_artifacts(root: Path, *paths: Optional[Path]) -> None:
    """
    Entfernt NUR Dateien, die dieser Aufruf selbst unter ``root`` angelegt hat.

    Aufrufer uebergeben ausschliesslich Pfade, die dieser Aufruf selbst exklusiv angelegt hat
    (copy_exclusive bzw. die Konvertierungsausgabe, die der Konverter gemeldet hat). Zusaetzliche
    Sicherung: nur regulaere Dateien, keine Symlinks, nur strikt unterhalb von ``root``
    (Originale ausserhalb bleiben unberuehrt); kein Verzeichnis-Aufraeumen.

    Alle Pfade werden versucht. Laesst sich eine eigene Datei nicht entfernen, wird
    ArtifactCleanupError geworfen (nie still verschluckt): sie koennte unmaskierte Inhalte
    oder einen Klarnamen tragen.
    """
    import stat

    root_resolved = root.resolve()
    stuck = 0
    for path in paths:
        if path is None:
            continue
        try:
            st = path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            stuck += 1
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        try:
            if root_resolved not in path.resolve().parents:
                continue
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            stuck += 1
    if stuck:
        raise ArtifactCleanupError(f"{stuck} eigene Ausgabe(n) konnten nicht entfernt werden")


def _remove_created_file(path: Path, identity: Optional[Tuple[int, int]]) -> None:
    """Entfernt eine soeben EXKLUSIV angelegte Datei -- nur wenn sie noch dieselbe Datei ist.

    Eine vorherige Abwesenheitspruefung oder Reservierung beweist kein Eigentum; hier zaehlt nur
    die erfolgreiche Exklusiverstellung (identity = dev/inode des offenen Handles). Wurde der
    Pfad inzwischen durch eine andere Datei ersetzt, bleibt sie unveraendert.
    """
    import stat

    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return
    if identity is None:
        # Eigentum nicht beweisbar (Identitaet des frisch angelegten Handles fehlt): nie blind loeschen.
        raise ArtifactCleanupError("1 eigene Ausgabe(n) konnten nicht entfernt werden (Dateiidentitaet fehlt)")
    if _file_identity(st) != identity:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ArtifactCleanupError("1 eigene Ausgabe(n) konnten nicht entfernt werden") from exc


def copy_exclusive(src: Path, dest: Path) -> None:
    """Kopiert ``src`` nach ``dest`` und legt ``dest`` EXKLUSIV an (O_EXCL, nie ueberschreibend).

    Existiert ``dest`` (auch durch einen zwischen Reservierung und Kopie erschienenen Fremden),
    wirft FileExistsError, ohne etwas zu veraendern. Bricht der Kopiervorgang nach dem Anlegen ab,
    wird die Teilkopie entfernt (ArtifactCleanupError, falls das nicht gelingt).
    """
    import shutil

    with open(src, "rb") as reader:
        writer = open(dest, "xb")
        identity = None
        try:
            identity = _file_identity(os.fstat(writer.fileno()))
            with writer:
                shutil.copyfileobj(reader, writer)
            shutil.copystat(src, dest)
        except BaseException:
            writer.close()
            _remove_created_file(dest, identity)
            raise


def _stat_if_exists(path: Path):
    """os.stat oder None, wenn der Pfad nicht existiert. Andere Fehler -> ValueError (fail-closed)."""
    try:
        return os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise ValueError("Quell- und Ausgabeordner lassen sich nicht sicher vergleichen") from None


def ensure_disjoint_roots(source: Path, target: Path) -> None:
    """Lehnt gleiche oder ineinander liegende Quell-/Zielordner ab (ValueError).

    Muss vor jedem mkdir, Profil-/Schluesselschreiben oder Aufraeumen des Zielordners laufen:
    sonst koennten Originale ueberschrieben oder als 'Ausgabe' geloescht werden. Die Meldung
    enthaelt keine Pfade.

    Zwei Stufen, keine pauschale casefold-Annahme: (1) kanonischer Pfadvergleich (resolve + normcase);
    (2) tatsaechliche Dateiidentitaet (os.path.samestat) fuer jeden EXISTIERENDEN Vorfahren beider Seiten.
    Stufe 2 erkennt dasselbe Verzeichnis in anderer Schreibweise auf case-insensitiven Volumes (APFS,
    NTFS) und Hardlink-/Bind-Konstellationen, ohne etwas ueber das Dateisystem zu raten: auf einem
    case-sensitiven Volume sind 'Quelle' und 'quelle' verschiedene Verzeichnisse und bleiben erlaubt.
    Fehlt die Dateiidentitaet (st_ino == 0) oder ist ein Pfad nicht pruefbar, wird abgelehnt.
    """
    src = Path(os.path.normcase(str(source.resolve())))
    dst = Path(os.path.normcase(str(target.resolve())))
    if src == dst or src in dst.parents or dst in src.parents:
        raise ValueError("Quell- und Ausgabeordner duerfen weder gleich noch ineinander verschachtelt sein")

    src_st, dst_st = _stat_if_exists(src), _stat_if_exists(dst)

    def overlaps(chain_owner: Path, other_st) -> bool:
        if other_st is None:
            return False
        if other_st.st_ino == 0:
            raise ValueError("Quell- und Ausgabeordner lassen sich nicht sicher vergleichen")
        for ancestor in (chain_owner, *chain_owner.parents):
            st = _stat_if_exists(ancestor)
            if st is None:
                continue
            if st.st_ino == 0:
                raise ValueError("Quell- und Ausgabeordner lassen sich nicht sicher vergleichen")
            if os.path.samestat(st, other_st):
                return True
        return False

    if overlaps(dst, src_st) or overlaps(src, dst_st):
        raise ValueError("Quell- und Ausgabeordner duerfen weder gleich noch ineinander verschachtelt sein")


def _docx_parts(doc):
    """(Teil, Wurzel) für jeden Word-Teil mit Text: Haupttext zuerst, dann Kopf-/Fußzeilen, Fußnoten und Kommentare."""
    parts = [part for part in doc.part.package.iter_parts()
             if "wordprocessingml" in part.content_type and part.content_type.endswith("+xml")]
    for part in sorted(parts, key=lambda part: part is not doc.part):
        element = getattr(part, "element", None)
        yield part, element if element is not None else parse_xml(part.blob)


def _docx_text(doc) -> str:
    """Text aller Absätze, auch in verschachtelten Tabellen, Formularfeldern und Textfeldern."""
    return "\n".join(_docx_paragraph_text(p) for _part, root in _docx_parts(doc) for p in root.iter(docx_qn("w:p")))


def _in_this_paragraph(node, paragraph) -> bool:
    """False für Text eines Textfelds, das im Absatz verankert ist; er hat eigene Absätze."""
    return next(node.iterancestors(docx_qn("w:p")), None) is paragraph


def _docx_paragraph_text(paragraph) -> str:
    """Sichtbarer Text des Absatzes samt Links und Formularfeldern."""
    pieces = []
    for node in paragraph.iter(*map(docx_qn, ("w:t", "w:tab", "w:br", "w:cr"))):
        if _in_this_paragraph(node, paragraph):
            pieces.append((node.text or "") if node.tag == docx_qn("w:t")
                          else "\t" if node.tag == docx_qn("w:tab") else "\n")
    return "".join(pieces)


# Silbentrennung am Zeilenende ("Wend-/linger"), nicht "Eltern-/und Kindgespräch" oder "Hilfeplan-/Gespräch".
_LINE_END_HYPHEN = re.compile(r"(?<=[a-zäöüß])[-\u00ad] ?\n(?=[a-zäöüß])(?!(?:und|oder|bzw|sowie|bis)\b)")


def _pypdf_page_text(page) -> str:
    """pypdf schreibt die Zellen einer Tabellenzeile hintereinander; die Spaltenabstände zeigt nur der Layoutmodus."""
    text = page.extract_text() or ""
    for line in (page.extract_text(extraction_mode="layout") or "").splitlines():
        cells = re.split(r" {3,}", line.strip())
        if len(cells) > 1:
            text = text.replace(" ".join(cells), "\n".join(cells))
    return text


def _extract_pdf_text(path: Path) -> str:
    """Text aller Seiten samt ausgefüllter Formularfelder. PyMuPDF liest Tabellen und Umlaute genauer als pypdf."""
    fields = []
    if FITZ_AVAILABLE:
        with fitz.open(str(path)) as doc:
            if doc.needs_pass:
                raise ValueError("File has not been decrypted")
            pages = [(page.get_text(), bool(page.get_images(full=True))) for page in doc]
    else:
        with path.open("rb") as handle:
            reader = PdfReader(handle)
            pages = [(_pypdf_page_text(page), bool(len(page.images))) for page in reader.pages]
            # Die eingetragenen Werte gehören bei pypdf nicht zum Seitentext.
            for name, entry in (reader.get_fields() or {}).items():
                value = str(entry.value or "").lstrip("/").strip()
                if value and value != "Off":
                    fields.append(f"{name}: {value}")
    if any(has_image and not text.strip() for text, has_image in pages):
        raise ValueError("PDF enthält eine Bildseite ohne Textebene")
    return "\n".join([*(_LINE_END_HYPHEN.sub("", text) for text, _image in pages), *fields])


# Auch Diensthandy und Mobilrufnummer, nicht aber Telefonkosten, Hotel oder Mobilität.
_PHONE_LABEL = re.compile(r"(?i)(?:(?<![^\W\d_])(?:tel|mobil)|telefon|telefax|fax|handy|rufnummer|durchwahl)"
                          r"(?:nummern?|nr|n|liste)?(?![^\W\d_])")


def _load_workbook(path: Path):
    """Aus dem Speicher laden: openpyxl hält die Datei sonst offen, und Windows löscht eine abgewiesene Ausgabe nicht."""
    return openpyxl.load_workbook(io.BytesIO(path.read_bytes()), data_only=False)


def _numeric_phones(sheet) -> Dict[str, str]:
    """
    {"B2": "0746112345"}: Telefonnummern, die Excel als Zahl 746112345 gespeichert hat.

    Unter neun Ziffern ist unklar, ob vorn eine Null fehlt: Die Zahl bleibt, wie Excel sie zeigt.
    Unter sechs Ziffern ist es eher eine Dauer oder ein Jahr.
    Nur wo links daneben oder darüber Telefon, Handy, Fax, ... steht: Beträge und Mitgliedsnummern bleiben Zahlen.
    Eine leere Zeile beendet die Tabelle, und was die Zelle rechts daneben beschriftet, ist kein Spaltenkopf.
    """
    phones, above = {}, {}
    for row in sheet.iter_rows():
        left, left_column = "", 0
        if all(cell.value is None for cell in row):
            above.clear()
        for cell in row:
            value = cell.value
            if value is None:
                continue
            if isinstance(value, str) and re.search(r"[^\W\d_]", value):  # Beschriftung oder anderer Text
                left, left_column = value, cell.column
                above[cell.column] = value
                continue
            beside = _PHONE_LABEL.search(left)
            if beside:
                above.pop(left_column, None)
            if (isinstance(value, (int, float)) and 10 ** 5 <= value < 10 ** 13 and value == int(value)
                    and (beside or _PHONE_LABEL.search(above.get(cell.column, "")))):
                number = str(int(value))
                prefix = "" if len(number) < 9 else "+" if number.startswith("49") and len(number) > 10 else "0"
                phones[cell.coordinate] = prefix + number
    return phones


def _phone_cores(digits: str) -> set[str]:
    """
    Kernziffern einer Telefonnummer: 07461 12345, 0049 7461 12345, +49 (0) 7461 12345 und 746112345 ergeben 746112345.

    Mit und ohne „49“ vorn, weil auch eine Vorwahl wie 0491 so beginnt. Zu viel maskieren ist hier die sichere Seite.
    """
    digits = digits.removeprefix("00")
    cores = {digits.lstrip("0")}
    if digits.startswith("49"):
        cores.add(digits[2:].lstrip("0"))
    return {core for core in cores if len(core) >= 6}


def _phone_index(phone_mappings: dict[str, str]) -> dict[str, str]:
    index: dict[str, str] = {}
    for key, fake in phone_mappings.items():
        for core in _phone_cores(re.sub(r"\D", "", key)):
            index.setdefault(core, fake)
    return index


def _phone_cover(value, phone_index: dict[str, str]) -> str | None:
    """
    Ersatz für eine Zelle, deren Ziffern eine bekannte Telefonnummer sind.

    Excel zeigt 07461 12345 als 746112345 und +49 176 ... als 49176...: Null, Plus und Leerzeichen fehlen.
    Als Text steht die Nummer oft ohne Leerzeichen da, die der Schlüssel hat.
    """
    if isinstance(value, str):
        if not re.fullmatch(r"\+?\d[\d /()-]{4,}", value.strip()):
            return None
        digits = re.sub(r"\D", "", value)
    elif (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 10 ** 5
          or (isinstance(value, float) and not value.is_integer())):
        return None
    else:
        digits = str(int(value))
    return next((phone_index[core] for core in sorted(_phone_cores(digits)) if core in phone_index), None)


def _phone_cover_text(text: str, phone_index: dict[str, str]) -> str:
    """
    Text einer Zelle mit bekannten Telefonnummern ersetzt, auch mehreren ("746112345 / 0176 12345678").

    Ein Schrägstrich ohne Leerzeichen gehört zur Nummer (07461/12345), deshalb erst die ganze Zelle prüfen.
    """
    whole = _phone_cover(text, phone_index)
    if whole:
        return whole
    parts = re.split(r"(\s+/\s+|\s*[;,]\s*)", text)
    return "".join(part if i % 2 else (_phone_cover(part, phone_index) or part) for i, part in enumerate(parts))


class DocumentAnonymizer:
    """
    Anonymisiert Dokumente durch konsistente Pseudonymisierung.

    Workflow:
        1. create_profile() - Profil mit Tarnnamen erstellen
        2. anonymize_folder() - Alle Dokumente im Ordner anonymisieren
        3. Schluessel wird AES-verschluesselt gespeichert
    """

    _removed_images = 0  # je Aufruf von anonymize_file_with_output

    def __init__(self):
        self._progress = ProgressInfo()
        self._used_names: set = set()
        self.global_whitelist = self._load_global_whitelist()

    def _load_global_whitelist(self) -> dict:
        """Laedt die globale Whitelist aus data/anonymizer_whitelist.json."""
        whitelist_file = Path(__file__).parent.parent.parent.parent / "data" / "anonymizer_whitelist.json"
        if whitelist_file.exists():
            try:
                return json.loads(whitelist_file.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[WARN] Anonymizer Whitelist konnte nicht geladen werden: {e}")
        return {"titles": [], "names": [], "organizations": [], "office_titles": []}

    @property
    def progress(self) -> ProgressInfo:
        return self._progress

    def scan_text_for_sensitive_data(self, text: str, *, known_names: Iterable[str] | None = None,
                                     manual_terms: Iterable[str] | None = None,
                                     whitelist: Iterable[str] | None = None,
                                     confirm_names: bool = False) -> Dict[str, List[str]]:
        """
        Scannt Text nach sensiblen Daten (Telefon, E-Mail, Adressen, Institutionen).

        Args:
            text: Der zu scannende Text
            confirm_names: Nur Namen melden, die auch das deutsche Modell als Namen sieht (`_confirmed_names`)

        Returns:
            Dict mit Listen: {"phones": [...], "emails": [...], "addresses": [...], "institutions": [...]}
        """
        found = {
            "phones": [],
            "ids": [],
            "emails": [],
            "addresses": [],
            "institutions": [],
            "table_row_names": [],
            "ner_person_names": [],
            "person_dates": [],
            "ages": [],
            "genetics": [],
            "parent_professions": [],
            "family_health": [],
            "sensitive_lines": [],
            "domains": [],
            "ocr_emails": [],
        }
        allowed = [*self.global_whitelist.get("names", []),
                   *self.global_whitelist.get("organizations", []), *(whitelist or [])]

        # Telefonnummern finden
        phones = PHONE_PATTERN.findall(text)
        for phone in phones:
            _append_unique(found["phones"], phone)

        # Konto- und Kennnummern (IBAN, BIC, Steuer-ID, Versichertennummern), R7-F2
        found["ids"] = list(dict.fromkeys(m.group(0) for regex in ID_PATTERNS for m in regex.finditer(text)))
        for match in OCR_IBAN_PATTERN.finditer(text):
            value = match.group("value").strip()
            compact = re.sub(r"[^A-Z0-9]", "", value.upper()).translate(str.maketrans({"O": "0", "I": "1", "L": "1"}))
            truncated = bool(re.search(r"(?:\.{3}|…)\s*$", value))
            if 15 <= len(compact) <= 34 or (truncated and len(compact) >= 8):
                _append_unique(found["ids"], value)
        for value in _extract_labeled_id_values(text, allowed):
            _append_unique(found["ids"], value)

        # Adressen finden
        addresses = _find_street_addresses(text)
        for addr in addresses:
            cleaned = addr.strip()
            if cleaned and cleaned not in found["addresses"]:
                found["addresses"].append(cleaned)

        # Institutionsnamen finden (Schulen, Kliniken, etc.)
        institutions = INSTITUTION_PATTERN.finditer(text)
        for match in institutions:
            cleaned = _institution_name_end(match.group(0).strip())
            if (cleaned and not _is_generic_institution(cleaned)
                    and cleaned not in found["institutions"]
                    and not _is_fully_whitelisted(cleaned, allowed)):
                found["institutions"].append(cleaned)

        # Personennamen in Tabellenzeilen (z.B. Teilnehmerlisten in Gruppenprotokollen)
        table_names = TABLE_ROW_NAME_PATTERN.findall(text)
        for name in table_names:
            cleaned = _without_report_words(name)
            if cleaned and cleaned not in found["table_row_names"]:
                if not any(pattern.fullmatch(cleaned) for pattern in _whitelist_patterns(allowed)):
                    found["table_row_names"].append(cleaned)

        for name in _contact_line_names(text):
            if not any(pattern.fullmatch(name) for pattern in _whitelist_patterns(allowed)):
                _append_unique(found["table_row_names"], name)

        # Generische Personennamen-Erkennung (spaCy NER, DE+EN) -- Hauptmechanismus
        # fuer unbekannte Drittpersonen; faengt auch Namen und Schreibvarianten,
        # die keine Regel/Liste explizit vorgesehen hat.
        ner_names = []
        for raw_name in detect_person_names_ner(text, whitelist=allowed):
            name = _strip_whitelisted_spans(raw_name, allowed).strip()
            if (not name or _is_fully_whitelisted(raw_name, allowed)
                    or not _looks_like_person_name(name)
                    or _is_common_german_word(name, text)
                    or _is_non_person_ner_candidate(name, text)):
                continue
            _append_unique(ner_names, name)
        if confirm_names:
            ner_names = _confirmed_names(ner_names, text)
        found["ner_person_names"] = ner_names
        found["emails"] = _find_sensitive_emails(text, [*ner_names, *found["table_row_names"]], allowed,
            _terms_in_addresses(manual_terms or [], found), trusted_names=known_names or [])

        contextual = _contextual_sensitive_values(text, whitelist=allowed)
        for key in ("person_dates", "ages", "genetics", "parent_professions", "family_health",
                    "sensitive_lines", "domains", "ocr_emails", "phones"):
            for value in contextual.get(key, []):
                _append_unique(found[key], value)

        for key in ("table_row_names", "ner_person_names", "institutions"):
            # HTML-Teile werden mit Markup gescannt; der sichtbare Text folgt ohne Tags noch einmal.
            found[key] = [value for value in found[key] if "<" not in value and ">" not in value]

        return found

    @staticmethod
    def _add_contextual_mappings(mappings: Dict[str, Dict[str, str]], scanned_data: Dict[str, List[str]]) -> None:
        """Store contextual findings under reversible, unique placeholders."""
        labels = (
            ("person_dates", "PERSONENDATUM"),
            ("ages", "ALTER"),
            ("genetics", "GENETISCHE_ANGABE"),
            ("parent_professions", "BERUF_ANGEHOERIGE"),
            ("family_health", "FAMILIENANAMNESE"),
            ("sensitive_lines", "KONTAKTZEILE"),
            ("domains", "DOMAIN"),
            ("ocr_emails", "OCR_EMAIL"),
        )
        sensitive = mappings.setdefault("sensitive", {})
        source_values = {key for category in mappings.values() for key in category if key}
        all_values = {value for category in mappings.values() for value in category.values()}
        for field_name, label in labels:
            for value in scanned_data.get(field_name, []):
                # An explicit/profile mapping has precedence over an automatic
                # contextual placeholder for the same source value.
                if not value or value in source_values or value in all_values:
                    continue
                index = 1
                placeholder = f"[{label}_{index:03d}_ANON]"
                while any(placeholder in existing for existing in all_values):
                    index += 1
                    placeholder = f"[{label}_{index:03d}_ANON]"
                if field_name == "ages":
                    replacement = f"{_coarse_age_range(value)} {placeholder}"
                elif field_name == "parent_professions":
                    match = next((pattern.search(value) for pattern in _PARENT_PROFESSION_PATTERNS
                                  if pattern.search(value)), None)
                    replacement = (value[:match.start("value")] + placeholder + value[match.end("value"):]
                                   if match else placeholder)
                elif field_name == "family_health":
                    match = _family_health_value_match(value)
                    replacement = (value[:match.start("value")] + placeholder + value[match.end("value"):]
                                   if match else placeholder)
                else:
                    replacement = placeholder
                sensitive[value] = replacement
                source_values.add(value)
                all_values.add(replacement)

    @staticmethod
    def _scan_identity_terms(
        scanned_data: Dict[str, List[str]], whitelist: Optional[Iterable[str]] = None,
        source_text: str = "",
    ) -> List[str]:
        """Keep plausible pre-scan candidates for the exact-term output gate."""
        terms = []
        for field_name, values in scanned_data.items():
            for value in values or []:
                candidate = value.strip()
                if field_name in ("ner_person_names", "table_row_names"):
                    candidate = _strip_whitelisted_spans(candidate, whitelist or []).strip()
                    first, _, rest = candidate.partition(" ")
                    if rest and first.casefold() in _DETERMINERS:  # "Ein Fuchs": kein Vorname
                        candidate = rest
                    if (not candidate or not _looks_like_person_name(candidate)
                            or _is_common_german_word(candidate, source_text)
                            or _is_non_person_ner_candidate(candidate, source_text)):
                        continue
                elif field_name == "institutions" and _is_generic_institution(candidate):
                    continue
                if candidate and not _is_fully_whitelisted(candidate, whitelist or []):
                    _append_unique(terms, candidate)
        return terms

    @staticmethod
    def _add_scanned_mappings(
        mappings: Dict[str, Dict[str, str]], scanned_data: Dict[str, List[str]],
        excluded_name_parts: Optional[Iterable[str]] = None,
        whitelist: Optional[Iterable[str]] = None,
        source_text: str = "",
    ) -> None:
        """Merge scanner output into the profile without losing round-trip keys."""
        existing_keys = {key for category in mappings.values() for key in category}
        allowed_name_patterns = _whitelist_patterns(whitelist or [])
        names = mappings.setdefault("names", {})
        known_name_patterns = [
            re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.IGNORECASE)
            for name in names if name
        ]
        used_values = {value for category in mappings.values() for value in category.values()}
        candidates = [*scanned_data.get("table_row_names", []), *scanned_data.get("ner_person_names", [])]
        # "KOWALSKI" in einer Überschrift: eigener Platzhalter, sonst käme die Schreibweise nicht zurück
        candidates += [name.upper() for name in candidates if not source_text or name.upper() in source_text]
        for candidate in candidates:
            if not candidate:
                continue
            name = _strip_whitelisted_spans(candidate, whitelist or []).strip()
            if not name or _is_fully_whitelisted(candidate, whitelist or []):
                continue
            if any(pattern.search(candidate) for pattern in known_name_patterns):
                # Remove known names from noisy NER spans so report labels
                # cannot swallow them, while retaining any other person name
                # the same span may contain.
                remainder = name
                for pattern in known_name_patterns:
                    remainder = pattern.sub(" ", remainder)
                # Titel samt Punkt entfernen, sonst bleibt "Dr" aus "Frau Dr." als Name uebrig.
                remainder = re.sub(
                    rf"(?i)(?<![\w-])(?:{_TITLE}|(?:und|oder|sowie|frau|herrn?|dr|prof)\b)", " ", remainder)
                words = re.findall(r"[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?", remainder)
                words = [word for word in words
                         if word.casefold() not in _DETERMINERS and not _is_common_german_word(word, remainder)]
                name = " ".join(words)
                if not name or not _looks_like_person_name(name):
                    continue
            if (_is_non_person_ner_candidate(name, source_text)
                    or _is_common_german_word(name, source_text)
                    or name in existing_keys
                    or any(pattern.fullmatch(name.strip()) for pattern in allowed_name_patterns)):
                continue
            index = 1
            placeholder = f"[PERSON_{index:03d}_ANON]"
            while placeholder in used_values:
                index += 1
                placeholder = f"[PERSON_{index:03d}_ANON]"
            names[name] = placeholder
            used_values.add(placeholder)
            existing_keys.add(name)

        for phone in scanned_data.get("phones", []):
            if phone and phone not in existing_keys:
                mappings.setdefault("phones", {})
                mappings["phones"][phone] = _generate_fake_phone(
                    [*scanned_data.get("phones", []), *mappings["phones"], *mappings["phones"].values()]
                )
                existing_keys.add(phone)

        misc = mappings.setdefault("misc", {})
        used_values = {value for category in mappings.values() for value in category.values()}
        for value in scanned_data.get("ids", []):
            if not value or value in existing_keys:
                continue
            index = 1
            placeholder = f"[KENNUNG_{index:03d}_ANON]"
            while placeholder in used_values:
                index += 1
                placeholder = f"[KENNUNG_{index:03d}_ANON]"
            misc[value] = placeholder
            used_values.add(placeholder)
            existing_keys.add(value)

        for email in scanned_data.get("emails", []):
            if email and email not in existing_keys:
                mappings.setdefault("emails", {})
                mappings["emails"][email] = _unused(
                    lambda: _generate_fake_email(email, excluded_name_parts=excluded_name_parts)
                    if excluded_name_parts else _generate_fake_email(email), mappings["emails"].values()
                )
                existing_keys.add(email)

        for address in scanned_data.get("addresses", []):
            if address and address not in existing_keys:
                mappings.setdefault("addresses", {})
                mappings["addresses"][address] = _unused(_generate_fake_address, mappings["addresses"].values())
                existing_keys.add(address)

        for institution in scanned_data.get("institutions", []):
            if institution and institution not in existing_keys:
                _add_institution(mappings, institution)
                existing_keys.add(institution)

        DocumentAnonymizer._add_contextual_mappings(mappings, scanned_data)

    def create_profile(
        self,
        real_name: str,
        geburtsdatum: str,
        weitere_namen: Optional[List[str]] = None,
        weitere_daten: Optional[Dict[str, str]] = None,
        whitelist: Optional[List[str]] = None,
        scanned_data: Optional[Dict[str, List[str]]] = None
    ) -> AnonymProfile:
        """
        Erstellt ein Anonymisierungsprofil.

        Args:
            real_name: Echter Name des Klienten (z.B. "Max Mustermann")
            geburtsdatum: Echtes Geburtsdatum (dd.mm.yyyy)
            weitere_namen: Weitere zu ersetzende Namen (Aerzte, Angehoerige)
            weitere_daten: Weitere Daten {"adresse": "Musterstr. 5", "telefon": "07761/123"}
            whitelist: Namen die NICHT anonymisiert werden (z.B. Sachbearbeiter vom Amt)
            scanned_data: Automatisch erkannte Daten aus scan_text_for_sensitive_data()
                          {"phones": [...], "emails": [...], "addresses": [...]}
        """
        # Whitelist zusammenstellen (Global + Parameter)
        whitelist_set = set(whitelist) if whitelist else set()
        whitelist_set.update(self.global_whitelist.get("names", []))
        whitelist_set.update(self.global_whitelist.get("organizations", []))

        # Titel fuer automatische Erkennung
        titles = self.global_whitelist.get("titles", [])
        # Client-ID generieren
        client_id = f"K_{secrets.token_hex(3).upper()}"

        # Vorname extrahieren für Gender-Erkennung
        real_parts = real_name.strip().split()
        original_vorname = real_parts[0] if real_parts else ""
        excluded_name_parts = [real_name, *(weitere_namen or [])]

        # Tarnname mit Geschlechts-Matching generieren
        tarnname = _generate_tarnname(
            used_names=self._used_names,
            original_vorname=original_vorname,
            excluded_name_parts=excluded_name_parts,
        )
        self._used_names.add(tarnname)

        # Falsches Geburtsdatum (gleiches Alter)
        fake_geb, date_offset = _generate_fake_date_same_age(geburtsdatum)

        # Mappings aufbauen
        mappings: Dict[str, Dict[str, str]] = {
            "names": {},
            "dates": {},
            "addresses": {},
            "phones": {},
            "emails": {},
            "misc": {},
            "sensitive": {},
        }

        # Hauptname
        real_parts = real_name.strip().split()
        tarn_parts = tarnname.strip().split()

        mappings["names"][real_name] = tarnname
        # Auch Vorname und Nachname einzeln
        if len(real_parts) >= 2 and len(tarn_parts) >= 2:
            mappings["names"][real_parts[0]] = tarn_parts[0]   # Vorname
            mappings["names"][real_parts[-1]] = tarn_parts[-1]  # Nachname

        # Weitere Namen (nur wenn nicht auf Whitelist und keine Amtsperson)
        own_keys = set(mappings["names"])
        extra_words: List[str] = []
        skipped_officials = 0
        if weitere_namen:
            for name in weitere_namen:
                # Check ob explizit whitelisted
                if name in whitelist_set:
                    continue

                # Gap 2620c: Titel-Anrede zerlegen, z.B. "Frau Beispiel" ->
                # Phrase "Frau Beispiel" UND Nachname "Beispiel" alleinstehend.
                m = re.match(rf"^{_TITLE_CHAIN}(.+)$", name)
                if m:
                    title_fake = _generate_relative_tarnname(
                        name, mappings["names"], excluded_name_parts=excluded_name_parts)
                    mappings["names"][name] = title_fake

                    bare = m.group(1)
                    if bare not in mappings["names"] and bare not in whitelist_set:
                        bare_fake = _generate_relative_tarnname(
                            bare, mappings["names"], excluded_name_parts=excluded_name_parts)
                        mappings["names"][bare] = bare_fake
                        extra_words += add_person_parts(mappings["names"], bare, bare_fake, whitelist_set)
                    continue

                # Check ob Amtsperson durch Titel (z.B. "Dr. Meyer" -> "Dr." ist Title)
                is_amtsperson = any(title in name for title in titles)
                if is_amtsperson:
                    skipped_officials += 1
                    continue

                fake = _generate_relative_tarnname(
                    name, mappings["names"], excluded_name_parts=excluded_name_parts)
                mappings["names"][name] = fake
                ordered = " ".join(reversed(name.split(", ", 1))) if ", " in name else name
                extra_words += add_person_parts(mappings["names"], ordered, fake, whitelist_set)

        if skipped_officials:
            print(f"[WARN] {skipped_officials} Eintraege aus weitere_namen wegen der Titel-Ausnahme uebersprungen; "
                  "sie werden nicht ersetzt.")
        map_extra_name_words(mappings["names"], extra_words, excluded_name_parts)
        for name, fake in list(mappings["names"].items()):  # Überschriften: "WENDLINGER, BEN"
            mappings["names"].setdefault(name.upper(), fake.upper())

        word_names = sorted(word for word in set(mappings["names"]) - own_keys - set(weitere_namen or [])
                            if _is_word_name(word))

        # Geburtsdatum
        mappings["dates"][geburtsdatum] = fake_geb

        # Weitere Daten (explizit uebergeben)
        if weitere_daten:
            if "adresse" in weitere_daten:
                mappings["addresses"][weitere_daten["adresse"]] = _generate_fake_address()
            if "telefon" in weitere_daten:
                mappings["phones"][weitere_daten["telefon"]] = _generate_fake_phone(
                    [weitere_daten["telefon"], *mappings["phones"], *mappings["phones"].values()])
            if "email" in weitere_daten:
                mappings["emails"][weitere_daten["email"]] = _generate_fake_email(excluded_name_parts=excluded_name_parts)
            # Restliche als misc
            for key, val in weitere_daten.items():
                if key not in ("adresse", "telefon", "email") and val:
                    mappings["misc"][val] = f"[{key.upper()}_ANON]"

        # Automatisch gescannte Daten (Telefon, E-Mail, Adressen)
        if scanned_data:
            self._add_scanned_mappings(mappings, scanned_data, excluded_name_parts, whitelist_set)

        return AnonymProfile(
            word_names=word_names,
            skipped_officials=skipped_officials,
            client_id=client_id,
            tarnname=tarnname,
            fake_geburtsdatum=fake_geb,
            mappings=mappings,
            created=datetime.now().isoformat(),
            whitelist=sorted(whitelist_set)  # Task #801: im Profil fuehren
        )

    def extract_text_from_file(self, filepath: str) -> str:
        """Best-effort-Extraktion für allgemeine Anzeige- und Suchpfade."""
        try:
            return self._extract_text_from_file(filepath, strict=False, require_content=False)
        except Exception as e:
            print(f"[WARN] Text-Extraktion fehlgeschlagen: {e}")
            return ""

    def extract_text_from_file_strict(self, filepath: str, *, require_content: bool = True) -> str:
        """Strenge Extraktion für Vorabscan und Ausgabegate; Fehler brechen den Lauf ab."""
        return self._extract_text_from_file(filepath, strict=True, require_content=require_content)

    def unreadable_reason(self, filepath) -> str:
        """Grund in Nutzersprache, warum die Datei nicht lesbar ist; "" = lesbar."""
        try:
            self.extract_text_from_file_strict(str(filepath))
            return _unread_content_reason(Path(filepath))
        except Exception as exc:
            detail = f"{exc} {exc.__cause__ or ''}"
        for marker, reason in (
            ("Bildseite", "enthält eine Bildseite ohne Text, z. B. einen Scan"),
            ("extrahierbaren Text", "enthält keinen lesbaren Text"),
            ("nicht verfügbar", "das Leseprogramm für dieses Format fehlt"),
            ("not been decrypted", "mit einem Passwort geschützt"),
        ):
            if marker in detail:
                return reason
        return "beschädigt oder in einem unbekannten Format"

    def _extract_text_from_file(self, filepath: str, *, strict: bool, require_content: bool) -> str:
        path = Path(filepath)
        suffix = path.suffix.lower()
        if not path.is_file():
            raise FileNotFoundError(f"Eingabedatei fehlt: {path.name}")
        text = ""

        try:
            if suffix == ".docx":
                if not DOCX_AVAILABLE:
                    raise RuntimeError("python-docx ist nicht verfügbar")
                text = _docx_text(Document(str(path)))

            elif suffix == ".doc":
                # Altes Word-Binaerformat -- python-docx kann das NICHT lesen.
                # Ohne diesen Zweig bleiben .doc-Dateien (z.B. Aktendeckblatt)
                # bei der Sensible-Daten-Suche komplett unerkannt (leerer Text),
                # obwohl ihr Inhalt sehr wohl in den LLM-Prompt gebuendelt wird
                # (document_pipeline.py nutzt dieselbe Extraktion fuers Bundling).
                text = _extract_legacy_doc_text(str(path))

            elif suffix in (".txt", ".md"):
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    text = path.read_text(encoding="latin-1")

            elif suffix == ".pdf":
                if not (FITZ_AVAILABLE or PDF_AVAILABLE):
                    raise RuntimeError("pypdf ist nicht verfügbar")
                text = _extract_pdf_text(path)

            elif suffix in (".xlsx", ".xls"):
                if not EXCEL_AVAILABLE:
                    raise RuntimeError("openpyxl ist nicht verfügbar")
                # Read formula source as well as ordinary cells. Cached formula
                # results may be missing or stale and can hide embedded PII.
                wb = _load_workbook(path)
                extracted_lines = []
                for sheet in wb.worksheets:
                    extracted_lines.append(sheet.title)
                    phones = _numeric_phones(sheet)
                    # Die Beschriftung steht oft oben in der Spalte, nicht in der Zeile.
                    extracted_lines.extend(f"Telefon: {phone}" for phone in phones.values())
                    for row in sheet.iter_rows():
                        values = []
                        for cell in row:
                            value = phones.get(cell.coordinate, cell.value)
                            if isinstance(value, (datetime, date)):
                                values.append(value.isoformat()[:10])
                            else:
                                values.append(str(value).strip() if value is not None else "")
                        # Jede Zelle bleibt eine eigene Scan-Zeile. So treffen
                        # Zeilenerkenner und zellweise Ersetzung dieselben Werte.
                        extracted_lines.extend(value for value in values if value)
                        # Labels und Werte stehen in Tabellen oft nebeneinander.
                        # Die synthetische Zeile liefert den Kontext; der Wert
                        # bleibt zugleich separat als Mapping-Schlüssel erkennbar.
                        for index, label in enumerate(values[:-1]):
                            value = values[index + 1]
                            if not label or not value:
                                continue
                            if (SENSITIVE_ID_LABEL_PATTERN.search(label)
                                    or REGISTER_CONTEXT_LABEL_PATTERN.search(label)
                                    or SENSITIVE_CONTACT_LABEL_PATTERN.search(label)
                                    or SENSITIVE_PERSON_LABEL_PATTERN.search(label)
                                    or _PERSON_DATE_CONTEXT_PATTERN.search(label)):
                                extracted_lines.append(f"{label.rstrip(' :#=')} : {value}")
                text = "\n".join(extracted_lines)
                wb.close()

            elif suffix == ".eml":
                # RFC-822-E-Mail (Stdlib email-Modul, immer verfuegbar)
                text = _extract_eml_text(str(path))

            elif suffix == ".msg":
                # Outlook-Binaerformat (optionale extract-msg-Bibliothek)
                # Die Verfügbarkeit entscheidet _extract_msg_text (liefert "" ohne Bibliothek
                # oder bei unlesbarer Datei); leer heißt hier immer Ablehnung, nie "ungeprüft".
                text = _extract_msg_text(str(path))
                if strict and not text.strip():
                    raise RuntimeError("extract-msg ist nicht verfügbar" if not MSG_AVAILABLE
                                       else ".msg-Datei nicht lesbar")
            elif strict:
                raise ValueError(f"Nicht unterstütztes Dateiformat: {suffix or '(ohne Endung)'}")
        except Exception as e:
            if strict:
                raise RuntimeError(f"Strenge Extraktion fehlgeschlagen für {path.name}") from e
            print(f"[WARN] Text-Extraktion fehlgeschlagen fuer {path.name}: {e}")

        if strict and require_content and path.stat().st_size > 0 and not text.strip():
            # A syntactically valid workbook with no populated cells is a
            # legitimate empty input. Other non-empty files with no extracted
            # text remain a strict failure.
            if suffix not in (".xlsx", ".xls"):
                raise ValueError(f"Nicht-leere Eingabe ohne extrahierbaren Text: {path.name}")

        return text

    def scan_folder_for_sensitive_data(self, folder: str, *, known_names: Iterable[str] | None = None,
                                       manual_terms: Iterable[str] | None = None,
                                       whitelist: Iterable[str] | None = None) -> Dict[str, List[str]]:
        """
        Scannt ALLE Dateien in einem Ordner (rekursiv) nach sensiblen Daten.

        VORSICHT bei generischen Klienten-Ordnern: Enthaelt der Ordner neben
        klientenbezogenen Dokumenten auch generische Referenz-/Methodenmaterialien
        (z.B. Spielesammlungen, Fachbuecher), werden auch DEREN Personennamen
        (z.B. zitierte Autoren) als "Drittpersonen" erkannt -- das ist meist
        nicht gewollt. Fuer Klienten-Akten mit CORE/STUFE2/EXTENDED-Struktur
        `scan_files_for_sensitive_data()` mit einer vorgefilterten Dateiliste
        bevorzugen (siehe ReportWorkflowService.create_temp_profile).

        Args:
            folder: Pfad zum Ordner

        Returns:
            Aggregierte gefundene Daten {"phones": [...], "emails": [...], "addresses": [...]}
        """
        src = Path(folder)
        supported = {".docx", ".doc", ".txt", ".md", ".pdf", ".xlsx", ".xls", ".eml", ".msg"}
        filepaths = [f for f in src.rglob("*") if f.is_file() and f.suffix.lower() in supported]
        return self.scan_files_for_sensitive_data(filepaths, known_names=known_names, manual_terms=manual_terms, whitelist=whitelist)

    def scan_files_for_sensitive_data(self, filepaths: List[Path], *, known_names: Iterable[str] | None = None,
                                      manual_terms: Iterable[str] | None = None,
                                      whitelist: Iterable[str] | None = None,
                                      skip_unreadable: bool = False,
                                      confirm_names: bool = False) -> Dict[str, List[str]]:
        """
        Scannt eine EXPLIZITE Liste von Dateien nach sensiblen Daten (statt
        blind einen ganzen Ordnerbaum zu durchsuchen). Damit lassen sich z.B.
        generische Referenzmaterialien gezielt von der Personennamen-Erkennung
        ausschliessen.

        Args:
            filepaths: Liste von Dateipfaden
            skip_unreadable: Nicht lesbare Dateien auslassen statt abzubrechen; der Aufrufer meldet sie
                (`unreadable_reason`) und gibt nichts aus ihnen aus. Ist keine Datei lesbar, bleibt der Abbruch.
            confirm_names: wie in `scan_text_for_sensitive_data`

        Returns:
            Aggregierte gefundene Daten {"phones": [...], "emails": [...], "addresses": [...], ...}
        """
        combined = {
            "phones": [],
            "ids": [],
            "emails": [],
            "addresses": [],
            "institutions": [],
            "table_row_names": [],
            "ner_person_names": [],
            "person_dates": [],
            "ages": [],
            "genetics": [],
            "parent_professions": [],
            "family_health": [],
            "sensitive_lines": [],
            "domains": [],
            "ocr_emails": [],
        }

        known_names = tuple(known_names or [])
        manual_terms = tuple(manual_terms or [])
        whitelist = tuple(whitelist or [])
        email_candidates = []
        readable = 0
        unreadable: Optional[Exception] = None

        for filepath in sorted((Path(path) for path in filepaths), key=lambda path: str(path).casefold()):
            if not filepath.is_file():
                raise FileNotFoundError(f"Scan-Datei fehlt oder ist keine Datei: {filepath.name}")
            try:
                text = self.extract_text_from_file_strict(str(filepath))
            except Exception as exc:
                if not skip_unreadable:
                    raise
                unreadable = exc
                continue
            readable += 1
            found = self.scan_text_for_sensitive_data(text, known_names=known_names, manual_terms=manual_terms,
                                                      whitelist=whitelist, confirm_names=confirm_names)
            email_candidates.extend(EMAIL_PATTERN.findall(text))

            for key in combined:
                for item in found.get(key, []):
                    if item not in combined[key]:
                        combined[key].append(item)

        if unreadable and not readable:
            raise unreadable

        # A titled person may be introduced in another file of the same dossier.
        allowed = [*self.global_whitelist.get("names", []), *self.global_whitelist.get("organizations", []), *whitelist]
        combined["emails"] = _find_sensitive_emails(" ".join(email_candidates),
            [*combined["ner_person_names"], *combined["table_row_names"]], allowed,
            _terms_in_addresses(manual_terms, combined), trusted_names=known_names)
        return combined

    def anonymize_file(self, filepath: str, profile: AnonymProfile) -> Tuple[bool, int]:
        """
        Anonymisiert eine einzelne Datei.

        Returns:
            (success, replacement_count)

        Konvertierende Formate (.doc, .msg) ersetzen die Datei durch eine
        gleichnamige .txt; den dabei tatsaechlich entstandenen Pfad liefert
        anonymize_file_with_output().
        """
        success, count, _output = self.anonymize_file_with_output(filepath, profile)
        return success, count

    def anonymize_file_with_output(
        self, filepath: str, profile: AnonymProfile
    ) -> Tuple[bool, int, Optional[Path]]:
        """
        Wie anonymize_file, liefert zusaetzlich den VERBINDLICHEN Ausgabepfad.

        Konvertierende Formate (.doc, .msg -> gleichnamige .txt) entfernen die
        Eingabedatei. Nachfolgende Schritte (z.B. Dateinamen-Anonymisierung)
        muessen mit diesem Rueckgabepfad weiterarbeiten, nie mit dem
        Ursprungspfad. None = es existiert keine Ausgabedatei (fail-closed
        entfernt).

        Returns:
            (success, replacement_count, output_path)
        """
        self._removed_images = 0
        self.rejection_reason = ""  # Kategorie ohne Namen, warum die letzte Datei abgelehnt wurde
        reason = _unread_content_reason(Path(filepath))
        if reason:
            print(f"[WARN] Datei abgelehnt: {reason}")  # ohne Dateinamen, der kann identifizieren
            self.rejection_reason = reason
            if Path(filepath).suffix.lower() in _WORKING_COPY_SUFFIXES:
                Path(filepath).unlink(missing_ok=True)
            return False, 0, None
        # Direct and multi-file processing share the same detector so additions
        # to scan_text_for_sensitive_data cannot silently bypass this path.
        try:
            if Path(filepath).suffix.lower() == ".eml":
                self._removed_images = _strip_inline_images(Path(filepath))
                if self._removed_images:
                    print(f"[WARN] {self._removed_images} eingebettete Bilder wurden entfernt.")
            text = self.extract_text_from_file_strict(filepath)
        except Exception:
            # Callers copy the input into the output location before this
            # pre-scan. Whatever the format, an unreadable working copy is
            # still unanonymized and must not stay behind (None = no output).
            if Path(filepath).suffix.lower() in _WORKING_COPY_SUFFIXES:
                Path(filepath).unlink(missing_ok=True)
            return False, 0, None
        scanned = self.scan_text_for_sensitive_data(
            text,
            known_names=profile.mappings.get("names", {}).keys(),
            manual_terms=profile.mappings.get("misc", {}).keys(),
            whitelist=profile.whitelist,
            confirm_names=True,
        )
        self._add_scanned_mappings(profile.mappings, scanned, whitelist=profile.whitelist, source_text=text)
        profile.identity_terms = sorted(set(profile.identity_terms or []) | set(
            self._scan_identity_terms(scanned, profile.whitelist, text)
        ))

        left = [word for word in profile.word_names
                if any(not _names_a_person(m) for m in _term_pattern(word, ignore_case=False).finditer(text))]
        if left:
            print(f"[WARN] {len(left)} wortgleiche Namen stehen auch ohne Namensbezug im Text und bleiben dort stehen.")
        result = self._apply_profile_to_file_with_output(filepath, profile)
        if not result[0]:
            self.rejection_reason = _rejection_category(text, profile)
            print(f"[WARN] Datei abgelehnt: {self.rejection_reason}")
        return result

    def _apply_profile_to_file(self, filepath: str, profile: AnonymProfile) -> tuple[bool, int]:
        """Apply existing mappings only; inverse profiles must never be enriched."""
        success, count, _output = self._apply_profile_to_file_with_output(
            filepath, profile, verify_anonymized_output=False
        )
        return success, count

    def _apply_profile_to_file_with_output(
        self, filepath: str, profile: AnonymProfile, *, verify_anonymized_output: bool = True
    ) -> tuple[bool, int, Optional[Path]]:
        """Wie _apply_profile_to_file, mit verbindlichem Ausgabepfad (None = keine Ausgabe)."""
        path = Path(filepath)
        suffix = path.suffix.lower()
        input_nonempty = path.exists() and path.stat().st_size > 0
        if suffix == ".doc":
            success, count, output_path = self._convert_doc_to_txt(path, profile)
        elif suffix == ".msg":
            success, count, output_path = self._convert_msg_to_txt(path, profile)
        elif suffix == ".pdf":
            success, count, output_path = self._convert_pdf_to_txt(path, profile)
        else:
            success, count = self._apply_profile_in_place(path, profile)
            output_path = path if path.exists() else None
        if not success or output_path is None:
            return False, 0, None

        # Reverse mappings intentionally restore the original sensitive values.
        # They must not be subjected to the anonymization residual gate.
        if not verify_anonymized_output:
            return True, count, output_path

        # A shared post-scan gate covers every output format, including
        # converted legacy files. Any residual finding invalidates the output.
        try:
            post_text = self.extract_text_from_file_strict(
                str(output_path), require_content=input_nonempty
            )
        except Exception:
            post_text = None
        if post_text is not None and output_path.suffix.lower() in (".docx", ".xlsx"):
            post_text += "\n" + _external_link_targets(output_path)
        if post_text is not None and output_path.suffix.lower() == ".eml":
            replacements = self._sorted_replacements(profile)  # durch Tags geteilte Namen
            if any(_apply_replacements(r, replacements)[1] for r in _eml_html_readings(output_path)):
                post_text = None
        if post_text is None or self._has_unmasked_sensitive_findings(post_text, profile):
            output_path.unlink(missing_ok=True)
            if output_path != path:
                path.unlink(missing_ok=True)
            return False, 0, None
        return True, count, output_path

    def _apply_profile_in_place(self, path: Path, profile: AnonymProfile) -> tuple[bool, int]:
        """Formate, die am selben Pfad bleiben (oder fail-closed entfernt werden)."""
        suffix = path.suffix.lower()

        if suffix == ".docx":
            return self._anonymize_docx(path, profile)
        elif suffix == ".txt" or suffix == ".md":
            return self._anonymize_text(path, profile)
        elif suffix in (".xlsx", ".xls"):
            return self._anonymize_excel(path, profile)
        elif suffix == ".eml":
            return self._anonymize_eml(path, profile)
        else:
            return False, 0

    def anonymize_folder(
        self,
        folder: str,
        profile: AnonymProfile,
        password: str,
        output_folder: Optional[str] = None
    ) -> AnonymResult:
        """
        Anonymisiert alle Dokumente in einem Ordner.

        Args:
            folder: Quellordner
            profile: Anonymisierungsprofil
            password: Passwort fuer den Schluessel
            output_folder: Zielordner (default: klienten/<client_id>/)
        """
        result = AnonymResult()
        src = Path(folder)

        if output_folder:
            dest = Path(output_folder)
        else:
            try:
                from bach_paths import KLIENTEN_DIR
                dest = KLIENTEN_DIR / profile.client_id
            except ImportError:
                dest = src.parent.parent / "klienten" / profile.client_id

        # Gleiche/verschachtelte Wurzeln VOR jeder Schreibaktion ablehnen (mkdir, Profil, Schluessel)
        ensure_disjoint_roots(src, dest)

        # Erst alle Eingaben gemeinsam scannen und das Profil anreichern.
        # Dadurch ist die Abdeckung unabhängig von der Verarbeitungsreihenfolge.
        files = sorted(
            (f for f in src.rglob("*") if f.is_file() and not f.name.startswith(".")),
            key=lambda path: str(path.relative_to(src)).casefold(),
        )
        supported = {".docx", ".doc", ".txt", ".md", ".pdf", ".xlsx", ".xls", ".eml", ".msg"}
        scan_files = [path for path in files if path.suffix.lower() in supported]
        if scan_files:
            try:
                scanned = self.scan_files_for_sensitive_data(
                    scan_files,
                    known_names=profile.mappings.get("names", {}).keys(),
                    manual_terms=profile.mappings.get("misc", {}).keys(),
                    whitelist=profile.whitelist,
                    skip_unreadable=True,
                    confirm_names=True,
                )
                self._add_scanned_mappings(profile.mappings, scanned, whitelist=profile.whitelist)
                profile.identity_terms = sorted(set(profile.identity_terms or []) | set(
                    self._scan_identity_terms(scanned, profile.whitelist)
                ))
            except Exception:
                # Ohne vollständigen Vorab-Scan darf keine Rohkopie im Ziel
                # entstehen. Die Meldung enthält bewusst keine Aktenwerte.
                raise RuntimeError("Vorab-Scan fehlgeschlagen; es wurde keine Ausgabe geschrieben.") from None

        dest.mkdir(parents=True, exist_ok=True)
        (dest / "output").mkdir(exist_ok=True)

        self._progress = ProgressInfo(total_files=len(files), status="anonymizing")

        # Dateien verarbeiten
        claimed: Dict[str, str] = {}
        for filepath in files:
            self._progress.current_file = filepath.name
            self._progress.processed_files += 1
            result.processed_files += 1

            produced: List[Optional[Path]] = []   # nur was DIESER Aufruf angelegt hat
            try:
                # Relative Struktur beibehalten
                rel = filepath.relative_to(src)
                dest_file = dest / rel
                dest_file.parent.mkdir(parents=True, exist_ok=True)

                # Endgueltigen Ausgabenamen VOR dem Kopieren reservieren (auch das
                # .doc/.msg -> .txt-Ziel); Kollision oder vorhandene Datei = laut, nichts kopiert
                claim_output_name(claimed, dest_file, filepath, check_disk=True)

                # Datei kopieren und anonymisieren
                copy_exclusive(filepath, dest_file)
                produced.append(dest_file)  # Erst die erfolgreiche Exklusivkopie beweist Eigentum.

                success, count, output_file = self.anonymize_file_with_output(str(dest_file), profile)
                result.removed_images += self._removed_images
                produced.append(output_file)
                if not success or output_file is None:
                    # Nicht anonymisiert: keine Rohkopie im Ziel zuruecklassen
                    discard_own_artifacts(dest, *produced)
                    result.skipped_files += 1
                    reason = self.unreadable_reason(filepath) if filepath.suffix.lower() in supported else ""
                    reason = reason or getattr(self, "rejection_reason", "")
                    if reason:
                        result.errors.append(f"{filepath.name}: {reason}")
                    continue

                # Dateinamen anonymisieren (falls Name enthalten) -- am
                # verbindlichen Ausgabepfad, nicht am (ggf. konvertierten) Original
                self._anonymize_filename(output_file, profile)
                result.anonymized_files += 1
                result.replacements_total += count

            except ArtifactCleanupError:
                try:
                    discard_own_artifacts(dest, *produced)   # Rest best-effort, Fehler bleibt der erste
                except ArtifactCleanupError:
                    pass
                raise   # Sicherheitsfehler: nie in errors[] verwandeln, Lauf bricht ab
            except Exception as e:
                discard_own_artifacts(dest, *produced)   # wirft ArtifactCleanupError, wenn etwas bleibt
                result.errors.append(f"{filepath.name}: {e}")

        # Schluessel im lokalen Speicher speichern (NICHT in OneDrive)
        key_path = get_key_path(profile.client_id)
        encrypt_key_file(profile, str(key_path), password)

        # Profil-Info (ohne sensible Daten) speichern
        profil_info = {
            "client_id": profile.client_id,
            "tarnname": profile.tarnname,
            "fake_geburtsdatum": profile.fake_geburtsdatum,
            "created": profile.created,
            "files_anonymized": result.anonymized_files,
            "key_location": str(key_path),
            "key_info": "Schluessel liegt LOKAL (nicht in OneDrive)"
        }
        profil_path = dest / ".profil.json"
        profil_path.write_text(json.dumps(profil_info, indent=2, ensure_ascii=False), encoding="utf-8")

        self._progress.status = "done"
        return result

    def _anonymize_docx(self, path: Path, profile: AnonymProfile) -> Tuple[bool, int]:
        """Anonymisiert ein Word-Dokument."""
        if not DOCX_AVAILABLE:
            return False, 0

        doc = Document(str(path))
        count = 0
        sorted_replacements = self._sorted_replacements(profile)

        for part, root in _docx_parts(doc):
            for paragraph in root.iter(docx_qn("w:p")):
                # Läufe mit gleichem Elternteil (Absatz, Link, Formularfeld) gehören zusammen: So wird auch ein Wort
                # ersetzt, das mitten drin die Formatierung wechselt, und der Link bleibt erhalten. Läufe ohne Text
                # (Bild, Fußnotenzeichen, Feldgrenze) bleiben unberührt.
                groups: Dict[Any, list] = {}
                for run in paragraph.iter(docx_qn("w:r")):
                    if run.text and _in_this_paragraph(run, paragraph):
                        groups.setdefault(run.getparent(), []).append(run)
                for runs in groups.values():
                    text = "".join(run.text for run in runs)
                    new_text, n = _apply_replacements(text, sorted_replacements)
                    count += n
                    if new_text != text:
                        for run in runs:
                            run.text = ""
                        runs[0].text = new_text
            # Gelöschter Text (Änderungen nachverfolgen), Feldbefehle und Linkziele sieht nur, wer die Datei untersucht.
            for node in root.iter(docx_qn("w:delText"), docx_qn("w:instrText")):
                node.text = _apply_replacements(node.text or "", sorted_replacements)[0]
            for rel in part.rels.values():
                if rel.is_external:
                    rel._target = _apply_replacements(rel.target_ref, sorted_replacements)[0]
            if getattr(part, "element", None) is None:
                part._blob = serialize_part_xml(root)
            if profile.tarnname:  # leer beim Rückweg: Der fertige Bericht behält seine Angaben.
                for node in root.iter():
                    for name in (docx_qn("w:author"), docx_qn("w:initials")):
                        if name in node.attrib:
                            node.set(name, "")
        if profile.tarnname:
            for prop in ("author", "last_modified_by", "title", "subject", "keywords", "comments", "category"):
                setattr(doc.core_properties, prop, "")

            for rel_id, rel in list(doc.part.package.rels.items()):
                if rel.reltype.endswith("/thumbnail"):
                    del doc.part.package.rels[rel_id]  # Bild der ersten Seite, niemand kann es pruefen

        doc.save(str(path))
        return True, count

    def _anonymize_text(self, path: Path, profile: AnonymProfile) -> Tuple[bool, int]:
        """Anonymisiert eine Textdatei."""
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="latin-1")

        text, count = _apply_replacements(text, self._sorted_replacements(profile))
        path.write_text(text, encoding="utf-8")
        return True, count

    def _anonymize_doc(self, path: Path, profile: AnonymProfile) -> Tuple[bool, int]:
        """Kompatibilitaets-Wrapper; den Ausgabepfad liefert _convert_doc_to_txt."""
        success, count, _output = self._convert_doc_to_txt(path, profile)
        return success, count

    @staticmethod
    def _write_converted_txt(path: Path, text: str) -> Path:
        """
        Schreibt die Konvertierung nach <name>.txt -- exklusiv, nie ueberschreibend.

        Existiert die Zieldatei schon (gleicher Basisname, z.B. foo.doc + foo.txt),
        wird die unkonvertierte Kopie entfernt (fail-closed, kein Klartext-Rest) und
        FileExistsError geworfen; die vorhandene Datei bleibt unveraendert.
        """
        txt_path = converted_output_name(path)
        try:
            handle = txt_path.open("x", encoding="utf-8")
        except FileExistsError:
            path.unlink(missing_ok=True)
            raise FileExistsError(
                f"Konvertierungsziel existiert bereits (gleicher Basisname): {txt_path.name}"
            ) from None
        # Ab hier gehoert txt_path nachweislich diesem Aufruf (Exklusiverstellung). Schlaegt
        # Schreiben oder das Entfernen der Stage-Kopie fehl, wird genau diese Datei entfernt --
        # nie ein Pfad, der inzwischen durch eine fremde Datei ersetzt wurde.
        identity = None
        try:
            identity = _file_identity(os.fstat(handle.fileno()))
            with handle:
                handle.write(text)
            path.unlink(missing_ok=True)
        except BaseException:
            handle.close()
            _remove_created_file(txt_path, identity)
            raise
        return txt_path

    def _convert_doc_to_txt(
        self, path: Path, profile: AnonymProfile
    ) -> Tuple[bool, int, Optional[Path]]:
        """
        "Anonymisiert" ein altes Word-Binaerdokument (.doc).

        python-docx kann das binaere .doc-Format NICHT schreiben -- ohne
        diese Methode wird die Datei nur roh kopiert und bleibt zu 100%
        im Klartext (empirisch gefunden: Aktendeckblatt.doc landete
        unveraendert in data_ano/, Name/Diagnose/E-Mail vollstaendig lesbar).

        Workaround: Text extrahieren (antiword/LibreOffice), Ersetzungen
        anwenden, als GLEICHNAMIGE .txt-Datei speichern und das Original
        .doc loeschen. document_pipeline.py/DocumentCollector erkennt den
        Dokumenttyp anhand des Dateinamens (nicht der Endung), daher bleibt
        die Kategorisierung (z.B. "aktendeckblatt") beim Bundling erhalten.
        """
        text = _extract_legacy_doc_text(str(path))
        if not text:
            # Extraktion fehlgeschlagen (kein antiword/soffice verfuegbar o.ae.)
            # -- Datei NICHT unveraendert im "anonymisierten" Ordner belassen.
            path.unlink(missing_ok=True)
            return False, 0, None

        text, count = _apply_replacements(text, self._sorted_replacements(profile))
        return True, count, self._write_converted_txt(path, text)

    @staticmethod
    def _sorted_replacements(profile: AnonymProfile) -> List[Tuple[str, str]]:
        """
        Sammelt alle Mapping-Paare des Profils und sortiert sie
        laengestens-zuerst (verhindert Teilersetzungen, z.B. Nachname
        innerhalb "Vorname Nachname").

        Task #801: Schluessel auf der Profil-Whitelist (Amtspersonen/
        Sachbearbeiter) werden als LETZTE Verteidigungslinie gefiltert --
        selbst wenn doch ein Mapping fuer sie existiert (z.B. durch
        spaetere Profilanreicherung), werden sie hier NICHT ersetzt.
        """
        all_replacements = {}
        for category in profile.mappings.values():
            all_replacements.update(category)
        wl_lower = {w.strip().lower() for w in (profile.whitelist or []) if w.strip()}
        if wl_lower:
            all_replacements = {
                k: v for k, v in all_replacements.items()
                if k.strip().lower() not in wl_lower
                and not ("@" in k and k.rsplit("@", 1)[-1].lower() in wl_lower)
            }
        # Umschriften (Mueller, Muller, zerlegte Umlaute) bekommen denselben Tarnwert (R6-3).
        for key, value in list(all_replacements.items()):
            for variant in _spelling_variants(key):
                if variant.strip().lower() not in wl_lower:
                    all_replacements.setdefault(variant, value)
        ordered = sorted(all_replacements.items(), key=lambda x: len(x[0]), reverse=True)
        guarded = set(profile.word_names)
        return [(_WordName(old) if old in guarded else old, new) for old, new in ordered]

    def _anonymize_eml(self, path: Path, profile: AnonymProfile) -> Tuple[bool, int]:
        """
        Anonymisiert eine EML-Datei strukturerhaltend (Task #802).

        Kopfzeilen (From/To/Cc/Bcc/Subject/...), Textkoerper (text/plain,
        text/html) und Anlage-DATEINAMEN werden an Wortgrenzen ersetzt;
        Multipart-Struktur und Anlagen-Inhalte (z.B. base64-Binaerdaten)
        bleiben unveraendert, damit die E-Mail in Mail-Programmen lesbar
        bleibt. Die De-Anonymisierung laeuft ueber deanonymize_file mit
        invertierten Mappings ueber denselben Codepfad.

        Fail-closed: Ungueltiger Eingang wird aus dem Output-Ordner entfernt
        statt unanonymisiert liegenzubleiben (Philosophie wie _anonymize_doc).
        """
        try:
            msg = _BytesParser(policy=_email_policy.default).parsebytes(path.read_bytes())
        except Exception:
            path.unlink(missing_ok=True)
            return False, 0

        # parsebytes erzeugt auch fuer Muelleingang ein (fast) leeres
        # Message-Objekt -- ohne echtes Mail-Merkmal nicht als "erfolgreich
        # anonymisiert" durchwinken.
        if not any(msg.get(h) for h in _EML_VALIDITY_HEADERS) and not msg.is_multipart():
            path.unlink(missing_ok=True)
            return False, 0

        sorted_replacements = self._sorted_replacements(profile)
        count = 0

        # 1) Kopfzeilen-Werte (personenbezogene Header) ersetzen.
        #    Mehrfachvorkommen gleicher Header in Reihenfolge wieder anhaengen
        #    (replace_header behandelte nur das erste Vorkommen).
        for name in list(msg.keys()):
            if name.lower() not in _EML_SENSITIVE_HEADERS:
                continue
            values = msg.get_all(name)
            if not values:
                continue
            try:
                del msg[name]  # entfernt ALLE Vorkommen dieses Headers
            except Exception:
                continue
            for value in values:
                new_value, n = _apply_replacements(str(value), sorted_replacements)
                count += n
                msg[name] = new_value  # Message.__setitem__ haengt an

        # 2) Textkoerper + Anlage-DATEINAMEN (Anlagen-Inhalte bleiben unberuehrt)
        for part in msg.walk():
            # Was niemand liest (Received, X-..., Vor- und Nachspann), geht nicht mit hinaus.
            for name in {key for key in part.keys() if key.lower() not in _EML_KEPT_HEADERS}:
                del part[name]
            part.preamble = part.epilogue = None
            fn = part.get_filename()
            if fn:
                # Dateinamen-Ersetzung inkl. Unterstrich-/Zusammenschreib-Varianten
                # (s. _replace_in_filename): "Bericht_Max_Mustermann.pdf" enthaelt
                # das Mapping "Max Mustermann" nur als "Max_Mustermann".
                new_fn, n = _replace_in_filename(fn, sorted_replacements)
                if n:
                    part.set_param("filename", new_fn, header="content-disposition")
                    if part.get_param("name", header="content-type"):
                        part.set_param("name", new_fn, header="content-type")
                    count += n
                continue
            if part.get_content_maintype() == "text":
                try:
                    payload = part.get_content()
                except Exception:
                    continue
                if not isinstance(payload, str):
                    continue
                new_payload, n = _apply_replacements(payload, sorted_replacements)
                if n:
                    try:
                        part.set_content(new_payload, subtype=part.get_content_subtype())
                    except Exception:
                        path.unlink(missing_ok=True)
                        return False, 0
                    count += n

        try:
            path.write_bytes(msg.as_bytes(policy=_email_policy.default))
        except Exception as e:
            print(f"[WARN] EML-Serialisierung fehlgeschlagen fuer {path.name}: {e}")
            path.unlink(missing_ok=True)
            return False, 0

        return True, count

    def _anonymize_msg(self, path: Path, profile: AnonymProfile) -> Tuple[bool, int]:
        """Kompatibilitaets-Wrapper; den Ausgabepfad liefert _convert_msg_to_txt."""
        success, count, _output = self._convert_msg_to_txt(path, profile)
        return success, count

    def _convert_msg_to_txt(
        self, path: Path, profile: AnonymProfile
    ) -> Tuple[bool, int, Optional[Path]]:
        """
        Anonymisiert eine Outlook-.msg-Datei (Task #802).

        Das binaere OLE-Format ist ohne die optionale extract-msg-Bibliothek
        nicht lesbar. Wie beim .doc-Binaerformat wird deshalb der Text
        (Kopfzeilen + Body + Anlagenamen) extrahiert, anonymisiert und als
        GLEICHNAMIGE .txt-Datei gespeichert; das binaere Original wird aus dem
        Output-Ordner entfernt (document_pipeline.py kategorisiert nach
        Dateiname, nicht nach Endung).

        Fail-closed: Fehlt extract-msg (MSG_AVAILABLE False) oder scheitert
        das Lesen, wird die Kopie geloescht -- unanonymisierte .msg duerfen
        nicht im "anonymisierten" Klienten-Ordner landen.
        """
        text = _extract_msg_text(str(path))
        if not text:
            path.unlink(missing_ok=True)
            return False, 0, None

        sorted_replacements = self._sorted_replacements(profile)
        text, count = _apply_replacements(text, sorted_replacements)

        return True, count, self._write_converted_txt(path, text)

    def _anonymize_excel(self, path: Path, profile: AnonymProfile) -> Tuple[bool, int]:
        """
        Anonymisiert eine Excel-Datei (.xlsx, .xls).

        Ersetzt sensible Begriffe in allen Zellen aller Tabellenblätter.
        """
        if not EXCEL_AVAILABLE:
            return False, 0

        try:
            wb = _load_workbook(path)
        except Exception:
            return False, 0

        count = 0
        had_content = False
        sorted_replacements = self._sorted_replacements(profile)

        date_mappings = {}
        for category in ("dates", "sensitive", "misc"):
            date_mappings.update(profile.mappings.get(category, {}))
        phone_mappings = profile.mappings.get("phones", {})
        phone_index = _phone_index(phone_mappings)

        # Alle Tabellenblätter durchgehen
        for sheet_name in wb.sheetnames:
            sheet = wb[sheet_name]
            title, _n = _apply_replacements(sheet.title, sorted_replacements)
            if title != sheet.title:
                sheet.title = re.sub(r"[\[\]:*?/\\]", "", title)[:31]
            for lines in (sheet.oddHeader, sheet.evenHeader, sheet.firstHeader,
                          sheet.oddFooter, sheet.evenFooter, sheet.firstFooter):
                lines.left.text = lines.center.text = lines.right.text = None
            phones = _numeric_phones(sheet)
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.hyperlink is not None and cell.hyperlink.target:
                        cell.hyperlink.target = _apply_replacements(cell.hyperlink.target, sorted_replacements)[0]
                    if cell.comment is not None:  # verbundene Zellen lassen sich nicht beschreiben
                        cell.comment = None
                    if cell.coordinate in phones:
                        cell.value = phones[cell.coordinate]
                    if cell.value is not None and str(cell.value).strip():
                        had_content = True
                    if cell.value and isinstance(cell.value, str):
                        new_value, occurrences = _apply_replacements(cell.value, sorted_replacements)
                        # Auch nach dem Ersetzen: In "07461 12345 / 746112345" trifft der Schlüssel nur die erste
                        # Nummer. Der Index kennt nur echte Nummern, Ersatzwerte trifft er nicht.
                        covered = _phone_cover_text(new_value, phone_index)
                        count += occurrences + (covered != new_value)
                        if covered != cell.value:
                            cell.value = covered
                    elif str(cell.value) in phone_mappings:
                        # Dieselbe Zahl steht auch dort, wo kein „Telefon“ daneben steht.
                        cell.value = phone_mappings[str(cell.value)]
                        count += 1
                    elif _phone_cover(cell.value, phone_index):
                        cell.value = _phone_cover(cell.value, phone_index)
                        count += 1
                    elif isinstance(cell.value, (datetime, date)) and date_mappings:
                        # Excel speichert Datumszellen (z.B. Geburtsdatum in
                        # Zeitnachweis-Tabellen) oft als natives datetime/date-
                        # Objekt, NICHT als Text "TT.MM.JJJJ" -- der str()-Zweig
                        # oben griff hier nie, das echte Datum blieb also in
                        # jeder Datums-formatierten Zelle unanonymisiert.
                        cell_date_forms = (
                            cell.value.strftime("%d.%m.%Y"),
                            cell.value.strftime("%Y-%m-%d"),
                        )
                        fake_str = next((date_mappings[value] for value in cell_date_forms
                                         if value in date_mappings), None)
                        if fake_str:
                            try:
                                fake_dt = datetime.strptime(fake_str, "%d.%m.%Y")
                                if isinstance(cell.value, datetime):
                                    cell.value = fake_dt.replace(
                                        hour=cell.value.hour,
                                        minute=cell.value.minute,
                                        second=cell.value.second,
                                    )
                                else:
                                    cell.value = fake_dt.date()
                                count += 1
                            except ValueError:
                                # Kontextuelle Personendaten werden als
                                # Platzhalter gemappt, nicht als Tarn-Datum.
                                cell.value = fake_str
                                count += 1

        wb.properties = type(wb.properties)()
        wb.save(str(path))
        wb.close()
        # Der Excel-Pfad wird nach dem Schreiben erneut über dieselbe
        # Extraktion und Erkennung geprüft. Ein Restwert verwirft die Ausgabe.
        try:
            post_text = self.extract_text_from_file_strict(str(path))
        except Exception:
            path.unlink(missing_ok=True)
            return False, 0
        if self._has_unmasked_sensitive_findings(post_text, profile):
            path.unlink(missing_ok=True)
            return False, 0
        return True, count

    @staticmethod
    def _has_unmasked_sensitive_findings(text: str, profile: AnonymProfile) -> bool:
        """Strict output gate: mapped identities and hard identifiers only."""
        # Auch hinter HTML-Entities und URL-Kodierung (Linkziele, alt/title, Kommentare) darf nichts stehen.
        decoded = html.unescape(unquote_plus(text))
        if decoded != text and DocumentAnonymizer._has_unmasked_sensitive_findings(decoded, profile):
            return True
        # "BERUF" in "[BERUF_ANGEHOERIGE_001_ANON]" ist kein Rest aus der Akte.
        normalized_text = PLACEHOLDER_PATTERN.sub(
            lambda match: " " * len(match.group(0)), unicodedata.normalize("NFC", text))
        # A replacement that equals a mapped original (e.g. an identity mapping)
        # is still the real value and never counts as a safe output.
        originals = {
            re.sub(r"\s+", "", key).casefold()
            for mapping in profile.mappings.values() for key in mapping if key
        }
        mapped_outputs = [
            value for mapping in profile.mappings.values() for value in mapping.values()
            if value and re.sub(r"\s+", "", value).casefold() not in originals
        ]
        whitelist = profile.whitelist or []

        def is_safe_email(value: str) -> bool:
            compact = re.sub(r"\s+", "", value).casefold()
            domain = compact.rsplit("@", 1)[-1] if "@" in compact else ""
            if not domain:
                return False
            if domain.split(".", 1)[0] in _OFFICIAL_EMAIL_DOMAIN_LABELS:
                return True
            for allowed_value in [*mapped_outputs, *whitelist]:
                allowed = re.sub(r"\s+", "", allowed_value).casefold()
                if allowed == compact or ("@" not in allowed and allowed == domain):
                    return True
            return False

        safe_email_spans = []
        for pattern in (EMAIL_PATTERN, OCR_EMAIL_PATTERN):
            for match in pattern.finditer(text) if pattern is not OCR_EMAIL_PATTERN or "@" in text else ():
                value = match.groupdict().get("email") or match.group(0)
                if is_safe_email(value):
                    safe_email_spans.append(match.span("email") if "email" in match.groupdict() else match.span())

        identity_terms = {
            term for mapping in profile.mappings.values() for term in mapping if term
        }
        identity_terms.update(getattr(profile, "identity_terms", []) or [])
        word_names = {word.casefold() for word in profile.word_names}
        for url in re.findall(r"(?i)\b(?:https?|mailto|file):[^\s)>\]\"'\u241e]+", text):
            joined = re.sub(r"[\W_]", "", url).casefold()
            if any(len(t.split()) > 1 and re.sub(r"[\W_]", "", t).casefold() in joined for t in identity_terms):
                return True
        for term in identity_terms:
            if not term or re.fullmatch(r"\[[A-Z0-9_ -]{1,80}_ANON\]", term, re.IGNORECASE):
                continue
            if _is_fully_whitelisted(term, profile.whitelist or []):
                continue
            for variant in (term, *_spelling_variants(term)):
                for match in _term_pattern(variant).finditer(normalized_text):
                    if any(start <= match.start() and match.end() <= end for start, end in safe_email_spans):
                        continue
                    if _is_everyday_word(match, term, profile):
                        continue
                    # Ein wortgleicher Name in Kleinschreibung ist das Wort ("wir warten lange"); auch in
                    # entkodierten Fassungen und Linkzielen zaehlt dort nur der volle Name.
                    if term.casefold() in word_names and (match.group(0)[:1].islower() or not _names_a_person(match)):
                        continue
                    return True

        def is_safe_value(value: str, kind: str) -> bool:
            if not value or re.fullmatch(r"\[[A-Z0-9_ -]{1,80}_ANON\]", value.strip(), re.IGNORECASE):
                return True
            if kind in ("email", "ocr_email"):
                return is_safe_email(value)
            allowed = [*mapped_outputs, *whitelist]
            if kind == "phone":
                normalize = lambda item: re.sub(r"\D", "", item)
            elif kind in ("email", "ocr_email"):
                normalize = lambda item: re.sub(r"\s+", "", item).casefold()
            else:
                normalize = lambda item: re.sub(r"[^A-Z0-9]", "", item.upper())
            candidate = normalize(value)
            return bool(candidate and any(candidate == normalize(item) for item in allowed))

        hard_matches: List[Tuple[str, str]] = []
        # Dieselbe Entscheidung wie im Scan: "info@schule-nord.de" bleibt dort stehen und darf hier nicht sperren.
        hard_matches.extend((value, "email") for value in _find_sensitive_emails(
            text, profile.mappings.get("names", {}), whitelist))
        for match in OCR_EMAIL_PATTERN.finditer(text) if "@" in text else ():
            if re.search(r"\s", match.group("email")):
                hard_matches.append((match.group("email"), "ocr_email"))
        # "030 1234567 / 0171 7654321" aus zwei Ersatznummern liest PHONE_PATTERN als eine unbekannte Nummer.
        # Ersatznummern sind geprüfte Ausgaben; ohne Ziffer davor oder danach, damit keine echte Nummer mitverschwindet.
        phone_text = text
        fakes = (value for value in profile.mappings.get("phones", {}).values()
                 if value and re.sub(r"\s+", "", value).casefold() not in originals)
        for fake in sorted(fakes, key=len, reverse=True):
            phone_text = re.sub(rf"(?<![\d+]){re.escape(fake)}(?!\d)", lambda m: " " * len(m.group(0)), phone_text)
        for match in PHONE_PATTERN.finditer(phone_text):
            if len(re.findall(r"\d", match.group(0))) >= 7:
                hard_matches.append((match.group(0), "phone"))
        hard_matches.extend((value, "phone") for value in _labeled_phones(phone_text, min_digits=7))
        # A labelled identifier regex can span a neighboring placeholder and
        # ordinary text (for example "IBAN: [KENNUNG_001] heiratete am
        # [PERSONENDATUM_001]"). Placeholders are already verified outputs;
        # remove them before looking for residual identifier values.
        identifier_text = re.sub(
            r"\[[A-Z0-9_ -]{1,80}_ANON\]", " ", text, flags=re.IGNORECASE
        )
        for regex in (*ID_PATTERNS, OCR_IBAN_PATTERN):
            for match in regex.finditer(identifier_text):
                value = match.groupdict().get("value") or match.group(0)
                if re.search(r"\d", value):
                    hard_matches.append((value, "id"))
        hard_matches.extend((value, "id") for value in _extract_labeled_id_values(identifier_text)
                            if re.search(r"\d", value))

        return any(not is_safe_value(value, kind) for value, kind in hard_matches)

    def _anonymize_filename(self, filepath: Path, profile: AnonymProfile) -> Path:
        """
        Anonymisiert einen Dateinamen, falls er sensible Begriffe enthält.

        Returns:
            Neuer Pfad (umbenannt) oder urspruenglicher Pfad (unveraendert)
        """
        filename = filepath.stem
        suffix = filepath.suffix

        all_replacements = {}
        for category in profile.mappings.values():
            all_replacements.update(category)

        sorted_replacements = sorted(all_replacements.items(), key=lambda x: len(x[0]), reverse=True)

        # _replace_in_filename deckt auch Unterstrich-/Zusammenschreib-Varianten
        # des Namens ab ("Mail_Max_Mustermann.eml" statt "Mail Max Mustermann.eml")
        new_filename, _ = _replace_in_filename(filename, sorted_replacements)
        changed = new_filename != filename

        if changed:
            new_path = filepath.parent / f"{new_filename}{suffix}"
            if new_path.exists():
                # Path.rename ersetzt unter POSIX still; nie eine vorhandene Datei ueberschreiben
                raise FileExistsError(f"Anonymisierter Dateiname existiert bereits: {new_path.name}")
            filepath.rename(new_path)
            return new_path
        return filepath

    def _convert_pdf_to_txt(self, path: Path, profile: AnonymProfile) -> Tuple[bool, int, Optional[Path]]:
        """PDF -> <name>.pdf.txt mit Tarnnamen, wie bei .doc und .msg.

        Geschwärzt stand im Prompt "Frau  berichtete", von "Wend-/linger" blieb "linger" stehen, und Stempel,
        Anmerkungen und Dokumenteigenschaften behielten den Klartext.
        """
        text, count = _apply_replacements(
            self.extract_text_from_file_strict(str(path)), self._sorted_replacements(profile))
        return True, count, self._write_converted_txt(path, text)


# ═══════════════════════════════════════════════════════════════
# De-Anonymisierer
# ═══════════════════════════════════════════════════════════════

def reverse_pairs(mapping: Dict[str, str]) -> List[Tuple[str, str]]:
    """(Tarnwert, Original) für die Rückübersetzung, auch für den nackten Platzhalter.

    Tarnwerte wie "Der Onkel hat [FAMILIENANAMNESE_001_ANON]" oder "8–9 Jahre [ALTER_001_ANON]" enthalten Text um
    den Platzhalter. Ein Modell formuliert um und behält nur den Platzhalter; er steht dann für den Wert allein.
    """
    pairs = []
    for original, tarn in mapping.items():
        pairs.append((tarn, original))
        match = re.search(r"\[[A-Z0-9_]+_ANON\]", tarn)
        if not match or match.group(0) == tarn:
            continue
        before, after = tarn[:match.start()], tarn[match.end():]
        if original.startswith(before) and original.endswith(after):
            pairs.append((match.group(0), original[len(before):len(original) - len(after)]))
        else:  # Alter: vor dem Platzhalter steht die vergröberte Spanne
            pairs += [(match.group(0), original), (tarn.replace(" Jahre [", " Jahren ["), original)]
    return pairs


class DocumentDeanonymizer:
    """
    Stellt anonymisierte Dokumente wieder her.
    Ersetzt Tarnnamen durch echte Namen basierend auf dem Schluessel.
    """

    def deanonymize_file(
        self,
        filepath: str,
        profile: AnonymProfile
    ) -> Tuple[bool, int]:
        """
        De-anonymisiert eine einzelne Datei (umgekehrte Mappings).
        """
        # Umgekehrte Mappings erstellen
        reverse_profile = AnonymProfile(
            client_id=profile.client_id,
            tarnname="",
            fake_geburtsdatum="",
            mappings={}
        )

        for category, mapping in profile.mappings.items():
            reverse_profile.mappings[category] = dict(reverse_pairs(mapping))
            if category == "dates":  # Datumsvarianten mit gleicher Tarnform: Hauptform (erste) gewinnt
                reverse_profile.mappings[category] = {v: k for k, v in reversed(list(mapping.items()))}

        # Anonymizer mit umgekehrten Mappings nutzen
        anon = DocumentAnonymizer()
        return anon._apply_profile_to_file(filepath, reverse_profile)

    def deanonymize_folder(
        self,
        folder: str,
        schluessel_path: str,
        password: str,
        output_folder: str,
        client_id: str = None
    ) -> AnonymResult:
        """
        De-anonymisiert alle Dokumente in einem Ordner.

        Args:
            folder: Anonymisierter Ordner (z.B. klienten/K_0042/)
            schluessel_path: Pfad zur .schluessel.enc Datei (oder None wenn client_id gegeben)
            password: Passwort fuer den Schluessel
            output_folder: Zielordner (z.B. _ready_for_export/Max_Mustermann/)
            client_id: Klienten-ID — wenn angegeben, wird der lokale Schluessel genutzt
        """
        # Schluessel laden
        if client_id and not schluessel_path:
            schluessel_path = str(get_key_path(client_id))
        profile = decrypt_key_file(schluessel_path, password)

        result = AnonymResult()
        src = Path(folder)
        dest = Path(output_folder)
        dest.mkdir(parents=True, exist_ok=True)

        import shutil

        # Dateien kopieren und de-anonymisieren
        # .eml wurde strukturerhaltend anonymisiert -> Rueckweg ueber denselben
        # Codepfad; .msg wurde als .txt exportiert (kein .msg im anonymisierten
        # Ordner, daher hier keine .msg-Abdeckung noetig)
        deanon_suffixes = {".docx", ".txt", ".md", ".eml"}
        copy_only_suffixes = {".pdf"}
        all_suffixes = deanon_suffixes | copy_only_suffixes

        files = [f for f in src.rglob("*")
                 if f.is_file()
                 and not f.name.startswith(".")
                 and f.suffix.lower() in all_suffixes]

        for filepath in files:
            try:
                rel = filepath.relative_to(src)
                dest_file = dest / rel
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(filepath, dest_file)
                result.processed_files += 1

                # PDFs sind geschwärzt — keine De-Anonymisierung moeglich
                if filepath.suffix.lower() in copy_only_suffixes:
                    continue

                success, count = self.deanonymize_file(str(dest_file), profile)
                if success:
                    result.anonymized_files += 1
                    result.replacements_total += count

            except Exception as e:
                result.errors.append(f"{filepath.name}: {e}")

        return result


# ═══════════════════════════════════════════════════════════════
# CLI Interface
# ═══════════════════════════════════════════════════════════════

def main():
    """CLI Einstiegspunkt."""
    import sys

    if len(sys.argv) < 2:
        print("Document Anonymizer Service v1.0.0")
        print()
        print("Usage:")
        print("  python anonymizer_service.py create-profile <name> <geburtsdatum>")
        print("  python anonymizer_service.py anonymize <ordner> <passwort>")
        print("  python anonymizer_service.py deanonymize <ordner> <schluessel> <passwort> <output>")
        print("  python anonymizer_service.py test")
        return

    cmd = sys.argv[1]

    if cmd == "test":
        print("[TEST] Erstelle Testprofil...")
        anon = DocumentAnonymizer()
        profile = anon.create_profile(
            real_name="Max Mustermann",
            geburtsdatum="15.03.2016",
            weitere_namen=["Dr. Meyer", "Frau Schmidt"],
            weitere_daten={"adresse": "Musterstr. 5, 12345 Musterstadt", "telefon": "030 23125005"}
        )
        print(f"  Client-ID: {profile.client_id}")
        print(f"  Tarnname: {profile.tarnname}")
        print(f"  Fake-Geb.: {profile.fake_geburtsdatum}")
        print(f"  Mappings:")
        for cat, mapping in profile.mappings.items():
            print(f"    {cat}:")
            for k, v in mapping.items():
                print(f"      {k} -> {v}")

        # Verschluesselungstest
        if CRYPTO_AVAILABLE:
            test_path = Path("__test_schluessel.enc")
            encrypt_key_file(profile, str(test_path), "testpasswort123")
            print(f"\n  Schluessel gespeichert: {test_path}")

            loaded = decrypt_key_file(str(test_path), "testpasswort123")
            print(f"  Entschluesselt: {loaded.tarnname} (ID: {loaded.client_id})")
            assert loaded.tarnname == profile.tarnname
            assert loaded.mappings == profile.mappings
            print("  [OK] Verschluesselungstest bestanden")

            test_path.unlink()
        else:
            print("\n  [WARN] cryptography nicht installiert, Verschluesselungstest uebersprungen")

        print("\n[OK] Test abgeschlossen")

    else:
        print(f"Unbekannter Befehl: {cmd}")
        print("Nutze 'test' fuer einen Selbsttest")


if __name__ == "__main__":
    main()
