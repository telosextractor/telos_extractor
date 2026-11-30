from pathlib import Path

from telos.inbox.watcher import InboxWatcher


def _drop(inbox: Path, name: str) -> Path:
    path = inbox / name
    path.write_bytes(b"%PDF-1.4 test")
    return path


def test_file_is_handled_after_size_is_stable(tmp_path):
    seen = []
    watcher = InboxWatcher(tmp_path, seen.append)
    _drop(tmp_path, "a.pdf")
    assert watcher.poll() == []                       # first sight: wait
    assert [p.name for p in watcher.poll()] == ["a.pdf"]
    assert (tmp_path / "processed" / "a.pdf").exists()
    assert [p.name for p in seen] == ["a.pdf"]


def test_failing_handler_moves_file_to_failed(tmp_path):
    def broken(path):
        raise ValueError("boom")

    watcher = InboxWatcher(tmp_path, broken)
    _drop(tmp_path, "b.PDF")
    watcher.poll()
    watcher.poll()
    assert (tmp_path / "failed" / "b.PDF").exists()


def test_non_pdf_is_ignored_and_names_do_not_collide(tmp_path):
    watcher = InboxWatcher(tmp_path, lambda p: None)
    (tmp_path / "note.txt").write_text("x")
    (tmp_path / "processed" / "c.pdf").write_bytes(b"old")
    _drop(tmp_path, "c.pdf")
    watcher.poll()
    watcher.poll()
    assert (tmp_path / "note.txt").exists()
    assert (tmp_path / "processed" / "c_1.pdf").exists()


def test_needs_review_moves_file_to_review(tmp_path):
    from telos.pipeline import NeedsReviewError

    def unsure(path):
        raise NeedsReviewError(path.name)

    watcher = InboxWatcher(tmp_path, unsure)
    _drop(tmp_path, "d.pdf")
    watcher.poll()
    watcher.poll()
    assert (tmp_path / "review" / "d.pdf").exists()
