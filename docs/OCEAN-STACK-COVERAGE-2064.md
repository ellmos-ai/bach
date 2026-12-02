# Ocean-Stack-Abdeckung: 12 Bindings vs. 11/10 in der Doku

**Stand:** Branch `task-4524` · **Status:** Analysebericht (Doku, keine Codeänderung)
**Gegenstand:** Widersprüche zwischen der kanonischen Modulliste im Code, den
Doku-Aussagen zu „11 kanonischen Modulen" und der Changelog-Aussage „10 Module",
sowie die daraus folgenden Harmonisierungsstellen.

---

## (a) Befundlage und Issue-Quelle

Der Ocean-Stack-Bridge-Code führt 12 kanonische Module. Die Begleitdokumentation
nennt an drei Stellen abweichende Zahlen (11, 11, 10) und verwendet zusätzlich
zwei nicht deckungsgleiche Schreibweisen für `stack_role`. Der Befund stammt aus
der Sichtung von `OCEAN-TRANSFER-PLAN.md`, `ROADMAP.md`, `CHANGELOG.md` und
`system/hub/_services/ocean_stack_bridge.py`.

Kanonische Quelle (Code):

- `system/hub/_services/ocean_stack_bridge.py:29-42` — `CANONICAL_MODULES` mit
  12 Einträgen: `ocean-resources`, `task-master`, `ellmos-worker`,
  `review-policy`, `escalation-ladder`, `persona-routing`, `learning-loop`,
  `agent-library`, `capability-views`, `governance-bridge`, `doc-keeper`,
  `agents-heart`.
- `ocean_stack_bridge.py:606` — Docstring: „all 12 canonical Ocean modules".
- `ocean_stack_bridge.py:608-621` — Binding-Dict mit 12 Modulen; `:620`
  `"agents-heart": ("agents_heart", load_agents_heart_module)`.

## (b) Zählungen: 12 (Code) vs. 11 (Plan/Roadmap) vs. 10 (Changelog)

| Quelle | Zahl | Module |
| --- | --- | --- |
| Code (`CANONICAL_MODULES`) | **12** | inkl. `doc-keeper`, `agents-heart` |
| `OCEAN-TRANSFER-PLAN.md:9`, `:17`, `:21` | 11 | Liste `:22-32` endet bei `doc-keeper`; `agents-heart` fehlt |
| `ROADMAP.md:21` | 11 | Liste `:22-32` (Punkte 1–11, `doc-keeper` als 11.) |
| `CHANGELOG.md:12` | 10 | ohne `doc-keeper` **und** ohne `agents-heart` |
| `CHANGELOG.md:14` | 10 | „8/8 Tests prüfen alle 10 produktiven Ocean-Seams" |

Bewertung: Die 11 in Plan/Roadmap ist ein **Vorsprung von einer Generation** —
`agents-heart` wurde nachgezogen, ohne die Liste zu verlängern. Die 10 im
Changelog ist ein **Rücksprung um zwei Generationen**: hier fehlen beide
zuletzt ergänzten Module. Die Code-Zahl 12 ist maßgeblich, weil sie zur
ausgeführten Ladelogik (`:608-621`) und zum Consumer-Test gehört.

## (c) Deprecated-Marker-Lücke: `__ocean_deprecated__` vs. `__bach_deprecated__`

`system/hub/_services/ocean_stack_bridge.py:45-50` definiert den Dekorator
`@deprecated_legacy_bach`. Er setzt **`__ocean_deprecated__ = True`** sowie
`__ocean_replacement__`; eine Warnung erscheint nur bei `BACH_WARN_DEPRECATED=1`.

`CHANGELOG.md:13` und `OCEAN-TRANSFER-PLAN.md:33-35` dokumentieren dagegen
`__bach_deprecated__ = True`. Dieses Attribut existiert im Code nicht. Folgen:

1. Wer die Doku liest und auf `__bach_deprecated__` prüft, erhält **kein
   Signal** — die Deprecation läuft still ins Leere.
2. Reverse-Abhängigkeiten (Altmodule, die noch gegen BACH zeigen) sind damit
   nicht automatisiert auffindbar; die Rückmodularisierung verliert ihre
   Messgröße.
3. `DEPRICATED.md` (Zeilenausschnitt 15–21) enthält **keinen** Eintrag zu
   `__ocean_deprecated__`; die Altlastenliste führt damit den aktuellen Marker
   nicht.

**Korrektur:** Doku auf `__ocean_deprecated__` / `__ocean_replacement__`
umschreiben; `DEPRICATED.md` um eine Zeile zum Marker und zum
`BACH_WARN_DEPRECATED`-Schalter ergänzen.

## (d) `stack_role`-Schreibweise: Bindestriche (Code) vs. Unterstriche (Doku)

- `ocean_stack_bridge.py:640-642` — Schema `bach.ocean-stack-bindings.v1`,
  `stack_role: "branded-partial-os-stack-of-ocean"`, `legacy_mode:
  "deprecated-fallback-only"` — **Bindestriche**.
- `OCEAN-TRANSFER-PLAN.md:20` — `stack_role: "branded_partial_os_stack_of_ocean"`
  — **Unterstriche**.
- `ROADMAP.md:20` — `stack_role: "branded_partial_os_stack_of_ocean"` —
  **Unterstriche**.

Bewertung: Es handelt sich um einen Identitäts-String, nicht um eine lesbare
Bezeichnung. Wer ihn aus der Doku übernimmt, erzeugt Bindings, die am
Schema-Vergleich scheitern (String-Ungleichheit). Die Code-Schreibweise
(Bindestriche) ist verbindlich, weil sie im Export-Dict tatsächlich emittiert
wird. **Korrektur:** beide Doku-Stellen auf Bindestriche umstellen; zusätzlich
festhalten, dass `stack_role` maschinenlesbar und damit schreibweisekritisch ist.

## (e) Consumer-Abdeckung: 11 von 12 Seams

Der Consumer-Test `system/tests/test_ocean_stack_consumption.py` umfasst 8
Testfälle und deckt 10–11 der 12 Seams ab. Explizit abgedeckt ist
`agents-heart` (`:272` `test_bach_consumes_agents_heart_assignment`, `:275`
`load_agents_heart_module`).

**Restlücke: `doc-keeper`.** Damit erklärt sich auch `CHANGELOG.md:14`
(„8/8 Tests … alle 10 produktiven Ocean-Seams"): Die Aussage ist doppelt
veraltet — sie zählt gegen eine 10er-Liste und behauptet Vollständigkeit, die
der Test nicht liefert. Die Formulierung „alle" ist irreführend und sollte
durch die tatsächlich geprüfte Seam-Zahl ersetzt oder um die offene Lücke
ergänzt werden.

## (f) Rückmodularisierungsregel und Doku-Harmonisierungsliste

**Regel (`OCEAN-TRANSFER-PLAN.md:37-52`, Nutzerstart 13.10.2026):** Neue
Fachlogik gehört bevorzugt in das zuständige Ocean-Modul; BACH behält nur einen
schmalen Adapter. Verfahren in drei Stufen: **anbinden → markieren →
entfernen**. Werkzeug dafür: 54 OCEAN-TRANSFER-Tasks (#1854–#1916) mit 64
Folgeaufgaben. Für den vorliegenden Bericht relevant: Stufe „markieren"
funktioniert nur, wenn der Marker (c) und die Seam-Zählung (b, e) korrekt
dokumentiert sind.

**Harmonisierungsliste (Datei:Zeile → Soll):**

| Datei:Zeile | Ist | Soll |
| --- | --- | --- |
| `CHANGELOG.md:12` | 10 Module, `open-ocean` als Worker-Policy-Quelle | 12 Module, `ellmos-worker` als Worker-Policy-Quelle |
| `CHANGELOG.md:13` | `__bach_deprecated__ = True` | `__ocean_deprecated__ = True` |
| `CHANGELOG.md:14` | „8/8 Tests prüfen alle 10 … Seams" | geprüfte Seam-Zahl nennen; `doc-keeper` als offen markieren |
| `OCEAN-TRANSFER-PLAN.md:9` | „11 kanonische Module" | 12 |
| `OCEAN-TRANSFER-PLAN.md:17` | „11/11" | 12/12 bzw. 11/12 mit Lücke |
| `OCEAN-TRANSFER-PLAN.md:20` | `stack_role` mit Unterstrichen | Bindestriche |
| `OCEAN-TRANSFER-PLAN.md:21` | „11 produktiv angebundene Modul-Seams" | 12 |
| `OCEAN-TRANSFER-PLAN.md:22-32` | Liste endet bei `doc-keeper` | `agents-heart` ergänzen |
| `OCEAN-TRANSFER-PLAN.md:33-35` | `__bach_deprecated__ = True` | `__ocean_deprecated__ = True` |
| `ROADMAP.md:20` | `stack_role` mit Unterstrichen | Bindestriche |
| `ROADMAP.md:21` | „11 aktiv gebundene Ocean-Seams" | 12 |
| `ROADMAP.md:22-32` | Punkte 1–11 | Punkt 12 `agents-heart` ergänzen |
| `DEPRICATED.md:15-21` (Umfeld) | kein Eintrag zu `__ocean_deprecated__` | Marker + `BACH_WARN_DEPRECATED` dokumentieren |

**Reihenfolge der Abarbeitung:** (1) Code-nahe Doku (`OCEAN-TRANSFER-PLAN.md`,
`ROADMAP.md`) auf 12 und Bindestriche bringen, (2) `CHANGELOG.md` als
Zeitdokument mit Hinweis auf den späteren Stand korrigieren statt rückzudatieren,
(3) `DEPRICATED.md` um den Marker ergänzen, (4) `doc-keeper`-Consumer-Test
nachziehen, damit „12/12" belastbar wird.

---

*Quellenbasis: Code- und Doku-Sichtung im Arbeitsbaum `task-4524`. Es wurden
keine Testläufe und keine Codeänderungen vorgenommen.*
