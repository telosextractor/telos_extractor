"""LLM extraction of supplier documents (order confirmations, invoices,
delivery notes) via a local Ollama model.

The model gets the PDF text layer and must answer in a fixed JSON schema
(Ollama «structured outputs»).

Collective invoices: rules split the text into delivery blocks at known
anchor lines («Lieferung Nr.», «Ihre Bestellung:», …); the LLM then reads
one block per call plus one call for header and totals. This guarantees
that no block is skipped or duplicated. Documents without anchors fall back
to page chunks.

Configuration (environment):
  OLLAMA_HOST   default http://localhost:11434
  TELOS_MODEL   default qwen3:30b-a3b
  TELOS_CHUNK_CHARS  characters per LLM call in the fallback, default 6000
  TELOS_PARALLEL     parallel LLM calls, default 1 (needs OLLAMA_NUM_PARALLEL
                     on the server)
  TELOS_LLM_TIMEOUT  seconds per LLM call, default 300
  TELOS_MAX_TOKENS   maximum answer length per call, default 8192
"""

import hashlib
import http.client
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.request
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from telos.models import (
    DeliveryBlock, DeliveryNote, DocumentType, Invoice, Line, LineType,
    OrderConfirmation, Supplier, Totals,
)

log = logging.getLogger(__name__)

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_MODEL = "qwen3:30b-a3b"
CHUNK_CHARS = int(os.environ.get("TELOS_CHUNK_CHARS", 6_000))
PARALLEL = int(os.environ.get("TELOS_PARALLEL", 1))
TIMEOUT = int(os.environ.get("TELOS_LLM_TIMEOUT", 300))       # seconds per call
MAX_TOKENS = int(os.environ.get("TELOS_MAX_TOKENS", 8192))     # stops runaway answers
# Knowledge: format of our own purchase order numbers (e.g. 2601576)
ORDER_NUMBER_PATTERN = re.compile(os.environ.get("TELOS_ORDER_PATTERN", r"^\d{7}$"))
# Knowledge: labels suppliers put before our order number; the rule beats the LLM
ORDER_REFERENCE = re.compile(
    r"(Ihre Bestellung|Ihre Referenz|Ihre Bestell-?Nr|Bestell-?Nr|Bestellnr|Ihr Beleg|I/Bestell-Nr)"
    r"[\s\S]{0,40}?\b(\d{7})\b")
CACHE_VERSION = 4   # bump when prompt or schema change, invalidates cached answers


def order_reference(text: str) -> str | None:
    m = ORDER_REFERENCE.search(text)
    return m.group(2) if m else None

# Knowledge base: lines that start a delivery block on collective invoices.
BLOCK_ANCHORS = [
    r"^\s*Lieferung Nr\.",
    r"^\s*Ihre Bestellung:",
    r"^\s*Lieferschein\s+\d",
    r"^\s*Auftrag:",
]


# ---------- Extraction schema: what the LLM must return ----------

class ExtractedLine(BaseModel):
    line_type: LineType
    order_position: str | None
    supplier_article_number: str | None
    alternative_numbers: list[str] = []
    description: str
    quantity: float | None
    unit: str | None
    unit_price: float | None
    price_unit: float | None
    discount_percent: float | None
    net_amount: float


class ExtractedBlock(BaseModel):
    order_number: str | None
    delivery_note_number: str | None
    delivery_date: str | None
    lines: list[ExtractedLine]


class ExtractedDocument(BaseModel):
    document_number: str | None
    document_date: str | None
    currency: str | None
    order_number: str | None
    blocks: list[ExtractedBlock]
    charges: list[ExtractedLine]
    net_total: float | None
    vat_amount: float | None
    gross_total: float | None


RULES = """Regeln:
- Nur übernehmen, was im Text steht. Fehlt etwas: null. Nichts erfinden.
- Zahlen als reine Zahlen mit Punkt als Dezimaltrennzeichen, ohne Tausender-
  trennzeichen (1'289.80 -> 1289.80, 16,99 -> 16.99).
- Datum als YYYY-MM-DD.
- order_number = die Bestellnummer des Kunden («Ihre Bestellung», «Bestell-Nr.»,
  «Ihre Referenz», «Ihr Beleg», «I/Bestell-Nr.», «Bestellnr.»).
- Ein Block pro Lieferung bzw. Bestellnummer. Bei einer Sammelrechnung viele
  Blöcke. Bei einer Auftragsbestätigung genau ein Block.
- line_type: "article" für Waren, "charge" für Porto, Fracht, Verpackung,
  Zuschläge, "discount" für Rabattzeilen mit negativem Betrag.
- price_unit: 100 wenn der Preis «pro 100 Stück» gilt, sonst 1.
- quantity bei «bestellt / geliefert» (z.B. «12/10 Stk»): die gelieferte,
  verrechnete Menge (hier 10).
- Positionsnummern (10, 20, 30 … oder 0010, 0020 …) sind weder Menge noch
  Artikelnummer.
- Eine einzelne Ziffer nach dem Zeilenbetrag ist ein Steuercode, keine Menge.
- net_amount ist der gedruckte Zeilenbetrag. Nie selbst ausrechnen.
- order_position: referenzierte Bestellposition («Ihre Position 3» -> "3").
- supplier_article_number: nur die Artikel- bzw. Material-Nummer, ohne
  Bezeichnung, Preis oder Einheit. Weitere Nummern derselben Zeile
  (Typenbezeichnung, Bestellcode, Produkt-Nr.) in alternative_numbers.
- Zwischensummen, Überträge und Totale sind KEINE Zeilen.
- Kosten, die keiner Lieferung zugeordnet sind, in charges. Jede Zeile nur
  einmal erfassen: entweder im Block oder in charges, nie in beiden.
- Mehrwertsteuer (MwSt, MWST, USt) ist NIE eine Zeile, nur vat_amount.
- net_total = Total vor Mehrwertsteuer inklusive Nebenkosten (oft «Subtotal»,
  «Netto vor Steuern», «Total exkl. MwSt.»), nicht nur der Warenwert.
- gross_total = Endbetrag inklusive Mehrwertsteuer.
"""

PROMPT = """Du extrahierst Daten aus einem Geschäftsdokument eines Lieferanten
({doc_type}). Antworte ausschliesslich im vorgegebenen JSON-Schema.

{rules}{part}
Dokumenttext:
<<<
{text}
>>>"""


BLOCK_PROMPT = """Unten steht genau EIN Lieferblock aus einer Sammelrechnung eines
Lieferanten. Extrahiere nur diesen Block im vorgegebenen JSON-Schema.

{rules}
Blocktext:
<<<
{text}
>>>"""

HEADER_PROMPT = """Unten stehen Anfang und Ende einer Sammelrechnung eines Lieferanten.
Extrahiere nur Kopf- und Totaldaten (document_number, document_date, currency,
net_total, vat_amount, gross_total) und Kosten auf Rechnungsebene in charges.
blocks immer als leere Liste [].

{rules}
Text:
<<<
{text}
>>>"""


THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def json_payload(answer: str) -> str:
    """Tolerate reasoning models: drop <think> sections and ``` fences and
    keep the outermost JSON object."""
    answer = THINK.sub("", answer or "").strip()
    start, end = answer.find("{"), answer.rfind("}")
    return answer[start:end + 1] if start != -1 and end > start else answer


def split_blocks(text: str) -> tuple[str, list[str]] | None:
    """Split a collective invoice at the most frequent anchor (≥ 2 hits)."""
    counts = {a: len(re.findall(a, text, re.MULTILINE)) for a in BLOCK_ANCHORS}
    anchor = max(counts, key=counts.get)
    if counts[anchor] < 2:
        return None
    starts = [m.start() for m in re.finditer(anchor, text, re.MULTILINE)]
    blocks = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
    return text[:starts[0]], blocks


def _ollama_chat(prompt: str, model: str, host: str, schema: dict) -> str:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "format": schema,
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_ctx": 16384, "num_predict": MAX_TOKENS},
    }).encode()
    request = urllib.request.Request(f"{host}/api/chat", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        message = json.loads(response.read())["message"]
    return message.get("content") or message.get("thinking") or ""


def chunk_pages(text: str, max_chars: int = CHUNK_CHARS) -> list[str]:
    """Group pages (separated by form feed) into chunks below max_chars."""
    chunks, current = [], ""
    for page in text.split("\f"):
        if current and len(current) + len(page) > max_chars:
            chunks.append(current)
            current = ""
        current += page + "\n"
    return chunks + ([current] if current.strip() else [])


class LLMExtractor:
    def __init__(self, model: str | None = None, host: str | None = None,
                 chat: Callable[[str, str, str, dict], str] = _ollama_chat,
                 parallel: int = PARALLEL):
        self.model = model or os.environ.get("TELOS_MODEL", DEFAULT_MODEL)
        self.host = (host or os.environ.get("OLLAMA_HOST", DEFAULT_HOST)).rstrip("/")
        if not self.host.startswith("http"):
            self.host = "http://" + self.host
        self._chat = chat
        self.parallel = max(1, parallel)

    def reachable(self, timeout: float = 2) -> bool:
        """Does the Ollama server answer? Does not load or check the model."""
        try:
            with urllib.request.urlopen(f"{self.host}/api/version", timeout=timeout):
                return True
        except (OSError, ValueError, http.client.HTTPException):
            return False

    def _ask(self, label: str, prompt: str, schema: type[BaseModel]):
        log.info("LLM_START %s model=%s chars=%d", label, self.model, len(prompt))
        started = time.monotonic()
        json_schema = schema.model_json_schema()
        # The schema also goes into the prompt: some models ignore Ollama's
        # «format» constraint and invent their own field names (qwen3.6).
        prompt += ("\n\nAntworte exakt in diesem JSON-Schema, mit genau diesen "
                   "Feldnamen und ohne weitere Felder:\n" + json.dumps(json_schema, ensure_ascii=False))
        answer = self._chat(prompt, self.model, self.host, json_schema)
        try:
            result = schema.model_validate_json(json_payload(answer))
        except Exception:
            log.warning("LLM_INVALID_JSON %s: %r", label, answer[:300])
            raise
        log.info("LLM_DONE %s %.0fs", label, time.monotonic() - started)
        return result

    def extract_raw(self, text: str, doc_type: DocumentType) -> ExtractedDocument:
        split = split_blocks(text) if doc_type is DocumentType.INVOICE else None
        if split:
            return self._extract_blocks(*split, text)
        return self._extract_chunks(text, doc_type)

    def _extract_blocks(self, head: str, blocks: list[str], text: str) -> ExtractedDocument:
        n = len(blocks)
        jobs = [(f"header", HEADER_PROMPT.format(rules=RULES, text=head + "\n[…]\n" + text[-3000:]),
                 ExtractedDocument)]
        jobs += [(f"block {i}/{n}", BLOCK_PROMPT.format(rules=RULES, text=b), ExtractedBlock)
                 for i, b in enumerate(blocks, 1)]
        with ThreadPoolExecutor(self.parallel) as pool:
            results = list(pool.map(lambda job: self._ask(*job), jobs))
        header, extracted_blocks = results[0], results[1:]
        extracted_blocks = [
            b.model_copy(update={"order_number": order_reference(raw) or b.order_number})
            for b, raw in zip(extracted_blocks, blocks)]
        return header.model_copy(update={"blocks": extracted_blocks})

    def _extract_chunks(self, text: str, doc_type: DocumentType) -> ExtractedDocument:
        chunks = chunk_pages(text)
        parts = []
        for i, chunk in enumerate(chunks, 1):
            part = "" if len(chunks) == 1 else (
                f"\nHinweis: Teil {i} von {len(chunks)} des Dokuments. Nur die "
                f"Blöcke dieses Teils extrahieren; Totale nur, wenn sie hier stehen.\n")
            prompt = PROMPT.format(doc_type=doc_type.value, rules=RULES, part=part, text=chunk)
            parts.append(self._ask(f"chunk {i}/{len(chunks)}", prompt, ExtractedDocument))
        merged = _merge(parts)
        reference = order_reference(text)
        if reference:
            merged = merged.model_copy(update={"order_number": reference})
            if len({b.order_number for b in merged.blocks}) <= 1:
                merged = merged.model_copy(update={"blocks": [
                    b.model_copy(update={"order_number": reference}) for b in merged.blocks]})
        return merged

    def extract(self, text: str, doc_type: DocumentType, supplier: str,
                source_file: str | None = None, cache_dir: Path | None = None):
        """With cache_dir, the raw LLM answer is stored per text + model, so a
        document is only sent to the model once (a collective invoice takes minutes)."""
        cache = None
        if cache_dir is not None:
            key = f"{CACHE_VERSION}\n{self.model}\n{doc_type.value}\n{text}"
            digest = hashlib.sha256(key.encode()).hexdigest()[:16]
            cache = cache_dir / f"{digest}.json"
        if cache is not None and cache.exists():
            raw = ExtractedDocument.model_validate_json(cache.read_text(encoding="utf-8"))
            log.info("LLM_CACHE_HIT %s", source_file)
        else:
            raw = self.extract_raw(text, doc_type)
            if cache is not None:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(raw.model_dump_json(indent=1), encoding="utf-8")
        return to_document(postprocess(raw, text), doc_type, supplier, source_file)


TOTAL_WORDS = re.compile(r"^\s*(total|gesamt|summe|subtotal|zwischensumme|übertrag)\b", re.IGNORECASE)
VAT_WORDS = re.compile(r"\b(mwst|mwst\.|mehrwertsteuer|ust|vat)\b", re.IGNORECASE)


def clean(e: ExtractedDocument) -> ExtractedDocument:
    """Rule-based repair of typical LLM slips. Knowledge-based on purpose:
    the model reads, the rules make the result consistent."""
    totals = {round(v, 2) for v in (e.net_total, e.gross_total, e.vat_amount) if v is not None}

    def keep(line: ExtractedLine) -> bool:
        if VAT_WORDS.search(line.description):
            return False
        is_total = (line.line_type is not LineType.ARTICLE or not line.supplier_article_number) \
            and round(line.net_amount, 2) in totals
        return not (is_total or TOTAL_WORDS.search(line.description))

    def kind(line: ExtractedLine) -> ExtractedLine:
        if line.line_type is LineType.CHARGE and line.net_amount < 0:
            return line.model_copy(update={"line_type": LineType.DISCOUNT})
        return line

    e = e.model_copy(update={
        "charges": [kind(l) for l in e.charges],
        "blocks": [b.model_copy(update={"lines": [kind(l) for l in b.lines]}) for b in e.blocks]})
    charges = [l for l in e.charges if keep(l)]
    charge_keys = {(l.description.strip().lower(), round(l.net_amount, 2)) for l in charges}
    blocks = []
    for b in e.blocks:
        lines = [l for l in b.lines if keep(l) and not (
            l.line_type is not LineType.ARTICLE
            and (l.description.strip().lower(), round(l.net_amount, 2)) in charge_keys)]
        order_number = b.order_number
        if order_number and not ORDER_NUMBER_PATTERN.match(order_number.strip()):
            order_number = None             # model filled in a delivery note or article number
        blocks.append(b.model_copy(update={"lines": lines, "order_number": order_number}))

    net_total = e.net_total
    if net_total is None and e.gross_total is not None and e.vat_amount is not None:
        net_total = round(e.gross_total - e.vat_amount, 2)
    order_number = e.order_number
    if order_number and not ORDER_NUMBER_PATTERN.match(order_number.strip()):
        order_number = None
    return e.model_copy(update={"blocks": blocks, "charges": charges, "net_total": net_total,
                                "order_number": order_number})


NUMBER_TOKEN = re.compile(r"^(?=.*\d)[A-Za-z0-9][A-Za-z0-9\-./]{3,}$")
NOT_A_NUMBER = re.compile(r"^(\d{1,2}\.\d{1,2}\.\d{2,4}|[\d']+[.,]\d{1,2}%?|\d+%)$")


def _printed(amount: float, text: str) -> bool:
    plain = f"{amount:.2f}"
    whole, cents = plain.split(".")
    grouped = f"{int(whole):,}".replace(",", "'")
    variants = {plain, f"{whole},{cents}", f"{grouped}.{cents}", f"{grouped.replace(chr(39), '’')}.{cents}"}
    return any(v in text for v in variants)


def postprocess(raw: ExtractedDocument, text: str) -> ExtractedDocument:
    """Knowledge-based post-processing, identical for every extractor."""
    e = clean(raw)
    for rule in (reconcile_totals, fill_missing_references, add_alternative_numbers):
        e = rule(e, text)
    return reconcile_quantities(e)


def reconcile_quantities(e: ExtractedDocument) -> ExtractedDocument:
    """Rule: quantity = amount / (price × (1 − discount) / price unit). If the
    implied quantity is a whole number and differs from the extracted one, the
    LLM read the wrong column (e.g. a tax code «1» instead of «10»)."""
    def fix(line: ExtractedLine) -> ExtractedLine:
        if not line.unit_price or not line.net_amount or line.line_type is not LineType.ARTICLE:
            return line
        factor = (1 - (line.discount_percent or 0) / 100) / (line.price_unit or 1)
        if factor <= 0:
            return line
        unit_net = line.unit_price * factor
        whole = round(line.net_amount / unit_net)
        # only if the whole quantity reproduces the printed amount to the cent
        exact = abs(whole * unit_net - line.net_amount) <= max(0.011, abs(line.net_amount) * 0.0005)
        if whole > 0 and exact and line.quantity != whole:
            return line.model_copy(update={"quantity": float(whole)})
        return line

    return e.model_copy(update={
        "blocks": [b.model_copy(update={"lines": [fix(l) for l in b.lines]}) for b in e.blocks]})


def fill_missing_references(e: ExtractedDocument, text: str) -> ExtractedDocument:
    """Rule: if the whole document names exactly one order number (e.g. in the
    header, SFS), every block without its own reference belongs to it."""
    references = {m.group(2) for m in ORDER_REFERENCE.finditer(text)}
    if len(references) != 1:
        return e
    (reference,) = references
    return e.model_copy(update={
        "order_number": e.order_number or reference,
        "blocks": [b if b.order_number else b.model_copy(update={"order_number": reference})
                   for b in e.blocks]})


def reconcile_totals(e: ExtractedDocument, text: str) -> ExtractedDocument:
    """Rule: if net + VAT ≠ gross and gross − VAT is printed on the document,
    the LLM took the wrong net figure (e.g. goods value instead of subtotal).
    If gross − VAT is not printed, the document itself is inconsistent:
    keep the LLM value, the rule DOCUMENT_TOTAL_INCONSISTENT reports it."""
    if None in (e.net_total, e.vat_amount, e.gross_total):
        return e
    from_gross = round(e.gross_total - e.vat_amount, 2)
    if abs(e.net_total - from_gross) > 0.05 and _printed(from_gross, text):
        return e.model_copy(update={"net_total": from_gross})
    return e


def add_alternative_numbers(e: ExtractedDocument, text: str) -> ExtractedDocument:
    """Rule: every article-like token on the same text line as the extracted
    article number becomes an alternative number. Catches the LLM picking the
    wrong of two columns (e.g. order code instead of article number)."""
    lines = text.splitlines()

    def enrich(line: ExtractedLine) -> ExtractedLine:
        if not line.supplier_article_number:
            return line
        found = set(line.alternative_numbers)
        for row in lines:
            if line.supplier_article_number in row:
                found.update(t for t in row.split()
                             if NUMBER_TOKEN.match(t) and not NOT_A_NUMBER.match(t))
        found.discard(line.supplier_article_number)
        return line.model_copy(update={"alternative_numbers": sorted(found)})

    return e.model_copy(update={
        "blocks": [b.model_copy(update={"lines": [enrich(l) for l in b.lines]}) for b in e.blocks],
        "charges": [enrich(l) for l in e.charges]})


def _merge(parts: list[ExtractedDocument]) -> ExtractedDocument:
    first, last = parts[0], parts[-1]
    blocks, charges = [], []
    for p in parts:
        for b in p.blocks:
            if blocks and b.order_number == blocks[-1].order_number \
                    and b.delivery_note_number == blocks[-1].delivery_note_number:
                blocks[-1].lines.extend(b.lines)     # block continued on next chunk
            else:
                blocks.append(b)
        charges.extend(p.charges)
    pick = lambda attr: next((getattr(p, attr) for p in [last, *reversed(parts)] if getattr(p, attr) is not None), None)
    return first.model_copy(update={
        "blocks": blocks, "charges": charges,
        "net_total": pick("net_total"), "vat_amount": pick("vat_amount"),
        "gross_total": pick("gross_total"),
    })


# ---------- Mapping to the domain model ----------

def _d(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _line(e: ExtractedLine) -> Line:
    line_type = e.line_type
    if line_type is LineType.ARTICLE and not e.supplier_article_number:
        line_type = LineType.CHARGE      # article without number cannot be matched
    return Line(
        line_type=line_type, order_position=e.order_position,
        supplier_article_number=e.supplier_article_number,
        alternative_numbers=e.alternative_numbers, description=e.description,
        quantity=_d(e.quantity), unit=e.unit, unit_price=_d(e.unit_price),
        price_unit=_d(e.price_unit) or Decimal(1), discount_percent=_d(e.discount_percent),
        net_amount=_d(e.net_amount),
    )


def to_document(e: ExtractedDocument, doc_type: DocumentType, supplier: str,
                source_file: str | None = None):
    common = dict(
        document_number=e.document_number or "UNKNOWN",
        document_date=_date(e.document_date) or date.min,
        supplier=Supplier(name=supplier),
        currency=(e.currency or "CHF").upper(),
        source_file=source_file,
    )
    totals = Totals(net_total=_d(e.net_total) or Decimal(0), vat_amount=_d(e.vat_amount),
                    gross_total=_d(e.gross_total))
    all_lines = [_line(l) for b in e.blocks for l in b.lines] + [_line(l) for l in e.charges]

    if doc_type is DocumentType.ORDER_CONFIRMATION:
        order_number = e.order_number or next((b.order_number for b in e.blocks if b.order_number), None)
        return OrderConfirmation(**common, order_number=order_number or "UNKNOWN",
                                 lines=all_lines, totals=totals)
    if doc_type is DocumentType.INVOICE:
        blocks = [DeliveryBlock(order_number=b.order_number, delivery_note_number=b.delivery_note_number,
                                delivery_date=_date(b.delivery_date), lines=[_line(l) for l in b.lines])
                  for b in e.blocks] or [DeliveryBlock(order_number=e.order_number, lines=[])]
        return Invoice(**common, blocks=blocks, charges=[_line(l) for l in e.charges], totals=totals)
    if doc_type is DocumentType.DELIVERY_NOTE:
        return DeliveryNote(**common, order_number=e.order_number, lines=all_lines)
    raise ValueError(f"UNSUPPORTED_DOCUMENT_TYPE {doc_type}")
