# telos

Hybrid ML + rule-based matching of purchasing documents:
**purchase order ↔ order confirmation ↔ invoice** (delivery note optional).

Suppliers send order confirmations and invoices as PDF by e-mail – every
supplier with its own layout, units and price units, often as collective
invoices covering dozens of orders. telos **reads** these documents with
machine learning and **decides** with explicit rules whether an invoice can
be approved for payment or needs a manual check.

> Semester project – *Machine Learning and Knowledge-Based Systems*,
> BSc Business AI, FHNW. Authors: Jennifer Studer, Noah Rolli

## Why hybrid?

| Layer | Approach | Responsibility |
|---|---|---|
| Classification | ML classifier (e.g. TF-IDF + logistic regression) | Which document type, which supplier? |
| Extraction | Fixed parser (own orders) / LLM on PDF text layer (supplier documents) | What is written on the document? |
| Validation | Pydantic schemas | Is the extracted data well-formed? |
| Matching | Knowledge-based rule engine | Was it ordered, at this price, in this quantity? |

The model never decides whether an invoice is paid. Every error or notice
comes from an explicit rule with a code – results stay explainable.

## Pipeline

```mermaid
flowchart LR
    I[Inbox folder<br/>new PDF] --> T[PDF text layer]
    T --> C{Classifier<br/>document type}
    C -->|purchase order| P[Parser]
    C -->|confirmation / invoice /<br/>delivery note| L[LLM extraction]
    P --> V[Validation<br/>Pydantic]
    L --> V
    V --> R[Rule engine<br/>matching]
    R --> O[Approve<br/>or manual check]

    subgraph ML [Machine Learning]
        C
        L
    end
    subgraph KB [Knowledge-based]
        R
    end
```

Processed PDFs move to `processed/`, unreadable ones to `failed/`.
Later, a mail connector can fill the same inbox folder.

## Documentation

- [`docs/ist-prozess.md`](docs/ist-prozess.md) – current manual process (BPMN)
- [`docs/abgleich-modell.md`](docs/abgleich-modell.md) – target matching model, rules and error codes
- [`docs/dashboard-plan.md`](docs/dashboard-plan.md) – dashboard: storage, service layer, worker, pages

## Project structure

```
src/telos/
├── models.py     data model (documents, lines, findings)
├── pipeline.py   processing of one document
├── evaluation.py extraction quality against ground truth
├── service.py    everything the dashboard calls (queue, review, matching, approval)
├── store.py      SQLite: documents, match results, approvals, booked quantities
├── worker.py     background processing of the document queue
├── __main__.py   command line (train, match, worker, eval-extraction, …)
├── ui/           Streamlit dashboard (rendering only)
├── inbox/        folder watcher
├── extraction/   ML: PDF text, classification, extraction
└── rules/        knowledge base: matching rules
data/
├── private/      real documents – never committed
└── samples/      anonymised / synthetic test documents
tests/
docs/
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

Label real documents in `data/private/labels.csv` (columns `file`,
`document_type`, `supplier`), then:

```bash
python -m telos train                      # → data/private/classifier.joblib
python -m telos evaluate                   # leave-one-out
python -m telos evaluate --unseen-supplier # document type for a new supplier
python -m telos classify path/to/file.pdf
python -m telos extract path/to/file.pdf   # classify + extract (Ollama)
python -m telos label path/to/file.pdf invoice <supplier>   # confirm + retrain
python -m telos match path/to/invoice.pdf --docs data/private [--with-confirmations]
python -m telos eval-extraction --llm gemma4:26b   # vs. data/private/ground_truth
python -m telos eval-extraction --regex          # rule-based baseline (layout profiles)
python -m telos eval-compare                     # table of all evaluated models
python -m telos watch --extract            # inbox: data/inbox/
```

Supplier documents are extracted by a local [Ollama](https://ollama.com)
model (`OLLAMA_HOST`, default `http://localhost:11434`; `TELOS_MODEL`,
default `qwen3:30b-a3b`). LLM answers are cached in `data/private/cache/`,
so each document is sent to the model only once. Our own purchase orders use a fixed parser and
need no LLM.

The watcher moves each PDF to `processed/`, `failed/` or `review/`. Files in
`review/` were classified with low confidence: confirm them with
`telos label`, which adds them to the training data and retrains the
classifier (human in the loop).

Run from the repository root with `PYTHONPATH=src` or after `pip install -e .`.

## Dashboard

```bash
streamlit run src/telos/ui/app.py          # opens http://localhost:8501
```

| Page | Purpose |
|---|---|
| Eingang | upload PDFs or import `data/inbox/`, follow the processing status |
| Prüfen | confirm type and supplier of uncertain documents; the classifier is retrained |
| Abgleich | errors and notices per invoice, approve or withdraw an approval |
| Bestellungen | ordered, confirmed, invoiced and open quantity per order line |
| Auswertung | approval rate, most frequent findings, model comparison |

Uploaded documents are processed by a background worker that starts with the
dashboard. `python -m telos worker` runs the same queue without the dashboard.
Classification needs a trained classifier (`python -m telos train`).

Every approval requires the name of the approving person (as entered, there is
no login). An invoice with errors can only be approved with an explicit
override and a comment. Approved quantities are booked, so a later invoice
for the same order line is checked against what is still open.

Without Ollama the dashboard shows a notice: purchase orders and cached
documents still work, new supplier documents fail and can be retried later.
Set `TELOS_MODEL` to the model the cache was created with, otherwise cached
answers are not found.

## Data privacy

All processing runs locally. Real supplier documents are excluded via
`.gitignore`, as are uploads and the dashboard database (`data/private/`).
The tests use synthetic documents only.

## Status

- [x] Project structure
- [x] Current process / target model
- [x] Data model
- [x] Inbox watcher
- [x] Classification (document type, supplier)
- [x] Purchase order parser
- [x] LLM extraction
- [x] Rule engine (all codes from docs/abgleich-modell.md + UNIT_NOT_COMPARABLE)
- [x] Evaluation framework (ground truth, header/block/line metrics)
- [x] Model comparison (four LLMs and a regex baseline, `eval-compare`)
- [x] Dashboard (inbox, review, matching and approval, orders, statistics)
