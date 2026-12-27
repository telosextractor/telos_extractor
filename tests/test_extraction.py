import json
from decimal import Decimal

from telos.extraction.llm_extractor import LLMExtractor, chunk_pages
from telos.extraction.order_parser import parse_order_text
from telos.models import DocumentType, Invoice, LineType

ORDER = """Musterfirma GmbH
B E S T E L L U N G 2609999
Alpha Metall AG
Bestelldatum 01.11.26
Lieferantennummer 000123
Unser Zeichen Max Muster
Anlieferadresse Liefertermin 05.11.26
Artikelnummer Lieferanten-Nr.
Artikelbezeichnung Menge Einheit Preis Rab. % Betrag
123-4711 4711
Schraube M8 100 Stk. 0.50 10.00 45.00
Zusatztext
4712
Mutter M8 10 Stk 1.00 10.00
MwSt-Satz Belegbetrag Porto MwSt CHF Total
8.10 55.00 4.46 59.46
"""


def test_order_parser_reads_lines_and_totals():
    order = parse_order_text(ORDER)
    assert order.document_number == "2609999"
    assert order.supplier.supplier_number == "000123"
    assert [l.supplier_article_number for l in order.lines] == ["4711", "4712"]
    assert order.lines[0].discount_percent == Decimal("10.00")
    assert sum(l.net_amount for l in order.lines) == order.totals.net_total


def test_chunking_keeps_pages_together():
    chunks = chunk_pages("a" * 10 + "\f" + "b" * 10 + "\f" + "c" * 10, max_chars=15)
    assert len(chunks) == 3


def test_collective_invoice_is_merged_across_chunks():
    answers = iter([
        {"document_number": "R1", "document_date": "2026-10-31", "currency": "chf", "order_number": None,
         "blocks": [{"order_number": "2600001", "delivery_note_number": "L1", "delivery_date": None, "lines": [
             {"line_type": "article", "order_position": "1", "supplier_article_number": "4711",
              "description": "x", "quantity": 2, "unit": "ST", "unit_price": 5, "price_unit": 1,
              "discount_percent": None, "net_amount": 10}]}],
         "charges": [], "net_total": None, "vat_amount": None, "gross_total": None},
        {"document_number": None, "document_date": None, "currency": None, "order_number": None,
         "blocks": [{"order_number": "2600002", "delivery_note_number": "L2", "delivery_date": None, "lines": []}],
         "charges": [{"line_type": "charge", "order_position": None, "supplier_article_number": None,
                      "description": "Porto", "quantity": None, "unit": None, "unit_price": None,
                      "price_unit": None, "discount_percent": None, "net_amount": 9.5}],
         "net_total": 19.5, "vat_amount": 1.58, "gross_total": 21.08},
    ])
    extractor = LLMExtractor(chat=lambda prompt, model, host, schema: json.dumps(next(answers)))
    text = "page1" * 3000 + "\f" + "page2" * 3000
    invoice = extractor.extract(text, DocumentType.INVOICE, "alpha")
    assert isinstance(invoice, Invoice)
    assert [b.order_number for b in invoice.blocks] == ["2600001", "2600002"]
    assert invoice.is_collective
    assert invoice.charges[0].line_type is LineType.CHARGE
    assert invoice.totals.net_total == Decimal("19.5")
    assert invoice.currency == "CHF"


def test_clean_removes_vat_line_duplicate_charge_and_fixes_net_total():
    # Shape of the first real qwen3 answer on a single invoice
    from telos.extraction.llm_extractor import ExtractedDocument, clean
    article = {"line_type": "article", "order_position": "1", "supplier_article_number": "4711",
               "description": "Kabel", "quantity": 8, "unit": "Stk", "unit_price": 25,
               "price_unit": 1, "discount_percent": 26, "net_amount": 148}
    porto = {"line_type": "charge", "order_position": None, "supplier_article_number": None,
             "description": "Porto", "quantity": 1, "unit": None, "unit_price": 19.5,
             "price_unit": 1, "discount_percent": None, "net_amount": 19.5}
    vat = dict(porto, description="8.10% MwSt auf CHF 167.50", unit_price=13.55, net_amount=13.55)
    raw = ExtractedDocument.model_validate({
        "document_number": "1", "document_date": "2026-10-08", "currency": "CHF", "order_number": None,
        "blocks": [{"order_number": "A", "delivery_note_number": "L", "delivery_date": None,
                    "lines": [article, porto, vat]}],
        "charges": [porto, vat], "net_total": 148, "vat_amount": 13.55, "gross_total": 181.05})
    from telos.extraction.llm_extractor import reconcile_totals
    e = clean(raw)
    assert [l.description for l in e.blocks[0].lines] == ["Kabel"]
    assert [l.description for l in e.charges] == ["Porto"]
    assert reconcile_totals(e, "Subtotal 167.50\nTotal CHF 181.05").net_total == 167.5
    # inconsistent document (real AB): gross − VAT is not printed → keep
    assert reconcile_totals(e, "Total Warenwert 148.00\nTotal CHF 181.05").net_total == 148


def test_split_blocks_uses_most_frequent_anchor():
    from telos.extraction.llm_extractor import split_blocks
    text = "Rechnung 1\nLieferung Nr. A\nx\nLieferung Nr. B\ny\nTotal 5"
    head, blocks = split_blocks(text)
    assert head == "Rechnung 1\n"
    assert [b.splitlines()[0] for b in blocks] == ["Lieferung Nr. A", "Lieferung Nr. B"]
    assert split_blocks("Rechnung\nLieferschein 123\nTotal") is None


def test_collective_invoice_block_mode_one_call_per_block():
    calls = []

    def chat(prompt, model, host, schema):
        calls.append(schema.get("title"))
        if schema.get("title") == "ExtractedDocument":
            return json.dumps({"document_number": "R9", "document_date": "2026-10-31", "currency": "CHF",
                               "order_number": None, "blocks": [], "charges": [],
                               "net_total": 30, "vat_amount": 2.43, "gross_total": 32.43})
        number = "2600001" if "Nr. A" in prompt else "2600002"
        return json.dumps({"order_number": number, "delivery_note_number": "L" + number,
                           "delivery_date": None, "lines": [
            {"line_type": "article", "order_position": None, "supplier_article_number": "1",
             "description": "x", "quantity": 1, "unit": "ST", "unit_price": 15, "price_unit": 1,
             "discount_percent": None, "net_amount": 15}]})

    text = "Rechnung R9\nLieferung Nr. A\nx\nLieferung Nr. B\ny\nTotal 30"
    invoice = LLMExtractor(chat=chat).extract(text, DocumentType.INVOICE, "alpha")
    assert sorted(calls) == ["ExtractedBlock", "ExtractedBlock", "ExtractedDocument"]
    assert [b.order_number for b in invoice.blocks] == ["2600001", "2600002"]
    assert invoice.totals.net_total == Decimal("30")


def test_clean_drops_order_numbers_in_wrong_format():
    # Real case: blocks without «Ihre Referenz»: the model put VLS… or an article number there
    from telos.extraction.llm_extractor import ExtractedDocument, clean
    blocks = [{"order_number": n, "delivery_note_number": None, "delivery_date": None, "lines": []}
              for n in ("2601449", "VLS0069062", "I-11/4BFF-F-DN32")]
    raw = ExtractedDocument.model_validate({
        "document_number": "1", "document_date": None, "currency": None, "order_number": None,
        "blocks": blocks, "charges": [], "net_total": None, "vat_amount": None, "gross_total": None})
    assert [b.order_number for b in clean(raw).blocks] == ["2601449", None, None]


def test_alternative_numbers_from_same_text_line():
    # Real AB: LLM took the order code column, the article number is next to it
    from telos.extraction.llm_extractor import ExtractedDocument, add_alternative_numbers
    text = "1     EB-MSGR03-3000      3040387      08.10.2026     8.00 Stk    25.00    148.00\n"
    raw = ExtractedDocument.model_validate({
        "document_number": "1", "document_date": None, "currency": None, "order_number": None,
        "blocks": [{"order_number": None, "delivery_note_number": None, "delivery_date": None, "lines": [
            {"line_type": "article", "order_position": "1", "supplier_article_number": "EB-MSGR03-3000",
             "description": "Kabel", "quantity": 8, "unit": "Stk", "unit_price": 25, "price_unit": 1,
             "discount_percent": None, "net_amount": 148}]}],
        "charges": [], "net_total": None, "vat_amount": None, "gross_total": None})
    line = add_alternative_numbers(raw, text).blocks[0].lines[0]
    assert line.alternative_numbers == ["3040387"]


def test_quantity_is_repaired_from_amount_and_price():
    # Real case: «12/10 Stk 22.90 40% 137.40 1» – the LLM took the tax code 1 as quantity
    from telos.extraction.llm_extractor import ExtractedDocument, reconcile_quantities
    raw = ExtractedDocument.model_validate({
        "document_number": "1", "document_date": None, "currency": None, "order_number": None,
        "blocks": [{"order_number": None, "delivery_note_number": None, "delivery_date": None, "lines": [
            {"line_type": "article", "order_position": None, "supplier_article_number": "735997",
             "description": "x", "quantity": 1, "unit": "Stk", "unit_price": 22.90, "price_unit": 1,
             "discount_percent": 40, "net_amount": 137.40}]}],
        "charges": [], "net_total": None, "vat_amount": None, "gross_total": None})
    assert reconcile_quantities(raw).blocks[0].lines[0].quantity == 10


def test_single_document_reference_fills_blocks():
    # Real case: «Ihre Bestellung 2600570» only in the header, two delivery blocks
    from telos.extraction.llm_extractor import ExtractedDocument, fill_missing_references
    raw = ExtractedDocument.model_validate({
        "document_number": "1", "document_date": None, "currency": None, "order_number": None,
        "blocks": [{"order_number": None, "delivery_note_number": n, "delivery_date": None, "lines": []}
                   for n in ("L1", "L2")],
        "charges": [], "net_total": None, "vat_amount": None, "gross_total": None})
    e = fill_missing_references(raw, "Ihre Bestellung 2600570\\nLieferschein L1\\nLieferschein L2")
    assert [b.order_number for b in e.blocks] == ["2600570", "2600570"]
    many = fill_missing_references(raw, "Ihre Referenz: 2600001\\nIhre Referenz: 2600002")
    assert [b.order_number for b in many.blocks] == [None, None]


def test_failed_extraction_counts_as_missed():
    from telos.evaluation import score_failure, summarize
    gt = {"document_type": "invoice", "document_number": "1", "blocks": [{}, {}], "lines": [{}] * 5}
    s = score_failure(gt, "x.pdf", "TimeoutError", 300)
    summary = summarize([s], "m")
    assert summary["failed"] == 1 and summary["line_recall"] == 0 and summary["block_recall"] == 0


def test_json_payload_tolerates_reasoning_models():
    from telos.extraction.llm_extractor import json_payload
    assert json_payload('<think>hmm {x}</think>\n```json\n{"a": 1}\n```') == '{"a": 1}'
    assert json_payload('{"a": {"b": 2}}') == '{"a": {"b": 2}}'


def test_quantity_rule_keeps_correct_quantity_when_discount_is_missing():
    # Real case: «8 Stk 25.00 … 148.00», discount (26 %) not extracted → 148/25 = 5.92, not a whole quantity
    from telos.extraction.llm_extractor import ExtractedDocument, reconcile_quantities
    raw = ExtractedDocument.model_validate({
        "document_number": "1", "document_date": None, "currency": None, "order_number": None,
        "blocks": [{"order_number": None, "delivery_note_number": None, "delivery_date": None, "lines": [
            {"line_type": "article", "order_position": None, "supplier_article_number": "3040387",
             "description": "x", "quantity": 8, "unit": "Stk", "unit_price": 25, "price_unit": 1,
             "discount_percent": None, "net_amount": 148}]}],
        "charges": [], "net_total": None, "vat_amount": None, "gross_total": None})
    assert reconcile_quantities(raw).blocks[0].lines[0].quantity == 8
