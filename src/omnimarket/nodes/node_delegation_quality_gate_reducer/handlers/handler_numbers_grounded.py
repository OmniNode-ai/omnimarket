# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``numbers_grounded`` check of the delegation quality gate (OMN-19529).

It moved here from ``handler_quality_gate`` with OMN-28676, which lets the check
also read the files the model was shown.
"""

from __future__ import annotations

import re

from omnimarket.delegation.content_grounding import (
    evaluate_numeric_grounding,
    resolve_numeric_grounding_policy,
)
from omnimarket.delegation.identifier_grounding import (
    answer_segment,
    resolve_identifier_grounding_policy,
)
from omnimarket.handlers.counted_items import _counted_noun, _is_one, _singular
from omnimarket.inference.request_instruction import instruction_text
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.grounding_checks import (
    UNGROUNDED_PREFIX,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_identifier_grounding import (
    ModelUngroundedIdentifier,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_numeric_grounding import (
    ModelNumericGroundingPolicy,
    ModelUngroundedNumber,
)


class HandlerNumbersGrounded:
    """Refuse a number that neither the request nor a file that was read holds."""

    def handle(
        self,
        content: str,
        grounding_source: str | None,
        *,
        files_read: tuple[str, ...] = (),
    ) -> tuple[str | None, bool, tuple[ModelUngroundedIdentifier, ...]]:
        """Run the contract-declared number-grounding check (OMN-19529).

        Returns ``(failure_reason_or_None, evaluated, ungrounded)``. The ungrounded
        numbers are carried as ``ModelUngroundedIdentifier`` rows of class
        ``number`` so they reach the result's existing ``ungrounded_identifiers``
        field -- no new wire key -- rendered ``number:9 (Nine)``.

        ``files_read`` is the text of each file the model was shown (OMN-28676).
        Its numbers count as given too. It decides nothing else: whether the
        check runs, and which counts of a list are honest, is read from
        ``grounding_source`` alone, so a file can turn a refusal into a pass and
        never the reverse. In a file, ``30_000`` is also read as ``30000``, and a
        comma joins digits only in the thousands form, as in ``31,000``.
        """
        policy = resolve_numeric_grounding_policy()
        joined = tuple(
            re.sub(policy.file_grouped_pattern, lambda m: m[0].replace("_", ""), text)
            for text in files_read
        )
        thousands_or_comma = rf"({policy.file_thousands_pattern})|,"
        verdict = evaluate_numeric_grounding(
            content=content,
            grounding_source=grounding_source,
            policy=policy,
            files_read=tuple(
                re.sub(thousands_or_comma, lambda m: m[1] or ", ", text)
                for text in files_read + joined
            ),
        )
        if not verdict.evaluated:
            return None, False, ()
        # OMN-18925: a count of the input's own headings is given, too.
        ungrounded = tuple(
            item
            for item in verdict.ungrounded
            if not self._headings_prove(content, grounding_source or "", item, policy)
        )
        rows = tuple(
            ModelUngroundedIdentifier(
                class_name="number",
                identifier=item.rendered(),
                looked_up_as=item.value,
            )
            for item in ungrounded
        )
        if not rows:
            return None, True, ()
        rendered = ", ".join(item.rendered() for item in ungrounded)
        reason = (
            f"{UNGROUNDED_PREFIX}: {len(rows)} number(s) stated by the response "
            f"occur nowhere in the grounding source and are not marked unverified: "
            f"{rendered}"
        )
        return reason, True, rows

    def _headings_prove(
        self,
        content: str,
        source: str,
        number: ModelUngroundedNumber,
        policy: ModelNumericGroundingPolicy,
    ) -> bool:
        """Whether the input's headings prove every use of ``number``.

        Each place the answer states the number counts exactly that many of
        what the headings at one level hold. A request that forbids a derived
        number is obeyed.
        """
        counted = policy.counted_items
        value = int(number.value) if number.value.isdigit() else 0
        if not counted.min_items <= value <= counted.max_items:
            return False
        request = instruction_text(
            re.sub(counted.headings.material_block_pattern, " ", source)
        )
        if any(
            re.search(pattern, request, re.IGNORECASE)
            for pattern in counted.request_forbids_patterns
        ):
            return False
        titles = self._section_titles(source, policy)
        segmented = answer_segment(
            content,
            terminator=resolve_identifier_grounding_policy().answer_segment.stray_trace_terminator,
        )
        for pattern in policy.excluded_answer_spans:
            segmented = re.sub(pattern, " ", segmented, flags=re.DOTALL)
        words = [word for word, held in policy.number_words.items() if held == value]
        forms = "|".join(map(re.escape, (number.as_written, str(value), *words)))
        uses = list(
            re.finditer(
                rf"(?<![\w.#/:-])(?:{forms})(?!\w|\.\d)", segmented, re.IGNORECASE
            )
        )
        return bool(uses) and all(
            self._counts_headings(segmented, use.end(), value, titles, policy)
            for use in uses
        )

    def _section_titles(
        self, source: str, policy: ModelNumericGroundingPolicy
    ) -> list[str]:
        """The titles at the shallowest heading level that has enough of them.

        A lone title above the sections is skipped, and so is a "#" comment in
        a fenced code block.
        """
        headings = policy.counted_items.headings
        by_level: dict[int, list[str]] = {}
        for match in re.finditer(
            headings.heading_pattern,
            re.sub(headings.fence_pattern, "", source),
            flags=re.MULTILINE,
        ):
            by_level.setdefault(len(match["marks"]), []).append(match["title"])
        for level in sorted(by_level):
            if len(by_level[level]) >= policy.counted_items.min_items:
                return by_level[level]
        return []

    def _counts_headings(
        self,
        answer: str,
        end: int,
        value: int,
        titles: list[str],
        policy: ModelNumericGroundingPolicy,
    ) -> bool:
        """Whether the number ending at ``end`` counts ``value`` of the ``titles``.

        The counted noun is a word for a heading, or every title names it, or it
        wraps the one word between the number and itself and every title names
        that word ("handler modules"). A longer or altered modifier names
        another kind ("billing handler modules", "non-handler modules").
        """
        counted = policy.counted_items
        noun = _counted_noun(answer, end, counted)
        if noun is None:
            return False
        if noun in counted.headings.nouns:
            return len(titles) == value
        names = [noun]
        if noun in counted.headings.wrapper_nouns:
            tokens = answer[end:].split()[:2]
            if len(tokens) == 2:
                wrapper = re.search(r"[^\W\d_]+", tokens[1])
                kind = re.match(counted.headings.kind_pattern, tokens[0])
                if wrapper and kind and _singular(wrapper[0]) == noun:
                    word = kind["kind"]
                    names.append(_singular(word) or word.lower())
        return any(self._things_named(titles, name, policy) == value for name in names)

    def _things_named(
        self, titles: list[str], name: str, policy: ModelNumericGroundingPolicy
    ) -> int:
        """How many things called ``name`` the titles hold; 0 unless all name it.

        A title names a noun as its label ("handler_x", "Phase 4") or as its
        last word. Titles labelled with the noun and one number are one thing.
        """
        label = re.compile(policy.counted_items.headings.label_pattern, re.IGNORECASE)
        things: set[str | int] = set()
        for position, title in enumerate(titles):
            match = label.match(title)
            labelled = match["noun"].lower() if match else ""
            if match and name in (labelled, _singular(labelled)):
                number = match["number"]
                things.add(number.lower() if number else position)
            elif _is_one(title, name):
                things.add(position)
            else:
                return 0
        return len(things)


__all__ = ["HandlerNumbersGrounded"]
