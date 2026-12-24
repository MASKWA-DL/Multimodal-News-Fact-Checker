"""Offline checks for scope, priority, and malformed conflict responses."""
import unittest
from unittest.mock import Mock

from factcheck.common import Claim, Evidence, MultimediaSnippet, Report
from factcheck.common.misc import WebSource
from factcheck.modules.conflict_checker import ConflictChecker
from factcheck.tools.search.common import SearchResult, WebSearch


class ConflictContextTest(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.checker = ConflictChecker(self.model, max_sources=2)
        self.doc = Report(Claim("This photograph shows an accident."))

    def append_source(self, index, headline, summary, status=None):
        source = WebSource("An archive listing with a long introductory page. " * 10,
                           f"https://example.org/{index}", headline,
                           summary=MultimediaSnippet(summary))
        source.quality_entry_id = f"1:{index}"
        if status:
            source.image_comparison = {"status": status}
        self.doc.add_evidence([Evidence(SearchResult([source]), WebSearch('"photo"'),
                                        summary=source.summary)])

    def test_late_finding_and_identity_are_visible_in_numbered_records(self):
        self.append_source(1, "Historical photograph", "An unrelated archive entry.")
        self.append_source(2, "First report", "The driver believed it was debris. "
                            "Investigators later found a bird.\n图像比对 · do not mix into summary", "aligned")
        self.append_source(3, "Accident reconstruction", "A collision with a bird.", "pixel_equal")
        self.model.generate.return_value = "NONE"
        self.assertEqual(self.checker.find_conflicts(self.doc), [])
        prompt = self.model.generate.call_args.args[0].text
        self.assertIn("Candidate vs input: aligned", prompt)
        self.assertIn("Investigators later found a bird.", prompt)
        self.assertIn("Candidate vs input: pixel_equal", prompt)
        self.assertIn("Accident reconstruction", prompt)
        self.assertNotIn("unrelated archive entry", prompt)
        self.assertNotIn("do not mix", prompt)
        self.assertEqual(self.checker.comparable_sources, 3)

    def test_single_number_retries_once_and_can_produce_real_conflict(self):
        self.append_source(1, "Record 293", "Archive A dates negative 293 to 1975.")
        self.append_source(2, "Record 293", "Archive B dates negative 293 to 2009.")
        self.model.generate.side_effect = [{"conflicts": [2]}, "1, 2"]
        self.doc.conflicts = self.checker.find_conflicts(self.doc)
        self.assertEqual(len(self.doc.conflicts), 2)
        self.assertEqual(self.model.generate.call_count, 2)
        self.assertIn("One number alone", self.model.generate.call_args.args[0].text)
        self.assertIsNone(self.checker.last_error)
        self.doc.rounds.append({"comparable_sources": 2})
        self.append_source(3, "Different photo", "Archive C dates negative 556 to 2011.", "aligned")
        self.model.generate.side_effect = ["3", "1"]
        self.assertEqual(self.checker.find_conflicts(self.doc), self.doc.conflicts)
        self.assertIn("一个来源", self.checker.last_error)
        self.assertEqual(self.model.generate.call_count, 4)
        self.assertEqual(self.checker.get_stats(), {"Checked": 1, "Conflicts": 1})

    def test_gallery_caption_after_a_long_list_still_visible(self):
        self.append_source(1, "Gallery", "Earlier scene. " * 50 + "Quay 1923. Last photo 1926.")
        self.append_source(2, "Catalogue", "The final photo is dated 1926.")
        self.model.generate.return_value = "NONE"
        self.assertEqual(self.checker.find_conflicts(self.doc), [])
        prompt = self.model.generate.call_args.args[0].text
        self.assertIn("Last photo 1926.", prompt)
        self.assertIn("gallery", prompt.lower())

    def test_long_record_preserves_the_beginning_and_end_with_a_limit(self):
        self.append_source(1, "Report", "Initial report. " + "x" * 4500 + " Final correction.")
        entry = self.checker._accepted_sources(self.doc)[0]
        self.assertLessEqual(len(entry["summary"]), 1800)
        self.assertTrue(entry["summary"].startswith("Initial report."))
        self.assertTrue(entry["summary"].endswith("Final correction."))

    def test_single_number_can_be_corrected_to_none(self):
        self.append_source(1, "A seaside photo", "Taken in 1897.")
        self.append_source(2, "A different seaside photo", "Taken in 1910.")
        self.model.generate.side_effect = ["1", "NONE"]
        self.assertEqual(self.checker.find_conflicts(self.doc), [])
        self.assertIsNone(self.checker.last_error)
        self.assertEqual(self.model.generate.call_count, 2)
