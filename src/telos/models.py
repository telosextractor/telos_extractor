"""Data model of telos.

Layer A: what is written on the documents (output of parser / LLM extraction).
Layer B: what the matching produces (output of the rule engine).

Document types: purchase order (Bestellung), order confirmation (AB),
invoice (Rechnung), delivery note (Lieferschein, optional).
"""

from datetime import date
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field, model_validator


# ---------- Enums ----------

class DocumentType(str, Enum):
    PURCHASE_ORDER = "purchase_order"
    ORDER_CONFIRMATION = "order_confirmation"
    INVOICE = "invoice"
    DELIVERY_NOTE = "delivery_note"
    UNKNOWN = "unknown"


class LineType(str, Enum):
    """Kind of line on an order confirmation or invoice."""
    ARTICLE = "article"
    CHARGE = "charge"        # Porto, Fracht, Verpackung, Zuschlag
    DISCOUNT = "discount"    # negative amount, e.g. online-shop discount


class Severity(str, Enum):
    ERROR = "error"          # blocks approval
    NOTICE = "notice"        # shown, does not block


# ---------- Shared building blocks ----------

class Supplier(BaseModel):
    name: str
    supplier_number: str | None = None   # our number for the supplier, e.g. 001447
    customer_number: str | None = None   # our customer number at the supplier


class Line(BaseModel):
    """One line on any document.

    Quantities and prices are taken as printed. `price_unit` captures prices
    per 100 pieces etc.; normalisation happens in the rule engine.
    """
    line_type: LineType = LineType.ARTICLE
    position: str | None = None               # position number on this document
    order_position: str | None = None         # referenced order position («Ihre Position 3»)
    supplier_article_number: str | None = None
    alternative_numbers: list[str] = []       # type code, material no. … also on the line
    own_article_number: str | None = None     # only on purchase orders
    description: str
    quantity: Decimal | None = None
    unit: str | None = None                   # Stk, ST, STK, m, STG, Rolle …
    unit_price: Decimal | None = None         # list price before discount
    price_unit: Decimal = Decimal(1)          # e.g. 100 for «/100 ST»
    discount_percent: Decimal | None = None
    net_amount: Decimal                       # line total as printed

    @model_validator(mode="after")
    def article_needs_number(self):
        if self.line_type is LineType.ARTICLE and not self.supplier_article_number:
            raise ValueError("article line requires supplier_article_number")
        return self


class Totals(BaseModel):
    net_total: Decimal                  # before VAT
    vat_rate: Decimal | None = None     # e.g. 8.10
    vat_amount: Decimal | None = None
    gross_total: Decimal | None = None  # after VAT


class Document(BaseModel):
    """Fields every document has."""
    document_type: DocumentType
    document_number: str
    document_date: date
    supplier: Supplier
    currency: str = "CHF"
    source_file: str | None = None


# ---------- Layer A: documents ----------

class PurchaseOrder(Document):
    """Bestellung – our own ERP layout."""
    document_type: DocumentType = DocumentType.PURCHASE_ORDER
    requested_delivery_date: date | None = None
    ordered_by: str | None = None
    lines: list[Line]
    totals: Totals


class OrderConfirmation(Document):
    """Auftragsbestätigung (AB) – one order per confirmation."""
    document_type: DocumentType = DocumentType.ORDER_CONFIRMATION
    order_number: str                   # our Bestellnummer
    is_change: bool = False             # Änderungs-AB
    confirmed_delivery_date: date | None = None
    lines: list[Line]
    totals: Totals | None = None


class DeliveryBlock(BaseModel):
    """Part of an invoice that belongs to one delivery.

    Single invoices have one block, collective invoices (Sammelrechnungen)
    have many. The order number may be missing (only a contact person).
    """
    order_number: str | None = None
    delivery_note_number: str | None = None
    delivery_date: date | None = None
    confirmation_number: str | None = None
    lines: list[Line]


class Invoice(Document):
    """Rechnung – single or collective."""
    document_type: DocumentType = DocumentType.INVOICE
    blocks: list[DeliveryBlock] = Field(min_length=1)
    charges: list[Line] = []            # charges / discounts on invoice level
    totals: Totals

    @property
    def is_collective(self) -> bool:
        return len({b.order_number for b in self.blocks}) > 1


class DeliveryNote(Document):
    """Lieferschein – optional."""
    document_type: DocumentType = DocumentType.DELIVERY_NOTE
    order_number: str | None = None
    lines: list[Line]


# ---------- Layer B: matching result ----------

class Finding(BaseModel):
    """One error or notice raised by a rule. Text is generated from `code` at output."""
    code: str                           # e.g. LINE_NOT_ORDERED
    severity: Severity
    order_number: str | None = None
    delivery_note_number: str | None = None
    supplier_article_number: str | None = None
    expected: str | None = None
    actual: str | None = None


class MatchResult(BaseModel):
    invoice_number: str
    findings: list[Finding] = []
    # quantities to book per "order number/position" once the invoice is approved
    bookings: dict[str, Decimal] = {}

    @property
    def approved(self) -> bool:
        return not any(f.severity is Severity.ERROR for f in self.findings)
