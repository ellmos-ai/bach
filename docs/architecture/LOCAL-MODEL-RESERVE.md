# Lokale Modellreserve

## Stand und Zuständigkeit

Task #1981 ergänzt das vorhandene HostInferenceGate um eine optionale
Reservensperre am nächsten Modellaufruf. Die Source implementiert weder einen
zweiten Scheduler noch einen Modellrouter. Installation, aktivierte Konfiguration
und tatsächliche große Modellinferenz sind gesondert nachzuweisen.

Ein wartender Modellaufruf hält keine Inferenzfackel. Sein Task-/Chatkontext bleibt
im bestehenden Lauf; bereits ausgeführte Tools werden nicht erneut ausgeführt.
Nach Ablauf des begrenzten Wartens wird der Aufruf als Fehler zurückgegeben.
Unbekannte ältere Fehlerzustände werden dadurch nicht automatisch neu gestartet.
Manuelles Aus/Pause, Konfigurationsänderungen und Leaseverlust bleiben die
vorhandenen Abbruchgates. Ein ausgefallener Schreibaufruf wird nicht wiederholt.

## Explizite Konfiguration

Die private Datei liegt unter dem tatsächlichen `BACH_RUNTIME_DIR`, sonst unter
`~/.bach/runtime`, in `local-inference/resource-reserve.json`. Ohne Datei gilt das
vorherige Verhalten; `not_configured` ist kein Nachweis gesicherter Reserve.
Eine vorhandene ungültige Datei blockiert. Lesen legt keine Konfiguration an.
In **Einstellungen → Modelle & Ressourcen** lässt sich die Reserve für ein
installiertes Ollama-Modell ausdrücklich speichern. Die Vorschau liest den
Modell-Digest, die Mindestgröße und den Kontext des konfigurierten nativen
Ollama-Anbieters. Die Eingaben
für Betriebssystem, Speicherplatz, Modellgewichte, KV-Cache und Overhead sind
Budgetgrenzen. Änderungen am installierten Modell, am Kontext oder an der Policy
erfordern eine aktuelle Vorschau. Die Einrichtung lädt kein Modell.

Der API-Vertrag ist `GET /api/system/models/resource-reserve?model=<Name>`
und `PUT /api/system/models/resource-reserve`. Der Schreibaufruf bindet die
Vorschau über `expected_revision`, `expected_digest` und `expected_num_ctx`.
Änderungen an der Hostreserve wirken für alle Budgets dieser Installation. Die
Vorschau nennt auch den im Budget gespeicherten Kontext. Weicht er vom
Anbieterkontext ab, muss das Budget vor der Ausführung erneut geprüft und
gespeichert werden. Der Worker prüft sein tatsächlich verwendetes Modell und
seinen Kontext zusätzlich vor der Inferenz.

Vertrag `bach.local-resource-reserve.v1`, ausschließlich folgende Felder:

| Feld | Bedeutung |
|---|---|
| `enabled` | ausdrückliche Aktivierung der Reservensperre |
| `memory_reserve_bytes` | freie zusätzliche OS-/BACH-Reserve, mindestens 512 MiB |
| `disk_reserve_bytes` | Reserve auf den tatsächlichen TaskDB-/Slot-/Runtime-Dateisystemen |
| `wait_seconds` | gesamtes begrenztes Warten, 1–3600 Sekunden |
| `poll_seconds` | Ressourcenabfrageintervall, 1–60 Sekunden |
| `models` | Budgets je exakt angebotenem Ollama-Modellnamen |

Ein Modellbudget enthält genau `digest`, `weight_budget_bytes`,
`kv_headroom_bytes`, `overhead_bytes`, `num_ctx`. Digest und Gewichtsuntergrenze
kommen aus der nativen `/api/tags`-Antwort. Remoteherkunft wird aus `/api/show`
oder dem exakt passenden, eindeutigen `/api/tags`-Eintrag bestätigt. Ollama kann
die Remoteangaben in `/api/show` auslassen und dort ein leeres lokales Format
melden. Ein bestätigter Cloudalias benötigt dann weder lokalen Format-/RAM-
Nachweis noch `/api/ps`. Fremde Katalogeinträge, mehrdeutige Identität oder
ungültige Remoteangaben geben keine Freigabe. Vorhandene `name`-/`model`-Felder
müssen gültige, übereinstimmende Identitäten liefern; nur ein fehlender Tag wird
auf `:latest` normalisiert. Ein fehlendes Kompatibilitätsfeld ist zulässig.
Diese Metadatenprüfung startet keine Inferenz und lädt kein Modell.
Die Gewichtsuntergrenze ist keine gesamte RAM-Messung. KV-/Overheadwerte sind
explizite konservative Budgets; sie dürfen nicht als gemessene Nutzung ausgegeben
werden. Kontext muss zum tatsächlich gesendeten `num_ctx` passen. Keine
automatische Kontextverkleinerung, Modellladung/-entladung oder bezahlte Umleitung.

Eine verifizierte `/api/ps`-Residenz mit exakt gleichem Digest und ausreichendem
`context_length` verhindert eine zweite Gewichtsreservierung. KV-/Overheadreserve
wird weiterhin konservativ verlangt. Fehlende Kontextmetadaten erlauben keinen
Residenzkredit. Präfixgleichheit unterschiedlicher Modell-Tags reicht nicht.

HTTP-Leseantworten und Wartedauer sind begrenzt. Fehlende/beschädigte Messungen
werden als unbekannt behandelt. Ein unmögliches oder widersprüchliches Budget
wartet nicht unbegrenzt. Ausdrückliche `:cloud`-Ziele sowie nativ bestätigte
`remote_host`-/`remote_model`-Ziele erhalten keine lokale Inferenzfackel. Ein
aktiviertes Policyprofil für einen derzeit nicht unterstützten lokalen Provider
bleibt blockiert; dieses Paket implementiert Ollama, keinen geratenen LM-Studio-
Speichervertrag.

## Empirie und weitere Abnahme

Die Messung auf Mac Studio am 10.10.2026 um 05:14 UTC ergab 32 GiB physischen RAM,
etwa 14,4 GiB verfügbaren RAM und weniger als 1 GiB freien Plattenplatz. Das ist
eine Momentaufnahme und keine Abnahme des 27B-Modells. Die drei aktuellen eigenen
Prüfkandidaten belegten zusammen ungefähr 196 MiB; größere fremde Forschungs- und
Entwicklungsbestände wurden nicht verändert.

Der spätere isolierte Kandidatenreadback um 13:28 UTC bestätigte die native
Kontextvorgabe 16384. Mit ausdrücklich vorgeschlagenen 4 GiB OS-, 2 GiB KV- und
1 GiB Overheadreserve verlangte 4B 10906176503 Bytes und war in dieser Probe
budgetfähig; 27B verlangte 25690914615 Bytes bei rund 16031711232 verfügbaren
Bytes und wartete. Die vorgeschlagene Diskreserve war 8 GiB. Das sind
konfigurierte Budgets und Momentaufnahmen, keine gemessenen KV-/RAM-Verbräuche.
Das Reservemodul und das Policyprofil waren dabei nicht produktiv installiert;
`enforced=true` im isolierten Receipt gilt nur für den geprüften Kandidaten.

Das große Hauptmodell bleibt das gewünschte Ziel. 4B ist kein abschließend
akzeptierter Ersatz. #1994 führt die gesonderte Eigentums-/Speicherentscheidung;
#2011/#1949 führen Modellsteckplätze, Slotparallelität, KV-/Residenzbudgets und
Vordergrund-Pull mit Hintergrundrückgabe. Dieser Reservencheck belegt nicht deren
vollständige Integration. Residenzkredit ist keine prozentuale Fackelaufteilung.

Bestehender `compute_turn_status` enthält beim Warten `resource_waiters` mit
Prüfzeit, Zustandsenum, Policyversion und Budget-/Messwerten; `active` bleibt
ausschließlich der tatsächliche HostInferenceGate-Besitz. Keine Prompts,
Credentials, Taskresultate oder privaten Pfade in dieser Projektion.

Vor Betrieb: regulärer Merge, gültiges natives Policyprofil, native Lesemessung,
isolierte Low-Disk-/Low-RAM-/Timeout-/Abbruch-/Wiederaufnahmeprüfungen, danach
ausdrücklich gestartete tatsächliche Aufgabe mit Tool-/Ergebnis-/Leasebeleg.
Rückweg: laufenden Versuch an sicherer Grenze beenden, Policy ausdrücklich
deaktivieren oder den vorherigen integrierten Stand einsetzen. Das alte Verhalten
ohne Reservensperre wird dadurch nicht zu einer Kapazitätsfreigabe.


## Pfadprüfung über den installierten API-Einstieg

Die Ressourcenprüfung bezieht den TaskDB-Pfad direkt aus der bestehenden
Pfadautorität `hub.bach_paths.BACH_DB`. Sie benötigt keinen privaten Export
aus `bach_api`. Der Root-Einstieg für editable Installationen exportiert
nur die öffentliche API; eine andere Importreihenfolge darf die
Ressourcenprüfung deshalb nicht verändern. Slot- und Runtimepfade folgen
weiterhin ihrer vorhandenen Konfiguration. Die Pfadprüfung öffnet oder
migriert keine Datenbank und legt fehlende Dateien nicht an.

Die Regression verwendet einen eigenen Prozess mit dem echten Root-Einstieg
vor `system`, isolierten TaskDB-/Slot-/Runtimepfaden und einem gesperrten
Datenbankzugriff. Sie prüft sowohl die Dateisystemwurzeln als auch eine
Ressourcenprobe mit synthetischen Modell- und Kapazitätswerten. Diese Prüfung
belegt den Importvertrag, keine echte Inferenz oder Kapazität des Hauptmodells.

Am 12.10.2026 wurden die native Ressourcenpolicy und die Modellsteckplatz-
Registry explizit aktiviert. Der danach gestartete Buddha-Versuch für #2120
scheiterte vor der Inferenz am privaten API-Import; die Task blieb offen und
ihre Lease wurde zurückgegeben. Die vorherigen Metadatenproben verwendeten
einen anderen Importkontext und deckten diesen Fehler nicht ab.
Eine Quellenkorrektur allein startet den Worker nicht neu. Nach regulärer
Integration sind der tatsächliche Control-Importkontext, ein ausdrücklich
gestarteter Lauf, Werkzeugwirkung und Ergebnis erneut nachzuweisen.
