"""Read the text layer of a PDF, render its pages for viewing."""

import io
from pathlib import Path

import pdfplumber


class NoTextLayerError(Exception):
    """The PDF has no extractable text (e.g. a scan). Code: NO_TEXT_LAYER."""

    code = "NO_TEXT_LAYER"


def extract_text(path: Path) -> str:
    """Return the text of all pages, separated by form feeds."""
    with pdfplumber.open(path) as pdf:
        # x_tolerance 1.5 (default 3): keeps tightly set columns apart, e.g.
        # «270 735997» and «137.40 1» instead of «270735997» and «137.401»
        pages = [page.extract_text(x_tolerance=1.5) or "" for page in pdf.pages]
    text = "\f".join(pages)
    if not text.strip():
        raise NoTextLayerError(str(path))
    return text


def render_pages(path: Path, resolution: int = 110) -> list[bytes]:
    """Every page as PNG (for the dashboard preview, no extra dependency)."""
    images = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            buffer = io.BytesIO()
            page.to_image(resolution=resolution).original.save(buffer, format="PNG")
            images.append(buffer.getvalue())
    return images
