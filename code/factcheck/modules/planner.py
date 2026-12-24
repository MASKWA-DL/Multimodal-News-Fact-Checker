import re
from typing import Collection

import pyparsing as pp

from factcheck.common.action import (Action)
from factcheck.tools import IMAGE_ACTIONS, ReverseSearch
from factcheck.tools.search.common import ImageSearch, WebSearch
from factcheck.common import logger, Report, Model
from factcheck.prompts.prompts import PlanPrompt
from factcheck.utils.image_evidence import clean_report_text


class Planner:
    """Chooses the next actions to perform based on the current knowledge as contained
    in the FC document."""

    def __init__(self,
                 valid_actions: Collection[type[Action]],
                 llm: Model,
                 extra_rules: str):
        self.valid_actions = valid_actions
        self.llm = llm
        self.max_attempts = 5
        self.extra_rules = extra_rules

    def get_available_actions(self, doc: Report):
        available_actions = []
        completed_actions = set(type(a) for a in doc.get_all_actions())

        if doc.claim.has_image():  # TODO: enable multiple image actions for multiple images
            available_actions += [a for a in IMAGE_ACTIONS if a not in completed_actions]

        # TODO: finish this method

        return available_actions

    def plan_next_actions(self, doc: Report, all_actions=False) -> (list[Action], str):
        # TODO: include image in planning
        performed_actions = doc.get_all_actions()
        images = doc.claim.images
        new_valid_actions = []

        # Check if actions have been performed before adding them to valid actions
        for action_class in self.valid_actions:
            if action_class is ReverseSearch and not images:
                continue
            is_performed = False
            for action in performed_actions:
                if isinstance(action, action_class):
                    is_performed = True
                    break

            if not action_class.is_limited or (action_class.is_limited and not is_performed):  # FIXME
                new_valid_actions.append(action_class)
            else:
                logger.log(f"INFO: Dropping action '{action_class.name}' as it was already performed.")

        #self.valid_actions = new_valid_actions
        prompt = PlanPrompt(doc, new_valid_actions, self.extra_rules, all_actions)
        n_attempts = 0

        while n_attempts < self.max_attempts:
            n_attempts += 1

            response = self.llm.generate(prompt)
            if response is None:
                logger.warning("No new actions were found.")
                return [], ""

            actions = response["actions"]
            reasoning, _ = clean_report_text(response["reasoning"], doc)

            # Filter out actions that have been performed before
            # A single-photo claim should receive a provenance check before
            # deciding. Use only the supplied photo, even if the model names
            # an image from a previous result. Lens enforces hosting consent.
            filtered = []
            if len(images) == 1 and ReverseSearch in new_valid_actions:
                filtered.append(ReverseSearch(images[0].reference))
            for action in actions:
                if type(action) not in new_valid_actions or action in performed_actions:
                    continue
                if isinstance(action, ReverseSearch) and (
                        any(isinstance(a, ReverseSearch) for a in filtered)
                        or action.image.reference not in {image.reference for image in images}):
                    continue
                if action not in filtered:
                    filtered.append(action)
            # When further searches still target an unlinked photo, try a
            # visual query once instead of repeating only web searches.
            last = doc.rounds[-1] if doc.rounds else {}
            if (len(images) == 1 and ImageSearch in new_valid_actions
                    and (last.get("feedback") or {}).get("reason") == "insufficient"
                    and (last.get("grounding") or {}).get("link") == "missing"
                    and not any(isinstance(a, ImageSearch) for a in performed_actions + filtered)):
                suggestion = (last["feedback"].get("next_search") or "").strip().strip('"')
                if (4 <= len(suggestion) <= 140 and not re.search(r"https?://|[<>\r\n]", suggestion, re.I)
                        and any(isinstance(a, WebSearch) for a in filtered)):
                    # Keep the first text search for the factual record.
                    filtered.append(ImageSearch(f'"{suggestion}"'))
            actions = filtered

            if len(actions) > 0:
                return actions, reasoning
            else:
                logger.warning("No new valid actions were found in the plan.")
                return [], ""


def _process_answer(answer: str) -> str:
    reasoning = answer.split("NEXT_ACTIONS:")[0].strip()
    return reasoning.replace("REASONING:", "").strip()


def _extract_arguments(arguments_str: str) -> list[str]:
    """Separates the arguments_str at all commas that are not enclosed by quotes."""
    ppc = pp.pyparsing_common

    # Setup parser which separates at each comma not enclosed by a quote
    csl = ppc.comma_separated_list()

    # Parse the string using the created parser
    parsed = csl.parse_string(arguments_str)

    # Remove whitespaces and split into arguments list
    return [str.strip(value) for value in parsed]
