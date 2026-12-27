"""Rule engine on synthetic documents that mirror the real sample cases."""

from datetime import date
from decimal import Decimal as D

from telos.models import (
    DeliveryBlock, DeliveryNote, Invoice, Line, LineType, OrderConfirmation,
    PurchaseOrder, Severity, Supplier, Totals,
)
from telos.rules.matching import MatchContext, match_confirmation, match_invoice

SUP = Supplier(name="Alpha Metall AG")
DAY = date(2026, 10, 1)


def art(nr, qty, price, pos=None, unit="Stk"):
    return Line(position=pos, supplier_article_number=nr, description=f"Artikel {nr}",
                quantity=D(qty), unit=unit, unit_price=D(price), net_amount=D(qty) * D(price))


def charge(text, amount):
    return Line(line_type=LineType.CHARGE, description=text, net_amount=D(amount))


def order(number="2601000", lines=None):
    lines = lines or [art("4711", 10, "2.00", "1"), art("4712", 5, "10.00", "2")]
    net = sum(l.net_amount for l in lines)
    return PurchaseOrder(document_number=number, document_date=DAY, supplier=SUP,
                         lines=lines, totals=Totals(net_total=net))


def invoice(blocks, charges=(), net=None):
    lines = [l for b in blocks for l in b.lines] + list(charges)
    net = D(net) if net is not None else sum(l.net_amount for l in lines)
    return Invoice(document_number="R1", document_date=DAY, supplier=Supplier(name="Alpha Metall"),
                   blocks=blocks, charges=list(charges), totals=Totals(net_total=net))


def block(lines, number="2601000", note="LS1"):
    return DeliveryBlock(order_number=number, delivery_note_number=note, lines=lines)


def codes(result):
    return sorted(f.code for f in result.findings)


def test_complete_invoice_is_approved():
    r = match_invoice(invoice([block([art("4711", 10, "2.00"), art("4712", 5, "10.00")])]),
                      MatchContext(orders={"2601000": order()}))
    assert codes(r) == [] and r.approved
    assert r.bookings == {"2601000/1": D(10), "2601000/2": D(5)}


def test_partial_delivery_and_open_line_are_notices():
    r = match_invoice(invoice([block([art("4711", 6, "2.00")])]),
                      MatchContext(orders={"2601000": order()}))
    assert codes(r) == ["ORDER_LINE_OPEN", "PARTIAL_QUANTITY"]
    assert r.approved


def test_unordered_article_blocks_approval():         # real case: screws only on AB/invoice
    r = match_invoice(invoice([block([art("4711", 10, "2.00"), art("9999", 200, "0.324")])]),
                      MatchContext(orders={"2601000": order()}))
    assert "LINE_NOT_ORDERED" in codes(r) and not r.approved


def test_over_quantity_including_earlier_invoices():
    ctx = MatchContext(orders={"2601000": order()}, ledger={("2601000", "1"): D(8)})
    r = match_invoice(invoice([block([art("4711", 4, "2.00")])]), ctx)
    assert "QUANTITY_OVER_ORDERED" in codes(r)


def test_rounding_within_tolerance_but_real_price_change_fails():
    ok = match_invoice(invoice([block([art("4711", 10, "2.02"), art("4712", 5, "10.00")])]),
                       MatchContext(orders={"2601000": order()}))
    assert codes(ok) == []
    bad = match_invoice(invoice([block([art("4711", 10, "2.50"), art("4712", 5, "10.00")])]),
                        MatchContext(orders={"2601000": order()}))
    assert codes(bad) == ["PRICE_MISMATCH"]


def test_price_is_checked_against_confirmation_first():
    ab = OrderConfirmation(document_number="AB1", document_date=DAY, supplier=SUP, order_number="2601000",
                           lines=[art("4711", 10, "2.50"), art("4712", 5, "10.00")])
    r = match_invoice(invoice([block([art("4711", 10, "2.50"), art("4712", 5, "10.00")])]),
                      MatchContext(orders={"2601000": order()}, confirmations={"2601000": ab}))
    assert codes(r) == ["PRICE_CHANGED_BY_SUPPLIER"] and r.approved


def test_unconfirmed_postage_is_notice_confirmed_is_silent():   # real case: Porto 19.50
    inv = invoice([block([art("4711", 10, "2.00"), art("4712", 5, "10.00"), charge("Porto", "19.50")])])
    assert codes(match_invoice(inv, MatchContext(orders={"2601000": order()}))) == ["CHARGE_NOT_CONFIRMED"]
    ab = OrderConfirmation(document_number="AB1", document_date=DAY, supplier=SUP, order_number="2601000",
                           lines=[art("4711", 10, "2.00"), charge("Porto", "19.50")])
    assert codes(match_invoice(inv, MatchContext(orders={"2601000": order()},
                                                 confirmations={"2601000": ab}))) == []


def test_postage_on_invoice_level_is_checked_too():     # real case: postage below the blocks, not on the AB
    inv = invoice([block([art("4711", 10, "2.00"), art("4712", 5, "10.00")])], charges=[charge("Porto", "19.50")])
    ab = OrderConfirmation(document_number="AB1", document_date=DAY, supplier=SUP, order_number="2601000",
                           lines=[art("4711", 10, "2.00"), art("4712", 5, "10.00")])
    r = match_invoice(inv, MatchContext(orders={"2601000": order()}, confirmations={"2601000": ab}))
    assert codes(r) == ["CHARGE_NOT_CONFIRMED"] and r.approved
    assert r.findings[0].actual == "Porto 19.50"

    ab.lines.append(charge("Porto", "19.50"))
    assert codes(match_invoice(inv, MatchContext(orders={"2601000": order()},
                                                 confirmations={"2601000": ab}))) == []


def test_invoice_level_charge_may_be_confirmed_by_any_of_its_orders():
    other = order("2601001", [art("5000", 1, "5.00", "1"), charge("Fracht", "30.00")])
    inv = invoice([block([art("4711", 10, "2.00"), art("4712", 5, "10.00")]),
                   block([art("5000", 1, "5.00")], number="2601001")], charges=[charge("Fracht", "30.00")])
    assert codes(match_invoice(inv, MatchContext(orders={"2601000": order(), "2601001": other}))) == []


def test_unknown_order_and_wrong_total():
    r = match_invoice(invoice([block([art("4711", 10, "2.00")], number="2609999")], net="99.00"),
                      MatchContext(orders={"2601000": order()}))
    assert codes(r) == ["ORDER_NOT_FOUND", "TOTAL_MISMATCH"]


def test_missing_reference_is_resolved_via_article_numbers():   # real case: only contact person
    b = DeliveryBlock(order_number=None, lines=[art("4712", 5, "10.00"), art("4711", 10, "2.00")])
    r = match_invoice(invoice([b]), MatchContext(orders={"2601000": order()}))
    assert codes(r) == ["ORDER_REFERENCE_MISSING"] and r.approved


def test_unit_change_is_flagged_not_compared():           # real case: m vs Stange
    o = order(lines=[art("3056147", 6, "7.00", "1", unit="m")])
    r = match_invoice(invoice([block([art("3056147", 1, "36.50", unit="STG")])]),
                      MatchContext(orders={"2601000": o}))
    assert "UNIT_NOT_COMPARABLE" in codes(r)


def test_optional_delivery_note():
    note = DeliveryNote(document_number="LS1", document_date=DAY, supplier=SUP, lines=[art("4711", 8, "2.00")])
    r = match_invoice(invoice([block([art("4711", 10, "2.00"), art("4712", 5, "10.00")])]),
                      MatchContext(orders={"2601000": order()}, delivery_notes={"LS1": note}))
    assert "DELIVERY_QUANTITY_MISMATCH" in codes(r)


def test_confirmation_check_finds_extra_line_and_price_change():
    ab = OrderConfirmation(document_number="AB1", document_date=DAY, supplier=SUP, order_number="2601000",
                           lines=[art("4711", 10, "2.40"), art("9999", 1, "5.00")])
    assert sorted(f.code for f in match_confirmation(ab, order())) == ["LINE_NOT_ORDERED", "PRICE_CHANGED_BY_SUPPLIER"]
    assert all(f.severity in (Severity.ERROR, Severity.NOTICE) for f in match_confirmation(ab, order()))


def test_misread_unit_with_same_numbers_is_ignored():      # real case, hose: «M» read as «Stk»
    o = order(lines=[art("197379", 50, "1.71", "1", unit="M")])
    r = match_invoice(invoice([block([art("197379", 50, "1.71", unit="Stk")])]),
                      MatchContext(orders={"2601000": o}))
    assert codes(r) == []


def test_alternative_number_and_token_matching():          # real AB: type code + article no.
    line = art("EB-MSGR03-3000", 10, "2.00")
    line.alternative_numbers = ["4711"]
    noisy = art("Y-STECKVERBIND. 4712 10.00", 5, "10.00")
    r = match_invoice(invoice([block([line, noisy])]), MatchContext(orders={"2601000": order()}))
    assert codes(r) == []


def test_exact_article_number_beats_shared_family_code():   # real case: «CNV08» on several lines
    a = art("492077", 2, "4.56", "1"); a.alternative_numbers = ["CNV08"]
    b = art("492079", 2, "4.92", "2"); b.alternative_numbers = ["CNV08"]
    o = order(lines=[a, b])
    line = art("492079", 2, "4.92"); line.alternative_numbers = ["CNV08"]
    r = match_invoice(invoice([block([line])]), MatchContext(orders={"2601000": o}))
    assert "PRICE_MISMATCH" not in codes(r)
