# Plan: Dashboard (Streamlit)

Umsetzungsplan zu `docs/dashboard-briefing.md`. Regeln (`rules/`) und
LLM-Prompt bleiben unverändert.

## Aufbau

```
src/telos/store.py      SQLite-Speicher (data/private/telos.db), nur Lesen/Schreiben
src/telos/service.py    TelosService: alles, was die UI aufruft
src/telos/worker.py     Hintergrundverarbeitung der Warteschlange
src/telos/ui/app.py     Streamlit-Einstieg, ruft nur TelosService auf
src/telos/ui/pages/     Eingang · Prüfen · Abgleich · Bestellungen · Auswertung
tests/test_store.py, tests/test_service.py, tests/test_worker.py
```

Start: `streamlit run src/telos/ui/app.py`. Neue Abhängigkeit: `streamlit`
in `requirements.txt`.

## 1. Speicher (`store.py`)

Eine Datei `data/private/telos.db` (bereits gitignored), Standardbibliothek
`sqlite3`, eine Verbindung pro Aufruf (Streamlit und Worker laufen in
verschiedenen Threads). Beträge und Mengen als `TEXT` gespeichert und in
Python als `Decimal` gelesen, nie als `REAL`.

| Tabelle | Inhalt |
|---|---|
| `documents` | id, Dateiname, Pfad, SHA-256 (eindeutig → kein Doppelimport), Status (`queued` · `processing` · `done` · `review` · `failed`), Typ, Lieferant, beide Sicherheiten, Dokumentnummer, Bestellnummer (bei AB), extrahiertes Dokument als JSON, Fehlercode, Zeitstempel |
| `match_results` | pro Rechnung: letztes `MatchResult` als JSON, Zeitpunkt, `approved` |
| `approvals` | pro Rechnung: Zeitpunkt, freigebende Person, Kommentar, ob trotz Fehlern freigegeben |
| `bookings` | Ledger: Rechnung, Bestellnummer, Position, Menge – Zeilen entstehen nur bei Freigabe |

Der Ledger für `MatchContext(ledger=…)` ist die Summe aus `bookings` pro
(Bestellnummer, Position), **ohne** die Buchungen der gerade geprüften
Rechnung. So zeigt eine bereits freigegebene Rechnung beim erneuten Öffnen
dasselbe Ergebnis wie bei der Freigabe.

## 2. Service-Schicht (`service.py`)

`TelosService(base_dir, classifier, extractor)`: Classifier und Extractor
werden übergeben, damit Tests mit Attrappen ohne PDFs und ohne Ollama laufen.

| Funktion | Zweck |
|---|---|
| `add_document(pdf_bytes, name)` / `import_folder(path)` | PDF speichern (Uploads unter `data/private/uploads/`), in Warteschlange stellen; Duplikate per Hash erkennen |
| `process_next()` | ein Dokument aus der Warteschlange: Text → Klassifikation → Extraktion; unsicher (< 50 %) → `review` |
| `list_documents(status=None, type=None)` | Liste für «Eingang» |
| `review_queue()` / `confirm_label(doc_id, type, supplier)` | «Prüfen»: `training.add_label`, neu trainieren, Classifier neu laden, Dokument erneut einreihen |
| `match(invoice_id)` | `MatchContext` aus allen Bestellungen, ABs und dem Ledger bauen, `match_invoice` ausführen, Ergebnis speichern |
| `confirmation_findings(order_number)` | `match_confirmation` für AB gegen Bestellung |
| `approve(invoice_id, approved_by, comment=None, override=False)` | in **einer Transaktion**: neu abgleichen gegen aktuellen Ledger, bei Fehlern nur mit `override` und Kommentar, Name der freigebenden Person immer Pflicht, dann `bookings` schreiben |
| `revoke(invoice_id)` | Freigabe zurücknehmen, Buchungen löschen |
| `order_overview(order_number)` | pro Position: bestellt · bestätigt (AB) · verrechnet (Ledger) · offen |
| `statistics()` | Freigabequote, häufigste Fehlercodes, Eval-Dateien aus `data/private/eval/` |

Texte kommen aus `rules/report.MESSAGES` / `describe`, nicht aus dem Service.

## 3. Hintergrundverarbeitung (`worker.py`)

Die Warteschlange ist die Tabelle `documents` (Status `queued`). Ein Worker
holt in einer Schleife das nächste Dokument (`process_next`). Er läuft als
Thread, den die App einmal über `st.cache_resource` startet. Zusätzlich gibt es
den CLI-Befehl `python -m telos worker` für den Betrieb als eigenen Prozess.
Ein Dokument, das bei einem Absturz auf `processing` hängen bleibt, wird beim
Start wieder auf `queued` gesetzt. Fehlt Ollama und gibt es keinen Cache-Treffer,
erhält das Dokument den Status `failed` mit dem Code `LLM_UNAVAILABLE`.
Der vorhandene `InboxWatcher` bleibt für die CLI unverändert. Die App übernimmt
`data/inbox/` per Knopf oder Polling über `import_folder`.

## 4. Seiten

| Seite | Inhalt |
|---|---|
| **Eingang** | Upload (mehrere PDFs), Knopf «Eingangsordner übernehmen», Tabelle mit Status, Typ, Lieferant (Sicherheit nur unter «Prüfen»); Auto-Refresh, solange etwas läuft; Hinweis, wenn der Worker steht oder Ollama nicht erreichbar ist |
| **Prüfen** | PDF-Vorschau links, Dropdowns Typ/Lieferant rechts (Vorschlag vorausgewählt), «Bestätigen» → Modell lernt |
| **Abgleich** | Rechnungsliste mit Ampel; Detail: Fehler vor Hinweisen, gruppiert nach Bestellung und Lieferblock, Soll/Ist nebeneinander, Upload-Hinweis bei `ORDER_NOT_FOUND`, Knöpfe «Neu abgleichen» und «Freigeben» |
| **Bestellungen** | pro Bestellung und Position: bestellt · bestätigt · verrechnet · offen; AB-Befunde |
| **Auswertung** | Modellvergleich aus `eval/*.json`, Fehlercodes als Balken, Freigabequote |

## Reihenfolge (je ein Commit, Tests grün)

1. `store.py` + Tests
2. `service.py`: Import, Warteschlange, Review, Abgleich, Freigabe/Ledger + Tests
3. `worker.py` + CLI-Befehl `worker` + Tests
4. Streamlit-Gerüst + Seite «Eingang»
5. «Prüfen» · 6. «Abgleich» · 7. «Bestellungen» · 8. «Auswertung»

## Zu klären

- ~~**Freigabe trotz Fehler**~~ – entschieden: erlaubt, mit Pflichtkommentar,
  in der Auswertung separat gezählt. Wer freigibt, wird mit Namen gespeichert
  (Selbstangabe, es gibt kein Login).
- **LLM-Modell**: Der Cache-Schlüssel enthält den Modellnamen. Damit
  Beispiele ohne Ollama laden, muss `TELOS_MODEL` auf das Modell gesetzt sein,
  mit dem Noah den Cache erzeugt hat.
- **PDF-Vorschau**: `st.pdf` braucht eine neuere Streamlit-Version plus
  Zusatzpaket; sonst eingebettetes PDF.
