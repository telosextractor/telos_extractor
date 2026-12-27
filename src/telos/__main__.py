"""Command line: python -m telos <command>. Parses input only, no logic."""

import argparse
import json
import logging
from pathlib import Path

DEFAULT_LABELS = Path("data/private/labels.csv")
DEFAULT_MODEL = Path("data/private/classifier.joblib")
DEFAULT_INBOX = Path("data/inbox")
DEFAULT_CACHE = Path("data/private/cache")


def main() -> None:
    parser = argparse.ArgumentParser(prog="telos")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("train", help="train classifier from labelled PDFs")
    p.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL)

    p = sub.add_parser("evaluate", help="leave-one-out evaluation")
    p.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    p.add_argument("--unseen-supplier", action="store_true",
                   help="hold out all documents of the supplier (type only)")

    p = sub.add_parser("classify", help="classify one PDF")
    p.add_argument("file", type=Path)
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL)

    p = sub.add_parser("extract", help="classify and extract one PDF (needs Ollama for supplier documents)")
    p.add_argument("file", type=Path)
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    p.add_argument("--llm", help="Ollama model, default $TELOS_MODEL or qwen3:30b-a3b")

    p = sub.add_parser("match", help="match an invoice against the orders and ABs in a folder")
    p.add_argument("invoice", type=Path)
    p.add_argument("--docs", type=Path, default=Path("data/private"),
                   help="folder with purchase orders and order confirmations")
    p.add_argument("--with-confirmations", action="store_true",
                   help="also extract order confirmations via LLM (slower, cached)")
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    p.add_argument("--llm", help="Ollama model")

    p = sub.add_parser("eval-extraction", help="measure LLM extraction against ground truth")
    p.add_argument("--llm", help="Ollama model, default $TELOS_MODEL or qwen3:30b-a3b")
    p.add_argument("--regex", action="store_true", help="evaluate the regex baseline instead of an LLM")
    p.add_argument("--gt", type=Path, default=Path("data/private/ground_truth"))
    p.add_argument("--docs", type=Path, default=Path("data/private"))
    p.add_argument("--only", help="only files whose name contains this text")

    sub.add_parser("eval-compare", help="compare all saved extraction evaluations")

    p = sub.add_parser("label", help="confirm type and supplier of a PDF, then retrain")
    p.add_argument("file", type=Path)
    p.add_argument("document_type", choices=["purchase_order", "order_confirmation", "invoice", "delivery_note"])
    p.add_argument("supplier")
    p.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL)

    p = sub.add_parser("watch", help="process every PDF dropped into the inbox")
    p.add_argument("--llm", help="Ollama model; without it, supplier documents are only classified")
    p.add_argument("--extract", action="store_true", help="also extract supplier documents via Ollama")
    p.add_argument("--inbox", type=Path, default=DEFAULT_INBOX)
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL)

    p = sub.add_parser("worker", help="process the dashboard queue (data/private/telos.db)")
    p.add_argument("--llm", help="Ollama model, default $TELOS_MODEL or qwen3:30b-a3b")
    p.add_argument("--once", action="store_true", help="work off the queue, then exit")

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.command == "train":
        from telos.extraction.training import load_dataset, train
        dataset = load_dataset(args.labels)
        train(dataset).save(args.model)
        print(f"trained on {len(dataset)} documents → {args.model}")

    elif args.command == "evaluate":
        from telos.extraction.training import leave_one_out, load_dataset
        rows = leave_one_out(load_dataset(args.labels), unseen_supplier=args.unseen_supplier)
        for r in rows:
            correct = r.true_type == r.predicted_type and (
                args.unseen_supplier or r.true_supplier == r.predicted_supplier)
            mark = "ok " if correct else "ERR"
            print(f"{mark} {r.file:55} {r.predicted_type:18} {r.type_confidence:.2f}  "
                  f"{r.predicted_supplier:12} {r.supplier_confidence:.2f}")
        n = len(rows)
        print(f"document type: {sum(r.true_type == r.predicted_type for r in rows)}/{n}")
        if not args.unseen_supplier:
            print(f"supplier:      {sum(r.true_supplier == r.predicted_supplier for r in rows)}/{n}")

    elif args.command == "classify":
        from telos.extraction.classifier import DocumentClassifier
        from telos.pipeline import process_document
        result = process_document(args.file, DocumentClassifier.load(args.model))
        print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))

    elif args.command == "extract":
        from telos.extraction.classifier import DocumentClassifier
        from telos.extraction.llm_extractor import LLMExtractor
        from telos.pipeline import process_document
        result = process_document(args.file, DocumentClassifier.load(args.model),
                                  LLMExtractor(model=args.llm), min_confidence=0.0,
                                  cache_dir=DEFAULT_CACHE)
        print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))

    elif args.command == "match":
        from telos.extraction.classifier import DocumentClassifier
        from telos.extraction.llm_extractor import LLMExtractor
        from telos.models import DocumentType
        from telos.pipeline import process_document
        from telos.rules.matching import MatchContext, match_confirmation, match_invoice
        from telos.extraction.text import extract_text
        from telos.rules.report import describe, render

        classifier = DocumentClassifier.load(args.model)
        extractor = LLMExtractor(model=args.llm)
        orders, confirmations = {}, {}
        for path in sorted(p for p in args.docs.iterdir() if p.suffix.lower() == ".pdf"):
            prediction = classifier.predict(extract_text(path))
            if prediction.document_type is DocumentType.PURCHASE_ORDER:
                doc = process_document(path, classifier, None, min_confidence=0.0).document
                orders[doc.document_number] = doc
            elif prediction.document_type is DocumentType.ORDER_CONFIRMATION and args.with_confirmations:
                doc = process_document(path, classifier, extractor, min_confidence=0.0,
                                       cache_dir=DEFAULT_CACHE).document
                confirmations[doc.order_number] = doc
        invoice = process_document(args.invoice, classifier, extractor, min_confidence=0.0,
                                   cache_dir=DEFAULT_CACHE).document
        print(f"{len(orders)} Bestellungen, {len(confirmations)} ABs geladen")
        for number, ab in confirmations.items():
            for f in match_confirmation(ab, orders[number]) if number in orders else []:
                print(f"  [AB {number}] {f.code}: {describe(f)}")
        print(render(match_invoice(invoice, MatchContext(orders=orders, confirmations=confirmations))))

    elif args.command == "eval-extraction":
        import time
        from telos.evaluation import render_summary, save, score_document, score_failure, summarize
        from telos.extraction.llm_extractor import LLMExtractor
        from telos.extraction.text import extract_text
        from telos.models import DocumentType

        if args.regex:
            from telos.extraction.regex_baseline import RegexExtractor
            extractor = RegexExtractor()
        else:
            extractor = LLMExtractor(model=args.llm)
        scores = []
        for gt_file in sorted(args.gt.glob("*.json")):
            if args.only and args.only.lower() not in gt_file.name.lower():
                continue
            gt = json.loads(gt_file.read_text(encoding="utf-8"))
            pdf = next(p for p in args.docs.iterdir() if p.stem == gt_file.stem)
            text = extract_text(pdf)
            started = time.monotonic()
            try:
                doc = extractor.extract(text, DocumentType(gt["document_type"]), "eval", pdf.name,
                                        cache_dir=DEFAULT_CACHE)
            except Exception as error:          # timeout, invalid JSON, schema violation
                logging.getLogger("telos").warning("EXTRACTION_FAILED %s %s", pdf.name, type(error).__name__)
                scores.append(score_failure(gt, pdf.name, type(error).__name__, time.monotonic() - started))
                continue
            seconds = time.monotonic() - started
            cached = not args.regex and seconds < 1
            scores.append(score_document(doc, gt, pdf.name, None if cached else seconds))
        summary = summarize(scores, extractor.model)
        save(summary, Path("data/private/eval") / f"{extractor.model.replace(':', '_')}.json")
        print(render_summary(summary))

    elif args.command == "eval-compare":
        from telos.evaluation import render_comparison
        files = sorted(Path("data/private/eval").glob("*.json"))
        print(render_comparison([json.loads(f.read_text(encoding="utf-8")) for f in files]))

    elif args.command == "label":
        from telos.extraction.training import add_label, load_dataset, train
        from telos.models import DocumentType
        add_label(args.labels, args.file, DocumentType(args.document_type), args.supplier)
        dataset = load_dataset(args.labels)
        train(dataset).save(args.model)
        print(f"labelled {args.file.name}, retrained on {len(dataset)} documents")

    elif args.command == "watch":
        from telos.extraction.classifier import DocumentClassifier
        from telos.extraction.llm_extractor import LLMExtractor
        from telos.inbox.watcher import InboxWatcher
        from telos.pipeline import process_document
        classifier = DocumentClassifier.load(args.model)
        extractor = LLMExtractor(model=args.llm) if (args.extract or args.llm) else None

        def handle(path: Path) -> None:
            result = process_document(path, classifier, extractor)
            print(json.dumps(result.as_dict(), ensure_ascii=False), flush=True)

        InboxWatcher(args.inbox, handle).run()

    elif args.command == "worker":
        from telos.extraction.llm_extractor import LLMExtractor
        from telos.service import TelosService
        from telos.worker import Worker
        service = TelosService(Path("."), extractor=LLMExtractor(model=args.llm))
        worker = Worker(service)
        if args.once:
            service.recover()
            print(f"processed {worker.run_pending()} documents")
        else:
            worker.run()


if __name__ == "__main__":
    main()
