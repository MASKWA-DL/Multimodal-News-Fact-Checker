"""Bounded PDF text extraction, run separately so a broken document can time out."""
import sys

import pymupdf


def extract(data: bytes) -> str:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if not doc.is_pdf or doc.needs_pass:
            return ""
        parts = []
        remaining = 96_000
        for page in doc.pages(0, min(doc.page_count, 20)):
            text = page.get_text("text", sort=True).strip()[:remaining]
            if text:
                parts.append(text)
                remaining -= len(text)
            if not remaining:
                break
        # A title alone is not page content (e.g. an image-only scan).
        if not parts:
            return ""
        title = (doc.metadata or {}).get("title") or ""
        return "\n\n".join([title[:512], *parts]).strip()


if __name__ == "__main__":
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    sys.stdout.buffer.write(extract(sys.stdin.buffer.read()).encode("utf-8"))
