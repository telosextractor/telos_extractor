"""Queue processing (service.process_next) and the background worker.

Synthetic documents: the «PDF» carries its text after the header, a fake
classifier decides by keywords, the LLM is a stub – no Ollama, no real PDFs.
"""

import http.server
import json
import threading
import time
import urllib.error
from decimal import Decimal

import pytest

from telos.extraction.classifier import Prediction
from telos.extraction.llm_extractor import LLMExtractor
from telos.models import DocumentType
from telos.service import TelosService
from telos.store import Status
from telos.worker import Worker
from tests.test_extraction import ORDER

HEADER = b"%PDF-1.4\n"


def pdf(text: str) -> bytes:
    return HEADER + text.encode()


def read_text(path) -> str:
    data = path.read_bytes()
    if b"BROKEN" in data:
        raise ValueError("no text layer")
    return data[len(HEADER):].decode()


class FakeClassifier:
    """B E S T E L L U N G → order, «Rechnung» → invoice, else unsure."""

    def predict(self, text: str) -> Prediction:
        if "B E S T E L L U N G" in text:
            return Prediction(DocumentType.PURCHASE_ORDER, 0.9, "alpha", 0.9)
        if "Rechnung" in text:
            return Prediction(DocumentType.INVOICE, 0.9, "alpha", 0.8)
        return Prediction(DocumentType.ORDER_CONFIRMATION, 0.3, "alpha", 0.6)


def invoice_chat(prompt, model, host, schema):
    return json.dumps({
        "document_number": "R1", "document_date": "2026-11-30", "currency": "CHF",
        "order_number": "2609999", "charges": [],
        "blocks": [{"order_number": "2609999", "delivery_note_number": None,
                    "delivery_date": None, "lines": [
                        {"line_type": "article", "order_position": None,
                         "supplier_article_number": "4711", "description": "Schraube",
                         "quantity": 100, "unit": "Stk", "unit_price": 0.5, "price_unit": 1,
                         "discount_percent": 10, "net_amount": 45}]}],
        "net_total": 45, "vat_amount": 3.65, "gross_total": 48.65})


def offline_chat(prompt, model, host, schema):
    raise urllib.error.URLError("connection refused")


def make_service(tmp_path, chat=invoice_chat, classifier=None) -> TelosService:
    return TelosService(tmp_path, classifier=classifier or FakeClassifier(),
                        extractor=LLMExtractor(model="stub", chat=chat), read_text=read_text)


def test_empty_queue_returns_none(tmp_path):
    assert make_service(tmp_path).process_next() is None


def test_order_is_parsed_without_llm(tmp_path):
    service = make_service(tmp_path, chat=offline_chat)    # orders never ask the LLM
    service.add_document(pdf(ORDER), "bestellung.pdf")
    record = service.process_next()
    assert record.status is Status.DONE and record.error is None
    assert record.document_type == "purchase_order" and record.supplier == "alpha"
    assert record.document_number == "2609999" and record.order_number == "2609999"
    assert json.loads(record.payload)["lines"][0]["supplier_article_number"] == "4711"


def test_invoice_is_extracted_and_cached(tmp_path):
    service = make_service(tmp_path)
    service.add_document(pdf("Rechnung R1\nLieferung zu Bestellung 2609999"), "rechnung.pdf")
    record = service.process_next()
    assert record.status is Status.DONE
    assert record.document_number == "R1" and record.order_number == "2609999"
    assert len(list(service.cache_dir.iterdir())) == 1


def test_unsure_document_goes_to_review_with_suggestion(tmp_path):
    service = make_service(tmp_path)
    service.add_document(pdf("Auftragsbestaetigung"), "ab.pdf")
    record = service.process_next()
    assert record.status is Status.REVIEW and record.error == "NEEDS_REVIEW"
    assert record.document_type == "order_confirmation" and record.type_confidence == 0.3
    assert record.payload is None


def test_ollama_down_fails_with_code(tmp_path):
    service = make_service(tmp_path, chat=offline_chat)
    service.add_document(pdf("Rechnung R1"), "rechnung.pdf")
    record = service.process_next()
    assert record.status is Status.FAILED and record.error == "LLM_UNAVAILABLE"


def test_cache_hit_works_without_ollama(tmp_path):
    make_service(tmp_path).add_document(pdf("Rechnung R1"), "rechnung.pdf")
    make_service(tmp_path).process_next()                          # fills the cache
    service = make_service(tmp_path, chat=offline_chat)
    record, _ = service.add_document(pdf("Rechnung R1"), "kopie.pdf")
    service.store.requeue(record.id)
    assert service.process_next().status is Status.DONE


def test_retry_failed_requeues_after_ollama_is_back(tmp_path):
    service = make_service(tmp_path, chat=offline_chat)
    service.add_document(pdf("Rechnung R1"), "rechnung.pdf")
    service.process_next()
    assert service.retry_failed() == 1
    service._extractor = LLMExtractor(model="stub", chat=invoice_chat)
    record = service.process_next()
    assert record.status is Status.DONE and record.error is None


def test_unreadable_pdf_fails_with_code(tmp_path):
    service = make_service(tmp_path)
    service.add_document(pdf("BROKEN"), "kaputt.pdf")
    assert service.process_next().error == "TEXT_UNREADABLE"


def test_missing_classifier_fails_with_code(tmp_path):
    service = TelosService(tmp_path, read_text=read_text)          # no classifier.joblib
    service.add_document(pdf(ORDER), "bestellung.pdf")
    assert service.process_next().error == "CLASSIFIER_MISSING"


def test_queue_is_processed_oldest_first(tmp_path):
    service = make_service(tmp_path)
    service.add_document(pdf(ORDER), "erst.pdf")
    service.add_document(pdf("Rechnung R1"), "zweit.pdf")
    assert [service.process_next().file_name for _ in range(2)] == ["erst.pdf", "zweit.pdf"]
    assert service.process_next() is None


def test_recover_requeues_documents_stuck_in_processing(tmp_path):
    service = make_service(tmp_path)
    service.add_document(pdf(ORDER), "bestellung.pdf")
    service.store.claim_next()                                     # crash after claiming
    assert service.recover() == 1
    assert service.process_next().status is Status.DONE


def test_worker_works_off_queue_in_background(tmp_path):
    service = make_service(tmp_path)
    service.add_document(pdf(ORDER), "bestellung.pdf")
    service.add_document(pdf("Rechnung R1"), "rechnung.pdf")
    worker = Worker(service, interval=0.05).start()
    try:
        deadline = time.monotonic() + 5
        while service.list_documents(Status.QUEUED) and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        worker.stop(timeout=5)
    assert not worker.alive
    assert [d.status for d in service.list_documents()] == [Status.DONE, Status.DONE]


def test_run_pending_returns_count(tmp_path):
    service = make_service(tmp_path)
    service.add_document(pdf(ORDER), "bestellung.pdf")
    assert Worker(service).run_pending() == 1
    assert Worker(service).run_pending() == 0


@pytest.mark.parametrize("error, code", [
    (urllib.error.URLError("refused"), "LLM_UNAVAILABLE"),
    (TimeoutError(), "LLM_UNAVAILABLE"),
    (ValueError("bad json"), "EXTRACTION_FAILED"),
    (RuntimeError("?"), "PROCESSING_FAILED"),
])
def test_error_codes(error, code):
    from telos.service import _error_code
    assert _error_code(error) == code


# ---------- viewing ----------

MINIMAL_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
               b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
               b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 100]>>endobj\n"
               b"trailer<</Root 1 0 R>>\n%%EOF")


def test_extracted_invoice_is_shown_as_flat_lines(tmp_path):
    from telos.service import document_lines
    service = make_service(tmp_path)
    record, _ = service.add_document(pdf("Rechnung R1"), "rechnung.pdf")
    assert service.extracted_document(record.id) is None          # not processed yet
    service.process_next()
    invoice = service.extracted_document(record.id)
    assert invoice.document_number == "R1"
    [line] = document_lines(invoice)
    assert line["order_number"] == "2609999" and line["supplier_article_number"] == "4711"
    assert line["net_amount"] == Decimal("45")


def test_order_lines_carry_no_block(tmp_path):
    from telos.service import document_lines
    service = make_service(tmp_path)
    record, _ = service.add_document(pdf(ORDER), "bestellung.pdf")
    service.process_next()
    lines = document_lines(service.extracted_document(record.id))
    assert [line["supplier_article_number"] for line in lines] == ["4711", "4712"]


def test_original_and_page_images(tmp_path):
    service = make_service(tmp_path)
    record, _ = service.add_document(MINIMAL_PDF, "leer.pdf")
    assert service.document_file(record.id) == MINIMAL_PDF
    [page] = service.document_pages(record.id, resolution=36)
    assert page.startswith(b"\x89PNG")


def test_llm_available_reflects_whether_ollama_answers(tmp_path):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/api/version" else 404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{server.server_port}"
    service = TelosService(tmp_path, extractor=LLMExtractor(model="stub", host=host))
    assert service.llm_available()
    server.shutdown()
    server.server_close()
    assert not service.llm_available()
