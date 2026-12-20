"""SQLite storage: queue, match results, approvals and ledger."""

import sqlite3
import threading
from decimal import Decimal as D

import pytest

from telos.store import AlreadyApprovedError, Status, Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "telos.db")


def add(store, name="r1.pdf", sha=None):
    record, _ = store.add_document(name, f"/docs/{name}", sha or name)
    return record


def test_add_document_is_queued_and_deduplicated_by_hash(store):
    first, created = store.add_document("r1.pdf", "/a/r1.pdf", "abc")
    again, created_again = store.add_document("copy.pdf", "/b/copy.pdf", "abc")
    assert created and not created_again
    assert again.id == first.id and again.file_name == "r1.pdf"
    assert first.status is Status.QUEUED
    assert len(store.list_documents()) == 1


def test_claim_next_takes_oldest_and_marks_processing(store):
    a, b = add(store, "a.pdf"), add(store, "b.pdf")
    claimed = store.claim_next()
    assert claimed.id == a.id and claimed.status is Status.PROCESSING
    assert store.claim_next().id == b.id
    assert store.claim_next() is None


def test_claim_next_never_hands_out_a_document_twice(store):
    for i in range(20):
        add(store, f"{i}.pdf")
    claimed, lock = [], threading.Lock()

    def worker():
        while (record := store.claim_next()) is not None:
            with lock:
                claimed.append(record.id)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(claimed) == list(range(1, 21))


def test_reset_processing_requeues_stuck_documents(store):
    add(store)
    store.claim_next()
    assert store.reset_processing() == 1
    assert store.list_documents(Status.QUEUED)[0].status is Status.QUEUED


def test_save_processing_and_filters(store):
    inv, order = add(store, "r.pdf"), add(store, "b.pdf")
    store.save_processing(inv.id, Status.DONE, document_type="invoice", type_confidence=0.93,
                          supplier="A", supplier_confidence=0.81, document_number="R1",
                          payload='{"x": 1}')
    store.save_processing(order.id, Status.REVIEW, document_type="purchase_order",
                          type_confidence=0.4, supplier="A", supplier_confidence=0.3)
    saved = store.get_document(inv.id)
    assert saved.status is Status.DONE and saved.document_number == "R1"
    assert saved.payload == '{"x": 1}' and saved.type_confidence == pytest.approx(0.93)
    assert [d.id for d in store.list_documents(Status.REVIEW)] == [order.id]
    assert [d.id for d in store.list_documents(document_type="invoice")] == [inv.id]


def test_requeue_clears_error(store):
    doc = add(store)
    store.save_processing(doc.id, Status.FAILED, error="LLM_UNAVAILABLE")
    store.requeue(doc.id)
    again = store.get_document(doc.id)
    assert again.status is Status.QUEUED and again.error is None


def test_save_match_overwrites_previous_result(store):
    inv = add(store)
    store.save_match(inv.id, '{"v": 1}', approved=False)
    store.save_match(inv.id, '{"v": 2}', approved=True)
    match = store.get_match(inv.id)
    assert match.result == '{"v": 2}' and match.approved
    assert len(store.list_matches()) == 1


def test_approve_books_quantities_as_decimal(store):
    inv = add(store)
    store.approve(inv.id, lambda ledger: {("2601000", "1"): D("2.5"), ("2601000", "2"): D("5")},
                  comment="ok")
    assert store.ledger() == {("2601000", "1"): D("2.5"), ("2601000", "2"): D("5")}
    assert store.bookings(inv.id)[("2601000", "1")] == D("2.5")
    approval = store.get_approval(inv.id)
    assert approval.comment == "ok" and not approval.override


def test_ledger_sums_partial_invoices_and_excludes_own_bookings(store):
    first, second = add(store, "r1.pdf"), add(store, "r2.pdf")
    store.approve(first.id, lambda ledger: {("2601000", "1"): D("4")})
    seen = {}

    def decide(ledger):
        seen.update(ledger)
        return {("2601000", "1"): D("6")}

    store.approve(second.id, decide)
    assert seen == {("2601000", "1"): D("4")}               # first invoice only
    assert store.ledger() == {("2601000", "1"): D("10")}
    assert store.ledger(exclude_invoice=second.id) == {("2601000", "1"): D("4")}


def test_approve_twice_is_rejected(store):
    inv = add(store)
    store.approve(inv.id, lambda ledger: {})
    with pytest.raises(AlreadyApprovedError):
        store.approve(inv.id, lambda ledger: {})


def test_failed_decision_books_nothing(store):
    inv = add(store)

    def decide(ledger):
        raise ValueError("errors found")

    with pytest.raises(ValueError):
        store.approve(inv.id, decide)
    assert store.get_approval(inv.id) is None and store.ledger() == {}


def test_revoke_removes_approval_and_bookings(store):
    inv = add(store)
    store.approve(inv.id, lambda ledger: {("2601000", "1"): D("3")})
    assert store.revoke(inv.id)
    assert store.get_approval(inv.id) is None and store.ledger() == {}
    assert not store.revoke(inv.id)


def test_approvals_from_before_names_were_recorded_stay_readable(tmp_path):
    path = tmp_path / "telos.db"
    old = Store(path)
    first, second = add(old, "r1.pdf"), add(old, "r2.pdf")
    old.approve(first.id, lambda ledger: {("2601000", "1"): D("1")})
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE approvals DROP COLUMN approved_by")
    conn.commit()
    conn.close()
    store = Store(path)
    assert store.get_approval(first.id).approved_by is None
    assert store.ledger() == {("2601000", "1"): D("1")}
    store.approve(second.id, lambda ledger: {}, approved_by="Tester")
    assert [a.approved_by for a in store.list_approvals()] == [None, "Tester"]


def test_data_survives_reopening(tmp_path):
    path = tmp_path / "telos.db"
    first = Store(path)
    doc, _ = first.add_document("r.pdf", "/r.pdf", "h")
    first.approve(doc.id, lambda ledger: {("2601000", "1"): D("1")})
    reopened = Store(path)
    assert reopened.get_document(doc.id).file_name == "r.pdf"
    assert reopened.ledger() == {("2601000", "1"): D("1")}
