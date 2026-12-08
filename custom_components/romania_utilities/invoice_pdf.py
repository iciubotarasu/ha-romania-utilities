"""Text of an invoice PDF (blocking: run it in the executor)."""

from __future__ import annotations

import io
import logging

# pypdf warns about every Type1 font it cannot fully decode without fontTools;
# the invoice text is read correctly anyway, so keep the log clean.
logging.getLogger("pypdf").setLevel(logging.ERROR)


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader  # imported lazily: only Orange invoices need it

    reader = PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() or "" for page in reader.pages)
