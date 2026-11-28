"""Command line: python -m telos <command>. Parses input only, no logic."""

import argparse
import json
import logging
from pathlib import Path

DEFAULT_LABELS = Path("data/private/labels.csv")
DEFAULT_MODEL = Path("data/private/classifier.joblib")
DEFAULT_INBOX = Path("data/inbox")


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
                                  LLMExtractor(model=args.llm), min_confidence=0.0)
        print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))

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


if __name__ == "__main__":
    main()
