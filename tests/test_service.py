"""Service layer on synthetic bytes – no real PDFs needed."""

import pytest

from telos.service import NotAPdfError, TelosService
from telos.store import Status

PDF = b"%PDF-1.4 synthetic test document"


@pytest.fixture
def service(tmp_path):
    return TelosService(tmp_path)


def test_add_document_saves_file_and_queues_it(service):
    record, created = service.add_document(PDF, "rechnung.pdf")
    assert created and record.status is Status.QUEUED
    assert record.file_name == "rechnung.pdf"
    saved = service.uploads_dir / record.path.split("\\")[-1].split("/")[-1]
    assert saved.read_bytes() == PDF


def test_same_content_is_added_once(service):
    first, _ = service.add_document(PDF, "a.pdf")
    again, created = service.add_document(PDF, "b.pdf")
    assert not created and again.id == first.id
    assert len(service.list_documents()) == 1
    assert len(list(service.uploads_dir.iterdir())) == 1


def test_client_path_is_stripped(service):
    record, _ = service.add_document(PDF, "../../evil.pdf")
    assert record.file_name == "evil.pdf"
    assert all(p.parent == service.uploads_dir for p in service.uploads_dir.iterdir())


def test_non_pdf_is_rejected(service):
    with pytest.raises(NotAPdfError):
        service.add_document(b"hello", "notes.pdf")
    assert service.list_documents() == []
