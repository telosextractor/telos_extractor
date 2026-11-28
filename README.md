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

## Project structure

```
src/telos/
├── models.py     data model (documents, lines, findings)
├── inbox/        folder watcher
├── extraction/   ML: classification + extraction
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

## Data privacy

All processing runs locally. Real supplier documents are excluded via
`.gitignore`; the repository only contains anonymised or synthetic samples.

## Status

- [x] Project structure
- [x] Current process / target model
- [x] Data model
- [ ] Inbox watcher
- [ ] Classification
- [ ] Extraction prototype
- [ ] Rule engine
- [ ] Evaluation
