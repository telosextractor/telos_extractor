# Briefing: Dashboard für telos

Für die Person, die das Dashboard baut, und ihren Claude. Zuerst `CLAUDE.md`
und `docs/abgleich-modell.md` lesen; dieses Dokument beschreibt nur, was für
die Oberfläche wichtig ist.

## Ziel

Eine Oberfläche, mit der eine Sachbearbeiterin im Einkauf **täglich arbeiten**
kann: Dokumente einwerfen, unsichere Fälle bestätigen, Abweichungen prüfen,
Rechnungen freigeben. Zusätzlich eine Auswertungsseite für die Präsentation.

## Seiten (Vorschlag)

| Seite | Zweck | Backend-Funktionen |
|---|---|---|
| **Eingang** | PDFs hochladen oder aus `data/inbox/` übernehmen; Liste mit Typ, Lieferant, Sicherheit, Status | `extract_text`, `DocumentClassifier.predict`, `process_document` |
| **Prüfen** | Dokumente aus `review/`: PDF-Vorschau, Typ und Lieferant per Dropdown bestätigen → Modell lernt | `training.add_label`, `training.load_dataset`, `training.train` → `.save()` |
| **Abgleich** | Pro Rechnung Ampel (Freigabe / manuelle Prüfung), Fehler und Hinweise als Tabelle, Soll vs. Ist, Button «Freigeben» | `LLMExtractor.extract`, `match_invoice`, `match_confirmation`, `rules.report.MESSAGES` / `describe` |
| **Bestellungen** | Pro Bestellung: bestellt · bestätigt · verrechnet · offen | `parse_order`, Ledger (neu, siehe unten) |
| **Auswertung** | Modellvergleich, häufigste Fehlercodes, Freigabequote | `data/private/eval/*.json`, gespeicherte Ergebnisse |

## Schnittstellen zum Backend

Alles ist in Python unter `src/telos/` und hat keine Abhängigkeit zu einer UI.

```python
from pathlib import Path
from telos.extraction.text import extract_text
from telos.extraction.classifier import DocumentClassifier
from telos.extraction.order_parser import parse_order
from telos.extraction.llm_extractor import LLMExtractor
from telos.pipeline import process_document, NeedsReviewError
from telos.rules.matching import MatchContext, Tolerances, match_invoice, match_confirmation
from telos.rules.report import MESSAGES, describe
from telos.models import DocumentType, Severity

clf = DocumentClassifier.load(Path("data/private/classifier.joblib"))
p = clf.predict(extract_text(pdf))         # Prediction: document_type, type_confidence,
                                           #             supplier, supplier_confidence
order = parse_order(order_pdf)             # PurchaseOrder, schnell, ohne LLM
doc = LLMExtractor().extract(text, DocumentType.INVOICE, p.supplier, pdf.name,
                             cache_dir=Path("data/private/cache"))   # Invoice, langsam
result = match_invoice(doc, MatchContext(orders={order.document_number: order},
                                         confirmations={...}))
result.approved            # bool
result.findings            # list[Finding]: code, severity, order_number,
                           #   delivery_note_number, supplier_article_number, expected, actual
result.bookings            # {"2601576/3": Decimal("10"), ...} – bei Freigabe buchen
```

Alle Objekte sind Pydantic-Modelle: `model_dump(mode="json")` liefert JSON für
ein Frontend. Der CLI-Befehl `match` in `src/telos/__main__.py` ist ein
vollständiges Beispiel für den Ablauf.

## Was für ein Dashboard noch fehlt (Backend-Arbeit zuerst)

1. **Service-Schicht** `src/telos/service.py`: Funktionen wie
   `list_documents()`, `review_queue()`, `confirm_label(file, type, supplier)`,
   `match(invoice_file)`, `approve(invoice_file)`. Die UI ruft **nur** diese
   Funktionen auf. So bleibt die Logik testbar und die UI austauschbar.
2. **Speicher** für Ergebnisse, Freigaben und den Ledger (bereits verrechnete
   Mengen pro Bestellposition). Empfehlung: SQLite unter `data/private/telos.db`
   (Python-Standardbibliothek, eine Datei). Heute geht der Ledger nach jedem
   Lauf verloren; `MatchContext(ledger=…)` erwartet ihn als
   `{(Bestellnummer, Position): Menge}`.
3. **Hintergrundverarbeitung**: Die LLM-Extraktion dauert Sekunden bis Minuten.
   Nie im Render-Loop der UI aufrufen. Ein Hintergrund-Thread oder -Prozess
   verarbeitet die Warteschlange, die UI zeigt den Status (wartet · läuft ·
   fertig · Prüfen · Fehler). Der vorhandene `InboxWatcher` kann dafür die Basis sein.

## Technologie

| Option | Pro | Contra |
|---|---|---|
| **Streamlit** | Reines Python, in Stunden lauffähig, Tabellen, Uploads und PDF-Vorschau eingebaut | Design nur begrenzt anpassbar, App wird bei jeder Interaktion neu ausgeführt |
| **FastAPI + Frontend** (z.B. React, Svelte oder HTMX) | Volle Gestaltungsfreiheit, saubere API | Mehr Aufwand, zwei Codebasen |

Empfehlung: Wenn das **Design** im Vordergrund steht, FastAPI als dünne API über
der Service-Schicht und ein eigenes Frontend. Für einen schnellen
funktionierenden Prototyp Streamlit. Die Service-Schicht ist in beiden Fällen
dieselbe – darum zuerst bauen.

Streamlit-Hinweise: Classifier mit `st.cache_resource` laden; LLM-Aufrufe nie
direkt im Skript, sondern über die Warteschlange; PDF-Vorschau per
`st.pdf` (neuere Streamlit-Versionen) oder als eingebettetes PDF.

## Gestaltung

- Die wichtigste Information ist die **Ampel pro Rechnung**: grün (Freigabe,
  nur Hinweise), rot (Fehler, manuelle Prüfung). Fehler vor Hinweisen sortieren.
- Befunde gruppiert nach Bestellung und Lieferblock zeigen; Soll und Ist
  nebeneinander (`expected` / `actual`).
- Texte aus `rules/report.MESSAGES` verwenden, nicht im UI-Code neu formulieren.
- Sicherheit des Classifiers als Balken oder Prozent; unter 50 % → «Prüfen».
- `ORDER_NOT_FOUND` heisst oft nur «Bestell-PDF fehlt» – ein Upload-Hinweis
  direkt beim Befund hilft.

## Entwicklung ohne GPU-Server

LLM-Antworten liegen im Cache (`data/private/cache/`). Mit dem Ordner
`data/private/` von Noah (privat teilen, nicht über GitHub) öffnen sich alle
Beispieldokumente sofort, ohne Ollama. Für Tests lieber synthetische Daten wie
in `tests/test_matching.py`.

## Vorgehen mit Claude

1. Neuen Branch: `git checkout -b feature/dashboard`.
2. Claude zuerst lesen lassen: `CLAUDE.md`, dieses Briefing,
   `docs/abgleich-modell.md`, `src/telos/__main__.py` (Befehl `match`).
3. **Planen vor Bauen**: Claude einen Plan für Service-Schicht, Speicher und
   UI-Seiten erstellen lassen und ihn prüfen, bevor Code entsteht.
4. In kleinen Schritten bauen, je mit Tests und Commit:
   Service-Schicht → Speicher/Ledger → Hintergrundverarbeitung → eine Seite
   nach der anderen.
5. Regeln (`rules/`) und Prompt (`llm_extractor.py`) nur mit Absprache ändern:
   Sie sind Teil der Evaluation im Bericht.
6. Keine echten Namen, PDFs oder Screenshots mit echten Daten committen.

Beispiel-Prompt für den Start:

> Lies `CLAUDE.md` und `docs/dashboard-briefing.md`. Erstelle einen Plan für
> ein Dashboard mit [Streamlit | FastAPI + …]. Beginne mit einer
> Service-Schicht `src/telos/service.py` und einem SQLite-Speicher für
> Ergebnisse, Freigaben und Ledger, inklusive Tests. Noch keinen UI-Code.
