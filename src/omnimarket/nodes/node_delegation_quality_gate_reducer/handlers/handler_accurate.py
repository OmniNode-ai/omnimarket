# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disclaimers of an answer about itself, read for the ``accurate`` check.

The phrase list and the check moved here from ``handler_quality_gate`` with
OMN-18925, which made a phrase count only when it speaks about the answer.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_accuracy_disclaimer import (
    ModelAccuracyDisclaimer,
    ModelAccuracyDisclaimerRequest,
    ModelAccuracyDisclaimerResult,
)

_ACCURACY_UNCERTAINTY_PHRASES: tuple[str, ...] = (
    "cannot verify",
    "can't verify",
    "unable to verify",
    "could not verify",
    "couldn't verify",
    "not verified",
    "unverified",
    "not sure",
    "i don't know",
    "i do not know",
    "may be inaccurate",
    "might be inaccurate",
    "could be inaccurate",
    "without evidence",
)

# OMN-20489: a summary of a scan report, a CI log or a changelog reports the word
# "unverified" as a fact ("0 unverified secrets", `score_unverified_because`), so
# the bare word is not the summary disclaiming its own accuracy. Three of the
# 120 calibration answers were vetoed on it. Every other phrase, which does say
# the writer cannot vouch for the text, stays, and so does the `(unverified)`
# marker exemption. Scoped to the summarization class by the check name
# `accurate_summary`; `accurate` keeps the full list for every other class.
_SUMMARY_ACCURACY_UNCERTAINTY_PHRASES: tuple[str, ...] = tuple(
    phrase for phrase in _ACCURACY_UNCERTAINTY_PHRASES if phrase != "unverified"
)

# OMN-18925 AC61: a phrase above is a disclaimer only when it speaks about the
# answer. "The second host is not verified" reports the state of the thing
# described; "I could not verify this" and "this answer is unverified" do not.
_UNCHECKED_STATE_PHRASES: frozenset[str] = frozenset({"not verified", "unverified"})
_INACCURACY_HEDGE_PHRASES: frozenset[str] = frozenset(
    {"may be inaccurate", "might be inaccurate", "could be inaccurate"}
)
_FIRST_PERSON_PHRASES: frozenset[str] = frozenset({"i don't know", "i do not know"})

# Words that may stand between the thing spoken about and the phrase.
_DISCLAIMER_CONNECTORS = (
    r"(?:\s+(?:is|am|are|was|were|be|been|being|has|have|had|may|might|can|could|"
    r"will|would|should|do|does|did|remains?|still|currently|yet|also|as|"
    r"entirely|completely|largely|partly|partially|mostly|all|only|just|simply|"
    r"really|quite|therefore|so far))*\s*$"
)
_ANSWER_NOUNS = (
    r"(?:answer|response|reply|summary|report|document|draft|analysis|text|"
    r"information|assessment|explanation|overview|content|output|figures|numbers|"
    r"details|claims|statements|results|values|facts|findings|conclusions|list|"
    r"table|section)"
)
_WRITER_SUBJECT = r"\b(?:i|we)(?:'m|'ve|'re|'d|'ll)?"
_ANSWER_SUBJECT = (
    # "this is", "these are", "the following is": a bare demonstrative.
    r"(?:(?:^|[,:(\u2013\u2014]|\b(?:and|but|so|that|treat|consider)\s|"
    r"\b(?:all|some|much|most|none)\s+of\s)\s*"
    r"(?:this|these|the above|the following|everything above)"
    # "this answer", "these figures", "the response", "my own count".
    r"|\b(?:this|these|the above|the following)\s+(?:\w+\s+)?"
    + _ANSWER_NOUNS
    + r"(?:\s+(?:above|below|here|provided))?"
    # "the information provided", "the figures above".
    r"|\b" + _ANSWER_NOUNS + r"\s+(?:above|below|here|provided)"
    r"|\bthe\s+(?:answer|response|reply|summary)(?:\s+(?:above|below))?"
    r"|\bmy(?:\s+\w+){1,3})"
)
_SELF_SUBJECT_RE = re.compile(
    f"(?:{_WRITER_SUBJECT}|{_ANSWER_SUBJECT}){_DISCLAIMER_CONNECTORS}"
)
# A hedge ("may be inaccurate") on "the figures" is a hedge on what was answered.
_HEDGED_SUBJECT_RE = re.compile(
    r"\bthe\s+(?:numbers|figures|details|information)" + _DISCLAIMER_CONNECTORS
)
# Text before a phrase that names no subject at all: "Unverified.", "Note: ...".
_NO_SUBJECT = (
    r"^(?:[\s>*_\u2022(\[\"'`-]|\d+[.)]\s)*"
    r"(?:(?:note|caveat|disclaimer|warning|important|caution)\s*[:\u2013\u2014-]\s*)?"
)
_NO_SUBJECT_RE = re.compile(
    _NO_SUBJECT + r"(?:(?:please\s+)?note(?:\s+that)?\s+|"
    r"(?:also|still|currently|however|but|and|so|overall|otherwise)\b[,\s]*)*"
    r"[\s*_]*$"
)
# A sentence that opens on the writer or the answer, so a later "and is
# unverified" inherits that subject.
_SELF_OPENING_RE = re.compile(
    _NO_SUBJECT
    # "Not sure and cannot verify": the omitted writer is shared.
    + r"(?:(?:not sure|cannot verify|can't verify|unable to verify|could not verify|"
    r"couldn't verify)\b|"
    + r"(?:i|we)\b|(?:this|these)\s+(?:is|are|was|were|has|have|may|"
    r"might|can|could)\b|(?:this|these)\s+" + _ANSWER_NOUNS + r"\b)"
)
_SHARED_SUBJECT_RE = re.compile(r"\b(?:and|but|yet)" + _DISCLAIMER_CONNECTORS)
# A bare state word that ends its clause; "unverified secrets" describes a thing.
_BARE_STATE_END_RE = re.compile(
    r"^[*_\"'`)\]]*\s*(?:$|[.,;!?\u2013\u2014]|-\s|"
    r"(?:against|by|with|from|in|on|yet|independently|directly)\b)"
)
# The answer says what it could not do in its own run.
_RUN_LIMIT_RE = re.compile(
    r"(?:could not|couldn't|cannot|can't) be "
    r"(?:read|checked|opened|run|accessed|confirmed|verified) in this session"
)
# The phrase is tied to the run that wrote the answer.
_WRITERS_RUN_RE = re.compile(
    r"^[*_\"'`)\]]*\s+(?:here|by me|in this (?:session|run|response|answer))\b"
)
_FIRST_PERSON_RE = re.compile(
    r"(?<![\w'/.-])(?:i|i'm|i've|my|myself|me)(?![\w'/-]|\.\w)"
)
_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?;][*_\"'`)\]]*(?=\s)|\n")


def _speaks_about_the_answer(lowered: str, phrase: str, start: int) -> bool:
    """Whether the disclaimer ``phrase`` at ``start`` is about the answer itself.

    True when its subject is the writer or the answer, when the sentence names
    no subject at all, or when the phrase is tied to the writer's own run. A
    phrase whose sentence names another subject reports a fact about it.
    """
    if phrase in _FIRST_PERSON_PHRASES:
        return True
    end = start + len(phrase)
    left, right = 0, len(lowered)
    for boundary in _SENTENCE_BOUNDARY_RE.finditer(lowered):
        if boundary.end() <= start:
            left = boundary.end()
        elif boundary.start() >= end:
            right = boundary.start()
            break
    before = lowered[left:start].lstrip().replace("*", "").replace("`", "")
    after = lowered[end:right]
    paragraph_end = lowered.find("\n\n", end)
    paragraph = lowered[
        max(lowered.rfind("\n\n", 0, start), 0) : (
            len(lowered) if paragraph_end == -1 else paragraph_end
        )
    ]
    if _WRITERS_RUN_RE.search(after) or _RUN_LIMIT_RE.search(paragraph):
        return True
    if _SELF_SUBJECT_RE.search(before):
        return True
    if _SHARED_SUBJECT_RE.search(before) and _SELF_OPENING_RE.search(before):
        return True
    hedged = phrase in _INACCURACY_HEDGE_PHRASES or phrase == "without evidence"
    if hedged and (
        _HEDGED_SUBJECT_RE.search(before) or _FIRST_PERSON_RE.search(before)
    ):
        return True
    if phrase == "without evidence" or not _NO_SUBJECT_RE.search(before):
        return False
    return phrase not in _UNCHECKED_STATE_PHRASES or bool(
        _BARE_STATE_END_RE.search(after)
    )


def _is_gate_marker(lowered: str, start: int, end: int) -> bool:
    """Whether the phrase at ``[start, end)`` is the parenthesised marker ``(unverified)``.

    OMN-19432. The ``claims_grounded`` directive tells the model "if a state is
    essential and not given, write (unverified) right after it", and the
    grounding checks treat that marker as the sanctioned way to flag one. An
    answer that followed the directive was vetoed here for the same word, so
    the gate refused an answer for obeying the gate. Only the exact bracketed
    form counts; a bare "unverified" in prose is still the answer's own.
    """
    return start > 0 and lowered[start - 1] == "(" and lowered[end : end + 1] == ")"


class HandlerAccurate:
    """Find where an answer disclaims itself; a report about its subject is not one."""

    def handle(
        self, request: ModelAccuracyDisclaimerRequest
    ) -> ModelAccuracyDisclaimerResult:
        """Every occurrence of a listed phrase that speaks about the answer."""
        # One character for one character, so offsets still index the answer.
        lowered = request.content.lower().replace("\u2019", "'")
        phrases = (
            _SUMMARY_ACCURACY_UNCERTAINTY_PHRASES
            if request.summary
            else _ACCURACY_UNCERTAINTY_PHRASES
        )
        found: list[ModelAccuracyDisclaimer] = []
        for phrase in phrases:
            start = lowered.find(phrase)
            while start != -1:
                if not _is_gate_marker(
                    lowered, start, start + len(phrase)
                ) and _speaks_about_the_answer(lowered, phrase, start):
                    found.append(ModelAccuracyDisclaimer(phrase=phrase, offset=start))
                start = lowered.find(phrase, start + len(phrase))
        return ModelAccuracyDisclaimerResult(disclaimers=tuple(found))


__all__ = ["HandlerAccurate"]
