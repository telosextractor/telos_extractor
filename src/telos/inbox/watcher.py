"""Watch an inbox folder and hand every new PDF to a handler.

Polling instead of OS events: works the same on macOS, Windows and network
drives, and needs no extra dependency. A file is only picked up once its
size has stayed the same for one interval (still being copied otherwise).
Afterwards it moves to processed/, to review/ if the handler raised an
exception with code NEEDS_REVIEW, or to failed/ for any other exception.
"""

import logging
import shutil
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

PROCESSED = "processed"
FAILED = "failed"
REVIEW = "review"


class InboxWatcher:
    def __init__(self, inbox: Path, handler: Callable[[Path], None], interval: float = 2.0):
        self.inbox = inbox
        self.handler = handler
        self.interval = interval
        self._last_size: dict[Path, int] = {}
        for sub in (PROCESSED, FAILED, REVIEW):
            (inbox / sub).mkdir(parents=True, exist_ok=True)

    def poll(self) -> list[Path]:
        """One pass over the inbox. Returns the files handled in this pass."""
        handled = []
        for path in sorted(self.inbox.iterdir()):
            if not (path.is_file() and path.suffix.lower() == ".pdf"):
                continue
            size = path.stat().st_size
            if self._last_size.get(path) != size:
                self._last_size[path] = size       # new or still growing
                continue
            del self._last_size[path]
            target = PROCESSED
            try:
                self.handler(path)
            except Exception as error:
                if getattr(error, "code", None) == "NEEDS_REVIEW":
                    log.info("NEEDS_REVIEW %s", path.name)
                    shutil.move(path, _free_name(self.inbox / REVIEW / path.name))
                    handled.append(path)
                    continue
                log.exception("HANDLER_FAILED %s", path.name)
                target = FAILED
            shutil.move(path, _free_name(self.inbox / target / path.name))
            handled.append(path)
        return handled

    def run(self) -> None:
        log.info("WATCHING %s", self.inbox)
        while True:
            self.poll()
            time.sleep(self.interval)


def _free_name(path: Path) -> Path:
    """Avoid overwriting: invoice.pdf → invoice_1.pdf → invoice_2.pdf …"""
    candidate, n = path, 0
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
    return candidate
