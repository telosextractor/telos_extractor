"""Rule engine: match an invoice against purchase orders, order
confirmations and (optional) delivery notes.

Rules and codes follow docs/abgleich-modell.md. The engine only decides on
data that was already extracted; it never reads PDFs and never calls an LLM.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from telos.models import (
    DeliveryBlock, DeliveryNote, Finding, Invoice, Line, LineType, MatchResult,
    OrderConfirmation, PurchaseOrder, Severity,
)

ERROR, NOTICE = Severity.ERROR, Severity.NOTICE

# Knowledge: unit spellings that mean the same thing
UNIT_ALIASES = {
    "stk": "stk", "st": "stk", "stück": "stk", "pce": "stk", "pcs": "stk", "pc": "stk", "stck": "stk",
    "m": "m", "meter": "m", "mtr": "m",
    "rolle": "rolle", "rol": "rolle",
    "stg": "stange", "stange": "stange",
    "kg": "kg",
}


@dataclass
class Tolerances:
    """Parameters, not code: maintained per company (later per supplier)."""
    price_abs: Decimal = Decimal("0.05")    # CHF per unit
    price_rel: Decimal = Decimal("0.01")    # 1 % of the unit price
    total_abs: Decimal = Decimal("0.10")    # CHF on the invoice total


@dataclass
class MatchContext:
    orders: dict[str, PurchaseOrder]
    confirmations: dict[str, OrderConfirmation] = field(default_factory=dict)
    delivery_notes: dict[str, DeliveryNote] = field(default_factory=dict)
    # already invoiced quantity per (order number, order position) from approved invoices
    ledger: dict[tuple[str, str], Decimal] = field(default_factory=dict)
    tolerances: Tolerances = field(default_factory=Tolerances)


# ---------- helpers ----------

def _article_key(number: str | None) -> str | None:
    if not number:
        return None
    return re.sub(r"[\s.\-/]", "", number).lstrip("0").upper() or None


def _unit(unit: str | None) -> str | None:
    if not unit:
        return None
    u = unit.strip().lower().rstrip(".")
    return UNIT_ALIASES.get(u, u)


def _unit_price(line: Line) -> Decimal | None:
    """Net price per unit: line amount / quantity. Covers discounts and
    price units (per 100) without having to interpret them."""
    if not line.quantity:
        return None
    return line.net_amount / line.quantity


def _same_supplier(a: str, b: str) -> bool:
    na, nb = (re.sub(r"[^a-z0-9]", "", x.lower()) for x in (a, b))
    return bool(na and nb) and (na in nb or nb in na)


def _line_keys(line: Line) -> set[str]:
    """All identifiers of a line: article number, its single tokens
    («Y-STECKVERBIND. 153156 5.85» → 153156) and alternative numbers."""
    raw = [line.supplier_article_number or "", *line.alternative_numbers]
    tokens = [t for r in raw for t in [r, *r.split()]]
    return {k for k in map(_article_key, tokens) if k and len(k) >= 3}


def _find_line(order: PurchaseOrder, line: Line) -> Line | None:
    """Exact article number first; only then tokens and alternative numbers
    (family codes like «CNV08» are shared by several articles). Position
    reference disambiguates between equal candidates."""
    articles = [l for l in order.lines if l.line_type is LineType.ARTICLE]
    primary = _article_key(line.supplier_article_number)
    candidates = [l for l in articles if primary and _article_key(l.supplier_article_number) == primary]
    if not candidates:
        keys = _line_keys(line)
        candidates = [l for l in articles if _article_key(l.supplier_article_number) in keys]
    if not candidates:
        keys = _line_keys(line)
        candidates = [l for l in articles if _line_keys(l) & keys]
    if len(candidates) > 1 and line.order_position:
        by_position = [l for l in candidates if l.position == line.order_position]
        if by_position:
            return by_position[0]
    return candidates[0] if candidates else None


def _price_ok(a: Decimal, b: Decimal, tol: Tolerances) -> bool:
    return abs(a - b) <= max(tol.price_abs, abs(b) * tol.price_rel)


def _units_differ(line: Line, reference: Line, tol: Tolerances) -> bool:
    """Different unit labels only count if the numbers differ too: same
    quantity and same unit price means the label was misread («M» vs «Stk»)."""
    a, b = _unit(line.unit), _unit(reference.unit)
    if not a or not b or a == b:
        return False
    pa, pb = _unit_price(line), _unit_price(reference)
    same_numbers = line.quantity == reference.quantity and pa is not None and pb is not None \
        and _price_ok(pa, pb, tol)
    return not same_numbers


def _finding(code, severity, block: DeliveryBlock | None = None, line: Line | None = None,
             expected=None, actual=None, order_number=None) -> Finding:
    return Finding(
        code=code, severity=severity,
        order_number=order_number or (block.order_number if block else None),
        delivery_note_number=block.delivery_note_number if block else None,
        supplier_article_number=line.supplier_article_number if line else None,
        expected=None if expected is None else str(expected),
        actual=None if actual is None else str(actual),
    )


# ---------- rules ----------

def _check_totals(invoice: Invoice, tol: Tolerances) -> list[Finding]:
    findings = []
    lines = [l for b in invoice.blocks for l in b.lines] + invoice.charges
    computed = sum((l.net_amount for l in lines), Decimal(0))
    if abs(computed - invoice.totals.net_total) > tol.total_abs:
        findings.append(_finding("TOTAL_MISMATCH", ERROR,
                                 expected=invoice.totals.net_total, actual=computed))
    t = invoice.totals
    if t.vat_amount is not None and t.gross_total is not None \
            and abs(t.net_total + t.vat_amount - t.gross_total) > tol.total_abs:
        findings.append(_finding("DOCUMENT_TOTAL_INCONSISTENT", NOTICE,
                                 expected=t.gross_total, actual=t.net_total + t.vat_amount))
    return findings


def _resolve_order(block: DeliveryBlock, invoice: Invoice, ctx: MatchContext,
                   findings: list[Finding]) -> PurchaseOrder | None:
    if block.order_number:
        order = ctx.orders.get(block.order_number)
        if order is None:
            findings.append(_finding("ORDER_NOT_FOUND", ERROR, block))
        return order

    # No reference: search open orders of the supplier containing all articles
    findings.append(_finding("ORDER_REFERENCE_MISSING", NOTICE, block))
    articles = {_article_key(l.supplier_article_number) for l in block.lines
                if l.line_type is LineType.ARTICLE}
    for order in ctx.orders.values():
        ordered = {_article_key(l.supplier_article_number) for l in order.lines}
        if articles and articles <= ordered and _same_supplier(order.supplier.name, invoice.supplier.name):
            return order
    return None


def _check_header(invoice: Invoice, order: PurchaseOrder, block: DeliveryBlock) -> list[Finding]:
    findings = []
    if not _same_supplier(order.supplier.name, invoice.supplier.name):
        findings.append(_finding("HEADER_MISMATCH", ERROR, block, order_number=order.document_number,
                                 expected=order.supplier.name, actual=invoice.supplier.name))
    if order.currency != invoice.currency:
        findings.append(_finding("HEADER_MISMATCH", ERROR, block, order_number=order.document_number,
                                 expected=order.currency, actual=invoice.currency))
    return findings


def _charge_confirmed(line: Line, order: PurchaseOrder, ab: OrderConfirmation | None) -> bool:
    sources = order.lines + (ab.lines if ab else [])
    return any(l.line_type is LineType.CHARGE and abs(l.net_amount - line.net_amount) <= Decimal("0.05")
               for l in sources)


def match_invoice(invoice: Invoice, ctx: MatchContext) -> MatchResult:
    tol = ctx.tolerances
    findings = _check_totals(invoice, tol)
    invoiced_now: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    touched: dict[str, PurchaseOrder] = {}

    for block in invoice.blocks:
        order = _resolve_order(block, invoice, ctx, findings)
        if order is None:
            continue
        number = order.document_number
        touched[number] = order
        findings += _check_header(invoice, order, block)
        ab = ctx.confirmations.get(number)
        note = ctx.delivery_notes.get(block.delivery_note_number or "")

        for line in block.lines:
            if line.line_type is LineType.DISCOUNT:
                continue
            if line.line_type is LineType.CHARGE:
                if line.net_amount and not _charge_confirmed(line, order, ab):
                    findings.append(_finding("CHARGE_NOT_CONFIRMED", NOTICE, block, line,
                                             actual=f"{line.description} {line.net_amount}"))
                continue

            ordered = _find_line(order, line)
            if ordered is None:
                findings.append(_finding("LINE_NOT_ORDERED", ERROR, block, line,
                                         actual=f"{line.description} {line.quantity}"))
                continue
            confirmed = _find_line(ab, line) if ab else None
            reference = confirmed or ordered

            # Units
            if _units_differ(line, reference, tol):
                findings.append(_finding("UNIT_NOT_COMPARABLE", NOTICE, block, line,
                                         expected=reference.unit, actual=line.unit))
                continue

            # Quantity
            key = (number, ordered.position)
            invoiced_now[key] += line.quantity or 0
            open_quantity = (reference.quantity or 0) - ctx.ledger.get(key, Decimal(0))
            if invoiced_now[key] > open_quantity:
                findings.append(_finding("QUANTITY_OVER_ORDERED", ERROR, block, line,
                                         expected=open_quantity, actual=invoiced_now[key]))

            # Price: against AB, else order
            invoice_price, reference_price = _unit_price(line), _unit_price(reference)
            if invoice_price is not None and reference_price is not None \
                    and not _price_ok(invoice_price, reference_price, tol):
                findings.append(_finding("PRICE_MISMATCH", ERROR, block, line,
                                         expected=round(reference_price, 4), actual=round(invoice_price, 4)))
            if confirmed is not None:
                ab_price, order_price = _unit_price(confirmed), _unit_price(ordered)
                if ab_price is not None and order_price is not None \
                        and not _price_ok(ab_price, order_price, tol):
                    findings.append(_finding("PRICE_CHANGED_BY_SUPPLIER", NOTICE, block, line,
                                             expected=round(order_price, 4), actual=round(ab_price, 4)))

            # Delivery note (optional)
            if note is not None:
                delivered = _find_line(note, line)
                if delivered is None or delivered.quantity != line.quantity:
                    findings.append(_finding("DELIVERY_QUANTITY_MISMATCH", ERROR, block, line,
                                             expected=delivered.quantity if delivered else 0,
                                             actual=line.quantity))

    # Charges on invoice level belong to no block: any order of this invoice may confirm them
    for line in invoice.charges:
        if line.line_type is LineType.CHARGE and line.net_amount and not any(
                _charge_confirmed(line, order, ctx.confirmations.get(number))
                for number, order in touched.items()):
            findings.append(_finding("CHARGE_NOT_CONFIRMED", NOTICE, line=line,
                                     actual=f"{line.description} {line.net_amount}"))

    # Open order lines of the orders this invoice touches
    for number, order in touched.items():
        ab = ctx.confirmations.get(number)
        for ordered in order.lines:
            if ordered.line_type is not LineType.ARTICLE:
                continue
            key = (number, ordered.position)
            reference = (_find_line(ab, ordered) if ab else None) or ordered
            total = ctx.ledger.get(key, Decimal(0)) + invoiced_now.get(key, Decimal(0))
            remaining = (reference.quantity or 0) - total
            if remaining <= 0:
                continue
            code = "PARTIAL_QUANTITY" if invoiced_now.get(key) else "ORDER_LINE_OPEN"
            findings.append(Finding(code=code, severity=NOTICE, order_number=number,
                                    supplier_article_number=ordered.supplier_article_number,
                                    expected=str(reference.quantity), actual=str(total)))

    return MatchResult(invoice_number=invoice.document_number, findings=findings,
                       bookings={f"{k[0]}/{k[1]}": v for k, v in invoiced_now.items()})


def match_confirmation(ab: OrderConfirmation, order: PurchaseOrder,
                       tolerances: Tolerances | None = None) -> list[Finding]:
    """Early check when the AB arrives: unordered lines and price changes."""
    tol = tolerances or Tolerances()
    findings = []
    for line in ab.lines:
        if line.line_type is not LineType.ARTICLE:
            continue
        ordered = _find_line(order, line)
        if ordered is None:
            findings.append(Finding(code="LINE_NOT_ORDERED", severity=ERROR, order_number=order.document_number,
                                    supplier_article_number=line.supplier_article_number,
                                    actual=f"{line.description} {line.quantity}"))
            continue
        if _units_differ(line, ordered, tol):
            findings.append(Finding(code="UNIT_NOT_COMPARABLE", severity=NOTICE,
                                    order_number=order.document_number,
                                    supplier_article_number=line.supplier_article_number,
                                    expected=ordered.unit, actual=line.unit))
            continue
        a, b = _unit_price(line), _unit_price(ordered)
        if a is not None and b is not None and not _price_ok(a, b, tol):
            findings.append(Finding(code="PRICE_CHANGED_BY_SUPPLIER", severity=NOTICE,
                                    order_number=order.document_number,
                                    supplier_article_number=line.supplier_article_number,
                                    expected=str(round(b, 4)), actual=str(round(a, 4))))
    return findings


@dataclass
class PositionStatus:
    """One order position: ordered · confirmed (AB) · invoiced (approved) · open."""
    position: str | None
    supplier_article_number: str | None
    description: str
    unit: str | None
    ordered: Decimal
    confirmed: Decimal | None        # None: no AB, or the AB does not list the article
    invoiced: Decimal
    open: Decimal                    # confirmed quantity if known, else ordered, minus invoiced


def order_status(order: PurchaseOrder, ab: OrderConfirmation | None,
                 ledger: dict[tuple[str, str], Decimal]) -> list[PositionStatus]:
    """Same reference as match_invoice: the AB quantity counts where it exists."""
    rows = []
    for ordered in order.lines:
        if ordered.line_type is not LineType.ARTICLE:
            continue
        confirmed = _find_line(ab, ordered) if ab else None
        reference = confirmed or ordered
        invoiced = ledger.get((order.document_number, ordered.position), Decimal(0))
        rows.append(PositionStatus(
            position=ordered.position,
            supplier_article_number=ordered.supplier_article_number,
            description=ordered.description,
            unit=ordered.unit,
            ordered=ordered.quantity or Decimal(0),
            confirmed=confirmed.quantity if confirmed else None,
            invoiced=invoiced,
            open=(reference.quantity or Decimal(0)) - invoiced,
        ))
    return rows
