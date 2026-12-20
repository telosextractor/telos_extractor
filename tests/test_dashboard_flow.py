"""Review, matching, approval, order overview and statistics through the
service – synthetic order 2609999 (4711: 100 Stk, 4712: 10 Stk) and an
invoice over 100 × 4711, no real PDFs, no Ollama."""

import json
from decimal import Decimal

import pytest

from telos.models import DocumentType, Severity
from telos.service import (ApprovalBlockedError, ApproverRequiredError, CommentRequiredError,
                           InvalidLabelError, missing_orders, sorted_findings)
from telos.store import Status
from tests.test_extraction import ORDER
from tests.test_worker import make_service, pdf


@pytest.fixture
def service(tmp_path):
    return make_service(tmp_path)


def add(service, text, name):
    record, _ = service.add_document(pdf(text), name)
    service.process_next()
    return service.get_document(record.id)


def codes(result):
    return {f.code for f in result.findings}


def test_invoice_is_matched_once_its_order_arrives(service):
    invoice = add(service, "Rechnung R1", "rechnung.pdf")
    assert "ORDER_NOT_FOUND" in codes(service.match_result(invoice.id))
    assert missing_orders(service.match_result(invoice.id)) == ["2609999"]
    add(service, ORDER, "bestellung.pdf")                 # rematches open invoices
    result = service.match_result(invoice.id)
    assert result.approved and codes(result) == {"ORDER_LINE_OPEN"}


def test_approval_books_quantities_and_shows_in_order_overview(service):
    add(service, ORDER, "bestellung.pdf")
    invoice = add(service, "Rechnung R1", "rechnung.pdf")
    service.approve(invoice.id, "Tester")
    assert service.store.bookings(invoice.id) == {("2609999", "1"): Decimal("100")}
    [overview] = service.orders()
    first, second = overview.positions
    assert (first.ordered, first.invoiced, first.open) == (100, 100, 0)
    assert (second.ordered, second.invoiced, second.open) == (10, 0, 10)
    [row] = service.invoices()
    assert row.approval is not None and not row.approval.override


def test_second_invoice_for_same_quantity_needs_override_and_comment(service):
    add(service, ORDER, "bestellung.pdf")
    first = add(service, "Rechnung R1", "r1.pdf")
    service.approve(first.id, "Tester")
    second = add(service, "Rechnung R1 Kopie", "r2.pdf")
    assert "QUANTITY_OVER_ORDERED" in codes(service.match_result(second.id))
    with pytest.raises(ApprovalBlockedError):
        service.approve(second.id, "Tester")
    with pytest.raises(CommentRequiredError):
        service.approve(second.id, "Tester", override=True, comment="  ")
    service.approve(second.id, "Tester", override=True, comment="Nachlieferung, mit Einkauf geklärt")
    approval = service.approval(second.id)
    assert approval.override and approval.comment.startswith("Nachlieferung")
    stats = service.statistics()
    assert (stats.approved, stats.approved_with_override) == (2, 1)


def test_approval_records_who_approved(service):
    add(service, ORDER, "bestellung.pdf")
    invoice = add(service, "Rechnung R1", "rechnung.pdf")
    with pytest.raises(ApproverRequiredError):
        service.approve(invoice.id, "  ")
    assert service.approval(invoice.id) is None and service.store.ledger() == {}
    service.approve(invoice.id, " Tester ")
    assert service.approval(invoice.id).approved_by == "Tester"


def test_revoke_frees_the_quantity_again(service):
    add(service, ORDER, "bestellung.pdf")
    first = add(service, "Rechnung R1", "r1.pdf")
    second = add(service, "Rechnung R1 Kopie", "r2.pdf")
    service.approve(first.id, "Tester")
    service.rematch_open()
    assert not service.match_result(second.id).approved
    assert service.revoke(first.id)
    assert service.store.bookings(first.id) == {}
    assert service.match_result(second.id).approved


def test_findings_errors_first_grouped_by_order(service):
    invoice = add(service, "Rechnung R1", "rechnung.pdf")
    add(service, ORDER, "bestellung.pdf")
    service.approve(invoice.id, "Tester")
    duplicate = add(service, "Rechnung R1 Kopie", "r2.pdf")
    ordered = sorted_findings(service.match_result(duplicate.id).findings)
    assert ordered[0].severity is Severity.ERROR
    assert ordered[-1].severity is Severity.NOTICE


def test_confirmed_label_overrides_unsure_classifier(service):
    record, _ = service.add_document(pdf("Auftragsbestaetigung ohne Schluesselwort"), "ab.pdf")
    assert service.process_next().status is Status.REVIEW
    service.confirm_label(record.id, DocumentType.PURCHASE_ORDER, " beta ", retrain=False)
    queued = service.get_document(record.id)
    assert queued.status is Status.QUEUED and queued.confirmed and queued.supplier == "beta"
    with open(service.labels_path, encoding="utf-8") as f:
        assert f.read().splitlines()[-1].endswith("purchase_order,beta")
    assert "beta" in service.known_suppliers()
    processed = service.process_next()           # not a parsable order → fails, not review
    assert processed.status is Status.FAILED and processed.error == "ORDER_PARSE_FAILED"


def test_label_needs_type_and_supplier(service):
    record, _ = service.add_document(pdf("unklar"), "x.pdf")
    with pytest.raises(InvalidLabelError):
        service.confirm_label(record.id, DocumentType.INVOICE, "", retrain=False)
    with pytest.raises(InvalidLabelError):
        service.confirm_label(record.id, DocumentType.UNKNOWN, "alpha", retrain=False)


def test_import_folder_moves_files_and_skips_duplicates(service):
    service.inbox_dir.mkdir(parents=True)
    (service.inbox_dir / "a.pdf").write_bytes(pdf(ORDER))
    (service.inbox_dir / "b.PDF").write_bytes(pdf(ORDER))
    (service.inbox_dir / "notes.txt").write_text("x")
    assert service.import_folder() == (1, 1)
    assert sorted(p.name for p in (service.inbox_dir / "imported").iterdir()) == ["a.pdf", "b.PDF"]
    assert (service.inbox_dir / "notes.txt").exists()


def test_statistics_counts_codes_and_reads_evaluations(service):
    service.eval_dir.mkdir(parents=True)
    (service.eval_dir / "stub.json").write_text(json.dumps({"model": "stub", "line_f1": 0.9}))
    add(service, "Rechnung R1", "rechnung.pdf")
    stats = service.statistics()
    assert stats.invoices == 1 and stats.blocked == 1 and stats.ready == 0
    assert ("ORDER_NOT_FOUND", Severity.ERROR, 1) in stats.finding_codes
    assert stats.evaluations == [{"model": "stub", "line_f1": 0.9}]
