# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed task in the onex TUI said as one plain sentence: the cause and the fix.

OMN-26620 Amendment 23 item 1 (AC113). The causes follow the onex CLI's own
mapping (omnibase_infra handlers/delegate_plain_failure.py) and the Providers
page's recorded test causes (cli_config_page._cause); the fixes name the onex TUI's
own places. The provider's text and delegation's internal codes never reach the
screen: the caller writes the raw text to the log.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from omnimarket.handlers.task_context import STAYS
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import _cause

__all__ = ["task_failure", "task_too_long"]

Say = Callable[..., str]

# The onex CLI's own words for the same causes (delegate_plain_failure.py).
_NO_MODEL = re.compile(r"no local model is declared|no_provider_key|no model is")
#: The person's rule left no model, "local" or "free" (OMN-26620 AC220).
_RULE = re.compile(r"model_scope_leaves_no_model: your rule is (local|free)")
_EMPTY = re.compile(r"^empty_response|returned no answer")
_QUALITY = re.compile(r"quality")
_UNREACHED = re.compile(
    r"health probe|no_rung_reachable|connection refused|connecterror|connect error"
)
# Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f1, item 3): a server error is
# the provider's, and an onex fault is not any model's.
_SERVER = re.compile(
    r"\bhttp 5\d\d\b|'5\d\d [a-z ]+'|\bstatus(?:_code)?[ =:]+5\d\d\b"
    r"|error code: 5\d\d\b|internal server error|bad gateway|service unavailable"
)
_ONEX_FAULT = re.compile(r"^unhandled_error|traceback \(most recent call last\)")
_EVERY = re.compile(r"every_rung_failed|every model failed")

#: A recorded test cause (cli_config_page) -> (why words, fix words).
_BY_CAUSE = {
    "key": ("config_why_key", "task_fix_key"),
    "credit": ("task_why_credit", "task_fix_credit"),
    "busy": ("config_why_busy", "task_fix_busy"),
    "slow": ("task_why_slow", "task_fix_slow"),
    "unreached": ("task_why_unreached", "task_fix_test"),
    "missing": ("task_why_missing", "task_fix_models"),
    "refused": ("config_why_refused", "task_fix_test"),
}


def no_model_set_up(raw: str) -> bool:
    """Whether the CLI refused the task because there is no model to send it to."""
    return _NO_MODEL.search(" ".join(raw.split()).lower()) is not None


def task_too_long(say: Say, *, follows: bool) -> str:
    """The one sentence for a task that every model's own limit kept back."""
    if follows:
        why, fix = say("task_why_too_long_along"), say("task_fix_too_long_along")
    else:
        why, fix = say("task_why_too_long"), say("task_fix_too_long")
    return say("task_failed", why=why, fix=fix)


def task_failure(raw: str, model: str, say: Say) -> str:
    """The one sentence for a failed task, from the CLI's failure text ``raw``.

    ``model`` is the model that was asked, for a task that came back empty.
    """
    text = " ".join(raw.split())
    low = text.lower()
    if STAYS in text:
        why, fix = say("task_why_follow_up"), say("task_fix_follow_up")
        return say("task_failed", why=why, fix=fix)
    if not text or _EMPTY.search(low):
        return say("task_no_answer", model=model or say("task_the_model"))
    if rule := _RULE.search(low):
        only = "own_only" if rule[1] == "local" else "free_only"
        return say(
            "task_failed", why=say(f"task_why_{only}"), fix=say(f"task_fix_{only}")
        )
    if _NO_MODEL.search(low):
        return say(
            "task_failed", why=say("task_why_no_model"), fix=say("task_fix_no_model")
        )
    if _QUALITY.search(low):
        return say("task_failed", why=say("task_why_quality"), fix=say("task_fix_test"))
    if _ONEX_FAULT.search(low):
        return say("task_failed", why=say("task_why_onex"), fix=say("task_fix_doctor"))
    cause = _cause(text)
    if cause in ("refused", "unknown") and _SERVER.search(low):
        return say(
            "task_failed", why=say("task_why_provider_error"), fix=say("task_fix_later")
        )
    if cause in _BY_CAUSE:
        why, fix = _BY_CAUSE[cause]
        return say("task_failed", why=say(why), fix=say(fix))
    if _UNREACHED.search(low):
        return say(
            "task_failed", why=say("task_why_unreached"), fix=say("task_fix_test")
        )
    if _EVERY.search(low):
        return say("task_failed", why=say("task_why_every"), fix=say("task_fix_test"))
    return say("task_failed", why=say("task_why_other"), fix=say("task_fix_test"))
