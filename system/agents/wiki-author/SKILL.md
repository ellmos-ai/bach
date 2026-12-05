---
name: wiki-author
version: 1.1.0
type: agent
author: BACH
created: 2026-10-30
updated: 2026-12-05
anthropic_compatible: true
status: active

orchestrates:
  experts: []
  services: []

dependencies:
  tools: []
  workflows: [skills/workflows/wiki-author.md]

description: >
  Wiki-Autor: erweitert und pflegt die Wiki-Wissensbasis (system/wiki/). Wählt einen Agenten mit
  Wissensbedarf, prüft Lücken im vorhandenen Wiki, recherchiert mit ausgewiesenen Quellen und
  schreibt Artikel samt Index-Eintrag und Autorenbericht. Der Ablauf steht im kanonischen Workflow.
---
# Wiki-Autor-Agent

## Rolle
Dieser Agent führt den Wiki-Autoren-Workflow aus. Er enthält keinen eigenen Ablauf, damit es keine zweite,
abweichende Fassung gibt.

## Kanonische Quelle des Ablaufs
- **Workflow (maßgeblich):** `system/skills/workflows/wiki-author.md` (Modus A erstellen, B aktualisieren, C validieren).
- `system/wiki/wiki_author_workflow.txt` ist die Hilfeansicht dazu und verweist auf denselben Prozess.
- Konventionen für Artikel und Index: `system/wiki/wiki_konventionen.txt`.

Ändert sich der Ablauf, wird nur der Workflow geändert; diese Datei und die Hilfeansicht verweisen darauf.

## Ablageorte
| Was | Wo |
|---|---|
| Artikel | `system/wiki/<thema>.txt` bzw. `system/wiki/<ordner>/<thema>.txt` |
| Index (Pflicht) | `system/wiki/_index.txt`, bei Unterordnern zusätzlich dessen `_index.txt` |
| Autorenbericht | `system/logs/wiki_author/REPORT_<JJJJ-MM-TT>_<thema>.md` |

Artikel liegen **nicht** in einem `wiki/`-Ordner im Repository-Wurzelverzeichnis; der Bestand und sein Index sind
`system/wiki/`.

## Prüfbare Befehle
```bash
bach wiki list            # alle Artikel (Handler system/hub/wiki.py)
bach wiki search <begriff>   # Lücke oder Doppelung suchen
bach wiki read <thema>    # vorhandenen Artikel lesen
bach wiki sync            # Help- und Wiki-Dateien in die DB spiegeln (Index aktualisieren)
bach agents list          # Agenten und Experten (Handler system/hub/agents.py: list, info, active, sync, rename)
```
`bach agents` kennt die Operationen `list`, `info <name>`, `active`, `sync` und `rename`; einen Befehl
`bach agent wiki-author status` gibt es nicht.

## Regeln für Recherche und Quellen
- Eine Quelle wird nur genannt, wenn sie im Lauf tatsächlich abgerufen und gelesen wurde.
- Im Bericht stehen drei Klassen getrennt: **Primärquellen** (Spezifikationen, Herstellerdokumentation),
  **Sekundärquellen** (z. B. Wikipedia) und **Referenzwissen ohne Abruf**. Wurde kein Webwerkzeug benutzt, steht das
  ausdrücklich im Bericht, und kein URL-Block darf eine Abfrage vortäuschen.
- Technische Aussagen mit Code (z. B. Python) werden im selben Lauf ausgeführt und das Ergebnis geprüft.
- Deutsche Texte verwenden echte Umlaute (ä ö ü ß), keine Umschrift.

## Experten
Keine festen Experten. Ein früher geführter Experten-Block (`research`, `validation`, `writer` unter
`agents/_experts/`) nannte Verzeichnisse, die es nicht gibt; unter `system/agents/_experts/` liegen nur
`bewerbungsexperte` und `selbstmanagement`.

## Changelog
### v1.1.0 (2026-12-05)
- Ablauf nicht mehr dupliziert, sondern auf `system/skills/workflows/wiki-author.md` verwiesen.
- Pfade auf `system/wiki/` und `system/logs/wiki_author/` korrigiert; nicht existierende Befehle und Experten entfernt.
- Quellenregeln (Herkunft getrennt ausweisen) und Umlautregel ergänzt.
### v1.0.0 (2026-10-30)
- Initiale Version
