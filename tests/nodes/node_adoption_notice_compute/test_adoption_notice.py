# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The adoption notice decision: one warning per set of overdue changes, and a new merge starts a new install."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_adoption_notice_compute.handlers.handler_adoption_notice import (
    HandlerAdoptionNotice,
)
from omnimarket.nodes.node_adoption_notice_compute.models.model_adoption_notice import (
    ModelAdoptionNoticeRequest,
    ModelAdoptionNoticeResult,
    ModelMissingChange,
)

Decide = Callable[[ModelAdoptionNoticeRequest], ModelAdoptionNoticeResult]

WINDOW = 60
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)

# The recorded warnings: (installed revision, number of missing changes, "month-day time/age of the oldest one").
RECORDED: tuple[tuple[str, int, str], ...] = (
    (
        "d6d4d270ec51",
        1,
        """12-23T14:27:09/63 12-23T14:27:10/63 12-23T14:30:43/66 12-23T14:33:46/69
        12-23T14:33:47/69""",
    ),
    (
        "c44fa59483e0",
        3,
        """12-23T16:24:35/62 12-23T16:24:36/62 12-23T16:28:23/66 12-23T16:28:24/66
        12-23T16:32:06/70 12-23T16:32:07/70 12-23T16:32:19/70 12-23T16:32:20/70 12-23T16:33:28/71
        12-23T16:37:16/75 12-23T16:41:19/79 12-23T16:41:20/79""",
    ),
    (
        "79b30458ac51",
        2,
        """12-23T16:58:56/62 12-23T16:58:57/62 12-23T17:07:17/70 12-23T17:12:04/75
        12-23T17:12:05/75 12-23T17:13:02/76 12-23T17:13:03/76 12-23T17:13:13/76 12-23T17:13:14/76
        12-23T17:20:43/83 12-23T17:20:44/83 12-23T17:21:24/84 12-23T17:21:25/84""",
    ),
    (
        "79b30458ac51",
        3,
        """12-23T17:29:12/92 12-23T17:29:13/92 12-23T17:37:17/100 12-23T17:37:21/100
        12-23T17:37:28/100 12-23T17:37:29/100""",
    ),
    (
        "05b683550768",
        1,
        """12-23T20:07:16/79 12-23T20:07:17/79 12-23T20:25:56/97 12-23T20:26:00/97
        12-23T20:29:37/101 12-23T20:32:05/104 12-23T20:32:56/104 12-23T20:36:57/108 12-23T20:36:58/108
        12-23T20:38:41/110 12-23T20:38:42/110 12-23T20:38:43/110 12-23T20:41:15/113 12-23T20:41:16/113
        12-23T20:43:09/115 12-23T20:43:10/115 12-23T20:44:18/116 12-23T20:46:46/118""",
    ),
    ("0d7b81dde76e", 1, "12-24T04:37:16/98 12-24T04:37:17/98"),
    ("734db9630227", 1, "12-24T09:07:16/72 12-24T09:07:46/72"),
    ("57f9d25ee54b", 1, "12-24T12:13:59/85 12-24T12:14:29/85"),
    ("d2a5fa3e9fc3", 1, "12-24T17:37:16/71"),
    (
        "0f5a825940d2",
        1,
        """12-25T02:46:48/61 12-25T02:47:30/62 12-25T02:47:31/62 12-25T02:49:30/64
        12-25T02:50:06/64 12-25T02:53:39/68 12-25T02:53:40/68 12-25T02:53:53/68 12-25T02:53:54/68
        12-25T02:54:13/68 12-25T02:54:14/68""",
    ),
    (
        "72990d56bb4e",
        2,
        """12-25T05:20:23/61 12-25T05:20:24/61 12-25T05:22:17/63 12-25T05:22:50/64
        12-25T05:23:04/64""",
    ),
    (
        "cb8f0461c287",
        1,
        """12-25T15:08:08/73 12-25T15:08:09/73 12-25T15:09:16/75 12-25T15:10:00/75
        12-25T15:10:52/76 12-25T15:10:53/76 12-25T15:10:54/76 12-25T15:10:55/76 12-25T15:11:36/77
        12-25T15:11:37/77 12-25T15:12:36/78 12-25T15:12:37/78 12-25T15:13:16/79 12-25T15:13:17/79
        12-25T15:13:40/79 12-25T15:13:43/79 12-25T15:14:03/79 12-25T15:14:05/79 12-25T15:14:50/80
        12-25T15:14:51/80 12-25T15:15:45/81 12-25T15:15:46/81 12-25T15:18:09/83 12-25T15:18:11/83""",
    ),
)


def _events(text: str) -> list[tuple[datetime, int]]:
    events = []
    for item in text.split():
        stamp, age = item.split("/")
        events.append((datetime.fromisoformat(f"2026-{stamp}+00:00"), int(age)))
    return events


def _change(commit: str, age_minutes: float, now: datetime = NOW) -> ModelMissingChange:
    return ModelMissingChange(
        commit=commit, merged_at=now - timedelta(minutes=age_minutes)
    )


def _request(now: datetime = NOW, **fields: object) -> ModelAdoptionNoticeRequest:
    return ModelAdoptionNoticeRequest.model_validate(
        {"now": now, "window_minutes": WINDOW, **fields}
    )


def _replay(
    decide: Decide,
) -> list[tuple[int, int, int, ModelAdoptionNoticeResult]]:
    """Play the recording in time order, passing the stored values on: (group, event, recorded age, answer).

    A warning records the age of the oldest missing change only. Each other change it counts is taken as
    already overdue at the first warning that counts it.
    """
    oldest: dict[str, datetime] = {}
    for revision, _, text in RECORDED:
        for at, age in _events(text):
            merged = at - timedelta(minutes=age)
            oldest[revision] = min(merged, oldest.get(revision, merged))

    others: dict[str, list[ModelMissingChange]] = {}
    last_try: datetime | None = None
    warned_commits: tuple[str, ...] = ()
    warned_error: str | None = None
    answers = []
    for group, (revision, count, text) in enumerate(RECORDED):
        events = _events(text)
        known = others.setdefault(revision, [])
        while len(known) < count - 1:
            known.append(
                _change(f"{revision}-{len(known) + 2}", WINDOW + 1, events[0][0])
            )
        missing = (
            ModelMissingChange(commit=f"{revision}-1", merged_at=oldest[revision]),
            *known,
        )
        for index, (at, age) in enumerate(events):
            answer = decide(
                _request(
                    at,
                    missing=missing,
                    last_try=last_try,
                    last_warned_commits=warned_commits,
                    last_warned_error=warned_error,
                )
            )
            if answer.start_install:
                last_try = at
            warned_commits, warned_error = answer.warned_commits, answer.warned_error
            answers.append((group, index, age, answer))
    return answers


def judge(decide: Decide) -> list[str]:
    """Every way ``decide`` breaks the rule in the recording and in the cases that follow a stored answer."""
    failures: list[str] = []

    warned = [(group, index) for group, index, _, a in _replay(decide) if a.warn]
    if warned != [(group, 0) for group in range(len(RECORDED))]:
        failures.append(f"recording: {len(warned)} warnings for {len(RECORDED)} groups")

    first = decide(_request(missing=(_change("a", 90),)))
    stored = {
        "last_try": NOW,
        "last_warned_commits": first.warned_commits,
        "last_warned_error": first.warned_error,
    }
    later = NOW + timedelta(minutes=1)
    repeat = decide(_request(later, missing=(_change("a", 90),), **stored))
    if repeat.warn or repeat.start_install:
        failures.append("an unchanged event warned or started an install again")

    both = (_change("a", 90), _change("b", 80))
    if not decide(_request(later, missing=both, **stored)).warn:
        failures.append("a new overdue change did not warn")

    merged_since = (_change("a", 90), _change("c", -1))
    if not decide(
        _request(NOW + timedelta(minutes=2), missing=merged_since, **stored)
    ).start_install:
        failures.append("a merge after the last try did not start an install")

    return failures


def _real(request: ModelAdoptionNoticeRequest) -> ModelAdoptionNoticeResult:
    return HandlerAdoptionNotice().handle(request)


def test_recorded_warnings_become_one_for_each_group() -> None:
    answers = _replay(_real)

    assert len(answers) == 101
    assert [(g, i) for g, i, _, a in answers if a.warn] == [
        (group, 0) for group in range(len(RECORDED))
    ]
    assert [a.oldest_minutes for _, _, _, a in answers] == [
        age for _, _, age, _ in answers
    ]


def _warns_on_every_event(
    request: ModelAdoptionNoticeRequest,
) -> ModelAdoptionNoticeResult:
    answer = _real(request)
    return answer.model_copy(update={"warn": bool(answer.overdue)})


def _never_warns_again(
    request: ModelAdoptionNoticeRequest,
) -> ModelAdoptionNoticeResult:
    answer = _real(request)
    return answer.model_copy(
        update={"warn": bool(answer.overdue) and not request.last_warned_commits}
    )


def _waits_out_the_window(
    request: ModelAdoptionNoticeRequest,
) -> ModelAdoptionNoticeResult:
    due = bool(request.missing) and (
        request.last_try is None
        or request.now - request.last_try > timedelta(minutes=request.window_minutes)
    )
    return _real(request).model_copy(update={"start_install": due})


def _installs_on_every_event(
    request: ModelAdoptionNoticeRequest,
) -> ModelAdoptionNoticeResult:
    return _real(request).model_copy(update={"start_install": bool(request.missing)})


@pytest.mark.parametrize(
    ("decide", "refusal"),
    [
        (_warns_on_every_event, "recording: 101 warnings"),
        (_never_warns_again, "a new overdue change did not warn"),
        (_waits_out_the_window, "a merge after the last try did not start"),
        (_installs_on_every_event, "an unchanged event warned or started"),
    ],
    ids=["warns-every-event", "never-warns-again", "waits-window", "installs-always"],
)
def test_planted_wrong_decision_is_refused(decide: Decide, refusal: str) -> None:
    assert judge(_real) == []
    assert any(failure.startswith(refusal) for failure in judge(decide))


def test_rule_1_a_change_is_overdue_only_past_the_window() -> None:
    missing = (_change("young", 61), _change("edge", WINDOW), _change("old", 90))

    answer = _real(_request(missing=missing))

    assert answer.overdue == ("old", "young")
    assert answer.oldest_minutes == 90


@pytest.mark.parametrize(
    ("ages", "tried_minutes_ago", "starts"),
    [
        ((), None, False),
        ((5,), None, True),
        ((5,), 10, True),
        ((90,), 10, False),
        ((90,), WINDOW, False),
        ((90,), WINDOW + 1, True),
    ],
    ids=["nothing-missing", "no-try", "merged-since", "tried", "at-window", "stale"],
)
def test_rule_2_when_an_install_starts(
    ages: tuple[int, ...], tried_minutes_ago: int | None, starts: bool
) -> None:
    last_try = (
        None
        if tried_minutes_ago is None
        else NOW - timedelta(minutes=tried_minutes_ago)
    )
    missing = tuple(_change(f"c{age}", age) for age in ages)

    assert _real(_request(missing=missing, last_try=last_try)).start_install is starts


@pytest.mark.parametrize(
    ("warned_commits", "warned_error", "error", "warns"),
    [
        ((), None, None, True),
        (("a",), None, None, False),
        (("b",), None, None, True),
        (("a",), None, "install failed", True),
        (("a",), "install failed", "install failed", False),
        (("a",), "install failed", "clone missing", True),
    ],
    ids=["first", "same", "other-set", "new-error", "same-error", "other-error"],
)
def test_rule_3_warns_when_the_set_or_the_error_changes(
    warned_commits: tuple[str, ...],
    warned_error: str | None,
    error: str | None,
    warns: bool,
) -> None:
    answer = _real(
        _request(
            missing=(_change("a", 90),),
            last_try=NOW,
            last_try_error=error,
            last_warned_commits=warned_commits,
            last_warned_error=warned_error,
        )
    )

    assert answer.warn is warns
    assert (answer.warned_commits, answer.warned_error) == (("a",), error)


def test_rule_4_nothing_overdue_clears_the_stored_values() -> None:
    answer = _real(
        _request(
            missing=(_change("fresh", 5),),
            last_try_error="install failed",
            last_warned_commits=("a",),
            last_warned_error="install failed",
        )
    )

    assert answer.warn is False
    assert answer.oldest_minutes is None
    assert (answer.overdue, answer.warned_commits, answer.warned_error) == (
        (),
        (),
        None,
    )


@pytest.mark.parametrize(("window", "overdue"), [(30, ("a",)), (90, ())])
def test_rule_5_the_window_comes_from_the_caller(
    window: int, overdue: tuple[str, ...]
) -> None:
    request = ModelAdoptionNoticeRequest(
        now=NOW, window_minutes=window, missing=(_change("a", 45),)
    )

    assert _real(request).overdue == overdue
