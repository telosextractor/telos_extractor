"""Rule-based baseline: hand-written regex profiles per document layout.

Purpose: compare the classic approach (one parser per supplier layout) with
the LLM extraction under identical conditions – same output schema, same
post-processing, same evaluation. A profile is chosen by layout signature
words, never by supplier name.

Profiles implemented for the evaluation:
  positions_material   «Position … / Ihre Position», «Material-Nr. Einzelpreis Menge Gesamtpreis»
  delivery_lines_tax   «Lieferung Nr.», lines ending with a tax code, «Positions-Nettototal»
Documents with another layout raise NoProfileError – that is the point of
the baseline: every new layout needs new rules.
"""

import re
from typing import Callable

from telos.extraction.llm_extractor import (
    ExtractedBlock, ExtractedDocument, ExtractedLine, order_reference, postprocess, to_document,
)
from telos.models import DocumentType, LineType

AMOUNT = r"-?[\d'’]+(?:\.\d+)?"


class NoProfileError(Exception):
    """No regex profile matches this layout. Code: NO_PROFILE."""

    code = "NO_PROFILE"


def _num(value: str) -> float:
    return float(value.replace("'", "").replace("’", ""))


def _line(article: str, quantity: float, amount: float, alternatives=(), line_type=LineType.ARTICLE,
          description: str = "") -> ExtractedLine:
    return ExtractedLine(
        line_type=line_type, order_position=None, supplier_article_number=article,
        alternative_numbers=list(alternatives), description=description or article,
        quantity=quantity, unit=None, unit_price=None, price_unit=None,
        discount_percent=None, net_amount=amount)


def _document(number, net, vat, gross, blocks, order_number=None, charges=()) -> ExtractedDocument:
    return ExtractedDocument(
        document_number=number, document_date=None, currency="CHF", order_number=order_number,
        blocks=blocks, charges=list(charges), net_total=net, vat_amount=vat, gross_total=gross)


def _first(pattern: str, text: str, group: int = 1) -> str | None:
    m = re.search(pattern, text, re.MULTILINE)
    return m.group(group) if m else None


# ---------- Profile: positions_material ----------

POSITION_LINE = re.compile(rf"^(.+?) (\d{{3,8}}) ({AMOUNT}) (\d+) ({AMOUNT})\b")


def _positions_material(text: str, doc_type: DocumentType) -> ExtractedDocument:
    lines = text.splitlines()
    label = "Rechnungs-Nr." if doc_type is DocumentType.INVOICE else "Beleg-Nr."
    number = next((lines[i + 1].split()[1] for i, l in enumerate(lines)
                   if l.startswith("Kunden-Nr.") and label in l and len(lines[i + 1].split()) > 1), None)
    net = _first(rf"^Nettowarenwert CHF ({AMOUNT})", text)
    vat = _first(rf"^Mehrwertsteuer .* Betrag ({AMOUNT})", text)
    gross = _first(rf"^Gesamtpreis CHF ({AMOUNT})", text)

    blocks: list[ExtractedBlock] = []
    current: ExtractedBlock | None = None
    for i, l in enumerate(lines):
        if l.startswith("Ihre Bestellung:"):
            reference = next((m.group(1) for x in lines[i:i + 3]
                              if (m := re.search(r"\b(\d{7})\b", x))), None)
            note = next((lines[j + 1].strip() for j in range(i, min(i + 12, len(lines) - 1))
                         if lines[j].startswith("Unsere Lieferschein")), None)
            current = ExtractedBlock(order_number=reference, delivery_note_number=note,
                                     delivery_date=None, lines=[])
            blocks.append(current)
        elif re.match(r"^Position \d+", l) and i + 1 < len(lines):
            m = POSITION_LINE.match(lines[i + 1])
            if m:
                if current is None:
                    current = ExtractedBlock(order_number=None, delivery_note_number=None,
                                             delivery_date=None, lines=[])
                    blocks.append(current)
                current.lines.append(_line(m[2], _num(m[4]), _num(m[5]), description=m[1]))

    return _document(number, net and _num(net), vat and _num(vat), gross and _num(gross), blocks,
                     order_number=order_reference(text) if doc_type is DocumentType.ORDER_CONFIRMATION else None)


# ---------- Profile: delivery_lines_tax ----------

ARTICLE_LINE = re.compile(
    rf"^(?:\d+ )?(\d{{4,}}|[A-Z]{{3,}}\d+) (?:(.+?) )??(?:[\d'’]+ ?/ ?)?([\d'’]+(?:\.\d+)?) (\S+) "
    rf"({AMOUNT})(?: (?:\S+%|Kostenlos))? ({AMOUNT}) 1$")
OTHER_LINE = re.compile(rf"^(\d{{5}}-\d{{3}}) (.*?)({AMOUNT}) 1$")


def _delivery_lines_tax(text: str, doc_type: DocumentType) -> ExtractedDocument:
    lines = text.splitlines()
    number = _first(r"^(?:Rechnung|Auftragsbestätigung) (\S+) ", text)
    nets = re.findall(rf"^(Auftrags|Positions)-Nettototal .*CHF ({AMOUNT})$", text, re.MULTILINE)
    net = next((v for k, v in nets if k == "Auftrags"), nets[-1][1] if nets else None)
    vat = _first(rf"MWST CHF {AMOUNT} CHF ({AMOUNT})$", text)
    gross = _first(rf"^Gesamt-?[Tt]otal inkl\. MWST CHF ({AMOUNT})", text)

    blocks: list[ExtractedBlock] = []
    current: ExtractedBlock | None = None
    charges: list[ExtractedLine] = []
    for i, l in enumerate(lines):
        if m := re.match(r"^Lieferung Nr\. (\S+)", l):
            reference = next((r.group(1) for x in lines[i + 1:i + 3]
                              if x.startswith("Ihre Referenz") and (r := re.search(r"(\d{7})", x))), None)
            current = ExtractedBlock(order_number=reference, delivery_note_number=m[1],
                                     delivery_date=None, lines=[])
            blocks.append(current)
            continue
        target = current.lines if current is not None else None
        if target is None:
            current = ExtractedBlock(order_number=None, delivery_note_number=None, delivery_date=None, lines=[])
            blocks.append(current)
            target = current.lines
        if m := ARTICLE_LINE.match(l):
            target.append(_line(m[1], _num(m[3]), _num(m[6]), [m[2]] if m[2] else [],
                                description=m[2] or m[1]))
        elif m := OTHER_LINE.match(l):
            amount = _num(m[3])
            kind = LineType.DISCOUNT if amount < 0 else LineType.CHARGE
            target.append(_line(m[1], 1, amount, line_type=kind, description=m[2].strip() or m[1]))
        elif m := re.match(rf"^Onlineshop.*CHF (-{AMOUNT[1:]})$", l):
            charges.append(_line("", 1, _num(m[1]), line_type=LineType.DISCOUNT, description="Rabatt"))

    blocks = [b for b in blocks if b.lines or b.delivery_note_number]
    return _document(number, net and _num(net), vat and _num(vat), gross and _num(gross), blocks,
                     order_number=order_reference(text) if doc_type is DocumentType.ORDER_CONFIRMATION else None,
                     charges=charges)


# ---------- Dispatcher ----------

PROFILES: list[tuple[str, Callable[[str], bool], Callable]] = [
    ("positions_material", lambda t: "Material-Nr. Einzelpreis Menge Gesamtpreis" in t, _positions_material),
    ("delivery_lines_tax", lambda t: "Positions-Nettototal" in t, _delivery_lines_tax),
]


def profile_for(text: str) -> str | None:
    return next((name for name, matches, _ in PROFILES if matches(text)), None)


class RegexExtractor:
    """Same interface as LLMExtractor.extract, so evaluation and pipeline can swap them."""

    model = "regex-baseline"

    def extract(self, text: str, doc_type: DocumentType, supplier: str,
                source_file: str | None = None, cache_dir=None):
        for name, matches, parse in PROFILES:
            if matches(text):
                return to_document(postprocess(parse(text, doc_type), text), doc_type, supplier, source_file)
        raise NoProfileError(source_file or "")
