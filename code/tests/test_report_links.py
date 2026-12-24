"""Imported navigation fragments must not abort publication of a completed case."""
import tempfile
import unittest
from pathlib import Path

import pymupdf

from factcheck.common import Claim, Report


class ReportLinksTest(unittest.TestCase):
    def test_missing_page_anchor_keeps_text_and_other_links(self):
        report = Report(Claim("A report with quotations from a publisher."))
        report.justification = (
            "News Hub [Skip to main content](#main-content)\n\n"
            "Read the [source](https://example.org/news#main-content).\n\n"
            "[In this report](#details)\n\n<span id=\"details\">Details</span>"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report.save_to(root)
            self.assertIn(report.justification, (root / "report.md").read_text(encoding="utf8"))
            with pymupdf.open(root / "report.pdf") as doc:
                links = [link for page in doc for link in page.get_links()]
                text = " ".join(page.get_text() for page in doc)
                self.assertIn("Skip to main content", " ".join(text.split()))
                self.assertIn("https://example.org/news#main-content",
                              [link.get("uri") for link in links])
                self.assertTrue(any(link["kind"] == pymupdf.LINK_GOTO for link in links))


if __name__ == "__main__":
    unittest.main()
