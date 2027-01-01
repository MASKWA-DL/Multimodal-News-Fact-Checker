import re
from datetime import date
from typing import Any, Optional

from jinja2.exceptions import TemplateSyntaxError
from openai import APIError

from config.globals import api_keys
from factcheck.common import MultimediaSnippet, logger
from factcheck.common.events import emit
from factcheck.common.errors import ModelServiceError
from factcheck.common.provenance import read_profile
from factcheck.common.tool_status import attempt
from factcheck.prompts.prompts import SummarizeResultPrompt
from factcheck.tools.search.duckduckgo import DuckDuckGo
from factcheck.tools.search.google_vision_api import GoogleVisionAPI
from factcheck.tools.search.knowledge_base import KnowledgeBase
from factcheck.tools.search.query_serper import SerperAPI
from factcheck.tools.search.search_api import SearchAPI
from factcheck.tools.search.serper_lens import SerperLensAPI
from factcheck.tools.search.wiki_dump import WikiDumpAPI
from factcheck.tools.tool import Tool
from factcheck.utils.console import gray, orange
from factcheck.utils.image_evidence import clean_prose, comparison_note
from .lens_candidate import compare_article_photos, compare_photo
from .common import SearchResult, ReverseSearchResult, Search, WebSearch, WikiDumpLookup, ImageSearch, ReverseSearch
from factcheck.common.misc import WebSource, Query, ImageQuery, TextQuery

SEARCH_APIS = {
    "google": SerperAPI,
    "duckduckgo": DuckDuckGo,
    "wiki_dump": WikiDumpAPI,
    "averitec_kb": KnowledgeBase,
    "google_vision": GoogleVisionAPI,
    "serper_lens": SerperLensAPI,
}


class Searcher(Tool):
    """Searches the specified resource (Google, Wikipedia, ...) for evidence. Takes
    a list of specified search engines. The list defines the precedence of the search
    engines meaning that if search_engine[0] did not yield any results, search_engine[1]
    will be tried next."""
    name = "searcher"
    summarize = True
    search_apis: dict[str, SearchAPI]
    stats: dict[str, int]

    def __init__(self,
                 search_engine_config: dict[str, dict] = None,
                 summarize: bool = True,
                 max_searches: int = 5,
                 limit_per_search: int = 5,
                 max_result_len: int = None,  # chars
                 do_debug: bool = False,
                 reverse_limit: int | None = None,
                 **kwargs):
        super().__init__(**kwargs)

        if search_engine_config is None:
            if api_keys["serper_api_key"]:
                # Serper serves both plain web/image search and reverse image search.
                search_engine_config = {"google": {}, "serper_lens": {}}
            else:
                logger.log("No Serper API key provided. Falling back to DuckDuckGo.")
                search_engine_config = {"duckduckgo": {}}

        # Add device to knowledge base kwargs
        if "averitec_kb" in search_engine_config:
            search_engine_config["averitec_kb"].update(dict(device=self.device))

        # Setup search APIs
        self.search_apis = {}
        for se, kwargs in search_engine_config.items():
            api_class = SEARCH_APIS[se]
            if kwargs is None:
                kwargs = {}
            api = api_class(**kwargs)
            self.search_apis[se] = api

        # Register available tools
        actions = []
        available_apis = self.search_apis.keys()
        if "wiki_dump" in available_apis:
            actions.append(WikiDumpLookup)
        if "google" in available_apis:
            actions += [WebSearch, ImageSearch]
        if "duckduckgo" in available_apis or "averitec_kb" in available_apis:
            actions.append(WebSearch)
        if "google_vision" in available_apis or "serper_lens" in available_apis:
            actions.append(ReverseSearch)
        self.actions = actions

        self.summarize = summarize
        self.max_searches = max_searches
        self.limit_per_search = limit_per_search
        self.reverse_limit = limit_per_search if reverse_limit is None else reverse_limit
        self.max_result_len = 6000 if max_result_len is None else max_result_len
        self.restrict_results_until_date = None

        self.debug = do_debug

        # Cut the result text, maintaining a little buffer for the summary prompt
        self.known_web_sources = set()

        self.reset()

    def _perform(self, action: Search) -> SearchResult:
        # Pick the strictest specified end date
        end_date = self.restrict_results_until_date
        if action.end_date is not None:
            if end_date is None or action.end_date < end_date:
                end_date = action.end_date

        if action.search_type == "reverse" and isinstance(action, ReverseSearch):
            query = ImageQuery(
                text="",  # later on we can fill this to have keyword-guided scraping
                image=action.image,
                search_type=action.search_type,
                limit=self.reverse_limit,
                start_date=action.start_date,
                end_date=end_date
            )
        else:
            query = TextQuery(
                text=action.query_string,
                search_type=action.search_type,
                limit=self.limit_per_search,
                start_date=action.start_date,
                end_date=end_date
            )

        return self.search(query)

    def search(self, query: Query) -> SearchResult:
        """Searches for evidence using the search APIs according to their precedence."""

        last_result = None
        attempts = []
        for search_engine in list(self.search_apis.values()):
            is_reverse_engine = isinstance(search_engine, (GoogleVisionAPI, SerperLensAPI))
            try:
                if isinstance(query, ImageQuery) and query.search_type == 'reverse' and is_reverse_engine:
                    search_result = search_engine.search(query)
                elif isinstance(query, TextQuery) and (
                        query.search_type == 'search' or query.search_type == 'images') and not is_reverse_engine:
                    search_result = search_engine.search(query)
                else:
                    continue
            except Exception as e:
                # One broken tool must not abort the run; record it and try the next one.
                emit("tool", "search", engine=search_engine.name, query=str(getattr(query, "text", "")),
                     sources=0, failed=True, reason=type(e).__name__)
                self.total_searches += 1
                self.failed_searches += 1
                self.stats[search_engine.name] = self.stats.get(search_engine.name, 0) + 1
                logger.warning(f"Search engine '{type(search_engine).__name__}' failed: {e}")
                last_result = SearchResult(sources=[], failed=True)
                attempts.append(attempt(last_result, search_engine.name))
                last_result.attempts = attempts
                continue

            self.total_searches += 1
            if getattr(search_result, "failed", False):
                self.failed_searches += 1
                logger.warning(f"Search engine '{type(search_engine).__name__}' failed: "
                               f"{getattr(search_result, 'host_error', 'unknown error')}")
            elif getattr(search_result, "skip_reason", None):
                self.skipped_searches += 1
                logger.warning(f"Search engine '{type(search_engine).__name__}' skipped: "
                               f"{search_result.skip_reason}")
            else:
                self.successful_searches += 1
            emit("tool", "search", engine=search_engine.name, query=str(getattr(query, "text", "")),
                 sources=len(getattr(search_result, "sources", []) or []),
                 failed=bool(getattr(search_result, "failed", False)),
                 skipped=bool(getattr(search_result, "skip_reason", None)))

            # Remove known websites from search result and apply limit
            search_result.sources = self._remove_known_web_sources(search_result.sources)[:query.limit]

            # Track search engine call
            self.stats[search_engine.name] += 1

            # Log search result info
            logger.log(f"Got {len(search_result.sources)} new web source(s):")
            for i, web_source in enumerate(search_result.sources):
                result_summary = f"\t{i + 1}."
                if web_source.date is not None:
                    result_summary += f" {web_source.date.strftime('%B %d, %Y')}"
                result_summary += f" {web_source.url}"
                logger.log(result_summary)

            # Modify the raw web source text to avoid jinja errors when used in prompt
            limit = self.reverse_limit if is_reverse_engine else self.limit_per_search
            search_result.sources = self._postprocess_results(search_result.sources)[:limit]
            attempts.append(attempt(search_result, search_engine.name))
            search_result.attempts = attempts

            # If there is at least one new web source in the result, we were successful
            if len(search_result.sources) > 0:
                self._register_web_sources(search_result.sources)
                return search_result
            last_result = search_result
        # Preserve skip/failure metadata even when no new sources survived.
        return last_result

    def _remove_known_web_sources(self, web_sources: list[WebSource]) -> list[WebSource]:
        """Removes already known websites from the list web_sources. A known URL is
        re-admitted when the earlier entry produced no usable content and the new
        candidate carries more text (e.g. a full page instead of a snippet)."""
        fresh = []
        for source in web_sources:
            known = self._known_by_url.get(source.url)
            if known is None:
                fresh.append(source)
            elif (not known.is_relevant() or getattr(known, "quality_low_weight", False)) and (
                    len(source.text or "") > len(known.text or "")):
                fresh.append(source)
        return fresh

    def _register_web_sources(self, web_sources: list[WebSource]):
        """Adds the provided list of results to the set of known results."""
        self.known_web_sources |= set(web_sources)
        for source in web_sources:
            self._known_by_url[source.url] = source

    def reset(self):
        """Removes all known web sources and resets the statistics."""
        self.known_web_sources = set()
        self._known_by_url = {}
        self.stats = {s.name: 0 for s in self.search_apis.values()}
        for engine in self.search_apis.values():
            if hasattr(engine, "exclusions"):
                engine.exclusions.clear()
        self.total_searches = 0
        self.failed_searches = 0
        self.successful_searches = 0
        self.skipped_searches = 0
        self._article_image_checks = 0

    def _postprocess_results(self, results: list[WebSource]) -> list[WebSource]:
        """Modifies the results text to avoid jinja errors when used in prompt."""
        for result in results:
            result.text = self.postprocess_result(result.text, result.query)
        return results

    def postprocess_result(self, result: str, query: Query, filter_relevant: bool = True):
        """Keep surrounding context and original order, including corrections."""
        if result.lstrip().startswith("%PDF-"):
            return ""
        result = re.sub(r"\{\{[^{}\n]*}}", "", result[:48_000])
        result = re.sub(r"([^\w\s])\1{80,}", " ", result)
        budget = self.max_result_len
        if len(result) <= budget or budget < 1000:
            return result[:budget]
        # Rank fixed windows, not isolated sentences. Keep the lead and
        # nearby context, especially if a source corrects its initial account.
        words = set(re.findall(r"\w{3,}", (getattr(query, "text", "") or "").lower())) if filter_relevant else set()
        blocks = [result[i:i+750] for i in range(0, len(result), 750)]
        def score(i):
            text = blocks[i].lower()
            return (sum(word in text for word in words)
                    + 2 * bool(re.search(r"\b(?:correction|clarification|caption|photograph|photographer|"
                                         r"provided by|press release|according to|reported by)\b|"
                                         r"稿件来源|来源[：:]|据.{1,25}报道|记者采访|转载自", text)))
        ranked = sorted(range(1, len(blocks)), key=score, reverse=True)
        selected = {0, *ranked[:max(1, budget // 750 - 1)]}
        return "".join(("\n[…]\n" if i and i-1 not in selected else "") + blocks[i]
                       for i in sorted(selected))[:budget]

    def _summarize(self, result: SearchResult, **kwargs) -> Optional[MultimediaSnippet]:
        if not result:
            return None
        summaries, background = [], []
        doc = kwargs.get("doc")
        inputs = doc.claim.images if doc else []
        for index, source in enumerate(result.sources, 1):
            if isinstance(result, ReverseSearchResult) and not source.image_comparison:
                source.image_comparison = {"status": "unverified"}
            elif getattr(source.query, "search_type", None) == "search" and getattr(source, "article_photos", ()):
                # The same text query can be used for many different claims.
                source.image_comparison = None
                source.compared_input = None
                if len(inputs) == 1 and self._article_image_checks < 6:
                    source.image_comparison = compare_article_photos(inputs[0], source.article_photos)
                    source.compared_input = inputs[0].reference
                    self._article_image_checks += 1
            elif getattr(source.query, "search_type", None) == "images" and inputs:
                source.image_comparison = {"status": "unverified"}
                candidates = source.images
                if len(inputs) == len(candidates) == 1 and getattr(source, "candidate_url", None):
                    try:
                        data = candidates[0].path_to_file.read_bytes()
                        source.image_comparison = compare_photo(
                            inputs[0].path_to_file, data, "preview", source.candidate_url)
                        source.compared_input = inputs[0].reference
                    except OSError:
                        pass  # The article remains usable without the preview.
            self._summarize_single_web_source(source)
            useful = source.is_relevant()
            emit("tool", "source", index=index, total=len(result.sources),
                 url=source.url, title=source.title, summary=str(source.summary) if useful else None,
                 image_comparison=source.image_comparison)
            if useful:
                entry = getattr(source, "quality_entry_id", None)
                number = f"[{entry}] " if entry else ""
                if getattr(source, "quality_low_weight", False):
                    background.append(number + "[低权重参考 / Text for context only. Assess measured image overlap separately.] "
                                      + str(source))
                else:
                    summaries.append(number + str(source))
        # Keep each URL paired with its own account, including contradictory accounts.
        return MultimediaSnippet("\n\n".join(summaries + background)) if summaries or background else None

    def _summarize_single_web_source(self, web_source: WebSource):
        prompt = SummarizeResultPrompt(web_source)

        try:
            summary = self.llm.generate(prompt, max_attempts=3)
            if not summary:
                summary = "NONE"
        except ModelServiceError:
            raise
        except APIError as e:
            logger.log(orange(f"APIError: {e} - Skipping the summary for {web_source.url}."))
            logger.log(orange(f"Used prompt:\n{str(prompt)}"))
            summary = "NONE"
        except TemplateSyntaxError as e:
            logger.log(orange(f"TemplateSyntaxError: {e} - Skipping the summary for {web_source.url}."))
            summary = "NONE"
        except ValueError as e:
            logger.log(orange(f"ValueError: {e} - Skipping the summary for {web_source.url}."))
            summary = "NONE"
        except Exception as e:
            logger.log(orange(f"Error while summarizing! {e} - Skipping the summary for {web_source.url}."))
            summary = "NONE"

        # Only the downloader can supply an image. The model sees one source
        # and cannot introduce IDs belonging to the claim or another source.
        summary, _ = clean_prose(read_profile(web_source, summary))
        if (not summary or summary.upper() == "NONE") and (web_source.image_comparison or {}).get(
                "status") in {"aligned", "pixel_equal"}:
            summary = "无可用文字摘要，仅记录候选图的比对结果。"
        if summary and summary.upper() != "NONE":
            images = [image for image in web_source.images if image.path_to_file.is_file()]
            note = comparison_note(web_source.image_comparison)
            caption = (web_source.image_comparison or {}).get("figure_caption")
            if caption:
                note += "\n该候选图所在 figure 的原图注（网页自述） · " + caption
            web_source.summary = MultimediaSnippet([summary, *images, "\n" + note if note else ""])
        else:
            web_source.summary = MultimediaSnippet("NONE")

        if web_source.is_relevant():
            logger.log("Useful result: " + gray(str(web_source)))

    def get_stats(self) -> dict[str, Any]:
        return {
            "Search engine calls": self.stats,
            "Filtered sources": [item for engine in self.search_apis.values()
                                 for item in getattr(engine, "exclusions", [])],
            "Total searches": self.total_searches,
            "Failed searches": self.failed_searches,
            "Skipped searches": self.skipped_searches,
            "Successful searches": self.successful_searches,
        }

    def set_date_restriction(self, until: date):
        self.restrict_results_until_date = until
