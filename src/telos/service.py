"""Service layer: everything the dashboard calls. The UI renders, this decides.

First slice: adding documents to the queue and listing them. Processing,
review, matching and approval follow (see docs/dashboard-plan.md).
"""

import hashlib
from pathlib import Path

from telos.store import DocumentRecord, Status, Store


class NotAPdfError(ValueError):
    code = "NOT_A_PDF"


class TelosService:
    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.private_dir = self.base_dir / "data" / "private"
        self.uploads_dir = self.private_dir / "uploads"
        self.store = Store(self.private_dir / "telos.db")

    def add_document(self, data: bytes, file_name: str) -> tuple[DocumentRecord, bool]:
        """Save an uploaded PDF and queue it. Returns (record, created);
        the same content uploaded twice is only stored once."""
        if not data.startswith(b"%PDF"):
            raise NotAPdfError(file_name)
        name = Path(file_name).name                 # never trust a client path
        sha = hashlib.sha256(data).hexdigest()
        if (known := self.store.find_by_sha(sha)) is not None:
            return known, False
        target = self.uploads_dir / f"{sha[:12]}_{name}"
        if not target.exists():
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return self.store.add_document(name, target, sha)

    def list_documents(self, status: Status | None = None,
                       document_type: str | None = None) -> list[DocumentRecord]:
        return self.store.list_documents(status, document_type)
