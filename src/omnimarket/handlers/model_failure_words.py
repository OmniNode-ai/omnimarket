# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed model test said in plain words: what failed and the fix (OMN-26620 AC51).

The recorded reason stays as ``onex delegate`` wrote it; routing, ``--json`` and
``--verbose`` read that. Only the printed line is translated here. A reason that
carries none of delegation's own words (a provider's message, say) is shown as it
is.
"""

from __future__ import annotations

import re

#: Words only delegation's internals use. A reason carrying one is translated.
_INTERNAL = re.compile(
    r"returned_to_caller|do the task in this session|backend|tenant|\brung\b"
    r"|\b[a-z]+(?:_[a-z]+)+:|\bOMN-\d+"
)
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("key", re.compile(r"credential_rejected|AUTH_FAILED|HTTP 40[13]|\b401\b")),
    (
        "model",
        re.compile(r"model_attribution_mismatch|served ids|model_not_found|HTTP 404"),
    ),
    (
        "silent",
        re.compile(
            r"health probe|no_rung_reachable|Connect(?:ion)?(?: refused|Error)"
            r"|no answer within|timed out|Timeout",
        ),
    ),
    ("quality", re.compile(r"quality")),
    ("busy", re.compile(r"HTTP 429|rate_limited|throttl|quota")),
)


def plain_failure(
    reason: str | None,
    *,
    label: str,
    local: bool,
    endpoint: str | None = None,
    headline: bool = False,
    then: str = "",
    app: bool = False,
) -> str:
    """What failed and what to do about it, for ``label``'s test.

    ``headline`` says a silent model in AC51's sentence, "No model answered:
    ... Check ..., then ``then``." ``app`` words the fix without a terminal
    command or flag, for the onex app's pages.
    """
    raw = " ".join((reason or "").split())
    if not _INTERNAL.search(raw):
        return raw or "the test did not pass"
    kind = next((name for name, found in _KINDS if found.search(raw)), "other")
    url = (endpoint or "").removesuffix("/v1/chat/completions")
    who = (
        (f"the local model at {url}" if url else "the local model") if local else label
    )
    if kind == "key":
        fix = (
            f"If it needs one, add it{'' if app else ' with --key'}"
            if local
            else "Check the key and add it again"
        )
        return f"{who} refused the key. {fix}"
    if kind == "model":
        fix = "Pick one it does" if app else "Name one it does with --model"
        return f"{who} does not offer this model. {fix}"
    if kind == "silent":
        check = "it is running" if local else "your network and the provider's status"
        if not headline:
            return f"{who} did not respond. Check {check}"
        after = f", then {then}" if then else ""
        return f"No model answered: {who} did not respond. Check {check}{after}."
    if kind == "quality":
        return f"{who} answered, but not with what the test asked. Try another model"
    if kind == "busy":
        return f"{who} is busy (throttled). Try again shortly"
    if app:
        return f"{who} did not pass the test. Check it, then add it again"
    return f"{who} did not pass the test. Run onex models test --verbose to see why"


__all__: list[str] = ["plain_failure"]
