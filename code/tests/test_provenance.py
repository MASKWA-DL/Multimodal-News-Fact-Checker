"""Offline checks for publisher identity, attribution and sufficiency across rounds."""
import csv
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from factcheck.common import Claim, Evidence, Image, Label, MultimediaSnippet, Report
from factcheck.common.authority import CATEGORIES, ROOT, directory, host, identify, page_grade
from factcheck.common.fact_index import passage_catalog
from factcheck.common.misc import TextQuery, WebSource
from factcheck.common.provenance import read_profile, review_sources, support_gap
from factcheck.fact_checker import FactChecker
from factcheck.modules.conflict_checker import ConflictChecker
from factcheck.modules.doc_summarizer import DocSummarizer
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.prompts.prompts import JudgePrompt
from factcheck.tools.search.common import SearchResult, WebSearch
from factcheck.tools.search.searcher import Searcher


class PublisherTest(unittest.TestCase):
    def test_snapshot_and_sources(self):
        manifest = json.loads((ROOT / "manifest.json").read_text("utf8"))
        self.assertGreater(len(directory()), 50000)
        self.assertGreater(manifest["categories"]["newsroom"], 5000)
        self.assertEqual(len(directory()), manifest["count"])
        self.assertEqual(sum(manifest["source_counts"].values()), manifest["count"])
        self.assertTrue(all(r[0] in CATEGORIES and r[1] and r[3] for r in directory().values()))
        with (ROOT / "directory.tsv").open(encoding="utf8", newline="") as stream:
            self.assertEqual(sum(1 for _ in csv.reader(stream, delimiter="\t")), len(directory())+1)
        self.assertEqual(hashlib.sha256((ROOT / "directory.tsv").read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                         manifest["directory_sha256"])

    def test_exact_host_and_reference(self):
        for good in ("https://WWW.NASA.GOV./mission", "http://nasa.gov", "https://nasa.gov:443"):
            self.assertEqual(identify(good)["grade"], "A")
        for unknown in ("https://nasa.gov.unlisted.example", "https://blog.nasa.gov", "https://nasa.gov@other.test",
                        "https://other.test@nasa.gov", "https://nasa.gov:9009", "https://[broken", "file:///nasa.gov"):
            self.assertEqual(identify(unknown)["grade"], "U", unknown)
        self.assertEqual(host("https://news.nasa.gov.example/"), "news.nasa.gov.example")
        for ref, link in (("Q", "https://www.wikidata.org/wiki/Q"), ("0", "https://ror.org/0")):
            domain = next(k for k, row in directory().items() if row[3].startswith(ref))
            self.assertTrue(identify("https://"+domain)["reference"].startswith(link))

    def test_identity_alone_is_never_enough(self):
        authority = identify("https://science.nasa.gov/news/")
        self.assertEqual(page_grade(authority, "record", "yes", "accepted"), "A")
        self.assertEqual(page_grade(authority, "record", "no", "accepted"), "C")
        self.assertEqual(page_grade(authority, "release", "yes", "accepted"), "C")
        self.assertEqual(page_grade(authority, "listing", "yes", "accepted"), "D")
        self.assertEqual(page_grade(authority, "record", "yes", "low_weight"), "D")
        self.assertEqual(page_grade(identify("https://www.reuters.com"), "report", "yes", "accepted"), "B")
        self.assertEqual(page_grade(identify("https://www.reuters.com"), "reprint", "yes", "accepted"), "C")
        self.assertEqual(page_grade(identify("https://example.invalid"), "record", "yes", "accepted"), "U")

    def test_long_page_keeps_attribution_and_correction(self):
        s = Searcher(search_engine_config={}, max_result_len=2600)
        text = "Intro.\n" + "Opening remarks. " * 240 + "Provided by Harbour Authority.\n"
        text += "Weather report. " * 129 + "Correction: the opening was postponed."
        short = s.postprocess_result(text, TextQuery(text="harbour"))
        self.assertIn("Provided by Harbour Authority", short)
        self.assertIn("Correction:", short)
        self.assertLessEqual(len(short), 2600)

    def test_exact_whitespace_duplicate_removed_but_correction_retained(self):
        article = "Information about the estuary. " * 36 + "Bridge opened in 2019."
        pages = [WebSource(t, "https://example.org/"+str(n)) for n, t in enumerate(
            (article, article.replace(" ", " \n "), article.replace("2019", "2021")))]
        result = SearchResult(pages)
        quality = EvidenceChecker().check_result(result)
        self.assertEqual([v.status for v in quality.source_verdicts], ["accepted", "downgraded", "accepted"])
        self.assertIsNone(quality.source_verdicts[-1].checks["independent"])
        self.assertIn("2021", result.sources[-1].text)


CLAIM = "The city opened the new harbour on Tuesday."
CREDIT = "Provided by Harbour Authority."
ANNOUNCE = "The authority announced a plan to open the new harbour at an inauguration ceremony on Tuesday."
OBSERVED = "The dated harbour log records the opening on Tuesday and the first vessel entering the new dock."


def profile(kind="release", basis="statement", quote=ANNOUNCE, attribution=CREDIT,
            origin="Harbour Authority", url=""):
    return dict(kind=kind, basis=basis, summary="Event information.", quote=quote, attribution=attribution,
                origin=origin, origin_url=url)


def page(site, data=None, extra=""):
    data = data or profile()
    body = data["attribution"] + "\n" + data["quote"] + "\n" + extra
    source = WebSource(body, "https://"+site, "Harbour record")
    source.summary = MultimediaSnippet(read_profile(source, data))
    return source


def row(key, relation="original", shows="statement", parent="", ref="quote", fit="yes"):
    return dict(id=key, fit=fit, shows=shows, relation=relation, ref=ref, same_as=parent)


def scope(*pages, level="completion", predicate="opened"):
    return {"scope": dict(level=level, predicate=predicate, pages=list(pages),
                          gap="Missing log.", next_search="harbour log")}


class OriginTest(unittest.TestCase):
    def setUp(self):
        self.doc = Report(Claim([CLAIM]))
        self.checker = EvidenceChecker()

    def add(self, *sources):
        result = SearchResult(list(sources))
        quality = self.checker.check_result(result)
        self.doc.add_evidence([Evidence(result, WebSearch('"harbour"'), MultimediaSnippet("report"), quality)])

    def assess(self, *rows, **kwargs):
        review_sources(self.doc, scope(*rows, **kwargs), passage_catalog(self.doc))

    def gap(self, *keys):
        return support_gap(self.doc, {"sources": list(keys)})

    def test_invalid_quotes_links_and_domain_overrides_rejected(self):
        source = WebSource("Published by [**City Council**](/city). See [source](/harbour/1)", "https://example.org/a")
        info = profile("report", "observed", "unverifiable extra text", "Published by City Council.",
                       "Invented", "https://example.org/harbour/2")
        info["grade"] = "A"
        read_profile(source, json.dumps(info))
        p = source.provenance
        self.assertEqual((p["basis"], p["origin"], p["origin_url"], p["quote"]), ("unknown", "", "", ""))
        self.assertEqual(p["publisher"]["grade"], "U")
        self.assertEqual(p["attribution"], "Published by City Council.")
        info.update(origin_url="https://example.org/harbour/1", origin="City Council")
        read_profile(source, info)
        self.assertEqual(source.provenance["origin_url"], info["origin_url"])
        self.assertEqual(source.provenance["origin"], "City Council")
        for bad in ("{", {"kind": [], "quote": {}}, {"summary": "x", "origin_url": "http://["}):
            read_profile(source, bad)
            self.assertFalse(source.provenance["quote"])
            self.assertEqual(source.provenance["basis"], "unknown")

    def test_unmatched_or_cross_article_ref_cannot_supply_proof(self):
        data = profile("record", "observed", OBSERVED)
        self.add(page("authority.example/1", data), page("example.org/a"))
        self.assess(row("1:1", shows="direct", ref="1:2#1"), row("1:2"))
        self.assertEqual(self.doc.source_assessments["1:1"]["shows"], "unknown")
        self.assertTrue(self.gap("1:1"))
        self.assertTrue(self.gap("9:9"))
        self.assertTrue(self.gap())

    def test_reprinted_announcement_not_an_opening_even_on_credible_domains(self):
        self.add(page("reuters.com/press"), page("apnews.com/a", profile("reprint"), "A local note."),
                 page("un.org/press", profile("release", "observed"), "Official copy."))
        self.assess(row("1:1", shows="direct"), row("1:2", "independent", "direct", "1:1"),
                    row("1:3", shows="direct", parent="1:1"))
        self.assertEqual(self.doc.source_groups, [{"id": "G1", "sources": ["1:1", "1:2", "1:3"]}])
        self.assertEqual(self.doc.source_assessments["1:2"]["relation"], "derived")
        self.assertTrue(self.gap("1:1", "1:2", "1:3"))
        self.assertEqual(self.doc.to_result()["evidence"][2]["provenance"]["basis"], "statement")

    def test_publisher_statement_can_establish_announcement_even_if_original_is_later(self):
        self.doc = Report(Claim(["The city announced the opening."]))
        self.add(page("abc.example/item", profile("reprint", "secondary")),
                 page("city.example/opening", extra="A statement."))
        self.assess(row("1:1", "derived", parent="1:2"), row("1:2", parent="1:1"),
                    level="announcement", predicate="announced")
        self.assertEqual(len(self.doc.source_groups), 1)
        self.assertEqual(self.doc.source_assessments["1:2"]["relation"], "original")
        self.assertFalse(self.gap("1:2"))
        self.assertTrue(self.gap("1:1"))

    def test_same_named_publisher_and_shared_topic_do_not_merge_investigations(self):
        self.add(page("apnews.com/first", profile("report", "observed", OBSERVED)),
                 page("apnews.com/second", profile("report", "observed", "Reporters visited on Tuesday and saw it open.")))
        self.assess(row("1:1", "independent", "direct"), row("1:2", "independent", "direct", "1:1"))
        self.assertEqual(len(self.doc.source_groups), 2)
        self.assertFalse(self.gap("1:2"))

    def test_participant_may_link_a_release_and_also_document_an_event(self):
        original = "https://port.example/announcement"
        direct = "Our pilots brought the first vessel through the new harbour on Tuesday after it opened."
        account = profile("release", "observed", direct, "Published by the Pilots Association.",
                          "Pilots Association", original)
        account["participation"] = direct
        self.add(page("port.example/announcement"),
                 page("pilots.example/log", account, "[Earlier announcement]("+original+")"))
        self.assess(row("1:1"), row("1:2", "independent", "direct", "1:1"))
        self.assertEqual(len(self.doc.source_groups), 2)
        self.assertIsNone(self.gap("1:2"))
        self.assertTrue(self.gap("1:1"))
        self.assess(row("1:1"), row("1:2", "original", "direct"))
        self.assertTrue(self.gap("1:2"))

    def test_related_activity_and_invented_participation_do_not_prove_completion(self):
        planning = "We advised the city on preparations for the harbour opening."
        data = profile("release", "statement", planning, "Statement by Pilot Alliance.", "Pilot Alliance")
        data["participation"] = planning
        invented = dict(data, basis="observed", participation="We verified that the opening was completed.")
        self.add(page("pilots.example/statement", data), page("advisers.example/a", invented, "Another report."))
        self.assess(row("1:1", "independent", "direct"), row("1:2", "independent", "direct"))
        self.assertEqual(self.doc.decision_sources()["1:2"]["provenance"]["participation"], "")
        self.assertTrue(self.gap("1:1", "1:2"))
        self.assertEqual(self.doc.source_assessments["1:1"]["shows"], "statement")

    def test_shared_link_on_a_listing_identifies_reuse_without_promoting_it(self):
        url = "https://agency.example/news/31"
        self.add(page("index.example/a", profile("listing", url=url), "[release]("+url+")"),
                 page("index.example/b", profile("aggregation", url=url+"?utm_source=mirror"),
                      "[release]("+url+"?utm_source=mirror)"))
        self.assess(row("1:1"), row("1:2", "derived"))
        self.assertEqual(self.doc.source_groups[0]["sources"], ["1:1", "1:2"])
        self.assertEqual(self.doc.source_assessments["1:1"]["grade"], "D")
        self.assertTrue(self.gap("1:1", "1:2"))

    def test_emitted_gap_does_not_overstate_common_origin_or_strengthen_the_predicate(self):
        self.add(page("unlisted.example/statement"))
        self.assess(row("1:1"))
        self.doc.claim_scope["gap"] = "All information is copied and a receipt is required."
        self.assertIn("opened", self.gap("1:1"))
        self.assertNotIn("receipt", self.gap("1:1"))
        self.assertNotIn("copied", self.gap("1:1"))

    def test_rejected_support_cannot_reappear_as_fact_in_justification(self):
        self.add(page("unlisted.example/statement"))
        self.assess(row("1:1"))
        self.doc.verdict = Label.NEI
        self.doc.rounds = [{"grounding": {"sources": ["1:1"], "finding": "Definitely opened."},
                            "feedback": {"reason": "scope", "gap": self.gap("1:1")}}]
        model = Mock()
        text = DocSummarizer(model).summarize(self.doc)
        model.generate.assert_not_called()
        self.assertIn("证据不足", text)
        self.assertIn("https://unlisted.example/statement", text)
        self.assertNotIn("Definitely", text)

    def test_same_name_alone_or_short_name_inside_another_credit_cannot_prove_reuse(self):
        self.add(page("one.example/release", profile(quote="This brief refers to Tuesday's opening.")),
                 page("two.example/release", profile(quote="The authority announces another meeting on Wednesday.")),
                 page("three.example/copy", profile(quote="Published a new statement today.",
                                                     attribution="Statement provided by Harbour AuthorityX.", origin="")))
        self.assess(row("1:1"), row("1:2"), row("1:3", parent="1:1"))
        self.assertEqual(len(self.doc.source_groups), 3)

    def test_common_article_link_verified_even_across_languages_and_rounds(self):
        upstream = "https://example.org/doc?id=7"
        self.add(page("local.example/a", profile("reprint", "secondary", url=upstream), "[credit]("+upstream+")"))
        self.assess(row("1:1", "derived"))
        old = self.doc.source_groups
        different = "https://example.org/doc?id=8"
        self.add(page("post.example/2", profile("reprint", "secondary", "Authorities expressed hopes for a new dock.",
                                               url=different), "[origin]("+different+")"),
                 page("city.example/3", profile("reprint", "secondary", "该机构今日正式公布了港口的开通计划。",
                                               "转引文件原文如下", "", upstream), "[首发]("+upstream+")"))
        self.assess(row("2:1", "derived"), row("2:2", "derived"), level="announcement", predicate="The city")
        self.assertEqual(old, [{"id":"G1", "sources":["1:1"]}])
        self.assertEqual(self.doc.source_groups[0]["sources"], ["1:1", "2:2"])
        self.assertEqual(self.doc.source_assessments["2:2"]["links"][0]["basis"], "link")
        self.assertEqual(self.doc.claim_scope["level"], "completion")
        self.assertEqual(len(self.doc.source_groups), 2)

    def test_previous_credit_survives_omitted_relation_and_snapshots_stay_immutable(self):
        self.add(page("one.example/a"), page("two.example/b", profile("reprint", "secondary", "Opening planned for Tuesday.")))
        self.assess(row("1:1"), row("1:2", "derived", parent="1:1"))
        first = self.doc.source_assessments
        snapshot = json.dumps(first)
        self.assess(row("1:1"), row("1:2", "derived"))
        self.assertEqual(len(self.doc.source_groups), 1)
        self.assertEqual(json.dumps(first), snapshot)
        self.assertEqual(self.doc.source_assessments["1:2"]["same_as"], "1:1")

    def test_a_single_record_from_unlisted_host_can_settle_claim_only_if_cited(self):
        self.add(page("authority.example/registry", profile("record", "observed", OBSERVED)),
                 page("news.example/release"))
        self.assess(row("1:1", shows="direct"), row("1:2"))
        self.assertEqual(self.doc.source_assessments["1:1"]["grade"], "U")
        self.assertTrue(self.gap("1:2"))
        self.assertIsNone(self.gap("1:1"))
        self.assess(row("1:1", shows="direct", fit="no"), row("1:2"))
        self.assertTrue(self.gap("1:1"))

    def test_general_facts_and_fallback(self):
        self.add(page("city.example/registry", profile("record", "observed", OBSERVED)))
        self.assess(row("1:1", shows="direct"), level="general")
        self.assertIsNone(self.gap("1:1"))
        review_sources(self.doc, "incomplete", {})
        self.assertIsNone(self.gap("1:1"))
        self.assess(row("1:1", shows="background"))
        self.assertTrue(self.gap("1:1"))

    def test_bad_scope_cannot_turn_a_claim_into_a_different_announcement(self):
        self.add(page("city.example/registry"))
        self.assess(row("1:1"), predicate="announced", level="announcement")
        self.assertEqual(self.doc.claim_scope["level"], "unknown")
        self.assertTrue(self.gap("1:1"))

    def test_unsupported_text_and_image_decisions_require_citations(self):
        for has_image in (False, True):
            self.doc = Report(Claim([CLAIM] + ([Image(Path("in/example/sahara.webp"))] if has_image else [])))
            self.checker.reset()
            self.add(page("city.example/release"))
            self.assess(row("1:1"))
            prompt = JudgePrompt(self.doc, set(JudgePrompt.basis_labels.values()))
            link = "\nLink: independent" if has_image else ""
            for source in ("NONE", "99:9"):
                self.assertIsNone(prompt.extract(f"Finding: Opened.\nSources: {source}{link}\nBasis: confirmed\n"
                                                 "Final Verdict: supported"))
            self.assertTrue(self.gap("1:1"))

    def test_listing_cannot_establish_fact_and_retry_has_correct_protocol(self):
        self.add(page("prnewswire.com/list", profile("listing", "observed")))
        self.assess(row("1:1", shows="direct"))
        self.assertEqual(self.doc.source_assessments["1:1"]["grade"], "D")
        prompt = JudgePrompt(self.doc, set(JudgePrompt.basis_labels.values()))
        self.assertIsNone(prompt.extract("Finding: opened.\nSources: 1:1\nBasis: confirmed\nFinal Verdict: supported"))
        self.assertIn("Eligible IDs: NONE", prompt.retry_instruction)
        self.assertIsNotNone(prompt.extract("Finding: no record.\nSources: NONE\nBasis: unresolved\n"
                                           "Final Verdict: not enough information"))
        self.assertTrue(self.gap("1:1"))

    def test_repeated_news_does_not_fill_the_conflict_window(self):
        self.add(page("city.example/1"), page("copy.example/1", extra="Reposted"),
                 page("other.example/2", profile("report", "observed", "The harbour remained closed on Tuesday.")))
        self.assess(row("1:1"), row("1:2", "derived", parent="1:1"), row("1:3", "independent", "counter"))
        model = Mock()
        model.generate.return_value = "1, 2"
        conflicts = ConflictChecker(model, max_sources=2).find_conflicts(self.doc)
        self.assertEqual([c["entry_id"] for c in conflicts], ["1:1", "1:3"])

    def test_recheck_replaces_a_tentative_support_with_evidence_when_available(self):
        calls = []
        queries = iter(["opening", "harbour log"])
        pages = iter([profile(), profile("record", "observed", OBSERVED)])
        reviews = iter([scope(row("1:1")), scope(row("2:1", shows="direct"))])
        citations = iter(["1:1", "2:1"])

        def answer(prompt, **kwargs):
            calls.append(prompt)
            if prompt.name == "PlanPrompt":
                return {"actions": [WebSearch(f'"{next(queries)}"')], "reasoning": ""}
            if prompt.name == "SummarizeResultPrompt":
                return json.dumps(next(pages))
            if prompt.name == "DevelopPrompt":
                return json.dumps(next(reviews))
            if prompt.name == "JudgePrompt":
                return prompt.extract(f"Finding: Opened.\nSources: {next(citations)}\nBasis: confirmed\n"
                                      "Final Verdict: supported")
            return {"ConflictPrompt": "NONE", "SummarizeDocPrompt": "Harbour log."}[prompt.name]

        model = Mock(generate=Mock(side_effect=answer))
        tool = Searcher(search_engine_config={}, llm=model)
        tool.actions = [WebSearch]
        bodies = iter([ANNOUNCE, OBSERVED])
        tool._perform = lambda a: SearchResult([WebSource(CREDIT + " " + next(bodies), "https://example.org/"+a.query_string)])
        doc, _ = FactChecker(llm=model, tools=[tool], max_iterations=2).verify_claim([CLAIM])
        self.assertEqual(doc.verdict, Label.SUPPORTED)
        self.assertEqual([r["verdict"] for r in doc.rounds], ["NEI", "SUPPORTED"])
        self.assertEqual(doc.rounds[0]["feedback"]["reason"], "scope")
        self.assertEqual(list(doc.rounds[0]["source_assessments"]), ["1:1"])
        self.assertIn("Search suggestion: harbour log", [p.text for p in calls if p.name == "PlanPrompt"][1])
        self.assertEqual(doc.rounds[-1]["grounding"]["sources"], ["2:1"])
