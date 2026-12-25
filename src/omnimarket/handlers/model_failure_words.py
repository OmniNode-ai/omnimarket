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

#: How a try says that it ended before its model was asked (OMN-26620 AC188).
NOT_ASKED = (
    "failed health probe",  # its server did not answer
    "credential_absent",  # the key it needs is missing
    "model_attribution_mismatch",  # its server does not have the model
    "BYOK_MODEL_NOT_CHOSEN",  # its key has no model
    "BYOK_NO_PREFERRED_MODEL",  # its key has no model that onex uses
    "no request was sent",  # its key's models could not be read
    "declared grounding budget",  # the task is larger than it may take
)
#: Words only delegation's internals use. A reason carrying one is translated.
_INTERNAL = re.compile(
    r"returned_to_caller|do the task in this session|backend|tenant|\brung\b"
    r"|\b[a-z]+(?:_[a-z]+)+:|\bOMN-\d+"
    # A23 fixer f17, item 1: a typed class in capitals and an HTTP status (the coded
    # refusal machine channels carry, "PROVIDER_BILLING (HTTP 402): ...").
    r"|\b[A-Z]{2,}(?:_[A-Z]+)+ \((?:HTTP \d{3}|no status)|\bHTTP \d{3}\b"
)
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("billing", re.compile(r"PROVIDER_BILLING")),
    ("account", re.compile(r"PROVIDER_ACCOUNT_REFUSED")),
    (
        "key",
        re.compile(
            r"credential_rejected|key_rejected|AUTH_FAILED|provider_auth_failed"
            r"|HTTP 40[13]|\b401\b"
        ),
    ),
    (
        "model",
        re.compile(
            r"model_attribution_mismatch|served ids|model_not_found|MODEL_NOT_FOUND|HTTP 404"
        ),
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
    # OMN-26620 Amendment 23 fixer f10, item 2: the test's own typed causes.
    ("provider_error", re.compile(r"\bprovider_error:")),
    ("unreadable", re.compile(r"\bunreadable_answer:")),
    ("empty", re.compile(r"\bempty_answer:")),
    ("unreachable", re.compile(r"\bunreachable_server:")),
)
_WITHIN = re.compile(r"no answer within (\d+) ?s")
_NO_CREDIT = re.compile(
    r"insufficient_quota|insufficient[ _]credits?|no credit|payment required|\b402\b"
)
_REACH = re.compile(r"could not reach (\S+)")


def plain_failure(
    reason: str | None,
    *,
    label: str,
    local: bool,
    endpoint: str | None = None,
    headline: bool = False,
    then: str = "",
    app: bool = False,
    saved: bool = True,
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
    if not saved and not local and kind == "key":
        # OMN-26620 Amendment 23 item 4: nothing was kept, so the line names the cause
        # and the closing sentence (nothing_saved_words) says what to do.
        return f"{who} refused this key."
    if not saved and not local and (said := _unsaved_cause(kind, raw, who)):
        return said
    if kind == "key":
        fix = (
            # OMN-27629: a Local Provider takes no key (there is no --key), so a
            # server that wants one is added as OpenAI-compatible instead.
            (
                "A Local Provider takes no key: add a server that needs one as "
                + (
                    "OpenAI-Compatible"
                    if app
                    else "onex models add openai_compatible --url <address>"
                )
            )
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
    if kind == "billing":
        return f"{who} says this account has no credit. Add credit with the provider"
    if kind == "account":
        return f"{who} refused this account. Check the account with the provider"
    if kind == "quality":
        return f"{who} answered, but not with what the test asked. Try another model"
    if kind == "busy":
        return f"{who} is busy (throttled). Try again shortly"
    if app:
        return f"{who} did not pass the test. Check it, then add it again"
    if not saved:
        return f"{who} did not pass the test."
    return f"{who} did not pass the test. Run onex models test --verbose to see why"


def _unsaved_cause(kind: str, raw: str, who: str) -> str | None:
    """The cause of a failed add, in plain words (OMN-26620 A23 fixer f10, item 2).

    Nothing was kept, so only the cause is said; the closing sentence
    (``nothing_saved_words``) says what to do.
    """
    if kind == "billing" or (kind == "busy" and _NO_CREDIT.search(raw)):
        return f"{who} says this account has no credit."
    if kind == "account":
        return f"{who} refused this account."
    if kind == "busy":
        return f"{who} is limiting requests right now (rate limited)."
    if kind == "provider_error":
        return f"{who} had an error on its side."
    if kind == "unreadable":
        return f"{who} sent an answer onex could not read."
    if kind == "empty":
        return "the model answered with nothing."
    if kind == "unreachable":
        found = _REACH.search(raw)
        where = found.group(1) if found else who
        return f"onex could not reach {where}."
    if kind == "silent" and (within := _WITHIN.search(raw)):
        return f"{who} did not answer within {within.group(1)} s."
    return None


__all__: list[str] = ["plain_failure"]
