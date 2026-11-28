"""Deterministic parser for our own purchase orders (one fixed ERP layout).

Knowledge-based on purpose: our own layout never changes, so rules are
cheaper, faster and more reliable than an LLM here.
"""

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from telos.extraction.text import extract_text
from telos.models import Line, PurchaseOrder, Supplier, Totals

NUM = r"[\d']+\.\d{2}"
ORDER_NUMBER = re.compile(r"B\s*E\s*S\s*T\s*E\s*L\s*L\s*U\s*N\s*G\s+(\d+)")
FIELD = r"^{}\s+(\S+)"
TABLE_START = re.compile(r"^Artikelbezeichnung\s+Menge")
DATA_LINE = re.compile(
    rf"^(?P<desc>.+?)\s+(?P<qty>\d+(?:\.\d+)?)\s+(?P<unit>[^\s\d]+)\s+(?P<price>{NUM})"
    rf"(?:\s+(?P<disc>\d+\.\d{{2}}))?\s+(?P<amount>{NUM})$"
)
TOTALS_HEADER = re.compile(r"^MwSt-Satz\s+Belegbetrag")


class OrderParseError(Exception):
    code = "ORDER_PARSE_FAILED"


def _dec(value: str) -> Decimal:
    return Decimal(value.replace("'", ""))


def _date(value: str):
    return datetime.strptime(value, "%d.%m.%y").date()


def _field(text: str, label: str) -> str | None:
    m = re.search(FIELD.format(re.escape(label)), text, re.MULTILINE)
    return m.group(1) if m else None


def _table_lines(lines: list[str]) -> list[str]:
    """Item lines of all pages, without page headers and carry-overs."""
    result, in_table, page_start = [], False, False
    for line in lines:
        if TABLE_START.match(line):
            in_table, page_start = True, True
        elif "Übertrag" in line and page_start:
            page_start = False               # carry-over at top of page: skip
        elif TOTALS_HEADER.match(line) or "Übertrag" in line:
            in_table = False                 # end of page or end of items
        elif in_table and line.strip():
            result.append(line.strip())
            page_start = False
    return result


def parse_order_text(text: str, source_file: str | None = None) -> PurchaseOrder:
    lines = text.splitlines()

    m = ORDER_NUMBER.search(text)
    if not m:
        raise OrderParseError("ORDER_NUMBER_MISSING")
    order_number = m.group(1)
    title_index = next(i for i, l in enumerate(lines) if ORDER_NUMBER.search(l))
    supplier_name = lines[title_index + 1].strip()

    items = _table_lines(lines)
    order_lines = []
    for i, line in enumerate(items):
        d = DATA_LINE.match(line)
        if not d:
            continue
        numbers = items[i - 1].split() if i > 0 else []
        if not 1 <= len(numbers) <= 2:
            raise OrderParseError(f"ARTICLE_NUMBER_MISSING line {line!r}")
        order_lines.append(Line(
            position=str(len(order_lines) + 1),
            own_article_number=numbers[0],
            supplier_article_number=numbers[-1],
            description=d["desc"],
            quantity=_dec(d["qty"]),
            unit=d["unit"].rstrip("."),
            unit_price=_dec(d["price"]),
            discount_percent=_dec(d["disc"]) if d["disc"] else None,
            net_amount=_dec(d["amount"]),
        ))
    if not order_lines:
        raise OrderParseError("NO_LINES")

    totals_index = next((i for i, l in enumerate(lines) if TOTALS_HEADER.match(l)), None)
    if totals_index is None:
        raise OrderParseError("TOTALS_MISSING")
    values = [_dec(v) for v in re.findall(NUM, lines[totals_index + 1])]
    if len(values) == 5:
        rate, net, charge, vat, gross = values
    elif len(values) == 4:
        (rate, net, vat, gross), charge = values, Decimal(0)
    else:
        raise OrderParseError("TOTALS_UNREADABLE")
    if charge:
        order_lines.append(Line(line_type="charge", description="Porto", net_amount=charge))

    delivery = _field(text, "Anlieferadresse Liefertermin") or _field(text, "Liefertermin")
    return PurchaseOrder(
        document_number=order_number,
        document_date=_date(_field(text, "Bestelldatum")),
        supplier=Supplier(name=supplier_name, supplier_number=_field(text, "Lieferantennummer")),
        requested_delivery_date=_date(delivery) if delivery else None,
        ordered_by=(re.search(r"^Unser Zeichen\s+(.+)$", text, re.MULTILINE) or [None, None])[1],
        lines=order_lines,
        totals=Totals(net_total=net + charge, vat_rate=rate, vat_amount=vat, gross_total=gross),
        source_file=source_file,
    )


def parse_order(path: Path) -> PurchaseOrder:
    return parse_order_text(extract_text(path), source_file=path.name)
