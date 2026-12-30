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
Report Workflow Service
========================

Vereinheitlichter Workflow fuer Foerderberichte:
  1. Dateien importieren
  2. Temporaeres Anonymisierungsprofil erstellen
  3. Dokumente anonymisieren und in data_ano/ sortieren
  4. Prompt mit Wissensdatenbank-Kontext generieren
  5. Word-Dokument generieren und de-anonymisieren nach output_berichte/
  6. Cleanup - alle temporaeren Daten loeschen

Ordner-Mapping (Pipeline-Orchestrator verwaltet die neuen Namen):
  data_roh/       (frueher: data/)      - Rohdaten vom Benutzer
  data_ano/       (frueher: bundles/)   - Anonymisierte Dokumente
  output_berichte/ (frueher: output/)    - Fertige Berichte

KEIN permanentes Speichern von Profilen mehr!
Jeder Durchlauf startet frisch.

Version: 1.0.0
Erstellt: 2026-02-01
"""

import json
import logging
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Dict, List, Optional, Tuple
import secrets

SAFE_IMPORT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,127}$")


def _safe_import_name(path: Path) -> str:
    name = path.name
    if name in {"", ".", ".."} or not SAFE_IMPORT_NAME_RE.fullmatch(name):
        raise ValueError("Ungueltiger Import-Dateiname")
    return name

# Lokale Imports - mit Fallback für CLI-Ausführung
try:
    from . import anonymizer_service as _anon
    from .anonymizer_service import (
        DocumentAnonymizer,
        DocumentDeanonymizer,
        ArtifactCleanupError,
        claim_output_name,
        copy_exclusive,
        discard_own_artifacts,
        ensure_disjoint_roots,
        AnonymProfile,
        _generate_relative_tarnname,
        _generate_tarnname,
        _detect_gender,
        _generate_fake_date_same_age,
        _generate_fake_phone,
        _generate_fake_email,
        _generate_fake_address,
        _apply_replacements,
        _date_variant_pairs,
        TARN_VORNAMEN,
        TARN_VORNAMEN_M,
        TARN_VORNAMEN_W,
        TARN_NACHNAMEN
    )
    from .document_pipeline import (
        extraction_failed,
        not_considered,
        DocumentPipeline as DocumentCollector,
        DocumentCategory,
        TextBundle,
        CollectorResult
    )
    from .word_template_service import WordTemplateService
except ImportError:
    # CLI-Modus: Absoluter Import aus dem gleichen Ordner
    import sys
    _this_dir = Path(__file__).parent.resolve()
    if str(_this_dir) not in sys.path:
        sys.path.insert(0, str(_this_dir))
    # Auch BACH root fuer andere imports
    _bach_root = _this_dir.parent.parent.parent.parent
    if str(_bach_root / "system") not in sys.path:
        sys.path.insert(0, str(_bach_root / "system"))

    import anonymizer_service as _anon
    from anonymizer_service import (
        DocumentAnonymizer,
        DocumentDeanonymizer,
        ArtifactCleanupError,
        claim_output_name,
        copy_exclusive,
        discard_own_artifacts,
        ensure_disjoint_roots,
        AnonymProfile,
        _generate_relative_tarnname,
        _generate_tarnname,
        _detect_gender,
        _generate_fake_date_same_age,
        _generate_fake_phone,
        _generate_fake_email,
        _generate_fake_address,
        _apply_replacements,
        _date_variant_pairs,
        TARN_VORNAMEN,
        TARN_VORNAMEN_M,
        TARN_VORNAMEN_W,
        TARN_NACHNAMEN
    )
    from document_pipeline import (
        extraction_failed,
        not_considered,
        DocumentPipeline as DocumentCollector,
        DocumentCategory,
        TextBundle,
        CollectorResult
    )
    from word_template_service import WordTemplateService


# ═══════════════════════════════════════════════════════════════
# Package import: bach_paths.py (Single Source of Truth)
# ═══════════════════════════════════════════════════════════════
# Der System-Root ist der Paket-Importpfad. Das direkte Voranstellen von
# system/hub würde Standardbibliotheksmodule wie ``email`` überschatten.
try:
    from hub.bach_paths import get_path, BACH_ROOT
    _USE_BACH_PATHS = True
except ImportError:
    _USE_BACH_PATHS = False


# ═══════════════════════════════════════════════════════════════
# Konfiguration
# ═══════════════════════════════════════════════════════════════

# Basis-Pfade - aus bach_paths.py oder Fallback
if _USE_BACH_PATHS:
    BACH_BASE = BACH_ROOT
    BERICHTE_BASE = get_path("berichte")
    TEMPLATE_PATH = get_path("bericht_template")
    WISSENSDATENBANK = get_path("wissensdatenbank")
else:
    # Fallback: Dynamisch ermitteln
    _SERVICE_DIR = Path(__file__).resolve().parent
    BACH_BASE = _SERVICE_DIR.parent.parent.parent.parent
    BERICHTE_BASE = BACH_BASE / "user" / "documents" / "foerderplaner" / "Berichte"
    TEMPLATE_PATH = BACH_BASE / "system" / "skills" / "_templates" / "bericht_template_universal.docx"
    WISSENSDATENBANK = Path.home() / "OneDrive" / "Dokumente" / "_Wissensdatenbank"

ICF_REF_PATH = BACH_BASE / "system" / "agents" / "_experts" / "foerderplaner" / "Kontext" / "ICF-Checker_Tabelle.docx"

# Whitelist: Diese generischen Behoerdenbegriffe werden NICHT anonymisiert
DEFAULT_WHITELIST = [
    "YOUR_NAME",  # User-specific: add names to preserve here
    "Landratsamt", "Jugendamt", "Sozialamt",
]


def _template_path() -> Path:
    """Vorlage: Umgebungsvariable FOERDERBERICHT_TEMPLATE (private Bindung) vor Standardpfad."""
    override = os.environ.get("FOERDERBERICHT_TEMPLATE", "").strip()
    return Path(override) if override else TEMPLATE_PATH


def _generator_path() -> Path:
    override = os.environ.get("FOERDERBERICHT_GENERATOR", "").strip()
    return Path(override) if override else (
        BACH_BASE / "system" / "agents" / "_experts" / "report_generator" / "generator.py"
    )


def _report_text(value) -> str:
    """JSON-Wert als lesbarer Text: Ja/Nein, leere Felder weglassen, Eintraege getrennt."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Ja" if value else "Nein"
    if isinstance(value, dict):
        return "\n".join(
            f"{k}: {_report_text(v)}" for k, v in value.items() if v not in ("", None, [], {})
        )
    if isinstance(value, list):
        sep = "\n\n" if any(isinstance(v, dict) for v in value) else "\n"
        return sep.join(t for t in (_report_text(v) for v in value) if t)
    return str(value)


def _flatten_report(data: Dict, owners: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Berichts-JSON -> {{PLATZHALTER}}-Werte: Blattname und voller Pfad, GROSS, nur Text.

    owners (optional) merkt je Platzhalter den Schluessel der obersten Ebene.
    """
    out: Dict[str, str] = {}

    def walk(value, path, top):
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, path + [str(key).upper()], top or str(key))
        elif path:
            text = _report_text(value)
            for name in ("_".join(path), path[-1]):
                if name not in out:
                    out[name] = text
                    if owners is not None:
                        owners[name] = top

    walk(data, [], None)
    return out


_STAMM_FIELDS = {
    "NAME": "name", "GEBURTSDATUM": "geburtsdatum", "SACHBEARBEITER": "sachbearbeiter",
    "KOSTENZUSAGE_ENDE": "kostenzusage_ende", "WEITERBEWILLIGUNG_AB": "weiterbewilligung_ab",
    "FOERDERUNGSBEGINN": "foerderungsbeginn", "THERAPEUT_EINZEL": "therapeut_einzel",
    "THERAPEUT_GRUPPE": "therapeut_gruppe", "KOPIE_AN": "kopie_an",
    "Zeichen Amtschreiben": "zeichen_amt", "AMT_ADRESSE": "amt_adresse", "LANDKREIS": "landkreis",
}
_BEREICH_FIELDS = {
    "BEREICH_MOBILITAET": "mobilitaet", "BEREICH_SELBSTVERSORGUNG": "selbstversorgung",
    "BEREICH_HAUSHALT": "haushalt", "BEREICH_LEBENSBEREICHE": "lebensbereiche",
    "BEREICH_GESELLSCHAFT_FREIZEIT": "gesellschaft_freizeit",
}
_UMWELT_FIELDS = {
    "UMWELT_WAHRNEHMUNG": "wahrnehmung", "UMWELT_KOMMUNIKATION": "kommunikation",
    "UMWELT_KOGNITION_MOTORIK": "kognition_motorik", "UMWELT_MEDIZINISCHES": "medizinisches",
}


def _area_text(value) -> str:
    """Text eines Bereichs/Umweltfaktors: nur aktive (Flag-Format) bzw. gefuellte Codes (flaches Format)."""
    if not isinstance(value, dict):
        return str(value or "")
    if value.get("aktiv"):
        return str(value.get("text") or "")
    codes = [v for k, v in value.items() if k not in ("aktiv", "text") and isinstance(v, str) and v.strip()]
    return "\n\n".join(codes)


def _diagnosis_line(diag) -> str:
    if not isinstance(diag, dict):
        return str(diag)
    line = f"{diag.get('icd_code', '')} {diag.get('bezeichnung', '')}".strip()
    extras = [x for x in (f"Diagnose {diag['diagnostiker']}" if diag.get("diagnostiker") else "", diag.get("datum", "")) if x]
    return line + (f" ({', '.join(extras)})" if extras else "")


_OPTIONAL_FIELDS = {"THERAPEUT_GRUPPE", "KOPIE_AN", "SONSTIGE_EMPFEHLUNG", *_BEREICH_FIELDS, *_UMWELT_FIELDS}
# Ohne Angabe bleiben diese Felder leer, statt "Weiterbewilligung" zu raten (Warnung meldet die Luecke)
_NO_DEFAULT_FIELDS = ("Empfehlung", "Weiterbewilligung oder Beendigung")


def _as_bool(value) -> Optional[bool]:
    """verlaengerung: bool oder gaengige Textform (ja/nein/true/false/...); sonst None."""
    if isinstance(value, bool):
        return value
    text = str(value if value is not None else "").strip().lower()
    if text in ("ja", "true", "1", "weiterbewilligung", "verlaengerung", "verlängerung"):
        return True
    if text in ("nein", "false", "0", "beendigung"):
        return False
    return None


def _schema_fields(data: Dict) -> Dict[str, Tuple[Optional[str], str]]:
    """Platzhalter der Foerderbericht-Vorlage aus dem schema-foermigen JSON.

    Wert None = Feld fehlt in den Daten (anders als bewusst leer). Nur wenn 'stammdaten' vorhanden ist.
    """
    stamm = data.get("stammdaten")
    if not isinstance(stamm, dict):
        return {}
    out: Dict[str, Tuple[Optional[str], str]] = {}

    def put(name, top, present, value):
        # Pflichtfeld leer = Luecke (Warnung), optionale Felder duerfen leer sein
        filled = present and (name in _OPTIONAL_FIELDS or bool(value.strip()))
        out[name] = (value if filled else None, top)

    for name, key in _STAMM_FIELDS.items():
        put(name, "stammdaten", key in stamm, _report_text(stamm.get(key)))
    put("DIAGNOSE_1", "stammdaten", "diagnosen" in stamm,
        "\n".join(_diagnosis_line(d) for d in stamm.get("diagnosen") or []))
    empf = data.get("empfehlung") if isinstance(data.get("empfehlung"), dict) else {}
    cont_key = "verlaengerung" if "verlaengerung" in empf else "verlängerung"
    decision = _as_bool(empf.get(cont_key))
    put("Empfehlung", "empfehlung", decision is not None, "die Weiterbewilligung" if decision else "die Beendigung")
    put("Weiterbewilligung oder Beendigung", "empfehlung", decision is not None,
        "Weiterbewilligung" if decision else "Beendigung")
    put("UMFANG", "empfehlung", "umfang" in empf, _report_text(empf.get("umfang")))
    put("SONSTIGE_EMPFEHLUNG", "empfehlung", "sonstige_empfehlung" in empf,
        _report_text(empf.get("sonstige_empfehlung")))
    abschluss = data.get("abschluss") if isinstance(data.get("abschluss"), dict) else {}
    for name in ("AKTUELLE_ENTWICKLUNGEN", "BEDINGUNGSMODELL"):
        put(name, "abschluss", name.lower() in abschluss, _report_text(abschluss.get(name.lower())))
    put("BESONDERE_FAEHIGKEITEN", "besondere_faehigkeiten", "besondere_faehigkeiten" in data,
        _report_text(data.get("besondere_faehigkeiten")))
    for fields, top in ((_BEREICH_FIELDS, "bereiche"), (_UMWELT_FIELDS, "umweltfaktoren")):
        group = data.get(top) if isinstance(data.get(top), dict) else {}
        for name, key in fields.items():
            put(name, top, key in group, _area_text(group.get(key)))
    return out


def _report_markdown(data: Dict) -> str:
    """Berichts-JSON als lesbarer Markdown-Text (Abschnitt je Schluessel der obersten Ebene)."""
    return "\n\n".join(
        f"## {str(key).replace('_', ' ').title()}\n\n{_report_text(value)}"
        for key, value in data.items()
    )


_PLACEHOLDER_RE = re.compile(r"\{\{([^}]+)\}\}")


def _doc_placeholders(doc) -> set:
    """Alle {{NAME}}-Platzhalter in Absaetzen und Tabellen (Kopf-/Fusszeilen bewusst nicht)."""
    paragraphs = list(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                paragraphs.extend(cell.paragraphs)
    return {m.strip() for p in paragraphs for m in _PLACEHOLDER_RE.findall(p.text)}


# ═══════════════════════════════════════════════════════════════
# Datenklassen
# ═══════════════════════════════════════════════════════════════

class PromptPrivacyError(ValueError):
    """Datenschutz-Sperre: Der Cloud-Prompt wird nicht gebaut.

    ``code`` ist maschinenlesbar (identity_terms_in_prompt, ner_unavailable, runtime_stale, runtime_unverified,
    document_scan_missing, profile_missing, birth_date_invalid); Meldung und Code enthalten nie Werte des Falls (sie landen in
    GUI-Antworten).
    """

    def __init__(self, message: str, code: str = "identity_terms_in_prompt"):
        super().__init__(message)
        self.code = code


def require_runtime_identity() -> None:
    """Cloud-Modus nur mit Code auf dem kanonischen Stand (fail-closed bei veraltetem Spiegel).

    Ein veralteter gitloser Spiegel kann die neueren Sperren (NER, Kennungen) gar nicht kennen
    (T-20261111-107529991). ``stale`` sperrt; ``unverified`` nur bei bekanntem Spiegel (Pointer), sonst
    (Release ohne Klon) und bei ``checkout`` bleibt es offen, siehe report_runtime_identity.
    """
    try:
        from . import report_runtime_identity as _identity
    except ImportError:  # CLI-Modus, wie die Imports oben
        import report_runtime_identity as _identity
    ident = _identity.runtime_identity()
    if ident["status"] == "unverified" and ident.get("has_pointer"):
        raise PromptPrivacyError(
            "Cloud-Modus verweigert: Der ausgefuehrte Berichtscode ist ein bekannter gitloser Spiegel, sein Stand "
            "liess sich aber nicht gegen den kanonischen Klon pruefen (Klon fehlt, Git- oder Lesefehler). "
            "BACH_CANONICAL_CLONE auf den Klon setzen oder den Spiegel mit repo_mirror.py --apply nachziehen "
            "(Pruefung: python report_runtime_identity.py). Es wurde nichts gesendet.",
            code="runtime_unverified",
        )
    if ident["status"] == "stale":
        raise PromptPrivacyError(
            f"Cloud-Modus verweigert: Der ausgefuehrte Berichtscode weicht vom kanonischen Stand ab "
            f"({len(ident['differing'])} Datei(en), Spiegel-Commit {ident['source_commit'][:9] or '?'}, kanonisch "
            f"{ident['canonical_commit'][:9] or '?'}). Spiegel mit repo_mirror.py --apply nachziehen und den Prozess "
            "neu starten (Pruefung: python report_runtime_identity.py). Es wurde nichts gesendet.",
            code="runtime_stale",
        )


def require_cloud_ner() -> None:
    """Cloud-Modus nur mit vollstaendiger Namenserkennung (fail-closed).

    Ohne spaCy/NER-Modelle blieben Namen Dritter, Strassen und Orte im Freitext stehen.
    Prueft zuerst die Laufzeit-Identitaet: alle Cloud-Wege laufen hier durch.
    """
    require_runtime_identity()
    ready, reason = _anon.ner_ready()
    if not ready:
        raise PromptPrivacyError(
            f"Cloud-Modus verweigert: Namenserkennung unvollstaendig ({reason}). "
            "spaCy mit " + " und ".join(_anon.NER_MODELS)
            + " installieren oder Modus 'lokal' nutzen. Es wurde nichts gesendet.",
            code="ner_unavailable",
        )


def require_birth_date(value) -> str:
    """Geburtsdatum fuer den Cloud-Weg in der Hauptform TT.MM.JJJJ (R7-F1, fail-closed).

    Jede gaengige Eingabeform wird gelesen (3.7.14, 2014-07-03, 3. Juli 2014, ...). Fehlt das Datum oder
    ist es nicht lesbar, gibt es keinen Platzhalter: Sonst bliebe das echte Datum der Akte im Prompt.
    """
    normalized = _anon.normalize_date(value)
    if not normalized:
        raise PromptPrivacyError(
            "Datenschutz-Sperre: Das Geburtsdatum fehlt oder ist nicht lesbar (z. B. TT.MM.JJJJ). Ohne es "
            "bliebe das echte Datum der Akte im Cloud-Prompt stehen. Geburtsdatum angeben oder Modus 'lokal' "
            "nutzen. Es wurde nichts gesendet.",
            code="birth_date_invalid",
        )
    return normalized


def _fold(text: str) -> str:
    """Vergleichsform der Sperre: Gross/klein, Umlaut/ae/ohne Punkte, zerlegte Zeichen und "_" gleich."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return text.replace("ae", "a").replace("oe", "o").replace("ue", "u").replace("_", " ")


def _assert_no_identity_terms(terms, *parts, birth_date: str = "", case_parts=(), allowed=()) -> None:
    """Sperrt, wenn eine Kennung des Falls in den Teilen steht (fail-closed: Falschtreffer brechen nur ab).

    Verglichen wird in der Vergleichsform (_fold), mit Beugungsendungen ("Muellers", "Muellerin") und
    "_" als Trenner (R6-1/R6-3); das Geburtsdatum zusaetzlich in jeder Schreibweise (R6-2).
    In den Fallteilen (`case_parts`: Akte, Zusatzanweisungen) zusaetzlich (R7-F2/F3): Namensteile ab
    5 Buchstaben als Wortanfang ("Berghoferhaus") und Telefon-/Konto-/Kennnummern nach Muster.
    `allowed` (Tarnwerte, Whitelist) sperrt nie; so loest die Whitelist einen Falschtreffer ("Ernstfall").
    Das gilt auch fuer Teile davon: der Ort "Talheim" in der freigegebenen Domain "landkreis-talheim.de".
    Die Meldung nennt bewusst keinen Wert (sie landet in Logs und GUI-Antworten).
    """
    text = "\n".join(p or "" for p in parts)
    case_text = "\n".join(p or "" for p in case_parts)
    keys = sorted({_fold(t) for t in terms if t and t.strip()}, key=len, reverse=True)
    hits = set()
    # "Die Mutter von Ben leidet an [FAMILIENANAMNESE_001_ANON]" enthaelt den echten Namen und erlaubt nichts.
    allowed = [a for a in allowed if a and a.strip() and "_ANON]" not in a]
    allowed_folded = {_fold(a).strip() for value in allowed for a in (value, *value.split())}
    allowed_values = sorted({_fold(a).strip() for a in allowed}, key=len, reverse=True)
    allowed_pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, allowed_values)) + r")(?!\w)"
                                 if allowed_values else r"(?!)")

    def find(pattern, value):
        value = _fold(_anon.PLACEHOLDER_PATTERN.sub(" ", value))  # "ALTER" im Platzhalter ist kein Name
        spans = [m.span() for m in allowed_pattern.finditer(value)]
        return {m.group(0) for m in pattern.finditer(value)
                if not any(start <= m.start() and m.end() <= end for start, end in spans)}

    # Namen mit zwei Buchstaben zuletzt und ohne die Stellen, an denen sie nur ein Wort sind ("an", "li.").
    short = [t.strip() for t in terms if t and len(t.strip()) <= 2]
    reduced = text
    for term in short:
        reduced = _anon._without_short_words(reduced, term)
    for group, value in (([k for k in keys if len(k) > 2], text), ([k for k in keys if len(k) <= 2], reduced)):
        if group:
            hits |= find(re.compile(
                r"(?<!\w)(?:" + "|".join(_anon.not_inside_range(k) + re.escape(k) for k in group) + r")"
                + _anon.INFLECTION_SUFFIX + r"?(?!\w)"), value)
    stems = [k for k in keys if len(k) >= 5 and k.isalpha()]
    if stems and case_text:
        prefix = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, stems)) + r")\w*")
        hits |= find(prefix, case_text)
    hits |= {m.group(0).strip() for regex in _anon.CASE_NUMBER_PATTERNS for m in regex.finditer(case_text)}
    hits = {h for h in hits if _fold(h).strip() not in allowed_folded}
    dates = _anon.date_pattern(birth_date) if birth_date else None
    if dates:
        hits |= {m.group(0) for m in dates.finditer(unicodedata.normalize("NFC", text))}
    if hits:
        raise PromptPrivacyError(
            f"Datenschutz-Sperre: {len(hits)} Kennung(en) des Falls stuenden noch im Cloud-Prompt "
            "(z. B. andere Schreibweise, Wortteil, unerkannte Telefon-, Konto- oder Mail-Angabe). Es wurde "
            "nichts gesendet. Begriffsliste (oder bei Falschtreffern die Whitelist) ergaenzen oder Modus "
            "'lokal' nutzen."
        )


def _restore_original_values(text: str, mappings: Dict[str, str]) -> str:
    """Replace only source matches, never reprocess restored original identities."""
    pairs = sorted(((key, value) for key, value in mappings.items() if key), key=lambda pair: (-len(pair[0]), pair[0]))
    return _apply_replacements(text, pairs)[0]


@dataclass
class TempAnonymProfile:
    """
    Temporaeres Anonymisierungsprofil.

    Wird NICHT persistent gespeichert - existiert nur waehrend
    des Workflow-Durchlaufs im Speicher.
    """
    tarnname: str
    fake_geburtsdatum: str
    mappings: Dict[str, Dict[str, str]]
    original_name: str = ""
    _temp_dir: Optional[Path] = None
    created: str = field(default_factory=lambda: datetime.now().isoformat())
    whitelist: list[str] = field(default_factory=list)
    # Sichere Kennungen des Falls (Name, Eltern, Geburtsdatum + Schreibweisen, Adresse, Begriffsliste,
    # gefundene Telefon/Mail): duerfen in keiner Schreibweise im Cloud-Prompt stehen (Datenschutz-Sperre).
    identity_terms: list[str] = field(default_factory=list)
    # Akte mit Namenserkennung gescannt (Telefon, Mail, Adressen, Namen Dritter): Pflicht fuer Cloud.
    document_scanned: bool = False

    def get_all_mappings(self) -> Dict[str, str]:
        """Flache Map aller Ersetzungen (Original -> Tarn)."""
        result = {}
        for category in self.mappings.values():
            result.update(category)
        return result

    def get_reverse_mappings(self) -> Dict[str, str]:
        """
        Umgekehrte Map (Tarn -> Original) fuer De-Anonymisierung.

        WICHTIG: Mehrere Originalwerte koennen auf denselben Tarn-Wert
        abbilden (z.B. voller mehrteiliger Name UND jedes einzelne Wort ->
        derselbe Fake-Vorname, siehe create_temp_profile). Bei blindem
        Ueberschreiben gewinnt zufaellig der ZULETZT eingefuegte (oft ein
        einzelnes Wort statt des vollstaendigen Namens) -- deshalb wird hier
        bei Kollision immer der LAENGSTE (vollstaendigste) Originalwert
        bevorzugt.
        """
        result = {}
        for category in self.mappings.values():
            for tarn, original in _anon.reverse_pairs(category):
                if tarn not in result or len(original) > len(result[tarn]):
                    result[tarn] = original
        return result

    def cleanup(self):
        """Loescht temporaere Daten."""
        if self._temp_dir and self._temp_dir.exists():
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None

    def to_anonym_profile(self) -> AnonymProfile:
        """Konvertiert zu AnonymProfile fuer bestehende Services."""
        return AnonymProfile(
            client_id=f"TEMP_{secrets.token_hex(4)}",
            tarnname=self.tarnname,
            fake_geburtsdatum=self.fake_geburtsdatum,
            mappings=self.mappings,
            created=self.created,
            whitelist=self.whitelist,
            identity_terms=self.identity_terms,
            # Hier gibt es keine Schluesseldatei, die neu gespeichert werden muesste: Die Zuordnungen sind
            # dasselbe dict wie im Sitzungsprofil und wachsen dort mit.
            key_unsaved=True,
        )


@dataclass
class WorkflowSession:
    """Session-Status fuer einen Workflow-Durchlauf."""
    session_id: str
    status: str = "initialized"  # initialized, importing, anonymizing, generating, completed, error
    profile: Optional[TempAnonymProfile] = None
    input_files: List[Path] = field(default_factory=list)
    bundle: Optional[TextBundle] = None
    output_path: Optional[Path] = None
    error_message: str = ""
    warnings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)  # verarbeitet, aber bitte pruefen; zaehlt nicht als ausgelassen
    created: str = field(default_factory=lambda: datetime.now().isoformat())
    anonymized: bool = False  # data_ano/ in dieser Session mit diesem Profil erzeugt
    workspace: Optional[tempfile.TemporaryDirectory] = field(default=None, repr=False)
    owner_device_id: Optional[int] = field(default=None, repr=False)
    last_activity: float = field(default_factory=monotonic, repr=False)

    def to_dict(self) -> dict:
        """Serialisiert Session fuer API-Response."""
        return {
            "session_id": self.session_id,
            "status": self.status,
            "tarnname": self.profile.tarnname if self.profile else None,
            "input_files_count": len(self.input_files),
            "output_path": str(self.output_path) if self.output_path else None,
            "error": self.error_message or None,
            "warnings": list(self.warnings),
            "created": self.created
        }


# ═══════════════════════════════════════════════════════════════
# Report Workflow Service
# ═══════════════════════════════════════════════════════════════

_MANUAL_TITLES = ("Frau", "Herr", "Dr.", "Prof.", "Frau Dr.", "Herr Dr.", "Frau Prof.", "Herr Prof.")


_STREET_TYPES = ("straße", "strasse", "str.", "str", "weg", "gasse", "platz", "allee", "ring", "pfad")


def _street_name_pairs(street: str) -> List[Tuple[str, str]]:
    """(echter, Tarn-)Strassenname ohne Hausnummer (R7-F4): "Lindenweg 12a" -> Lindenweg, Lindenstr.,
    Lindenstraße, ... Je Strassentyp ein eigener Tarnname ("Tarnweg", "Tarnstr."), damit die
    Rueckuebersetzung eindeutig bleibt. Ohne erkennbaren Typ ("Am Bach") nur der Name selbst."""
    name = re.sub(r"(?i)\s*(?:nr\.?\s*)?\d+\s*[a-z]?\s*$", "", street or "").strip()
    match = re.fullmatch(r"(?P<stem>.{3,}?)(?P<type>(?i:" + "|".join(map(re.escape, _STREET_TYPES)) + "))", name)
    if not match:
        return [(name, "Tarnweg")] if len(name) >= 4 else []
    case = str.capitalize if match["type"][0].isupper() else str
    return [(match["stem"] + case(t), "Tarn" + t) for t in _STREET_TYPES]


def _expand_manual_terms(terms, whitelist):
    """Manuelle Begriffsliste -> [(Schreibweise, Platzhalter)], laengste zuerst gleichrangig.

    - jeder Begriff und jede Variante bekommt einen eigenen Platzhalter BEGRIFF_nn (ohne Klammern: die Rueckuebersetzung arbeitet mit Wortgrenzen)
    - Namen (1-3 grossgeschriebene Woerter ohne Ziffern) zusaetzlich mit Anrede (Frau/Herr/Dr./Prof.)
    - zweiteilige Namen mit bekanntem Vornamen zusaetzlich einzeln (Vor- und Nachname)
    - jeweils auch GROSSgeschrieben (Ueberschriften)
    """
    try:
        from .anonymizer_service import DEUTSCHE_VORNAMEN_M, DEUTSCHE_VORNAMEN_W
    except ImportError:  # CLI-Modus ohne Paketkontext
        from anonymizer_service import DEUTSCHE_VORNAMEN_M, DEUTSCHE_VORNAMEN_W
    out, seen = [], set()

    def add(form):
        form = form.strip()
        if not form or form in seen or form in whitelist:
            return
        seen.add(form)
        out.append((form, f"BEGRIFF_{len(out) + 1:02d}"))
        up = form.upper()
        if up != form and up not in seen and up not in whitelist:
            seen.add(up)
            out.append((up, out[-1][1]))  # gleicher Platzhalter wie die Normalform

    for term in terms or []:
        term = (term or "").strip()
        if not term:
            continue
        add(term)
        words = term.split()
        is_name = (
            1 <= len(words) <= 3
            and not any(ch.isdigit() for ch in term)
            and all(w[:1].isupper() for w in words)
        )
        if not is_name:
            continue
        for title in _MANUAL_TITLES:
            add(f"{title} {term}")
        if len(words) == 2 and (
            words[0].lower() in DEUTSCHE_VORNAMEN_M or words[0].lower() in DEUTSCHE_VORNAMEN_W
        ):
            for w in words:
                add(w)
                for title in ("Frau", "Herr", "Dr."):
                    add(f"{title} {w}")
    return out


class ReportWorkflowService:
    """
    Vereinheitlichter Workflow fuer Foerderberichte.

    Workflow:
        1. start_session() - Neue Session starten
        2. import_files() - Dateien nach data_roh/ kopieren
        3. create_cloud_profile() - Temporaeres Profil (NER-Pflicht, Scan der Akte)
        4. anonymize_to_bundles() - Dateien anonymisieren nach data_ano/
        5. generate_prompt() - Prompt mit Wissensdatenbank
        6. generate_report() - Word-Dokument erstellen nach output_berichte/
        7. cleanup() - Alles aufräumen

    Usage:
        service = ReportWorkflowService()
        session = service.start_session()
        service.import_files(session, [Path("dokument.docx")])
        service.create_cloud_profile(session, "Max Mustermann", "15.03.2016")
        service.anonymize_to_bundles(session)
        prompt = service.generate_prompt(session)  # PromptPrivacyError = Sperre, nichts gesendet
        # ... LLM aufrufen ...
        service.generate_report(session, llm_response)
        service.cleanup(session)
    """

    WEB_SESSION_IDLE_SECONDS = 2 * 60 * 60

    def __init__(self, base_path: Optional[Path] = None):
        """
        Args:
            base_path: Basis-Ordner fuer Berichte (Default: user/foerderplaner/Berichte)
        """
        self.base_path = base_path or BERICHTE_BASE
        self._ensure_folder_structure()
        self._sessions: Dict[str, WorkflowSession] = {}
        self._used_tarnnames: set = set()

    def _get_icf_reference(self) -> str:
        """
        Gibt die vollstaendige Liste aller gueltigen ICF-Codes zurueck.
        Nutzt dieselbe Quelle wie der Generator (build_icf_reference),
        damit Prompt und Validierung identische Code-Listen verwenden.
        """
        try:
            import importlib.util
            generator_path = _generator_path()
            spec = importlib.util.spec_from_file_location(
                "report_generator_ref", str(generator_path)
            )
            generator_mod = importlib.util.module_from_spec(spec)
            gen_dir = str(generator_path.parent)
            if gen_dir not in sys.path:
                sys.path.insert(0, gen_dir)
            spec.loader.exec_module(generator_mod)
            return generator_mod.build_icf_reference()
        except Exception as e:
            print(f"[WARN] Konnte build_icf_reference nicht importieren: {e}")

        # Vollstaendige Fallback-Liste (identisch mit generator.py)
        return """=== GUELTIGE ICF-CODES (NUR DIESE VERWENDEN!) ===
ACHTUNG: Verwende AUSSCHLIESSLICH die folgenden Codes.
Andere Codes wie D1, D2, D3, D7, D240, D7103, D880 etc. existieren NICHT!

Lernen und Wissensanwendung:
  D1310: Symbolspiel  D1314: So-tun-als-ob-Spiel
  D1630: Rollenspiele/Theory of Mind  D1370: Groesse/Form/Menge
  D1371: Klassifizieren  D1631: Logische Zusammenhaenge
  D1632: Ursache-Wirkung  D160: Aufmerksamkeit umlenken
  D161: Aufmerksamkeit aufrechterhalten  D177: Auswahl treffen
  D135: Wiederholen  D1330: Woerter sprechen
  D1331: Einfache Saetze  D1332: Komplexe Saetze
  D1402: Woerter verstehen  D1400: Buchstaben erkennen
  D1401: Buchstaben aussprechen  D1450: Handmotorik
  D1451: Morphem-Graphem  D1452: Woerter schreiben
  D1660: Lesestrategien  D1661: Lesen

Allgemeine Aufgaben:
  D210: Einzelaufgabe  D220: Mehrfachaufgaben
  D230: Tagesroutine  D250: Verhaltensregulation

Kommunikation:
  D331: Lautieren  D310: Sprache verstehen
  D330: Sprechen  D315: Nonverbal verstehen
  D335: Nonverbal senden  D3350: Koerpersprache
  D3351: Zeichen/Symbole  D3352: Piktogramme
  D350: Konversation  D3500-D3504: Unterhaltung
  D3600: Kommunikationsgeraete

Interpersonelle Interaktionen:
  D7100: Respekt  D7101: Anerkennung
  D7102: Toleranz  D7104: Soziale Zeichen
  D7105: Naehe/Distanz  D7106: Vertrautheit
  D7200: Beziehungen fuehren  D7201: Trennung
  D7202: Emotionsregulation  D7203: Soziale Regeln
  D7204: Sozialer Abstand  D730: Fremde
  D740: Formelle Beziehungen  D7500: Freundschaften
  D7501: Nachbarn  D7502: Bekannte
  D7503: Gleichaltrige  D760: Familie  D770: Sexualitaet"""

    def _ensure_folder_structure(self):
        """Erstellt die Ordnerstruktur falls nicht vorhanden."""
        # Pipeline-Ordnerstruktur (v3 -- nur 4 Ordner + README)
        (self.base_path / "data_roh").mkdir(parents=True, exist_ok=True)
        (self.base_path / "data_ano").mkdir(parents=True, exist_ok=True)
        (self.base_path / "data_bundled").mkdir(parents=True, exist_ok=True)
        (self.base_path / "output_berichte").mkdir(parents=True, exist_ok=True)
        # KEINE Legacy-Ordner (bundles/, data/, output/) mehr erstellen!

    # ─────────────────────────────────────────────────────────────
    # Schritt 1: Session starten
    # ─────────────────────────────────────────────────────────────

    def start_session(self, *, isolate_files: bool = False) -> WorkflowSession:
        """
        Startet eine neue Workflow-Session.
        isolate_files kapselt importierte Akten und Zwischenprodukte für Web-Sitzungen.

        Returns:
            WorkflowSession mit eindeutiger ID
        """
        session_id = f"WF_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
        session = WorkflowSession(session_id=session_id)
        if isolate_files:
            session.workspace = tempfile.TemporaryDirectory(prefix="bach-report-")
            for name in ("data_roh", "data_ano"):
                (Path(session.workspace.name) / name).mkdir()
        self._sessions[session_id] = session
        return session

    def _working_dir(self, session: WorkflowSession, name: str) -> Path:
        base = Path(session.workspace.name) if session.workspace else self.base_path
        return base / name

    def _output_dir(self, session: WorkflowSession) -> Path:
        base = self.base_path / "output_berichte"
        return base / session.session_id if session.workspace else base

    def get_session(self, session_id: str) -> Optional[WorkflowSession]:
        """Holt eine bestehende Session."""
        return self._sessions.get(session_id)

    def get_web_session(
        self, session_id: str, device_id: Optional[int], *, closing: bool = False
    ) -> Optional[WorkflowSession]:
        session = self.get_session(session_id)
        if device_id is None or not session or not session.workspace or session.owner_device_id != device_id:
            return None
        if closing:
            return session
        now = monotonic()
        if now - session.last_activity >= self.WEB_SESSION_IDLE_SECONDS:
            return None
        session.last_activity = now
        return session

    def reap_web_sessions(self, *, closing: bool = False) -> None:
        now = monotonic()
        for session in list(self._sessions.values()):
            if session.workspace and (closing or now - session.last_activity >= self.WEB_SESSION_IDLE_SECONDS):
                try:
                    self.cleanup(session)
                except OSError as exc:
                    logging.getLogger(__name__).warning("BACH report workspace cleanup failed: %s", type(exc).__name__)

    # ─────────────────────────────────────────────────────────────
    # Schritt 2: Dateien importieren
    # ─────────────────────────────────────────────────────────────

    def import_files(
        self,
        session: WorkflowSession,
        files: List[Path],
        clear_existing: bool = True
    ) -> int:
        """
        Importiert Dateien in den data_roh/ Ordner (frueher: data/).

        Args:
            session: Aktive Session
            files: Liste von Dateipfaden
            clear_existing: Bestehende Dateien in data_roh/ loeschen

        Returns:
            Anzahl importierter Dateien
        """
        session.status = "importing"
        # Neue Dateien kennt der Akten-Scan des bestehenden Profils nicht (R7-F5): Scan, Bundle und
        # data_ano/ gelten nicht mehr; der Cloud-Weg sperrt mit document_scan_missing bis zum neuen Profil.
        if session.profile is not None:
            session.profile.document_scanned = False
        session.bundle = None
        session.anonymized = False
        data_dir = self._working_dir(session, "data_roh")
        data_dir.mkdir(parents=True, exist_ok=True)

        # Dateien kopieren
        imported = 0
        for filepath in files:
            if not filepath.exists():
                continue

            if filepath.is_file():
                dest = data_dir / _safe_import_name(filepath)
                shutil.copy2(filepath, dest)
                session.input_files.append(dest)
                imported += 1
            elif filepath.is_dir():
                # Ordner rekursiv kopieren
                dest = data_dir / _safe_import_name(filepath)
                shutil.copytree(filepath, dest, dirs_exist_ok=True)
                session.input_files.extend(list(dest.rglob("*")))
                imported += len(list(dest.rglob("*")))

        return imported

    def import_from_folder(
        self,
        session: WorkflowSession,
        folder: Path,
        clear_existing: bool = True
    ) -> int:
        """
        Importiert alle Dateien aus einem Ordner.

        Args:
            session: Aktive Session
            folder: Quellordner
            clear_existing: Bestehende Dateien loeschen

        Returns:
            Anzahl importierter Dateien
        """
        if not folder.exists() or not folder.is_dir():
            session.error_message = "Ordner nicht gefunden"
            session.status = "error"
            return 0

        files = list(folder.iterdir())
        return self.import_files(session, files, clear_existing)

    # ─────────────────────────────────────────────────────────────
    # Schritt 3: Temporaeres Anonymisierungsprofil
    # ─────────────────────────────────────────────────────────────

    def create_temp_profile(
        self,
        session: WorkflowSession,
        client_name: str,
        geburtsdatum: str = "",
        additional_terms: Optional[List[str]] = None,
        whitelist: Optional[List[str]] = None,
        scan_folder: Optional[Path] = None,
        parent_names: Optional[List[str]] = None,
        client_address: Optional[str] = None,
        vorname_hint: Optional[str] = None,
        nachname_hint: Optional[str] = None,
    ) -> TempAnonymProfile:
        """
        Erstellt ein temporaeres Anonymisierungsprofil.

        Args:
            session: Aktive Session
            client_name: Echter Name des Klienten
            geburtsdatum: Geburtsdatum (dd.mm.yyyy)
            additional_terms: Weitere zu anonymisierende Begriffe
            whitelist: Begriffe die NICHT anonymisiert werden
            scan_folder: Ordner fuer automatische Erkennung von Tel/Mail/Adressen
            parent_names: Liste der Elternnamen (z.B. ["Maria Mustermann", "Hans Mustermann"])
            client_address: Adresse des Klienten (wird anonymisiert)
            vorname_hint: Expliziter (ggf. mehrteiliger) Vorname, falls bekannt
                          (z.B. "Amara Wanjiru"). Ueberschreibt die Vorname/Nachname-
                          Erkennung aus client_name.
            nachname_hint: Expliziter (ggf. mehrteiliger) Nachname, falls bekannt
                          (z.B. "Osei Boateng").

        Returns:
            TempAnonymProfile (nicht persistent!)
        """
        session.status = "anonymizing"

        # Whitelist
        wl = set(DEFAULT_WHITELIST)
        if whitelist:
            wl.update(whitelist)

        # Vorname extrahieren fuer Gender-Erkennung
        real_parts = client_name.strip().split()
        original_vorname = real_parts[0] if real_parts else ""
        excluded_name_parts = [
            client_name,
            vorname_hint or "",
            nachname_hint or "",
            *(parent_names or []),
            *(additional_terms or []),  # echte Namen der Begriffsliste duerfen nicht als Tarnname auftauchen
        ]

        # Gender erkennen
        detected_gender = _detect_gender(original_vorname)
        print("[INFO] Gender-Erkennung abgeschlossen")

        # Tarnname mit passendem Geschlecht generieren
        tarnname = _generate_tarnname(
            self._used_tarnnames,
            gender=detected_gender,
            original_vorname=original_vorname,
            excluded_name_parts=excluded_name_parts,
        )
        self._used_tarnnames.add(tarnname)

        # Falsches Geburtsdatum. Jede Eingabeform zaehlt (3.7.14, 2014-07-03, ...), Hauptform TT.MM.JJJJ;
        # nicht lesbar -> keine Datumszuordnung, der Cloud-Weg sperrt dann mit birth_date_invalid (R7-F1).
        geburtsdatum = _anon.normalize_date(geburtsdatum)
        fake_geb = _generate_fake_date_same_age(geburtsdatum)[0] if geburtsdatum else ""

        # Mappings aufbauen
        mappings: Dict[str, Dict[str, str]] = {
            "names": {},
            "dates": {},
            "addresses": {},
            "phones": {},
            "ids": {},  # Konto- und Kennnummern aus dem Akten-Scan (R7-F2)
            "emails": {},
            "misc": {},
            "sensitive": {},
        }

        # Hauptname
        tarn_parts = tarnname.strip().split()

        mappings["names"][client_name] = tarnname

        # Varianten fuer Namen (CAPS, etc.)
        name_variants = {}
        for real, fake in mappings["names"].items():
            name_variants[real.upper()] = fake.upper()
        mappings["names"].update(name_variants)

        # Vorname/Nachname-Grenze bestimmen: explizite Hints > "Nachname, Vorname"
        # Format > Fallback (nur erstes/letztes Wort des flachen Namens).
        # WICHTIG: Mehrteilige Vor-/Nachnamen (z.B. Vorname "Amara Wanjiru",
        # Nachname "Osei Boateng") wurden zuvor nur ueber ein einzelnes
        # Token erfasst -- mittlere Namensteile blieben komplett unanonymisiert.
        vorname_real = vorname_hint
        nachname_real = nachname_hint
        extra_words: List[str] = []
        if not (vorname_real and nachname_real) and ", " in client_name:
            parts = client_name.split(", ", 1)
            if len(parts) == 2:
                nachname_real, vorname_real = parts[0].strip(), parts[1].strip()
        if not (vorname_real and nachname_real) and len(real_parts) >= 2:
            given, surname = _anon.split_full_name(client_name)
            vorname_real, nachname_real = given[0], " ".join(surname)
            extra_words.extend(given[1:])

        vorname_fake = tarn_parts[0]
        nachname_fake = tarn_parts[-1]

        if vorname_real and nachname_real:
            extra_words.extend(nachname_real.split()[:-1])
            for real_val, fake_val, words in (
                    (vorname_real, vorname_fake, vorname_real.split()),
                    (nachname_real, nachname_fake, _anon.surname_forms(nachname_real.split()))):
                # Ganzen (ggf. mehrteiligen) Namensteil mappen ...
                mappings["names"][real_val] = fake_val
                mappings["names"][real_val.upper()] = fake_val.upper()
                # ... UND jedes einzelne Wort separat -- faengt Dokumente ab,
                # die nur einen Teil eines mehrteiligen Namens verwenden
                # oder die Wortreihenfolge vertauschen.
                for word in words:
                    mappings["names"][word] = fake_val
                    mappings["names"][word.upper()] = fake_val.upper()

        # Geburtsdatum, auch in anderen Schreibweisen (14.5.2017, 14. Mai 2017, 2017-05-14, ...);
        # die Hauptform bleibt der erste Eintrag (GEBURTSDATUM-Platzhalter liest ihn).
        if geburtsdatum:
            mappings["dates"][geburtsdatum] = fake_geb
            for real_form, fake_form in _date_variant_pairs(geburtsdatum, fake_geb):
                mappings["dates"].setdefault(real_form, fake_form)

        # Elternnamen anonymisieren (mit Gender-Matching)
        if parent_names:
            for parent_name in parent_names:
                if parent_name and parent_name not in wl:
                    parent_parts = parent_name.strip().split()
                    parent_vorname = parent_parts[0] if parent_parts else ""
                    parent_gender = _detect_gender(parent_vorname)

                    # Eltern-Tarnname mit passendem Geschlecht
                    parent_tarnname = _generate_relative_tarnname(
                        parent_name,
                        mappings["names"],
                        gender=parent_gender,
                        original_vorname=parent_vorname,
                        excluded_name_parts=excluded_name_parts,
                    )
                    parent_tarn_parts = parent_tarnname.strip().split()

                    # Vollstaendigen Namen mappen
                    mappings["names"][parent_name] = parent_tarnname
                    mappings["names"][parent_name.upper()] = parent_tarnname.upper()

                    # Rufname und Nachname einzeln; "Nowak" in "Katarzyna Nowak Zielinska" folgt
                    # unten mit eigenem Tarnnamen.
                    if len(parent_parts) >= 2 and len(parent_tarn_parts) >= 2:
                        vorname_fake_p = parent_tarn_parts[0]
                        nachname_fake_p = parent_tarn_parts[-1]
                        given, surname = _anon.split_full_name(parent_name)
                        extra_words.extend([*given[1:], *surname[:-1]])
                        if given[0] not in mappings["names"]:
                            mappings["names"][given[0]] = vorname_fake_p
                            mappings["names"][given[0].upper()] = vorname_fake_p.upper()
                        for word in _anon.surname_forms(surname):
                            if word not in mappings["names"]:
                                mappings["names"][word] = nachname_fake_p
                                mappings["names"][word.upper()] = nachname_fake_p.upper()

                    # Kein Klartext-Elternname im Log (sonst Leck ueber Konsolen-/Task-Output)
                    print(f"[INFO] Elternname anonymisiert -> {parent_tarnname}")

        _anon.map_extra_name_words(mappings["names"], extra_words, excluded_name_parts)

        # Klienten-Adresse explizit anonymisieren
        if client_address and client_address not in wl:
            fake_addr = _generate_fake_address()
            mappings["addresses"][client_address] = fake_addr
            # "Strasse Nr, PLZ Ort": Teile einzeln mappen, sonst rutscht der Freitext
            # ("... 18 in Freiburg") an die Cloud durch.
            address_re = r"^\s*(?P<street>[^,]+?\s\d+\w?)\s*,\s*(?P<plz>\d{5})\s+(?P<city>.+?)\s*$"
            parts = re.match(address_re, client_address)
            fake_parts = re.match(address_re, fake_addr)  # Tarnadresse: "Tarnweg 7, 00103 Tarnort C"
            if parts and fake_parts:
                for key in ("street", "plz", "city"):
                    mappings["addresses"].setdefault(parts[key], fake_parts[key])
                    mappings["addresses"].setdefault(parts[key].upper(), fake_parts[key].upper())
            # Strassenname auch ohne (gleiche) Hausnummer und mit anderem Strassentyp (R7-F4)
            for real_form, fake_form in _street_name_pairs(parts["street"] if parts else client_address.split(",")[0]):
                mappings["addresses"].setdefault(real_form, fake_form)
                mappings["addresses"].setdefault(real_form.upper(), fake_form.upper())
            # Kein Klartext-Adresse im Log
            print(f"[INFO] Klienten-Adresse anonymisiert -> {fake_addr}")

        # Zusaetzliche Begriffe = manuelle Begriffsliste je Klient (vorrangig vor der
        # automatischen Erkennung: "misc" steht in get_all_mappings() zuletzt und gewinnt).
        # Jede Schreibweise bekommt einen EIGENEN Platzhalter, damit die Rueckuebersetzung
        # eindeutig ist; fuer Namen kommen Anrede-Varianten ("Frau X") dazu.
        if additional_terms:
            for form, placeholder in _expand_manual_terms(additional_terms, wl):
                mappings["misc"][form] = placeholder

        # Sichere Kennungen des Falls fuer die Datenschutz-Sperre vor dem Senden. Bewusst VOR der
        # NER-Erkennung: deren Treffer sind heuristisch (Fehltreffer wie "Rueckruf") und wuerden
        # sonst Berichte grundlos sperren.
        identity = {k for cat in ("names", "dates", "addresses", "misc") for k in mappings[cat]}

        # Automatische Erkennung von Telefon, E-Mail, Adressen, Personennamen
        document_scanned = False
        if scan_folder and scan_folder.exists():
            ner_available = _anon.ner_ready()[0]  # Scan ohne NER findet keine Namen Dritter
            print(f"[INFO] Scanne Ordner nach sensiblen Daten: {scan_folder}")
            anonymizer = DocumentAnonymizer()

            # NUR CORE+STUFE2-Dokumente scannen (dieselbe Auswahl, die auch
            # tatsaechlich in den LLM-Prompt gebuendelt wird) -- NICHT den
            # gesamten Ordnerbaum. Generische Referenzmaterialien (Spiele-
            # sammlungen, Fachbuecher unter Foerderplanung/Material/...) landen
            # sonst faelschlich in der Personennamen-Erkennung (zitierte Autoren
            # o.ae. werden als "Drittperson" behandelt), obwohl sie gar nicht
            # in den Prompt einfliessen.
            try:
                subdirs = [d for d in scan_folder.iterdir() if d.is_dir() and not d.name.startswith(".")]
                scan_base = subdirs[0] if len(subdirs) == 1 else scan_folder
                collector = DocumentCollector()
                collector_result = collector.scan_folder(str(scan_base))
                relevant_files = [
                    doc.path for doc in collector_result.documents
                    if doc.category in (DocumentCategory.CORE, DocumentCategory.STUFE2)
                ]
                scanned = anonymizer.scan_files_for_sensitive_data(relevant_files, known_names=mappings["names"], manual_terms=mappings["misc"], whitelist=wl, skip_unreadable=True)
                # Set only after every readable file was scanned; unreadable files never reach
                # data_ano/ (anonymize_to_bundles). The cloud gate also requires an available NER model.
                document_scanned = bool(ner_available and relevant_files)
            except Exception as exc:
                session.status = "error"
                session.error_message = "Vorab-Scan fehlgeschlagen; das Profil wurde nicht freigegeben."
                raise RuntimeError(session.error_message) from None

            # Ohne die Namen Dritter (siehe oben): die prueft die Ausgabesperre je Datei in data_ano/.
            identity.update(_anon.DocumentAnonymizer._scan_identity_terms(
                {field: values for field, values in scanned.items()
                 if field not in ("ner_person_names", "table_row_names")}, wl))

            # Telefonnummern (kein Klartextwert im Log)
            for phone in scanned.get("phones", []):
                if phone not in wl:
                    fake_phone = _generate_fake_phone(
                        [*scanned.get("phones", []), *mappings["phones"], *mappings["phones"].values()])
                    mappings["phones"][phone] = fake_phone

            # Konto- und Kennnummern: je Wert ein eigener Platzhalter (eindeutige Rueckuebersetzung)
            for value in scanned.get("ids", []):
                if value not in wl:
                    mappings["ids"].setdefault(value, f"KENNUNG_{len(mappings['ids']) + 1:02d}")

            # E-Mail-Adressen (kein Klartextwert im Log)
            for email in scanned.get("emails", []):
                if email not in wl:
                    mappings["emails"][email] = _anon._unused(
                        lambda: _generate_fake_email(excluded_name_parts=excluded_name_parts),
                        mappings["emails"].values())

            # Straßenadressen (kein Klartextwert im Log)
            for addr in scanned.get("addresses", []):
                if addr not in wl:
                    mappings["addresses"][addr] = _anon._unused(
                        _generate_fake_address, mappings["addresses"].values())

            for institution in scanned.get("institutions", []):
                if not _anon._is_fully_whitelisted(institution, wl):
                    _anon._add_institution(mappings, institution)

            # Kontextuelle Erkennungen (u. a. Personendaten, Alter, Genetik,
            # Angehörigenangaben, OCR-Kontaktzeilen und Domains) werden wie
            # andere Scanfunde reversibel im Profil abgelegt.
            DocumentAnonymizer._add_contextual_mappings(mappings, scanned)
            identity.update(mappings["sensitive"])

            # Personennamen von Drittpersonen (z.B. andere Kinder in Gruppen-
            # protokollen) -- werden sonst von KEINER Erkennung erfasst, da nur
            # explizit uebergebene Namen (Klient/Eltern) gemappt werden.
            # Zwei Quellen kombiniert: eng verankerte Tabellenzeilen-Regel
            # (schnell, praezise) + spaCy-NER DE+EN (generisch, Hauptmechanismus
            # fuer unbekannte/fremdsprachige Namen und Schreibvarianten).
            third_party_names = list(scanned.get("table_row_names", []))
            for name in scanned.get("ner_person_names", []):
                if name not in third_party_names:
                    third_party_names.append(name)
            known_name_patterns = [
                re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.IGNORECASE)
                for name in mappings["names"] if name
            ]

            # WICHTIG -- zwei Sicherheitsmassnahmen gegen Dokumentenkorruption,
            # beide empirisch anhand eines echten Falls gefunden:
            #
            # 1) KEINE "echt klingenden" Tarnnamen aus dem kleinen Vor-/Nachnamen-
            #    Pool (_generate_tarnname, ~34 Eintraege, frueher mit normalen
            #    deutschen Woertern wie "Vogel", "Bauer", "Fischer", "Richter").
            #    Bei potenziell vielen (>50) NER-erkannten Drittpersonen sind
            #    Kollisionen (mehrere reale Namen -> derselbe Fake-Name) UND
            #    Ueberschneidungen mit gewoehnlichem Fliesstext praktisch
            #    garantiert. Eindeutige Platzhalter ("Person001", "Person002", ...)
            #    sind hier sicherer als Lesbarkeit -- die Identitaet von
            #    Drittpersonen ist fuer den Foerderbericht irrelevant.
            #
            # 2) KEINE Wort-fuer-Wort-Zerlegung (anders als beim Klienten/den
            #    Eltern, wo Vorname/Nachname-Grenze bekannt ist): Der Nachname
            #    einer Drittperson kann zufaellig ein gewoehnliches deutsches
            #    Wort sein (z.B. "Herr" = Anrede "Mr."). Wuerde nur "Herr" allein
            #    gemappt, wuerde JEDES Vorkommen im Dokument ersetzt (auch
            #    "Herr Beispiel", die Fachkraft). Nur die komplette erkannte
            #    Namensphrase wird ersetzt -- weniger Abdeckung, aber sicher.
            #
            # Beide Probleme traten real auf: 178 Drittpersonen-Namen mit der
            # alten Logik zerstoerten den gesamten Bericht bis zur Unlesbarkeit.
            third_party_counter = 0
            for third_name in third_party_names:
                # Table/NER spans can include an already-known client or parent
                # name with a generic prefix (for example, "Familie <name>").
                # Keep the unmatched candidate for the output gate, but never
                # turn the entire noisy span into a replacement mapping.
                if any(pattern.search(third_name) for pattern in known_name_patterns):
                    remainder = third_name
                    for pattern in known_name_patterns:
                        remainder = pattern.sub(" ", remainder)
                    remainder = re.sub(
                        r"(?i)\b(?:und|oder|sowie|familie|frau|herr|fr\.|hr\.|dr\.|prof\.)\b",
                        " ", remainder,
                    )
                    words = re.findall(r"[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?", remainder)
                    words = [word for word in words if not _anon._is_common_german_word(word, remainder)]
                    third_name = " ".join(words)
                    if not third_name or not _anon._looks_like_person_name(third_name):
                        continue
                if third_name in wl or third_name in mappings["names"]:
                    continue
                if not third_name.strip():
                    continue
                third_party_counter += 1
                fake_third = f"Person{third_party_counter:03d}"

                mappings["names"][third_name] = fake_third
                mappings["names"][third_name.upper()] = fake_third.upper()

            print(f"[INFO] Scan abgeschlossen: {len(scanned.get('phones', []))} Tel, "
                  f"{len(scanned.get('emails', []))} Mail, {len(scanned.get('addresses', []))} Adressen, "
                  f"{len(third_party_names)} Drittpersonen-Namen "
                  f"(davon {len(scanned.get('ner_person_names', []))} via NER)")

        # Regex-Funde (Telefon, Mail, Adressen) sind sichere Kennungen; kurze Woerter (< 3) und
        # Whitelist nicht, sonst sperrt die Pruefung ohne Wortgrenzen-Sinn ("li.", Amtspersonen).
        identity |= (set(mappings["phones"]) | set(mappings["ids"]) | set(mappings["emails"])
                     | set(mappings["addresses"]) | set(mappings["sensitive"]))
        identity_terms = sorted(
            t for t in identity
            if t.strip() and not _anon._is_fully_whitelisted(t, wl)
        )

        # Temporaeres Verzeichnis
        temp_dir = Path(tempfile.mkdtemp(prefix="bach_report_"))

        profile = TempAnonymProfile(
            tarnname=tarnname,
            fake_geburtsdatum=fake_geb,
            mappings=mappings,
            original_name=client_name,
            _temp_dir=temp_dir,
            whitelist=sorted(wl),
            identity_terms=identity_terms,
            document_scanned=document_scanned,
        )

        session.profile = profile
        # Ein neues Profil (z. B. nach einer Sperre mit ergaenzter Begriffsliste) macht abgeleitete Daten ungueltig.
        session.bundle = None
        session.anonymized = False
        return profile

    def create_cloud_profile(
        self, session: WorkflowSession, client_name: str, geburtsdatum: str = "", **kwargs
    ) -> TempAnonymProfile:
        """Profil fuer jeden Cloud-Weg (Pipeline, Chat-Werkzeug, GUI/API): NER-Pflicht, lesbares
        Geburtsdatum (kein Platzhalter, R7-F1) und Scan der importierten Akte (data_roh/, dieselbe
        Auswahl wie anonymize_to_bundles)."""
        require_cloud_ner()
        geburtsdatum = require_birth_date(geburtsdatum)
        if session.workspace and not session.input_files:
            raise PromptPrivacyError(
                "Zuerst die Akte fuer diesen Fall uebernehmen. Es wurde nichts gesendet.",
                code="document_scan_missing",
            )
        return self.create_temp_profile(
            session, client_name, geburtsdatum, scan_folder=self._working_dir(session, "data_roh"), **kwargs
        )

    def require_cloud_session(self, session: WorkflowSession) -> None:
        """Darf aus dieser Session ein Cloud-Prompt entstehen? Sonst PromptPrivacyError mit Code, ohne Werte.

        Profil mit Ersetzungen, lesbares Geburtsdatum, Akten-Scan mit Namenserkennung nach dem letzten
        Import (R7-F5). Gemeinsame Pruefung von generate_prompt und /api/report/readiness?session_id=.
        """
        profile = session.profile
        if not any((getattr(profile, "mappings", None) or {}).values()):
            raise PromptPrivacyError(
                "Datenschutz-Sperre: Fuer diesen Fall gibt es kein Pseudonymisierungsprofil. "
                "Zuerst das Profil anlegen. Es wurde nichts gesendet.",
                code="profile_missing",
            )
        require_birth_date(next(iter(profile.mappings.get("dates") or {}), ""))
        if not getattr(profile, "document_scanned", False):
            require_cloud_ner()
            raise PromptPrivacyError(
                "Datenschutz-Sperre: Die Akte wurde nicht (oder vor dem letzten Import) auf Namen Dritter, "
                "Telefonnummern, Mail-Adressen und Adressen gescannt. Profil nach dem Import der ganzen Akte "
                "anlegen. Es wurde nichts gesendet.",
                code="document_scan_missing",
            )

    def auto_detect_profile(
        self,
        session: WorkflowSession,
        folder_name: str
    ) -> TempAnonymProfile:
        """
        Erstellt Profil automatisch aus Ordnernamen.

        Erwartet Format: "Nachname, Vorname" oder "Vorname Nachname"

        Args:
            session: Aktive Session
            folder_name: Name des Klienten-Ordners

        Returns:
            TempAnonymProfile
        """
        # Name aus Ordnernamen extrahieren
        if ", " in folder_name:
            parts = folder_name.split(", ")
            name = f"{parts[1]} {parts[0]}"  # "Vorname Nachname"
        else:
            name = folder_name

        return self.create_temp_profile(session, name.strip())

    # ─────────────────────────────────────────────────────────────
    # Schritt 4: Anonymisieren und in Bundles sortieren
    # ─────────────────────────────────────────────────────────────

    @staticmethod
    def _guard_cleanup_failure(session: WorkflowSession, run):
        """Oeffentliche Workflowgrenze: ein Bereinigungsfehler verhindert jeden Erfolg.

        session.anonymized bleibt falsch; ArtifactCleanupError wird nie als Warnung behandelt.
        """
        session.anonymized = False
        try:
            return run()
        except ArtifactCleanupError:
            session.anonymized = False
            session.status = "error"
            session.error_message = "Eigene Ausgaben konnten nicht bereinigt werden; kein anonymisiertes Ergebnis"
            raise

    def anonymize_to_bundles(
        self,
        session: WorkflowSession,
        include_extended: bool = False
    ) -> CollectorResult:
        """Anonymisiert data_roh/ nach data_ano/ (Bereinigungsfehler -> ArtifactCleanupError, kein Erfolg)."""
        return self._guard_cleanup_failure(
            session, lambda: self._anonymize_to_bundles_impl(session, include_extended))

    def _anonymize_to_bundles_impl(
        self,
        session: WorkflowSession,
        include_extended: bool = False
    ) -> CollectorResult:
        """
        Anonymisiert Dokumente und sortiert sie in data_ano/ (frueher: bundles/).

        Args:
            session: Aktive Session mit Profil
            include_extended: Auch EXTENDED Dokumente verarbeiten

        Returns:
            CollectorResult mit Scan-Ergebnissen
        """
        if not session.profile:
            session.error_message = "Kein Profil erstellt"
            session.status = "error"
            return CollectorResult()

        data_dir = self._working_dir(session, "data_roh")
        ano_dir = self._working_dir(session, "data_ano")
        complete = True
        session.anonymized = False

        # Quelle und Ziel duerfen sich nicht ueberlappen (sonst loescht das Leeren die Originale)
        ensure_disjoint_roots(data_dir, ano_dir)

        # data_ano/ leeren
        self._deep_cleanup(ano_dir)

        # Klienten-Unterordner erkennen: Scanne von dort (nicht data_roh selbst)
        # damit Root-Dateien korrekt als CORE/protokoll erkannt werden
        subdirs = [d for d in data_dir.iterdir() if d.is_dir() and not d.name.startswith(".")]
        scan_base = subdirs[0] if len(subdirs) == 1 else data_dir

        # Dokumente scannen
        collector = DocumentCollector()
        result = collector.scan_folder(str(scan_base))

        self._add_warnings(session, not_considered(data_dir, result.documents, include_extended))

        # Anonymizer
        anonymizer = DocumentAnonymizer()
        anonym_profile = session.profile.to_anonym_profile()

        # Dateien verarbeiten
        claimed_outputs: Dict[str, str] = {}
        for doc in result.documents:
            if doc.category == DocumentCategory.SKIP:
                continue
            if doc.category == DocumentCategory.EXTENDED and not include_extended:
                continue

            # Alles nach data_ano/ (keine Trennung core/extended mehr)
            dest_file = ano_dir / doc.path.name
            claim_output_name(claimed_outputs, dest_file, doc.path, check_disk=True)
            self._copy_claimed(doc.path, dest_file)

            # Anonymisieren + Dateinamen anonymisieren; Fehlschlag/Ausnahme entfernt
            # die eigenen Kopien (kein Klartext in data_ano). Ausnahmen laufen weiter nach oben.
            final_path = self._anonymize_copy(anonymizer, anonym_profile, session.profile, dest_file, ano_dir)
            if final_path is None:
                complete &= self._report_left_out(session, anonymizer, doc.path)
            else:
                self._report_empty(session, collector, doc, final_path)
                self._report_review(session, anonymizer, doc.filename)

        session.anonymized = complete
        return result

    def anonymize_to_bundles_from_folder(
        self,
        session: WorkflowSession,
        source_folder: Path,
        include_extended: bool = False
    ) -> CollectorResult:
        """Anonymisiert einen Ordner nach data_ano/ (Bereinigungsfehler -> ArtifactCleanupError, kein Erfolg)."""
        return self._guard_cleanup_failure(
            session, lambda: self._anonymize_to_bundles_from_folder_impl(session, source_folder, include_extended))

    def _anonymize_to_bundles_from_folder_impl(
        self,
        session: WorkflowSession,
        source_folder: Path,
        include_extended: bool = False
    ) -> CollectorResult:
        """
        Anonymisiert Dokumente aus einem spezifischen Ordner und sortiert sie in data_ano/ (frueher: bundles/).

        Diese Variante scannt einen explizit angegebenen Ordner statt data_roh/.
        Nuetzlich wenn die Daten bereits in data_roh/ liegen und nicht kopiert werden sollen.

        Args:
            session: Aktive Session mit Profil
            source_folder: Ordner mit Quelldokumenten
            include_extended: Auch EXTENDED Dokumente verarbeiten

        Returns:
            CollectorResult mit Scan-Ergebnissen
        """
        if not session.profile:
            session.error_message = "Kein Profil erstellt"
            session.status = "error"
            return CollectorResult()

        ano_dir = self._working_dir(session, "data_ano")
        complete = True
        session.anonymized = False

        # Quelle und Ziel duerfen sich nicht ueberlappen (sonst loescht das Leeren die Originale)
        ensure_disjoint_roots(Path(source_folder), ano_dir)

        # data_ano/ leeren
        self._deep_cleanup(ano_dir)

        # Dokumente aus dem angegebenen Ordner scannen
        collector = DocumentCollector()
        result = collector.scan_folder(str(source_folder))

        print(f"[DEBUG] Scan von {source_folder}: {result.core_count} CORE, {result.stufe2_count} STUFE2, {result.extended_count} EXTENDED")

        self._add_warnings(session, not_considered(Path(source_folder), result.documents, include_extended))

        # Anonymizer
        anonymizer = DocumentAnonymizer()
        anonym_profile = session.profile.to_anonym_profile()

        # Dateien verarbeiten
        processed = 0
        claimed_outputs: Dict[str, str] = {}
        for doc in result.documents:
            if doc.category == DocumentCategory.SKIP:
                continue
            if doc.category == DocumentCategory.EXTENDED and not include_extended:
                continue

            # Alles nach data_ano/ (keine Trennung core/extended mehr)
            dest_file = ano_dir / doc.path.name
            claim_output_name(claimed_outputs, dest_file, doc.path, check_disk=True)
            try:
                self._copy_claimed(doc.path, dest_file)
            except ArtifactCleanupError:
                raise   # Sicherheitsfehler: kein Warn-und-weiter
            except Exception as e:
                print(f"[WARN] Konnte {doc.path.name} nicht kopieren: {e}")
                session.warnings.append(f"Nicht kopiert: {doc.path.name}")
                complete = False
                continue

            # Anonymisieren + Dateinamen anonymisieren. Fehlschlag oder Ausnahme:
            # eigene Rohkopie/Zwischenausgabe wird entfernt, die Datei zaehlt nicht als anonymisiert.
            try:
                final_path = self._anonymize_copy(anonymizer, anonym_profile, session.profile, dest_file, ano_dir)
            except ArtifactCleanupError:
                raise   # Sicherheitsfehler: kein Warn-und-weiter
            except Exception as e:
                print(f"[WARN] Konnte {dest_file.name} nicht anonymisieren: {e}")
                final_path = None
            if final_path is None:
                complete &= self._report_left_out(session, anonymizer, doc.path)
            else:
                processed += 1
                self._report_empty(session, collector, doc, final_path)
                self._report_review(session, anonymizer, doc.filename)

        print(f"[DEBUG] {processed} Dateien in data_ano/ verarbeitet")
        session.anonymized = complete
        return result

    @staticmethod
    def _add_warnings(session: WorkflowSession, warnings: List[str]) -> None:
        session.warnings.extend(w for w in warnings if w not in session.warnings)

    @staticmethod
    def _report_review(session: WorkflowSession, anonymizer, filename: str) -> None:
        """Pruefliste der gerade anonymisierten Datei in die Hinweise, ueber alle Dateien die wahrscheinlichen
        Namen zuerst. Enthaelt Klarnamen: nur lokale Ausgabe, nie Prompt oder Protokoll.
        """
        for entry in getattr(anonymizer, "review_list", []):
            label = "Wahrscheinlich Name" if entry.likely else "Vermutlich Wort"
            count = f" ({entry.count}×)" if entry.count > 1 else ""
            note = f"{label}: „{entry.word}“ in {filename}, {entry.location}: {entry.reason}{count}"
            if note not in session.notes:
                session.notes.append(note)
        session.notes.sort(key=lambda note: not note.startswith("Wahrscheinlich Name"))

    def _report_empty(self, session: WorkflowSession, collector, doc, output: Path) -> None:
        """Anonymisiert, aber ohne lesbaren Text: fehlt im Bericht und wird deshalb genannt."""
        text = collector._extract_text_from_file(output)
        if extraction_failed(text):
            self._add_warnings(session, [f"Nicht lesbar und deshalb ausgelassen: {doc.filename} (kein Text lesbar)"])

    @staticmethod
    def _report_left_out(session: WorkflowSession, anonymizer, source: Path) -> bool:
        """Meldet eine Datei, aus der nichts in data_ano/ steht. True = nicht lesbar: die uebrige Akte laeuft
        weiter; False = lesbar, aber nicht sicher anonymisierbar: der Cloud-Prompt bleibt gesperrt.

        Der Dateiname kann Klientendaten enthalten. session.warnings sieht nur der lokale Nutzer bzw. das Geraet
        der Session, nie der Prompt.
        """
        reason = anonymizer.unreadable_reason(source)
        warning = (f"Nicht lesbar und deshalb ausgelassen: {source.name} ({reason})" if reason
                   else f"Nicht anonymisiert, aus data_ano entfernt: {source.name}")
        if warning not in session.warnings:
            session.warnings.append(warning)
        return bool(reason)

    @staticmethod
    def _copy_claimed(src: Path, dest_file: Path) -> None:
        """Kopiert EXKLUSIV in das reservierte Ziel (ein erschienenes Fremdziel bleibt unveraendert);
        ein abgebrochener Kopiervorgang entfernt seine Teildatei, sonst ArtifactCleanupError."""
        copy_exclusive(src, dest_file)

    def _anonymize_copy(self, anonymizer, anonym_profile, profile: TempAnonymProfile,
                        dest_file: Path, ano_dir: Path) -> Optional[Path]:
        """
        Anonymisiert die bereits kopierte Datei und deren Dateinamen.

        Returns:
            Endgueltiger Pfad in data_ano, oder None, wenn die Anonymisierung
            fehlschlug (success=False / kein Ausgabepfad). Dann sind die eigenen
            Kopien (Rohkopie, Konvertierungsausgabe) entfernt; bei einer Ausnahme
            (Konverter, Umbenennung) ebenso, bevor sie weitergereicht wird. Entfernt
            wird nie ein Original und nie ein Pfad, der nicht von diesem Aufruf stammt
            (Rohkopie: copy_exclusive; Konvertierungsausgabe: vom Konverter gemeldet).
            Laesst sich eine eigene Datei nicht entfernen, wirft discard_own_artifacts
            ArtifactCleanupError -- das ist ein Sicherheitsfehler und kein Warnfall.
        """
        produced: List[Optional[Path]] = [dest_file]
        try:
            # rename=False: umbenannt wird nur hier, mit Zähler, damit zwei gleiche Namen beide ankommen.
            ok, _count, output_file = anonymizer.anonymize_file_with_output(
                str(dest_file), anonym_profile, rename=False, root=ano_dir)
            produced.append(output_file)
            if ok and output_file is not None:
                return self._anonymize_filename(output_file, profile)
        except Exception:
            discard_own_artifacts(ano_dir, *produced)
            raise
        discard_own_artifacts(ano_dir, *produced)
        return None

    def _anonymize_filename(self, filepath: Path, profile: TempAnonymProfile) -> Path:
        """Anonymisiert Dateinamen."""
        suffix = filepath.suffix

        # Erst die Namensregel des Moduls (Umlaut-Umschriften, ohne Groß/klein, auch ohne Wortgrenze),
        # dann wie bisher alle übrigen Zuordnungen (Telefon, Datum) über den Dateinamen
        safe = _anon._safe_file_name(filepath.name, profile.to_anonym_profile())
        sorted_mappings = DocumentAnonymizer._sorted_replacements(profile.to_anonym_profile())
        new_filename, _ = _anon._replace_in_filename(safe[:len(safe) - len(suffix)], sorted_mappings)
        new_filename = re.sub(r'[\\/:*?"<>|]', "-", new_filename)

        if new_filename != filepath.stem:
            new_path = filepath.parent / f"{new_filename}{suffix}"
            
            # Handle duplicate filenames (Windows safety)
            if new_path.exists() and new_path.resolve() != filepath.resolve():
                counter = 1
                while new_path.exists():
                    new_path = filepath.parent / f"{new_filename}_{counter}{suffix}"
                    counter += 1
            
            if new_path != filepath:
                try:
                    filepath.rename(new_path)
                    return new_path
                except FileExistsError:
                    # Final fallback if still collision (race condition)
                    import uuid
                    new_path = filepath.parent / f"{new_filename}_{uuid.uuid4().hex[:4]}{suffix}"
                    filepath.rename(new_path)
                    return new_path

        return filepath

    # ─────────────────────────────────────────────────────────────
    # Schritt 5: Prompt generieren
    # ─────────────────────────────────────────────────────────────

    def extract_bundle_text(self, session: WorkflowSession, from_data: bool = False) -> TextBundle:
        """
        Extrahiert Text aus Dokumenten.

        Args:
            session: Aktive Session
            from_data: True = aus data_roh/ scannen, False = aus data_ano/core

        Returns:
            TextBundle mit extrahiertem Text
        """
        if from_data:
            # Direkt aus data_roh/ scannen (wenn keine Anonymisierung zu data_ano/ erfolgt)
            scan_dir = self._working_dir(session, "data_roh")
        else:
            # Aus data_ano/ (nach anonymize_to_bundles)
            scan_dir = self._working_dir(session, "data_ano")

        collector = DocumentCollector()
        result = collector.scan_folder(str(scan_dir))

        # Mit Anonymisierung falls Profil vorhanden
        anonym_profile = session.profile.to_anonym_profile() if session.profile else None
        bundle = collector.extract_bundle(
            result.documents,
            include_extended=True,
            anonym_profile=anonym_profile
        )

        session.bundle = bundle
        return bundle

    def generate_prompt(
        self,
        session: WorkflowSession,
        include_wissensdatenbank: bool = True,
        berichtszeitraum: str = "01.01.2025 - 31.12.2025",
        custom_instructions: str = "",
        *,
        cloud: Optional[bool] = None,
    ) -> str:
        """
        Generiert den LLM-Prompt mit Kontext.

        Args:
            session: Aktive Session
            include_wissensdatenbank: Wissensdatenbank einbeziehen
            berichtszeitraum: Zeitraum fuer den Bericht
            custom_instructions: Zusaetzliche Anweisungen
            cloud: Prompt geht an ein Cloud-Modell. None = Profil mit Ersetzungen (wie bisher);
                   True erzwingt alle Cloud-Sperren auch ohne Profil (GUI/API-Weg).

        Returns:
            Fertiger Prompt fuer LLM

        Raises:
            PromptPrivacyError: Cloud-Weg ohne Profil, ohne Akten-Scan mit NER oder mit Kennungen
                des Falls im Prompt. Es wird nichts gebaut und nichts gesendet.
        """
        session.status = "generating"
        has_mappings = any((getattr(session.profile, "mappings", None) or {}).values())
        if cloud is None:
            cloud = has_mappings
        if cloud:
            self.require_cloud_session(session)
            # Wie die Pipeline: Bundle nur aus data_ano/, das in DIESER Session erzeugt wurde.
            if not session.bundle:
                if not session.anonymized:
                    self.anonymize_to_bundles(session)
                    if not session.anonymized:
                        raise PromptPrivacyError(
                            "Datenschutz-Sperre: Mindestens ein Dokument ließ sich nicht sicher anonymisieren. "
                            "Es wurde nichts gesendet. Profil prüfen und erneut erstellen.",
                            code="identity_terms_in_prompt",
                        )
                self.extract_bundle_text(session)

        # Bundle extrahieren falls noch nicht geschehen
        # Pruefe ob data_ano/ Dateien hat, sonst aus data_roh/ lesen
        ano_dir = self._working_dir(session, "data_ano")
        has_ano = ano_dir.exists() and any(ano_dir.iterdir())

        if not session.bundle:
            self.extract_bundle_text(session, from_data=not has_ano)

        bundle = session.bundle
        if not getattr(bundle, "files_processed", 1):
            raise PromptPrivacyError(
                "Kein Dokument ließ sich lesen; es wird kein Bericht erstellt. "
                "Die Gründe je Datei stehen in den Hinweisen.",
                code="no_readable_documents",
            )
        tarnname = session.profile.tarnname if session.profile else "Klient"

        # Wissensdatenbank-Kontext
        kb_context = ""
        if include_wissensdatenbank and WISSENSDATENBANK.exists():
            kb_context = self._search_wissensdatenbank([
                "ICF", "Berichtswesen", "Foerderplanung", "Methoden"
            ])

        # Cloud-Weg (Profil mit Ersetzungen): Wissensdatenbank und Zusatzanweisungen laufen durch
        # dieselbe Pseudonymisierung wie die Akte; danach prueft die Datenschutz-Sperre alle
        # veraenderlichen Teile auf Kennungen des Falls, in jeder Gross-/Kleinschreibung.
        if cloud:
            replacements = DocumentAnonymizer._sorted_replacements(session.profile.to_anonym_profile())
            kb_context = _apply_replacements(kb_context, replacements)[0]
            custom_instructions = _apply_replacements(custom_instructions or "", replacements)[0]
            fakes = list(session.profile.get_all_mappings().values())
            _assert_no_identity_terms(
                getattr(session.profile, "identity_terms", None) or [],
                bundle.core_text, bundle.stufe2_text, kb_context, custom_instructions, berichtszeitraum,
                birth_date=next(iter(session.profile.mappings.get("dates") or {}), ""),
                case_parts=(bundle.core_text, bundle.stufe2_text, custom_instructions),
                allowed=[*fakes, *(getattr(session.profile, "whitelist", None) or [])],
            )

        # Prompt zusammenbauen
        prompt = f"""=== FÖRDERBERICHT ERSTELLEN ===

Klient (anonymisiert): {tarnname}
Berichtszeitraum: {berichtszeitraum}

=== SYSTEM-GRENZEN / DATENSCHUTZ-GATE ===

Du arbeitest AUSSCHLIESSLICH mit dem anonymisierten Dokumenten-Bundle
aus diesem Prompt. Alles ausserhalb dieses Prompt-Inhalts ist tabu.

VERBOTEN:
- Keine Dateisystem-Pruefungen
- Keine Aussagen ueber Dateien, Ordner, Pfade oder Dateinamen
- Keine Bestaetigungen, ob etwas gespeichert, gefunden oder exportiert wurde
- Keine Meta-Kommentare ueber deinen Workflow, deine Pruefschritte oder Tools
- Keine Rueckfragen nach weiteren Dateien oder Dateilisten

Wenn Informationen fehlen:
- Lass Felder leer oder nutze null, sofern das Schema es erlaubt
- Erfinde keine Dateisystemdetails
- Erwaehne NICHT, dass etwas im Dateisystem fehlt oder geprueft werden muesste

=== DOKUMENTEN-BUNDLE (CORE + STUFE2) ===

{bundle.core_text}

{bundle.stufe2_text}

"""

        if kb_context:
            prompt += f"""=== FACHLICHER KONTEXT (Wissensdatenbank) ===

{kb_context}

"""

        prompt += f"""=== AUFGABE ===

Erstelle einen strukturierten JSON-Output fuer einen ICF-basierten Foerderbericht.

WICHTIGE REGELN:
1. Antworte NUR mit validem JSON - KEIN Markdown, KEINE Erklaerungen,
   KEINE Codeblocks, KEINE Metadaten vor oder nach dem JSON
2. Verwende den anonymisierten Namen wie angegeben
3. Formuliere im fachlichen Berichtsstil (3. Person, sachlich)
4. Beziehe dich auf konkrete Beobachtungen aus den Protokollen
5. Arbeite NUR mit dem Bundle-Text in diesem Prompt
6. Fuehre KEINE Dateisystem-, Datei-, Ordner- oder Existenzpruefungen aus
7. Erwaehne KEINE Pfade, Dateinamen, Prompt-Dateien, Speicherorte oder Export-Schritte
8. ICF-Codes: Verwende AUSSCHLIESSLICH die unten gelisteten ICF-Codes (d1-d9).
   - D880 existiert NICHT. Verwende D1310 oder D1314 fuer Spielverhalten.
9. DOKUMENTEN-PRIORISIERUNG (WICHTIG - beachte beim Schreiben!):
   Die Dokumente sind nach Prioritaet sortiert. Gewichte sie beim Schreiben entsprechend:
   HOHE PRIO:   Aktuelle Einzeltherapie-Protokolle, Aktendeckblatt, Hilfeplan, Bewilligungsbescheid
   MITTLERE PRIO: Berichte von Foerderstellen (z.B. Fachdienst / Foerderstelle), Arztberichte (<10 Jahre),
                   Schulberichte, E-Mails/Korrespondenz
   NIEDRIGE PRIO: Arztberichte aelter als 10 Jahre, veraltete Gutachten
   - Stuetze den Bericht VORRANGIG auf aktuelle Protokolle und Beobachtungen
   - Aeltere Dokumente nur fuer Diagnose-Historie und Hintergrundinformationen nutzen
   - Bei Widerspruechen zwischen alten und neuen Dokumenten: NEUERE Daten bevorzugen
   - HINWEIS: Innerhalb eines Protokoll-Dokuments stehen die NEUESTEN Eintraege am ENDE

STAMMDATEN-EXTRAKTION (alle Felder ausfuellen!):
- name: Den anonymisierten Namen verwenden (wie oben angegeben)
- geburtsdatum: Aus Aktendeckblatt/Stammdaten
- landkreis: Zustaendiger Landkreis bzw. Kostentraeger (aus Kostenzusage/Hilfeplan)
- zeichen_amt: Aktenzeichen des Amts (z.B. "AZ-0001")
- foerderungsbeginn: Wann begann die Foerderung bei Foerderstelle? (aus Aktendeckblatt)
- kostenzusage_ende: Datum Bewilligungsende (dd.mm.yyyy).
  * WICHTIG: Suche nach "Kostenzusage bis...", "befristet bis...", "Ende der Foerderung am..."
  * Wenn Text wie "bis Ende Februar 2026", konvertiere zu "28.02.2026"
  * Das Datum im Aktendeckblatt ist oft das Erstellungsdatum, NICHT das Ende!
- weiterbewilligung_ab: Ab wann soll die Weiterbewilligung gelten? (Tag nach kostenzusage_ende)
- sachbearbeiter: Name des zustaendigen Sachbearbeiters beim Jugendamt
  * Suche nach "Sachbearbeiter", "Ansprechpartner", Unterschrift in Amtsschreiben
- therapeut_einzel: Name des Einzeltherapeuten (aus Aktendeckblatt/Protokollen)
- therapeut_gruppe: Name des Gruppentherapeuten (leer wenn nicht vorhanden)
- kopie_an: Empfaenger fuer Kopien (z.B. Eltern, Schule - aus Hilfeplan)
- amt_adresse: VOLLSTAENDIGE Adresse des zustaendigen Jugendamts/Aussenstelle
  * WICHTIG: Behoerden koennen mehrere Standorte/Aussenstellen haben
  * Suche die EXAKTE Adresse aus Bewilligungsbescheid/Hilfeplan-Briefkopf
  * Format: "Behoerde Musterkreis\\nFachbereich Jugend & Familie\\nStrasse Nr\\nPLZ Ort"
  * Wenn nicht findbar: leer lassen (Default-Adresse wird verwendet)
- diagnosen: Fuer JEDE Diagnose erfassen:
  * icd_code: z.B. "F00.0"
  * bezeichnung: z.B. "Synthetische Beispiel-Diagnose"
  * diagnostiker: Wer hat diagnostiziert?
  * datum: Wann? (Jahr oder volles Datum)
  * quelle: Aus welchem Dokument? (z.B. "Bericht vom 12.03.2019")

VERFUEGBARE ICF-CODES:
{self._get_icf_reference()}

SPRACHE UND UMLAUTE:
- Schreibe ALLE Texte auf Deutsch mit korrekten Umlauten: ä, ö, ü, ß
- NICHT ae, oe, ue, ss verwenden - immer die echten Umlaute!
- Nur die JSON-KEYS bleiben in ASCII (z.B. "foerderziele", "verlaengerung")
- Alle TEXT-WERTE muessen deutsche Umlaute enthalten (z.B. "Förderung", "übernehmen", "Veränderung")

JSON-SCHEMA (ALLE Felder ausfuellen!):
{{
  "stammdaten": {{
    "name": "Anonymisierter Name",
    "geburtsdatum": "TT.MM.JJJJ",
    "berichtszeitraum": "TT.MM.JJJJ - TT.MM.JJJJ",
    "stundenumfang": "Bewilligter Umfang gemaess Kostenzusage",
    "landkreis": "Zustaendiger Landkreis / Kostentraeger",
    "zeichen_amt": "Aktenzeichen (z.B. AZ-0001)",
    "kostenzusage_ende": "TT.MM.JJJJ",
    "weiterbewilligung_ab": "TT.MM.JJJJ",
    "foerderungsbeginn": "TT.MM.JJJJ",
    "sachbearbeiter": "Name des Sachbearbeiters",
    "therapeut_einzel": "Name des Einzeltherapeuten",
    "therapeut_gruppe": "Name des Gruppentherapeuten oder leer",
    "kopie_an": "Empfaenger fuer Kopie",
    "amt_adresse": "Vollstaendige Adresse des Jugendamts (aus Hilfeplan/Bewilligung)",
    "diagnosen": [{{
      "icd_code": "F00.0",
      "bezeichnung": "Synthetische Beispiel-Diagnose",
      "diagnostiker": "Dr. Beispiel",
      "datum": "2020",
      "quelle": "Bericht vom 12.03.2020"
    }}],
    "therapieangebot": {{
      "einzelfoerderung": true,
      "gruppenfoerderung": false,
      "co_foerderung": false,
      "foerderdiagnostik": false
    }},
    "netzwerkarbeit": {{
      "elternarbeit": true,
      "kindergarten": false,
      "schule": false,
      "sonstige": false
    }}
  }},
  "foerderziele": [
    {{
      "icf_code": "D350",
      "zielformulierung": "Konversationsfaehigkeiten verbessern",
      "ist_stand": "Konkrete Beobachtung aus Protokollen (2-3 Saetze)",
      "erreicht": 2,
      "grund_nichterreichung": null
    }}
  ],
  "bereiche": {{
    "selbstversorgung": {{"aktiv": true, "text": "Individualisierter Text..."}},
    "gesellschaft_freizeit": {{"aktiv": false, "text": ""}}
  }},
  "umweltfaktoren": {{
    "kommunikation": {{"aktiv": true, "text": "..."}},
    "wahrnehmung": {{"aktiv": false, "text": ""}}
  }},
  "besondere_faehigkeiten": "Staerken des Klienten",
  "neue_ziele": [
    {{"icf_code": "D7503", "zielformulierung": "...", "ist_stand": "..."}}
  ],
  "empfehlung": {{
    "verlaengerung": true,
    "begruendung": ["therapieziele_nicht_erreicht"],
    "umfang": "Individuelle Einzelfoerderung gemaess Hilfeplan",
    "sonstige_empfehlung": ""
  }},
  "abschluss": {{
    "aktuelle_entwicklungen": "Zusammenfassender Absatz...",
    "bedingungsmodell": "Wenn X, dann Y - Prognose..."
  }}
}}

FOERDERZIELE -- HILFEPLAN ALS PRIMAERQUELLE (WICHTIG!):
- Wenn ein HILFEPLAN vorliegt, verwende den AKTUELLSTEN Hilfeplan!
  Dessen Rahmenziele und Ergebnisziele muessen als Foerderziele
  uebernommen werden! Formuliere sie woertlich oder sinngemaess.
- Ordne jedes Hilfeplan-Ziel dem passenden ICF-Code zu.
- Beschreibe im ist_stand den aktuellen Stand anhand der Protokoll-Beobachtungen.
- Nur wenn KEIN Hilfeplan vorliegt: Ziele aus dem Foerderverlauf ableiten.
- Themen die waehrend der Foerderung wichtig waren, aber NICHT zu den
  Hilfeplan-Zielen passen, gehoeren in die NEUE_ZIELE Tabelle.
- Beispiel: Hilfeplan sagt "Ich kann auf Menschen zugehen" -> foerderziele
  mit passendem ICF-Code, ist_stand aus Protokollen, erreicht-Bewertung.
  Thema "Emotionsregulation" war auch wichtig, steht aber nicht im Hilfeplan
  -> kommt in neue_ziele.

ZIELERREICHUNG (fuer foerderziele.erreicht):
- 1 = nicht erreicht
- 2 = teilweise erreicht
- 3 = vollstaendig erreicht

GRUND NICHTERREICHUNG (fuer foerderziele.grund_nichterreichung):
- null = kein Grund (bei erreicht=3)
- 1 = Foerderzeitraum zu kurz
- 2 = Veraenderte Rahmenbedingungen
- 3 = Entwicklungsbedingt noch nicht moeglich
- 4 = Sonstiges

CHECKBOXEN - THERAPIEANGEBOT (stammdaten.therapieangebot):
- einzelfoerderung (bool): Einzelfoerderung - Default: true
- gruppenfoerderung (bool): Gruppenfoerderung - Default: false
- co_foerderung (bool): Co-Foerderung - Default: false
- foerderdiagnostik (bool): Foerderdiagnostik - Default: false

CHECKBOXEN - NETZWERKARBEIT (stammdaten.netzwerkarbeit):
- elternarbeit (bool): Elternarbeit - Default: true
- kindergarten (bool): Kindergarten - Default: false
- schule (bool): Schule - Default: false
- sonstige (bool): Sonstige Stellen - Default: false

BEGRUENDUNGEN (fuer empfehlung.begruendung Array):
Bei Verlaengerung (verlaengerung: true):
- "therapieziele_nicht_erreicht" -> Checkbox "Therapieziele noch nicht erreicht"
- "uebergang_lebensbereich" -> Checkbox "Uebergang in den naechsten Lebensbereich"
- "krise_erhoehter_bedarf" -> Checkbox "Krise / erhoehter Bedarf"
- "sonstiges_verlaengerung" -> Checkbox "Sonstiges" (bei Verlaengerung)

Bei Beendigung (verlaengerung: false):
- "ziele_erreicht" -> Checkbox "Ziele erreicht"
- "andere_therapie_vorrangig" -> Checkbox "andere Therapie vorrangig"
- "pausierung" -> Checkbox "Pausierung"
- "sonstiges_beendigung" -> Checkbox "Sonstiges" (bei Beendigung)

JSON:
"""

        if custom_instructions:
            prompt += f"""=== ZUSÄTZLICHE ANWEISUNGEN ===

{custom_instructions}

"""

        return prompt

    def sanitize_llm_response(self, llm_response: str) -> str:
        """
        Entfernt technische Metadaten wie Pfade, Dateinamen und
        Dateisystem-Hinweise aus der LLM-Antwort.
        """
        import re

        if not llm_response:
            return ""

        path_patterns = (
            re.compile(r"[A-Za-z]:\\[^\s\"']+"),
            re.compile(r"(?:/[^/\s\"']+){2,}"),
        )
        leak_markers = (
            "data_roh",
            "data_ano",
            "data_bundled",
            "output_berichte",
            "prompt.txt",
            "llm_response.txt",
            "session_info.json",
            ".pipeline_lock",
            "ausgabepfad",
            "output_path",
        )
        workflow_markers = (
            "ich pruefe",
            "ich habe geprueft",
            "datei gefunden",
            "datei liegt",
            "datei befindet sich",
            "ordner enthaelt",
            "pfad:",
            "gespeichert:",
            "bericht erstellt:",
            "anonymisierter prompt:",
            "prompt-datei:",
        )

        cleaned_lines = []
        removed_any = False
        for raw_line in llm_response.splitlines():
            stripped = raw_line.strip()
            lower = stripped.lower()

            if any(marker in lower for marker in leak_markers):
                removed_any = True
                continue
            if any(lower.startswith(marker) for marker in workflow_markers):
                removed_any = True
                continue

            line = raw_line
            for pattern in path_patterns:
                if pattern.search(line):
                    removed_any = True
                    line = pattern.sub("[REDACTED_PATH]", line)
            cleaned_lines.append(line)

        cleaned = "\n".join(cleaned_lines).strip()
        if removed_any and not cleaned:
            raise ValueError(
                "LLM-Antwort enthielt nur Metadaten oder Dateisystemhinweise."
            )
        return cleaned or llm_response.strip()

    def _search_wissensdatenbank(self, topics: List[str], max_chars: int = 3000) -> str:
        """Durchsucht die Wissensdatenbank nach relevanten Inhalten."""
        results = []
        total_chars = 0

        for topic in topics:
            # Direkte Topic-Ordner
            topic_dir = WISSENSDATENBANK / topic
            if topic_dir.exists():
                for f in topic_dir.glob("*.md"):
                    if total_chars >= max_chars:
                        break
                    try:
                        content = f.read_text(encoding="utf-8")[:1000]
                        results.append(f"[{topic}/{f.name}]\n{content}")
                        total_chars += len(content)
                    except (OSError, UnicodeDecodeError):
                        pass

            # Suche in allen .md Dateien
            for f in WISSENSDATENBANK.rglob("*.md"):
                if total_chars >= max_chars:
                    break
                try:
                    content = f.read_text(encoding="utf-8")
                    if topic.lower() in content.lower():
                        excerpt = content[:500]
                        results.append(f"[{f.relative_to(WISSENSDATENBANK)}]\n{excerpt}")
                        total_chars += len(excerpt)
                except (OSError, UnicodeDecodeError):
                    pass

        return "\n\n".join(results[:10])  # Max 10 Eintraege

    # ─────────────────────────────────────────────────────────────
    # Schritt 6: Bericht generieren
    # ─────────────────────────────────────────────────────────────

    def generate_report(
        self,
        session: WorkflowSession,
        llm_response: str,
        auto_deanonymize: bool = True,
        report_data: Optional[Dict] = None
    ) -> Path:
        """
        Generiert das finale Word-Dokument.

        Versucht zuerst JSON zu parsen und den Generator zu nutzen.
        Fallback: Direktes Template-Fuellen mit Markdown-Text.

        Args:
            session: Aktive Session
            llm_response: Antwort vom LLM (JSON oder Markdown-Text)
            auto_deanonymize: Automatisch de-anonymisieren
            report_data: Optional - strukturierte Daten fuer Platzhalter

        Returns:
            Pfad zum fertigen Dokument
        """
        filtered_response = self.sanitize_llm_response(llm_response)

        # Versuche JSON zu parsen
        json_data = self._extract_json_from_response(filtered_response)

        if json_data:
            # JSON gefunden -> nutze den Generator
            return self._generate_from_json(session, json_data, auto_deanonymize)

        # Fallback: Alter Markdown-basierter Ansatz
        return self._generate_from_markdown(
            session, filtered_response, auto_deanonymize, report_data
        )

    def _extract_json_from_response(self, llm_response: str) -> Optional[Dict]:
        """
        Extrahiert JSON aus der LLM-Response.

        Behandelt verschiedene Formate:
        - Reines JSON
        - JSON in Markdown-Codeblock (```json ... ```)
        - JSON nach Text
        """
        text = llm_response.strip()

        # Fall 1: Markdown-Codeblock
        code_start = text.find("```")
        if code_start != -1:
            body_start = text.find("\n", code_start + 3)
            if body_start == -1:
                body_start = code_start + 3
            else:
                body_start += 1
            code_end = text.find("```", body_start)
        else:
            body_start = -1
            code_end = -1
        if body_start != -1 and code_end != -1:
            try:
                return json.loads(text[body_start:code_end].strip())
            except json.JSONDecodeError:
                pass

        # Fall 2: Reines JSON (beginnt mit {)
        if text.startswith('{'):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                pass

        # Fall 3: JSON irgendwo im Text
        json_start = text.find("{")
        json_end = text.rfind("}")
        if json_start != -1 and json_end > json_start:
            try:
                return json.loads(text[json_start:json_end + 1])
            except json.JSONDecodeError:
                pass

        return None

    def _generate_from_json(
        self,
        session: WorkflowSession,
        json_data: Dict,
        auto_deanonymize: bool
    ) -> Path:
        """Generiert Bericht aus JSON-Daten mit dem Generator."""
        # De-Anonymisierung der JSON-Daten vorab (damit auch der Markdown-Fallback
        # bereits vollstaendig de-anonymisierte Daten erhaelt, falls generator.py fehlt)
        if auto_deanonymize and session.profile:
            json_data = self._deanonymize_json(json_data, session.profile)
            original_name = session.profile.original_name
        else:
            original_name = session.profile.tarnname if session.profile else "Klient"

        generator_path = _generator_path()
        if os.environ.get("FOERDERBERICHT_GENERATOR", "").strip() and not generator_path.is_file():
            session.error_message = "Generator nicht gefunden. FOERDERBERICHT_GENERATOR prüfen."
            session.status = "error"
            return None
        template_path = _template_path()
        if generator_path.is_file() and template_path.is_file():
            try:
                # Generator importieren - Direkter Pfad, da 'agents' mit hub/agents.py kollidiert
                import sys
                import importlib.util
                spec = importlib.util.spec_from_file_location("report_generator", str(generator_path))
                generator_mod = importlib.util.module_from_spec(spec)
                # Generator braucht Zugriff auf seine Nachbar-Module
                gen_dir = str(generator_path.parent)
                if gen_dir not in sys.path:
                    sys.path.insert(0, gen_dir)
                spec.loader.exec_module(generator_mod)
                fill_template = generator_mod.fill_template

                # Output-Pfad
                safe_name = "".join(c for c in original_name if c.isalnum() or c in " -_").strip()
                timestamp = datetime.now().strftime("%Y%m%d")
                output_name = f"Foerderbericht_{safe_name}_{timestamp}.docx"
                output_dir = self._output_dir(session)
                output_dir.mkdir(parents=True, exist_ok=True)
                output_path = output_dir / output_name

                from docx import Document

                with tempfile.TemporaryDirectory(prefix=".report-", dir=output_dir) as staging:
                    rendered = Path(staging) / output_name
                    result = fill_template(
                        template_path=str(template_path),
                        report_data=json_data,
                        output_path=str(rendered),
                    )
                    if not result.success:
                        session.error_message = f"Generator-Fehler: {'; '.join(result.errors)}"
                        session.status = "error"
                        return None
                    if rendered.is_symlink() or not rendered.is_file():
                        raise OSError("Generator hat keine Arbeitsdatei geliefert.")
                    Document(rendered)
                    rendered.replace(output_path)

                session.output_path = output_path
                session.status = "completed"
                return output_path
            except Exception as exc:
                # Vorhandener Generator, der scheitert: Fehler, kein stiller Ersatzbericht.
                print("[FEHLER] fill_template Exception")
                session.error_message = f"Generator-Fehler: {type(exc).__name__}"
                session.status = "error"
                return None

        # Vorlagen-Fallback nur ohne privaten Generator: JSON-Felder in die {{PLATZHALTER}} der
        # Vorlage; ohne Vorlage meldet _generate_from_markdown den Fehler. json_data ist oben
        # bereits de-anonymisiert, daher keine zweite Rueckuebersetzung.
        owners: Dict[str, str] = {}
        flat = _flatten_report(json_data, owners)
        fields: Dict[str, Tuple[Optional[str], str]] = {k: (v, owners[k]) for k, v in flat.items()}
        fields.update(_schema_fields(json_data))
        return self._generate_from_markdown(
            session,
            _report_markdown(json_data),
            auto_deanonymize,
            json_data,
            content_already_deanonymized=True,
            fields=fields,
        )

    def _deanonymize_json(self, data: Dict, profile: TempAnonymProfile) -> Dict:
        """De-anonymisiert alle String-Werte in einem JSON-Dict rekursiv."""
        # get_reverse_mappings() bevorzugt bei Kollisionen bereits den
        # laengsten (vollstaendigsten) Originalwert -- eine zusaetzliche,
        # NAIVE Vorname/Nachname-Zerlegung (frueher hier per .split() ohne
        # Beruecksichtigung von "Nachname, Vorname"-Kommas) ist nicht mehr
        # noetig und war Ursache falscher Teil-Rueckuebersetzungen (z.B.
        # Fake-Vorname reversierte auf ein falsches Namensfragment).
        reverse_mappings = profile.get_reverse_mappings()

        if profile.tarnname and profile.original_name:
            reverse_mappings[profile.tarnname] = profile.original_name
            reverse_mappings[profile.tarnname.upper()] = profile.original_name.upper()
            # Fake-Geburtsdatum -> echtes (falls vorhanden)
            if profile.fake_geburtsdatum:
                # Suche das echte Geburtsdatum in den Datum-Mappings
                for orig_date, fake_date in reversed(list(profile.mappings.get("dates", {}).items())):  # Hauptform gewinnt
                    reverse_mappings[fake_date] = orig_date

        def deanon_value(value):
            if isinstance(value, str):
                return _restore_original_values(value, reverse_mappings)
            elif isinstance(value, dict):
                return {k: deanon_value(v) for k, v in value.items()}
            elif isinstance(value, list):
                return [deanon_value(item) for item in value]
            else:
                return value

        return deanon_value(data)

    def _generate_from_markdown(
        self,
        session: WorkflowSession,
        llm_response: str,
        auto_deanonymize: bool,
        report_data: Optional[Dict],
        *,
        content_already_deanonymized: bool = False,
        fields: Optional[Dict[str, Tuple[Optional[str], str]]] = None,
    ) -> Path:
        """Fallback: Generiert Bericht aus Markdown-Text ohne doppelte Rückersetzung."""
        try:
            from docx import Document
        except ImportError:
            session.error_message = "python-docx nicht installiert"
            session.status = "error"
            return None

        # Text de-anonymisieren
        if auto_deanonymize and session.profile:
            final_text = (
                llm_response if content_already_deanonymized else
                self._deanonymize_text(llm_response, session.profile)
            )
            original_name = session.profile.original_name
        else:
            final_text = llm_response
            original_name = session.profile.tarnname if session.profile else "Klient"

        # Basis-Platzhalter aus Session/Profil
        placeholders = self._build_placeholders(
            session, final_text, report_data, auto_deanonymize=auto_deanonymize
        )
        # Felder aus dem Berichts-JSON gewinnen gegen Standardwerte und Abschnittserkennung
        for key, (value, _top) in (fields or {}).items():
            if value is not None:
                placeholders[key] = value
            elif key in _NO_DEFAULT_FIELDS:
                placeholders[key] = ""

        # Ohne Vorlage gibt es keinen Foerderbericht -- kein Ersatzdokument mit Rohtext/JSON.
        template_path = _template_path()
        if not template_path.exists():
            session.error_message = (
                f"Vorlage nicht gefunden: {template_path.name}. Pfad per Umgebungsvariable "
                "FOERDERBERICHT_TEMPLATE binden; es wird kein Ersatzdokument erzeugt."
            )
            session.status = "error"
            return None

        doc = Document(str(template_path))
        template_fields = _doc_placeholders(doc)
        # Platzhalter in Paragraphen ersetzen
        self._replace_placeholders_in_doc(doc, placeholders)
        self._report_template_warnings(session, doc, template_fields, report_data, fields)

        # ICF-Tabelle (Tabelle 3): Ziele mit Vorlagenzeile fuellen, Ziele ohne Zeile anhaengen
        # und melden -- kein Foerderziel faellt still weg.
        data = report_data or {}
        foerderziele = [z if isinstance(z, dict) else {"zielformulierung": str(z)}
                        for z in (data.get("foerderziele") or data.get("förderziele") or [])]
        if foerderziele and len(doc.tables) >= 3:
            icf_table = doc.tables[2]
            placeable = {code.strip().upper() for row in icf_table.rows for cell in row.cells
                         for code in re.findall(r"\{([^{}]+?)-(?:Ziel|Ist|E|G)\}", cell.text)}
            try:
                WordTemplateService().fill_icf_placeholders_and_cleanup(icf_table, foerderziele, header_rows=1)
            except Exception as exc:
                placeable = set()  # nichts sicher eingetragen: alle Ziele anhaengen
                session.warnings.append(f"ICF-Tabelle nicht gefuellt ({type(exc).__name__})")
            extra = [z for z in foerderziele if str(z.get("icf_code") or "").strip().upper() not in placeable]

            def mark(value):  # Schreibweise wie fill_icf_placeholders_and_cleanup: "(2)"
                return f"({value})" if isinstance(value, int) and not isinstance(value, bool) else ""

            for ziel in extra:
                values = (ziel.get("icf_code"), ziel.get("kapitel"), ziel.get("zielformulierung"),
                          ziel.get("ist_stand"), mark(ziel.get("erreicht")), mark(ziel.get("grund_nichterreichung")))
                for cell, value in zip(icf_table.add_row().cells, values):
                    cell.text = str(value or "")
            if extra:
                session.warnings.append(
                    "Foerderziele ohne Zeile in der ICF-Tabelle (am Tabellenende angefuegt, bitte pruefen): "
                    + ", ".join(str(z.get("icf_code") or "ohne Code") for z in extra)
                )

        # Neue Ziele (Tabelle 4): Zeile 0 ist der Kopf; reicht die Vorlage nicht, kommen Zeilen dazu
        neue_ziele = [z if isinstance(z, dict) else {"zielformulierung": str(z)}
                      for z in (data.get("neue_ziele") or [])]
        if neue_ziele and len(doc.tables) >= 4:
            svc = WordTemplateService()
            table = doc.tables[3]
            added = 0
            for row_idx, ziel in enumerate(neue_ziele, start=1):
                if row_idx >= len(table.rows):
                    table.add_row()
                    added += 1
                for col, key in enumerate(("icf_code", "kapitel", "zielformulierung", "ist_stand")):
                    svc.set_cell_text(table, row_idx, col, str(ziel.get(key) or ""))
            if added:
                session.warnings.append(f"Tabelle der neuen Ziele um {added} Zeile(n) erweitert (bitte pruefen)")

        # Speichern
        safe_name = "".join(c for c in original_name if c.isalnum() or c in " -_").strip()
        timestamp = datetime.now().strftime("%Y%m%d")
        output_name = f"Foerderbericht_{safe_name}_{timestamp}.docx"
        output_dir = self._output_dir(session)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / output_name

        try:
            with tempfile.TemporaryDirectory(prefix=".report-", dir=output_dir) as staging:
                rendered = Path(staging) / output_name
                doc.save(str(rendered))
                rendered.replace(output_path)
        except OSError:
            session.error_message = "Der Bericht konnte nicht gespeichert werden."
            session.status = "error"
            return None

        session.output_path = output_path
        session.status = "completed"

        return output_path

    @staticmethod
    def _report_template_warnings(session, doc, template_fields, report_data, fields) -> None:
        """Echte Luecken melden: fehlende Daten, unaufgeloeste Felder, Inhalt ohne Platz."""
        fields = fields or {}
        missing = sorted(k for k, (v, _top) in fields.items() if v is None and k in template_fields)
        if missing:
            session.warnings.append("Daten fehlen fuer Vorlagenfelder: " + ", ".join(missing))
        unresolved = sorted(_doc_placeholders(doc) - set(missing))
        if unresolved:
            session.warnings.append("Vorlagenfelder ohne Inhalt: " + ", ".join(unresolved))
        if not fields:
            return
        used = {top for k, (_v, top) in fields.items() if k in template_fields}
        if len(doc.tables) >= 3:
            used.update(("foerderziele", "förderziele"))
        if len(doc.tables) >= 4:
            used.add("neue_ziele")
        unused = sorted(
            k for k, v in (report_data or {}).items()
            if k not in used and _report_text(v).strip()
        )
        if unused:
            session.warnings.append("Inhalt ohne Platz in der Vorlage: " + ", ".join(unused))

    def _deanonymize_text(self, text: str, profile: TempAnonymProfile) -> str:
        """De-anonymisiert Text (Tarnname -> Original)."""
        reverse_mappings = profile.get_reverse_mappings()
        if profile.tarnname and profile.original_name:
            reverse_mappings[profile.tarnname] = profile.original_name
            reverse_mappings[profile.tarnname.upper()] = profile.original_name.upper()
            if profile.fake_geburtsdatum:
                for orig_date, fake_date in reversed(list(profile.mappings.get("dates", {}).items())):  # Hauptform gewinnt
                    reverse_mappings[fake_date] = orig_date
        return _restore_original_values(text, reverse_mappings)

    def _build_placeholders(
        self,
        session: WorkflowSession,
        llm_text: str,
        report_data: Optional[Dict] = None,
        *,
        auto_deanonymize: bool = True,
    ) -> Dict[str, str]:
        """
        Erstellt Platzhalter-Mapping aus Session und LLM-Text.

        Die Platzhalter im Template haben das Format {{NAME}}.
        """
        import re

        placeholders = {}

        # Basis-Daten aus Profil
        if session.profile:
            original_name = (
                session.profile.original_name if auto_deanonymize else session.profile.tarnname
            )
            # Name aufteilen
            name_parts = original_name.split()
            if len(name_parts) >= 2:
                vorname = name_parts[0]
                nachname = " ".join(name_parts[1:])
            else:
                vorname = original_name
                nachname = ""

            # Bei "Nachname, Vorname" Format
            if ", " in original_name:
                parts = original_name.split(", ")
                nachname = parts[0]
                vorname = parts[1] if len(parts) > 1 else ""

            placeholders["NAME"] = original_name
            placeholders["VORNAME"] = vorname
            placeholders["NACHNAME"] = nachname

            # Geburtsdatum (aus Mappings extrahieren)
            for orig, tarn in session.profile.mappings.get("dates", {}).items():
                placeholders["GEBURTSDATUM"] = orig if auto_deanonymize else tarn
                break

        # Datum/Zeitraum
        placeholders["DATUM"] = datetime.now().strftime("%d.%m.%Y")
        placeholders["BERICHTSZEITRAUM"] = "01.01.2025 - 31.12.2025"

        # Wenn strukturierte Daten übergeben wurden
        if report_data:
            placeholders.update({k: v for k, v in report_data.items() if isinstance(v, str)})

        # LLM-Text parsen und Abschnitte extrahieren
        sections = self._parse_llm_sections(llm_text)
        placeholders.update(sections)

        # Erweiterte Platzhalter aus dem Generator (damit sie im Fallback zumindest leer sind)
        # und nicht als {{TAG}} im Dokument bleiben
        extended_defaults = {
            "{{SACHBEARBEITER}}": "",
            "{{KOSTENZUSAGE_ENDE}}": "",
            "{{WEITERBEWILLIGUNG_AB}}": "",
            "{{FOERDERUNGSBEGINN}}": "",
            "{{DIAGNOSE_1}}": "",
            "{{THERAPEUT_EINZEL}}": "",  # User-specific: set your name here
            "{{THERAPEUT_GRUPPE}}": "",
            "{{KOPIE_AN}}": "",
            "{{UMFANG}}": "",
            "{{SONSTIGE_EMPFEHLUNG}}": "",
            "{{Weiterbewilligung oder Beendigung}}": "Weiterbewilligung",
            "{{Empfehlung}}": "die Weiterbewilligung",
            "{{Zeichen Amtschreiben}}": "",
            "{{AKTUELLE_ENTWICKLUNGEN}}": sections.get("AKTUELLE_ENTWICKLUNGEN", ""),
            "{{BEDINGUNGSMODELL}}": "",
            "{{BESONDERE_FAEHIGKEITEN}}": "",
            "{{AMT_ADRESSE}}": "",
            "{{LANDKREIS}}": "",
            "{{BEREICH_MOBILITAET}}": "",
            "{{BEREICH_SELBSTVERSORGUNG}}": sections.get("BEREICH_SELBSTVERSORGUNG", ""),
            "{{BEREICH_HAUSHALT}}": "",
            "{{BEREICH_LEBENSBEREICHE}}": "",
            "{{BEREICH_GESELLSCHAFT_FREIZEIT}}": "",
            "{{UMWELT_WAHRNEHMUNG}}": "",
            "{{UMWELT_KOMMUNIKATION}}": sections.get("BEREICH_KOMMUNIKATION", ""), # Mapping auf Kommunikation
            "{{UMWELT_KOGNITION_MOTORIK}}": "",
            "{{UMWELT_MEDIZINISCHES}}": ""
        }
        
        # Nur Keys uebernehmen die noch nicht existieren
        for key, val in extended_defaults.items():
            if key not in placeholders and key.strip("{}") not in placeholders:
                # Key ist z.B. "{{SACHBEARBEITER}}", placeholders hat oft nur "SACHBEARBEITER" (ohne klammern)
                # WordTemplateService._replace_placeholders_in_doc erwartet keys MIT klammern fuer replace_in_text
                # ABER die `placeholders` map hier mischt keys mit und ohne Klammern?
                # Schauen wir _replace_placeholders_in_doc an: 
                #   key = match.group(1) -> WITHOUT braces
                #   placeholders.get(key)
                
                # Also muessen die Keys OHNE Klammern in die Map!
                clean_key = key.replace("{", "").replace("}", "")
                placeholders[clean_key] = val

        return placeholders

    def _parse_llm_sections(self, llm_text: str) -> Dict[str, str]:
        """
        Parst den LLM-Text und extrahiert Abschnitte fuer Platzhalter.

        Erkennt Markdown-Ueberschriften und ordnet sie Template-Platzhaltern zu.
        """
        import re

        sections = {}

        # Mapping von Ueberschriften zu Platzhaltern
        section_mapping = {
            "aktuelle situation": "AKTUELLE_SITUATION",
            "lebenssituation": "AKTUELLE_ENTWICKLUNGEN",
            "schulische": "AKTUELLE_ENTWICKLUNGEN",
            "familiäre": "AKTUELLE_ENTWICKLUNGEN",
            "d3": "BEREICH_KOMMUNIKATION",
            "kommunikation": "BEREICH_KOMMUNIKATION",
            "d5": "BEREICH_SELBSTVERSORGUNG",
            "selbstversorgung": "BEREICH_SELBSTVERSORGUNG",
            "d7": "BEREICH_INTERAKTION",
            "interpersonell": "BEREICH_INTERAKTION",
            "beziehung": "BEREICH_INTERAKTION",
            "d2": "BEREICH_AUFGABEN",
            "allgemeine aufgaben": "BEREICH_AUFGABEN",
            "zusammenfassung": "ZUSAMMENFASSUNG",
            "empfehlung": "Empfehlung",
            "gesamteinschätzung": "ZUSAMMENFASSUNG",
        }

        # Aktuellen Abschnitt tracken
        current_section = None
        current_content = []

        for line in llm_text.split("\n"):
            # Markdown-Ueberschrift erkennen
            if line.startswith("#"):
                # Vorherigen Abschnitt speichern
                if current_section and current_content:
                    sections[current_section] = "\n".join(current_content).strip()
                    current_content = []

                # Neuen Abschnitt bestimmen
                header = re.sub(r"^#+\s*", "", line).lower().strip()
                # Fix: Nur führende Ziffern/Punkte entfernen (z.B. "1. " oder "D3. ")
                header_clean = re.sub(r"^[\d\w]+\.\s*", "", header).strip()

                current_section = None
                for key, placeholder in section_mapping.items():
                    # Prüfe sowohl den originalen Header als auch den bereinigten
                    if key in header or key in header_clean:
                        current_section = placeholder
                        break
            elif current_section:
                current_content.append(line)

        # Letzten Abschnitt speichern
        if current_section and current_content:
            sections[current_section] = "\n".join(current_content).strip()

        # Gesamttext als Fallback
        sections["BERICHT_TEXT"] = llm_text

        return sections

    def _replace_placeholders_in_doc(self, doc, placeholders: Dict[str, str]):
        """
        Ersetzt {{PLATZHALTER}} im gesamten Word-Dokument.
        """
        import re

        def replace_in_text(text: str) -> str:
            """Ersetzt alle {{XXX}} Platzhalter (auch mit Leerzeichen)."""
            def replacer(match):
                key = match.group(1).strip()
                return placeholders.get(key, match.group(0))  # Original behalten wenn nicht gefunden

            # FIX: [^}]+ statt \w+ erlaubt Leerzeichen und Sonderzeichen in Platzhaltern
            return re.sub(r"\{\{([^}]+)\}\}", replacer, text)

        def replace_in_paragraph(paragraph):
            """Ersetzt Platzhalter in einem Paragraph."""
            # Volltext des Paragraphs
            full_text = paragraph.text
            if "{{" not in full_text:
                return

            new_text = replace_in_text(full_text)
            if new_text != full_text:
                # Text ersetzen (einfache Methode)
                # Alle Runs löschen und neuen Text setzen
                for run in paragraph.runs:
                    run.text = ""
                if paragraph.runs:
                    paragraph.runs[0].text = new_text
                else:
                    paragraph.add_run(new_text)

        def replace_in_table(table):
            """Ersetzt Platzhalter in Tabellenzellen."""
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        replace_in_paragraph(paragraph)

        # Hauptdokument
        for paragraph in doc.paragraphs:
            replace_in_paragraph(paragraph)

        # Tabellen
        for table in doc.tables:
            replace_in_table(table)

        # Header und Footer
        for section in doc.sections:
            for header in [section.header, section.first_page_header, section.even_page_header]:
                if header:
                    for paragraph in header.paragraphs:
                        replace_in_paragraph(paragraph)
            for footer in [section.footer, section.first_page_footer, section.even_page_footer]:
                if footer:
                    for paragraph in footer.paragraphs:
                        replace_in_paragraph(paragraph)

    # ─────────────────────────────────────────────────────────────
    # Schritt 7: Cleanup
    # ─────────────────────────────────────────────────────────────

    def _deep_cleanup(self, directory: Path, delete_root: bool = False):
        """
        Löscht rekursiv alle Dateien und leere Ordner in einem Verzeichnis.

        Im Gegensatz zu shutil.rmtree funktioniert dies auch bei OneDrive-Sync,
        da zuerst alle Dateien gelöscht werden und dann bottom-up die leeren
        Ordner entfernt werden.

        Args:
            directory: Zu bereinigendes Verzeichnis
            delete_root: Auch das Root-Verzeichnis löschen (Default: False)
        """
        if not directory.exists():
            return

        # Phase 1: Alle Dateien löschen (rekursiv)
        for f in directory.rglob("*"):
            if f.is_file():
                try:
                    f.unlink()
                except (PermissionError, OSError):
                    pass  # OneDrive sync kann Dateien sperren

        # Phase 2: Leere Ordner löschen (bottom-up)
        # Sortiere nach Pfadlänge absteigend, damit tiefste Ordner zuerst gelöscht werden
        all_dirs = sorted(
            [d for d in directory.rglob("*") if d.is_dir()],
            key=lambda p: len(p.parts),
            reverse=True
        )
        for d in all_dirs:
            try:
                if d.exists() and not any(d.iterdir()):
                    d.rmdir()
            except (PermissionError, OSError):
                pass

        # Phase 3: Root-Verzeichnis löschen falls gewünscht
        if delete_root:
            try:
                if directory.exists() and not any(directory.iterdir()):
                    directory.rmdir()
            except (PermissionError, OSError):
                pass

    def cleanup(self, session: WorkflowSession, keep_output: bool = True):
        """
        Räumt den Arbeitsordner der Web-Sitzung oder die Zwischenprodukte des lokalen Ablaufs auf.

        Args:
            session: Aktive Session
            keep_output: Output-Ordner behalten (Default: True)
        """
        if session.workspace:
            session.workspace.cleanup()
        else:
            # Legacy-Aufrufer verwalten ihren Rohdatenordner selbst.
            ano_dir = self._working_dir(session, "data_ano")
            if ano_dir.exists():
                for f in ano_dir.iterdir():
                    try:
                        if f.is_file():
                            f.unlink()
                    except PermissionError:
                        pass

        # Profil-Cleanup
        if session.profile:
            session.profile.cleanup()

        # Session entfernen
        if session.session_id in self._sessions:
            del self._sessions[session.session_id]

    def cleanup_all(self):
        """Räumt alle Sessions und temporären Daten auf."""
        for session_id in list(self._sessions.keys()):
            session = self._sessions[session_id]
            self.cleanup(session)


# ═══════════════════════════════════════════════════════════════
# Convenience-Funktionen
# ═══════════════════════════════════════════════════════════════

def quick_report(
    input_folder: Path,
    client_name: str,
    geburtsdatum: str = "",
    berichtszeitraum: str = "01.01.2025 - 31.12.2025"
) -> Tuple[str, Path]:
    """
    Schneller Workflow: Ordner -> Prompt (ohne LLM-Aufruf).

    Args:
        input_folder: Ordner mit Quelldokumenten
        client_name: Name des Klienten
        geburtsdatum: Geburtsdatum
        berichtszeitraum: Berichtszeitraum

    Returns:
        (prompt, data_path) - Prompt und Pfad zu den Daten

    Raises:
        PromptPrivacyError: ohne Namenserkennung oder lesbares Geburtsdatum, bevor eine Datei kopiert
            wird (R6-4, R7-F1).
    """
    require_cloud_ner()  # der Prompt ist fuer ein Cloud-Modell bestimmt (CLI "generate" sendet ihn)
    geburtsdatum = require_birth_date(geburtsdatum)
    service = ReportWorkflowService()
    session = service.start_session()

    # Pruefen ob input_folder bereits in data_roh/ liegt
    data_roh_dir = service.base_path / "data_roh"
    is_in_data = False
    try:
        input_folder.relative_to(data_roh_dir)
        is_in_data = True
    except ValueError:
        pass

    if is_in_data:
        # Daten liegen bereits in data_roh/ - nicht kopieren!
        print(f"[INFO] Daten bereits in data_roh/ - ueberspringe Import")
        session.status = "importing"
        session.input_files = list(input_folder.rglob("*"))
    else:
        # Import aus externem Ordner
        service.import_from_folder(session, input_folder)

    # Profil
    service.create_temp_profile(session, client_name, geburtsdatum, scan_folder=input_folder)

    # Anonymisieren - scan direkt den input_folder wenn in data/
    if is_in_data:
        result = service.anonymize_to_bundles_from_folder(session, input_folder)
    else:
        result = service.anonymize_to_bundles(session)

    # Prompt generieren
    prompt = service.generate_prompt(session, berichtszeitraum=berichtszeitraum)

    return prompt, service.base_path


def list_pending_reports() -> List[Dict]:
    """Listet alle Ordner in der Quarantine die verarbeitet werden koennten."""
    quarantine_dir = BACH_BASE / "user" / "foerderplaner" / "_incoming_quarantine"

    if not quarantine_dir.exists():
        return []

    results = []
    for folder in quarantine_dir.iterdir():
        if folder.is_dir() and not folder.name.startswith("."):
            file_count = len(list(folder.rglob("*")))
            results.append({
                "name": folder.name,
                "path": str(folder),
                "files": file_count
            })

    return results


# ═══════════════════════════════════════════════════════════════
# CLI Interface
# ═══════════════════════════════════════════════════════════════

def main():
    """CLI Einstiegspunkt."""
    import sys

    if len(sys.argv) < 2:
        print("Report Workflow Service v1.0.0")
        print()
        print("Usage:")
        print("  python report_workflow_service.py prompt <ordner> <name> [geb]   - Nur Prompt generieren")
        print("  python report_workflow_service.py generate <ordner> <name> [geb] - Kompletter Workflow (LLM + Bericht)")
        print("  python report_workflow_service.py list                           - Wartende Ordner anzeigen")
        print("  python report_workflow_service.py test                           - Schnelltest")
        print()
        print("Beispiel:")
        print("  python report_workflow_service.py generate \"data_roh/Mustermann, Max\" \"Max Mustermann\" \"01.01.2015\"")
        return

    cmd = sys.argv[1]

    if cmd == "prompt":
        if len(sys.argv) < 4:
            print("Fehler: Ordner und Name angeben")
            return

        folder = Path(sys.argv[2])
        name = sys.argv[3]
        geb = sys.argv[4] if len(sys.argv) > 4 else ""  # ohne Datum sperrt quick_report (R7-F1)

        print(f"Generiere Prompt fuer: {name}")
        prompt, data_path = quick_report(folder, name, geb)

        print(f"\n{'='*60}")
        print(prompt[:2000])
        print(f"{'='*60}")
        print(f"\nVollstaendiger Prompt: {len(prompt)} Zeichen")
        print(f"Daten unter: {data_path}")

    elif cmd == "list":
        pending = list_pending_reports()
        if pending:
            print("Wartende Ordner:")
            for item in pending:
                print(f"  - {item['name']} ({item['files']} Dateien)")
        else:
            print("Keine wartenden Ordner")

    elif cmd == "test":
        print("[TEST] Report Workflow Service")

        service = ReportWorkflowService()
        session = service.start_session()
        print(f"  Session: {session.session_id}")

        # Profil erstellen
        profile = service.create_temp_profile(
            session,
            "Max Mustermann",
            "15.03.2016",
            additional_terms=["Musterstr. 5", "030 23125005"]
        )
        print(f"  Tarnname: {profile.tarnname}")
        print(f"  Fake-Geb: {profile.fake_geburtsdatum}")
        print(f"  Mappings: {len(profile.get_all_mappings())} Eintraege")

        # Cleanup
        service.cleanup(session)
        print("\n[OK] Test abgeschlossen")

    elif cmd == "generate":
        # Kompletter Workflow: Prompt -> LLM -> Bericht
        if len(sys.argv) < 4:
            print("Fehler: Ordner und Name angeben")
            print("Usage: python report_workflow_service.py generate <ordner> <name> [geburtsdatum]")
            return

        folder = Path(sys.argv[2])
        name = sys.argv[3]
        geb = sys.argv[4] if len(sys.argv) > 4 else ""  # ohne Datum sperrt quick_report (R7-F1)

        print(f"=== BERICHTERSTELLUNG fuer: {name} ===\n")

        # Schritt 1: Prompt generieren
        print("[1/3] Generiere Prompt und Bundles...")
        prompt, data_path = quick_report(folder, name, geb)
        print(f"      Prompt: {len(prompt)} Zeichen")

        # Prompt in Datei speichern
        prompt_file = data_path / "data_bundled" / "prompt.txt"
        prompt_file.parent.mkdir(parents=True, exist_ok=True)
        prompt_file.write_text(prompt, encoding="utf-8")
        print(f"      Gespeichert: {prompt_file}")

        # Schritt 2: LLM-Verarbeitung (Claude API oder vorhandene Antwort)
        print("\n[2/3] LLM-Verarbeitung...")

        response_file = data_path / "data_bundled" / "llm_response.txt"

        # Pruefen ob bereits eine LLM-Antwort existiert
        if response_file.exists() and response_file.stat().st_size > 100:
            print(f"      Vorhandene LLM-Antwort gefunden: {response_file}")
            llm_response = response_file.read_text(encoding="utf-8")
            print(f"      LLM-Antwort: {len(llm_response)} Zeichen")
        else:
            # Automatisch an Claude API senden
            try:
                import anthropic
                print("      Sende Prompt an Claude API...")
                client = anthropic.Anthropic()
                message = client.messages.create(
                    model="claude-sonnet-4-20250514",
                    max_tokens=8192,
                    messages=[{"role": "user", "content": prompt}]
                )
                llm_response = message.content[0].text
                # Antwort speichern fuer Wiederverwendung
                response_file.parent.mkdir(parents=True, exist_ok=True)
                response_file.write_text(llm_response, encoding="utf-8")
                print(f"      Claude-Antwort: {len(llm_response)} Zeichen")
                print(f"      Gespeichert: {response_file}")
            except ImportError:
                print("\n      AKTION ERFORDERLICH (anthropic SDK nicht installiert):")
                print("      1. Oeffne den Prompt in: " + str(prompt_file))
                print("      2. Sende den Inhalt an Claude (z.B. via Claude Code oder Web)")
                print("      3. Speichere die Antwort in: " + str(response_file))
                print("      4. Fuehre diesen Befehl erneut aus")
                print("\n      Alternative: bach bericht finalize <ordner> <llm_response.txt>")
                return
            except Exception as e:
                print(f"\n      Claude API Fehler: {e}")
                print(f"      Prompt-Datei: {prompt_file}")
                print("      Manueller Fallback: Prompt an Claude senden, Antwort in " + str(response_file))
                return

        # Schritt 3: Bericht generieren
        print("\n[3/3] Erstelle Word-Dokument...")
        service = ReportWorkflowService()
        session = service.start_session()
        service.create_temp_profile(session, name, geb, scan_folder=folder)

        output_path = service.generate_report(session, llm_response)

        if output_path and output_path.exists():
            print(f"\n=== FERTIG ===")
            print(f"Bericht erstellt: {output_path}")
        else:
            print(f"\n=== FEHLER ===")
            print(f"Fehler: {session.error_message}")

    else:
        print(f"Unbekannter Befehl: {cmd}")


if __name__ == "__main__":
    main()
