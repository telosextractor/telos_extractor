# CLAUDE.md – telos

Guide for Claude (and humans) working in this repository. Read this first,
then `README.md`, `docs/abgleich-modell.md` and, for UI work,
`docs/dashboard-briefing.md`.

## What telos does

Hybrid ML + rule-based matching of purchasing documents:
**purchase order ↔ order confirmation (AB) ↔ invoice**, delivery note optional.
Principle: **the ML reads, the rules decide.** No model ever decides whether
an invoice is paid; every error or notice comes from an explicit rule with a code.

## Architecture

```
PDF → extraction/text.py           text layer (pdfplumber, x_tolerance=1.5)
    → extraction/classifier.py     ML: document type + supplier (TF-IDF + LogReg)
    → extraction/order_parser.py   own purchase orders (fixed ERP layout, no LLM)
    → extraction/llm_extractor.py  supplier documents via local Ollama LLM
                                   + rule-based post-processing (clean, reconcile_*)
    → rules/matching.py            knowledge base: match_invoice / match_confirmation
    → rules/report.py              German texts generated from codes
pipeline.py      one document: text → classify → extract
inbox/watcher.py folder watcher: processed/ · review/ · failed/
evaluation.py    extraction quality against ground truth
extraction/regex_baseline.py  regex profiles per layout, baseline for the evaluation
__main__.py      CLI only (no logic): train, evaluate, classify, extract, match,
                 label, watch, eval-extraction, eval-compare
models.py        Pydantic data model (Layer A: documents, Layer B: findings)
```

## Conventions (see CONTRIBUTING.md)

- English in code; German in `docs/` and user-facing texts.
- **No logic in entry points** (CLI, UI). Domain logic lives in `extraction/`,
  `rules/` or a service module; UIs only call functions and render results.
- Money and quantities: `Decimal`, never `float` (exception: the raw LLM schema).
- Findings carry **codes**, never sentences. Texts come from `rules/report.py`.
- Every new rule gets a test in `tests/` that mirrors a real case.
- Run `python -m pytest -q` before every commit.

## Data and privacy – important

- The repository is **public**. Never commit real documents, supplier or
  company names, screenshots with real data, or anything from `data/private/`.
- `data/private/` (gitignored) holds real PDFs, `labels.csv`,
  `classifier.joblib`, `cache/` (LLM answers), `ground_truth/`, `eval/`.
  It is shared between team members privately, never via GitHub.
- `data/inbox/` (gitignored) is the working inbox of the watcher.

## Running

```bash
source .venv/bin/activate
pip install -r requirements.txt
export PYTHONPATH=src
export OLLAMA_HOST=http://localhost:11434   # or an SSH tunnel to the GPU server
export TELOS_MODEL=qwen3.6:latest           # best F1; qwen3:30b-a3b is fastest
python -m pytest -q
python -m telos train
python -m telos match data/private/<invoice>.pdf --with-confirmations
```

LLM calls are slow (seconds per document, ~15–30 min for a 42-page collective
invoice) but cached in `data/private/cache/` – the second run is instant.
`CACHE_VERSION` in `llm_extractor.py` must be bumped when prompt or schema change.

## Things that are easy to get wrong

- Do not change the LLM prompt casually: it invalidates the cache and the model
  comparison in the evaluation.
- Matching uses the supplier article number first, alternatives only as fallback
  (shared family codes like «CNV08» exist).
- Prices are compared as net price per unit (amount ÷ quantity).
- Order numbers have 7 digits (`TELOS_ORDER_PATTERN`); other numbers in that field
  are treated as missing on purpose.
- `MatchResult.bookings` are quantities to book **after** approval; the
  persistent ledger is `bookings` in `store.py`, written only by `TelosService.approve`.
