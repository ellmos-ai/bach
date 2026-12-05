# Wiki-Autorenbericht: persoenlicher-assistent

Datum des Laufs: 2026-11-10 · Fassung korrigiert: 2026-12-05 (Review von PR #759)
Auftrag: Task #2110 (Korrekturrunde, review_findings_contract_not_met)

## Ausgangslage

Eine frühere Korrekturrunde hatte nur Pflegedateien angepasst, ohne einen Beitrag zum Wiki-Bestand (Review-Befund:
Vertrag nicht erfüllt). Der nachgelieferte Beitrag ist der Artikel **JSON-Grundlagen**. Er liegt im kanonischen Wiki unter
`system/wiki/json_grundlagen.txt` und ist in `system/wiki/_index.txt` aufgeführt (aufgenommen mit PR #831). Die
ursprünglich unter `wiki/` im Repository-Wurzelverzeichnis angelegten Dateien waren falsch platziert und sind entfernt.

## Agentenauswahl (Kriterium: ältester Pflegestand)

Gewählt wird der Agent, dessen `SKILL.md` das älteste `updated`-Datum trägt. Gemessen am 2026-12-05 an
`system/agents/persoenlicher-assistent/SKILL.md` (Kopf, Zeilen 5 und 6): `created: 2026-01-23`, `updated: 2026-02-04`.
Die Vergleichswerte der übrigen Agenten in der ersten Fassung (Stand des Laufs vom 2026-11-10) wurden hier nicht erneut
erhoben und sind deshalb nicht übernommen; das Auswahlergebnis beruht auf dem belegten Wert oben.

## Lückenanalyse

| Wissensbereich | Im Wiki? | Priorität |
|---|---|---|
| JSON-Datenformat | nein (im Index standen nur Einträge ohne Datei) | hoch |
| Wissenschaftliche Recherche | nein | mittel, Folgedurchlauf |

Ein Thema pro Durchlauf. JSON wurde gewählt, weil mehrere BACH-Agenten strukturierte Schlüssel/Wert-Daten verarbeiten.

## Herkunft der Aussagen (getrennt nach Klasse)

**Primärquellen, die der veröffentlichte Artikel angibt** (Kopfzeile `Quellen:` in `system/wiki/json_grundlagen.txt`):
1. RFC 8259, https://www.rfc-editor.org/rfc/rfc8259.html (Standard des Formats)
2. Python-Dokumentation zum Modul `json`, https://docs.python.org/3/library/json.html

**Sekundärquellen:** keine zugesichert. Die in der ersten Fassung als „offiziell“ aufgeführte Wikipedia-Seite ist keine
Primärquelle und wird nicht als Beleg angegeben.

**Referenzwissen ohne Abruf:** In dem Lauf vom 2026-11-10 wurde kein Webwerkzeug benutzt. Die Aussagen entstanden aus
dem Referenzwissen des Autoren-Agenten; die oben genannten URLs wurden in jenem Lauf **nicht abgerufen**. Die
Korrekturrunde (PR #831) hat den Artikel gegen die beiden Primärquellen geprüft.

**Nachgeprüft am 2026-12-05 (Ausführung):** `json.dumps({"k": "Schlüssel"}, ensure_ascii=False)` liefert
`{"k": "Schlüssel"}`; ohne `ensure_ascii=False` entsteht `{"k": "Schl\u00fcssel"}`. `ensure_ascii=False` gibt
Nicht-ASCII-Zeichen also direkt aus; es erzeugt keine Umschrift wie `ae`, `oe`, `ue`. Die frühere Fassung dieses Berichts
und des Artikels enthielt die gegenteilige Behauptung; sie ist falsch und wurde korrigiert.

## BACH-Relevanz

- `system/agents/research/SKILL.md`: strukturierte Wissensbestände sind Arbeitsmaterial der Recherche.
- `system/agents/queue-maintainer/SKILL.md`: die Task-Verwaltung arbeitet mit strukturierten Feldlisten.
- `system/wiki/wiki_konventionen.txt`: Format- und Indexregeln der Wiki-Artikel.

## Workflow-Quelle

Der Ablauf des Wiki-Autors steht kanonisch in `system/skills/workflows/wiki-author.md`. `system/wiki/wiki_author_workflow.txt`
ist die Hilfeansicht dazu; `system/agents/wiki-author/SKILL.md` verweist auf beide, statt den Ablauf zu wiederholen.
