"""Background processing of the document queue.

The queue is the documents table (status queued). The worker takes one
document after the other via TelosService.process_next and sleeps while the
queue is empty. It runs as a thread started once by the dashboard, or as its
own process via `python -m telos worker`.
"""

import logging
import threading

from telos.service import TelosService

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, service: TelosService, interval: float = 2.0):
        self.service = service
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_pending(self) -> int:
        """Process queued documents until the queue is empty. Returns how many."""
        done = 0
        while not self._stop.is_set() and self.service.process_next() is not None:
            done += 1
        return done

    def run(self) -> None:
        """Loop until stop(): recover from a crash, then work off the queue."""
        if recovered := self.service.recover():
            log.info("REQUEUED %d documents left in processing", recovered)
        log.info("WORKER_STARTED")
        while not self._stop.is_set():
            try:
                self.run_pending()
            except Exception:                   # e.g. database locked: try again later
                log.exception("WORKER_PASS_FAILED")
            self._stop.wait(self.interval)
        log.info("WORKER_STOPPED")

    def start(self) -> "Worker":
        """Run in a daemon thread (the dashboard)."""
        self._thread = threading.Thread(target=self.run, name="telos-worker", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float | None = None) -> None:
        """Stop after the document in progress (an LLM call is not interrupted)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()
