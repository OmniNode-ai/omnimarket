# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Planted wrong versions: each one is refused by a named case's own assertion.

A wrong version is the handler's own function, written out in one form, with one piece of text changed. The first ten
are the wrong versions of the design's tables C1 to C5, two for each function.
"""

from __future__ import annotations

import ast
import inspect
from typing import Any

import pytest

from omnimarket.nodes.node_ci_overflow_compute.handlers import (
    handler_ci_overflow_compute as handler,
)
from tests.nodes.node_ci_overflow_compute import (
    test_ci_overflow_decision as frozen,
)
from tests.nodes.node_ci_overflow_compute import (
    test_ci_overflow_decision_builder as built,
)

pytestmark = pytest.mark.unit

C1 = frozen.test_ci_overflow_decision_c1_read_overload
C2 = frozen.test_ci_overflow_decision_c2_read_held_up
C3 = frozen.test_ci_overflow_decision_c3_refuse_ask
C4 = frozen.test_ci_overflow_decision_c4_choose_reason
C5 = frozen.test_ci_overflow_decision_c5_decide
B1 = built.test_ci_overflow_decision_builder_read_overload
B5 = built.test_ci_overflow_decision_builder_decide

OVERLOAD_AGE = "<= request.limits.host_reading_max_age_seconds"
OVER_COUNT = "if len(over_hosts) >= request.limits.min_overloaded_hosts"
GO_REASONS = (
    "(EnumOverflowReason.MACHINES_OVERLOADED, EnumOverflowReason.RUNS_HELD_UP, "
    "EnumOverflowReason.OVERLOADED_AND_HELD_UP)"
)
SINCE = "overtaxed_since=request.load.overtaxed_since"

# name: (function, ((old, new), ...), named case, its arguments)
PLANTED: dict[str, tuple[str, tuple[tuple[str, str], ...], Any, tuple[Any, ...]]] = {
    "c1_old_entry_is_fresh": (
        "read_overload",
        ((OVERLOAD_AGE, OVERLOAD_AGE + " * 1000"),),
        C1,
        ("row4_second_over_host_is_old",),
    ),
    "c1_missing_host_counts_as_over": (
        "read_overload",
        (
            (
                OVER_COUNT,
                "if len(over_hosts) + missing_count >= request.limits.min_overloaded_hosts",
            ),
        ),
        C1,
        ("row5_one_host_never_seen",),
    ),
    "c2_more_than_instead_of_at_least": (
        "read_held_up",
        ((">= limit", "> limit"),),
        C2,
        ("row1_complete_at_limit",),
    ),
    "c2_failed_read_is_an_empty_queue": (
        "read_held_up",
        (
            (
                "FAILED:\n        return EnumOverflowSignal.UNKNOWN",
                "FAILED:\n        return EnumOverflowSignal.FREE",
            ),
        ),
        C2,
        ("row5_failed",),
    ),
    "c3_key_without_repository": (
        "refuse_ask",
        (("job.repository == ask.repository and ", ""),),
        C3,
        ("row4_key_listed_for_other_repository",),
    ),
    "c3_shadow_refused_like_off": (
        "refuse_ask",
        (("== EnumOverflowMode.OFF", "!= EnumOverflowMode.ON"),),
        C3,
        ("row2_listed_ordinary_shadow",),
    ),
    "c4_unknown_cancels_over": (
        "choose_reason",
        (
            (
                "    if overload is EnumOverflowSignal.OVER and",
                "    if EnumOverflowSignal.UNKNOWN in (overload, held_up):\n"
                "        return EnumOverflowReason.READING_UNKNOWN\n"
                "    if overload is EnumOverflowSignal.OVER and",
            ),
        ),
        C4,
        (frozen.OVER, frozen.UNKNOWN),
    ),
    "c4_unknown_with_free_is_free": (
        "choose_reason",
        (("FREE and held_up", "FREE or held_up"),),
        C4,
        (frozen.FREE, frozen.UNKNOWN),
    ),
    "c5_day_limit_with_more_than": (
        "decide",
        (("runs_today >= ", "runs_today > "),),
        C5,
        ("row4_day_limit_reached",),
    ),
    "c5_needs_both_signals": (
        "decide",
        ((GO_REASONS, "(EnumOverflowReason.OVERLOADED_AND_HELD_UP,)"),),
        C5,
        ("row1_overloaded",),
    ),
    "day_limit_zero_is_no_limit": (
        "decide",
        (
            (
                "if request.runs_today >=",
                "if request.limits.outside_runs_per_day and request.runs_today >=",
            ),
        ),
        B5,
        ("day_limit_zero_with_both_over",),
    ),
    "wall_clock_instead_of_instant": (
        "read_overload",
        (
            (
                "(request.now - entry.seen_at)",
                "(request.now.replace(tzinfo=None) - entry.seen_at.replace(tzinfo=None))",
            ),
        ),
        B1,
        ("offsets_at_freshness_and_hold_border",),
    ),
    "one_host_counts_twice": (
        "read_overload",
        (
            ("over_hosts = set()", "over_hosts = []"),
            ("over_hosts.add(", "over_hosts.append("),
        ),
        B1,
        ("same_host_twice_counts_once",),
    ),
    "unconfigured_host_votes": (
        "read_overload",
        (("entry.host not in request.limits.runner_hosts", "not entry.host"),),
        B1,
        ("unconfigured_host_is_no_deciding_vote",),
    ),
    "refusal_gives_a_job": (
        "decide",
        (("reason=refused, job=None", "reason=refused, job=request.limits.jobs[0]"),),
        B5,
        ("refused_job_is_given_no_job",),
    ),
    "used_day_hides_the_refusal": (
        "decide",
        (
            (
                "if refused is not None:",
                "if refused is not None and request.runs_today < request.limits.outside_runs_per_day:",
            ),
        ),
        B5,
        ("off_with_unapproved_wrong_trigger_and_used_day",),
    ),
    "used_day_hides_free_runners": (
        "decide",
        (
            (
                "if reason not in",
                "if request.runs_today < request.limits.outside_runs_per_day and reason not in",
            ),
        ),
        B5,
        ("free_with_used_day_in_shadow",),
    ),
    "job_found_by_key_alone": (
        "decide",
        (("candidate.repository == request.ask.repository and ", ""),),
        built.test_ci_overflow_decision_builder_job_is_the_exact_match,
        (),
    ),
}


def _plant(
    monkeypatch: pytest.MonkeyPatch,
    function: str,
    changes: tuple[tuple[str, str], ...],
) -> None:
    source = ast.unparse(ast.parse(inspect.getsource(getattr(handler, function))))
    for old, new in changes:
        assert old in source, f"nothing to change: {old}"
        source = source.replace(old, new, 1)
    namespace = dict(vars(handler))
    exec(f"from __future__ import annotations\n{source}", namespace)
    for module in (handler, frozen, built):
        monkeypatch.setattr(module, function, namespace[function])


@pytest.mark.parametrize("name", list(PLANTED))
def test_ci_overflow_decision_refuses_planted_version(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    function, changes, case, arguments = PLANTED[name]
    case(*arguments)
    _plant(monkeypatch, function, changes)
    with pytest.raises(AssertionError):
        case(*arguments)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("overload=overload", "overload=EnumOverflowSignal.UNKNOWN"),
        (SINCE, "overtaxed_since=None"),
    ],
)
def test_ci_overflow_decision_refuses_a_refusal_that_drops_a_reading(
    monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    case = "refused_job_is_given_no_job"
    B5(case)
    _plant(monkeypatch, "decide", ((old, new),))
    with pytest.raises(AssertionError):
        B5(case)
