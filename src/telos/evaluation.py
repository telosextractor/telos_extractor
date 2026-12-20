"""Evaluation of the LLM extraction against ground truth.

Ground truth: one JSON per document in data/private/ground_truth/ (never
committed), built semi-automatically and verified: the sum of all lines
equals the printed net total. Fields:

  document_type, document_number, order_number (ABs), net_total,
  vat_amount, gross_total, blocks [{order_number, delivery_note_number}],
  lines [{article, alternatives, quantity, quantity_alternatives, net_amount}]
  (quantity_alternatives: equally valid readings, e.g. 1 bar = 6 m)

Metrics per model:
  header   share of correct header fields (number, order, three totals)
  blocks   precision / recall of (order number, delivery note) pairs
  lines    precision / recall / F1 of article lines; a line counts as
           correct if article number, quantity and amount all match
"""

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from decimal import Decimal

from telos.models import Document, Invoice, LineType, OrderConfirmation
from telos.rules.matching import _line_keys

AMOUNT_TOLERANCE = Decimal("0.01")


def _key(value) -> str:
    return re.sub(r"[\s.\-/]", "", str(value or "")).lstrip("0").upper()


def _amount_ok(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(Decimal(str(a)) - Decimal(str(b))) <= AMOUNT_TOLERANCE


@dataclass
class DocumentScore:
    file: str
    seconds: float | None = None
    header_correct: int = 0
    header_total: int = 0
    blocks_tp: int = 0
    blocks_extracted: int = 0
    blocks_expected: int = 0
    lines_tp: int = 0
    lines_extracted: int = 0
    lines_expected: int = 0
    errors: list[str] = field(default_factory=list)


def score_failure(gt: dict, file: str, error: str, seconds: float | None = None) -> DocumentScore:
    """Extraction failed (timeout, invalid JSON …): everything expected counts as missed."""
    return DocumentScore(
        file=file, seconds=seconds,
        header_total=4 + ("order_number" in gt and gt["document_type"] == "order_confirmation"),
        blocks_expected=len(gt.get("blocks", [])), lines_expected=len(gt.get("lines", [])),
        errors=[f"EXTRACTION_FAILED:{error}"])


def score_document(doc: Document, gt: dict, file: str, seconds: float | None = None) -> DocumentScore:
    s = DocumentScore(file=file, seconds=seconds)

    # Header
    checks = {
        "document_number": _key(doc.document_number) == _key(gt["document_number"]),
        "net_total": _amount_ok(doc.totals.net_total, gt.get("net_total")),
        "vat_amount": _amount_ok(doc.totals.vat_amount, gt.get("vat_amount")),
        "gross_total": _amount_ok(doc.totals.gross_total, gt.get("gross_total")),
    }
    if "order_number" in gt and isinstance(doc, OrderConfirmation):
        checks["order_number"] = doc.order_number == gt["order_number"]
    s.header_total = len(checks)
    s.header_correct = sum(checks.values())
    s.errors += [f"header:{k}" for k, ok in checks.items() if not ok]

    # Blocks (invoices)
    if "blocks" in gt and isinstance(doc, Invoice):
        expected = Counter((b["order_number"], _key(b["delivery_note_number"])) for b in gt["blocks"])
        got = Counter((b.order_number, _key(b.delivery_note_number)) for b in doc.blocks)
        s.blocks_expected = sum(expected.values())
        s.blocks_extracted = sum(got.values())
        s.blocks_tp = sum((expected & got).values())

    # Lines
    if "lines" in gt:
        extracted = [l for l in (doc.lines if not isinstance(doc, Invoice)
                                 else [l for b in doc.blocks for l in b.lines])
                     if l.line_type is LineType.ARTICLE]
        s.lines_expected, s.lines_extracted = len(gt["lines"]), len(extracted)
        unused = list(extracted)
        for g in gt["lines"]:
            g_keys = {_key(g["article"]), *map(_key, g.get("alternatives", []))}
            hit = next((l for l in unused
                        if (_line_keys(l) & g_keys)
                        and l.quantity is not None
                        and l.quantity in {Decimal(str(q)) for q in [g["quantity"], *g.get("quantity_alternatives", [])]}
                        and _amount_ok(l.net_amount, g["net_amount"])), None)
            if hit is not None:
                unused.remove(hit)
                s.lines_tp += 1
            else:
                s.errors.append(f"line:{g['article']}")
    return s


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def summarize(scores: list[DocumentScore], model: str) -> dict:
    t = Counter()
    for s in scores:
        t.update({k: v for k, v in asdict(s).items() if isinstance(v, int)})
    precision = _ratio(t["lines_tp"], t["lines_extracted"])
    recall = _ratio(t["lines_tp"], t["lines_expected"])
    f1 = round(2 * precision * recall / (precision + recall), 3) if precision and recall else None
    seconds = [s.seconds for s in scores if s.seconds is not None]
    return {
        "model": model,
        "documents": len(scores),
        "header_accuracy": _ratio(t["header_correct"], t["header_total"]),
        "block_precision": _ratio(t["blocks_tp"], t["blocks_extracted"]),
        "block_recall": _ratio(t["blocks_tp"], t["blocks_expected"]),
        "line_precision": precision,
        "line_recall": recall,
        "line_f1": f1,
        "seconds_total": round(sum(seconds), 1) if seconds else None,
        "failed": sum(any(e.startswith("EXTRACTION_FAILED") for e in s.errors) for s in scores),
        "per_document": [asdict(s) for s in scores],
    }


def render_summary(summary: dict) -> str:
    rows = [f"Modell {summary['model']} · {summary['documents']} Dokumente"]
    for s in summary["per_document"]:
        lines = f"{s['lines_tp']}/{s['lines_expected']}" if s["lines_expected"] else "–"
        blocks = f"{s['blocks_tp']}/{s['blocks_expected']}" if s["blocks_expected"] else "–"
        secs = (f"{s['seconds']:.2f}s" if s["seconds"] is not None and s["seconds"] < 1
                else f"{s['seconds']:.0f}s" if s["seconds"] is not None else "Cache")
        if any(e.startswith("EXTRACTION_FAILED") for e in s["errors"]):
            secs += " ABBRUCH " + s["errors"][0].split(":", 1)[1]
        rows.append(f"  {s['file'][:44]:44} Kopf {s['header_correct']}/{s['header_total']}  "
                    f"Blöcke {blocks:6} Zeilen {lines:8} {secs}")
    rows.append(f"  Kopf {summary['header_accuracy']} · Blöcke P {summary['block_precision']} "
                f"R {summary['block_recall']} · Zeilen P {summary['line_precision']} "
                f"R {summary['line_recall']} F1 {summary['line_f1']} · "
                f"{str(summary['seconds_total']) + 's' if summary['seconds_total'] else 'aus Cache'}")
    return "\n".join(rows)


def render_comparison(summaries: list[dict]) -> str:
    head = (f"{'Modell':18} {'Kopf':>6} {'Block P':>8} {'Block R':>8} {'Zeile P':>8} "
            f"{'Zeile R':>8} {'F1':>6} {'Zeit':>8} {'Abbrüche':>9}")
    rows = [head]
    for s in summaries:
        rows.append(f"{s['model']:18} {s['header_accuracy']!s:>6} {s['block_precision']!s:>8} "
                    f"{s['block_recall']!s:>8} {s['line_precision']!s:>8} {s['line_recall']!s:>8} "
                    f"{s['line_f1']!s:>6} {s['seconds_total']!s:>7}s {s.get('failed', 0):>9}")
    return "\n".join(rows)


def save(summary: dict, path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
