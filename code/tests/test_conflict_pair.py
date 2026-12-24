"""Review a new two-source dispute without discarding an established one."""
from pathlib import Path
import unittest
from unittest.mock import Mock

from factcheck.common import Claim, Image, Report
from factcheck.modules.conflict_checker import ConflictChecker
from factcheck.prompts.prompts import ConflictPairPrompt


FIRST = "Photographer's record K123 describes the film as exposed in 2015 at Central Park."
SECOND = "The art museum exhibited a print from K123 at its gallery in the spring of 2022."
THIRD = "The gallery states that original negative K123 was first exposed in August 2022."


def reply(relation="compatible", first=FIRST, second=SECOND):
    return f"A: {first}\nB: {second}\nRelation: {relation}"


class ConflictPairTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.checker = ConflictChecker(self.model)
        self.doc = Report(Claim(["Photo taken in 2015", Image(Path("in/example/sahara.webp"))]))
        self.records = [dict(entry_id=f"1:{i}", text=value, summary=value, title="Record",
                             image_status=("aligned" if i == 1 else "no_match"),
                             action="web_search", url=f"https://example.org/{i}")
                        for i, value in enumerate((FIRST, SECOND), 1)]
        self.checker._accepted_sources = Mock(return_value=self.records)

    def test_exact_excerpts_in_order_only(self):
        prompt = ConflictPairPrompt("A caption.", FIRST, SECOND)
        self.assertEqual(prompt.extract(reply()), {"relation": "compatible", "quotes": [FIRST, SECOND]})
        for error in (reply("unrelated"), reply(first=SECOND, second=FIRST), reply(second=THIRD),
                      reply(first="K123"), reply(first="No data about dates"), reply() + "\nA: foo", "", None):
            self.assertIsNone(prompt.extract(error))

    def test_consistent_accounts_are_not_an_open_conflict(self):
        self.model.generate.side_effect = ["1, 2", reply()]
        self.assertEqual(self.checker.find_conflicts(self.doc), [])
        self.assertEqual(self.model.generate.call_count, 2)
        self.assertEqual(self.checker.get_stats(), {"Checked": 1, "Conflicts": 0})

    def test_uncertainty_and_unverifiable_quotes_keep_the_pair(self):
        for result in (None, reply("uncertain"), reply(second=THIRD), "compatible", RuntimeError()):
            with self.subTest(result=result):
                self.model.generate.side_effect = ["1, 2", result]
                self.assertEqual(len(self.checker.find_conflicts(self.doc)), 2)

    def test_false_year_is_preserved_and_not_cleared_by_repeating_the_review(self):
        self.records[1].update(text=THIRD, summary=THIRD)
        self.model.generate.side_effect = ["1, 2", reply("incompatible", second=THIRD)]
        self.doc.conflicts = self.checker.find_conflicts(self.doc)
        self.assertEqual(len(self.doc.conflicts), 2)
        self.doc.rounds.append({"comparable_sources": 2})
        self.records.append(dict(self.records[1], entry_id="2:1", url="https://example.org/3"))
        self.model.generate.side_effect = ["1, 2", reply()]
        self.assertEqual(self.checker.find_conflicts(self.doc), self.doc.conflicts)
        self.assertEqual(self.model.generate.call_count, 3)

    def test_three_sources_stay_open_and_two_text_records_can_be_checked(self):
        self.records.append(dict(self.records[1], entry_id="1:3", url="https://example.org/3"))
        self.model.generate.side_effect = ["1, 2, 3", "1, 2", reply()]
        self.assertEqual(len(self.checker.find_conflicts(self.doc)), 3)
        self.records[0]["image_status"] = "similar"
        self.assertEqual(self.checker.find_conflicts(self.doc), [])
        self.assertEqual(self.model.generate.call_count, 3)


    def test_malformed_structured_results_cannot_close_a_dispute(self):
        for quotes in (None, [FIRST], [SECOND, FIRST], [FIRST, False], [FIRST, THIRD]):
            self.model.generate.side_effect = [{"conflicts": [1, 2]},
                                               {"relation": "compatible", "quotes": quotes}]
            self.assertEqual(len(self.checker.find_conflicts(self.doc)), 2)

    def test_valid_structured_result_and_bounds(self):
        self.model.generate.side_effect = [{"conflicts": [1, 2]},
                                           {"relation": "compatible", "quotes": [FIRST, SECOND]}]
        self.assertEqual(self.checker.find_conflicts(self.doc), [])
        prompt = ConflictPairPrompt("Report", FIRST * 6, SECOND)
        self.assertTrue(prompt.extract(reply(first=FIRST * 3)))
        self.assertIsNone(prompt.extract(reply(first=FIRST * 5)))
        cut = FIRST + " […] " + THIRD
        self.assertIsNone(ConflictPairPrompt("Report", cut, SECOND).extract(reply(first=cut)))

    def test_missing_summary_skips_pair_check_and_keeps_both_sources(self):
        self.records[1]["summary"] = ""
        self.model.generate.side_effect = ["1, 2"]
        self.assertEqual(len(self.checker.find_conflicts(self.doc)), 2)
        self.assertEqual(self.model.generate.call_count, 1)

    def test_unimodal_task_keeps_original_conflict_checker(self):
        doc = Report(Claim("The opening was in the spring of 2022."))
        self.model.generate.side_effect = ["1, 2"]
        self.assertEqual(len(self.checker.find_conflicts(doc)), 2)
        self.assertEqual(self.model.generate.call_count, 1)
