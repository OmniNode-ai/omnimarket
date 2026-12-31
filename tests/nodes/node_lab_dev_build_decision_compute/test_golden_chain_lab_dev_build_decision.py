# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab dev build decision, its git and registry reads, and its shell answer (OMN-27641).

A Kubernetes CronJob polls the latest dev head, builds eligible inputs and pushes a tag the lab rollout node ranks.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.handlers.lab_dev_build_decision import (
    LabDevBuildError,
    extras_fingerprint,
    parse_extras,
)
from omnimarket.handlers.lab_dev_build_reads import (
    LABEL_BASE,
    LABEL_EXTRAS,
    LABEL_HEAD,
    ls_refs_request,
    parse_ls_refs,
    read_registry,
    render_env,
)
from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.models.lab_dev_build import (
    EnumDevBuildAction,
    ModelDevBuild,
    ModelInfraBaseReading,
    ModelLabDevBuildDecisionRequest,
    ModelLabDevBuildDecisionResult,
    ModelLabDevBuildDemand,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.handlers.handler_lab_dev_build_decision import (
    HandlerLabDevBuildDecision,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
OLD_HEAD = "b" * 40
EXTRA = "c" * 40
NOW = datetime(2026, 12, 19, 10, 30, 0, tzinfo=UTC)
BASE = "20261219T011818Z-7eb306d3"
BUILT = "20261219T100000Z-bbbbbbbb"


def _pkt(text: str) -> bytes:
    data = text.encode()
    return f"{len(data) + 4:04x}".encode() + data


def _builder_labels(head: str, extras: str = "-", base: str = BASE) -> dict[str, str]:
    return {LABEL_HEAD: head, LABEL_EXTRAS: extras, LABEL_BASE: base}


# ---- the git wire read -------------------------------------------------------------------------------------


def test_ls_refs_request_asks_for_only_the_branch_in_protocol_v2() -> None:
    body = ls_refs_request("dev")
    assert body.startswith(_pkt("command=ls-refs\n"))
    assert b"0001" in body
    assert _pkt("ref-prefix refs/heads/dev\n") in body
    assert body.endswith(b"0000")


def test_the_head_is_read_from_a_ls_refs_answer() -> None:
    answer = (
        _pkt(f"{HEAD} refs/heads/dev\n")
        + _pkt(f"{OLD_HEAD} refs/heads/dev-old\n")
        + b"0000"
    )
    assert parse_ls_refs(answer, "dev") == HEAD


def test_an_answer_without_the_branch_is_refused() -> None:
    answer = _pkt(f"{OLD_HEAD} refs/heads/dev-old\n") + b"0000"
    with pytest.raises(LabDevBuildError, match="refs/heads/dev"):
        parse_ls_refs(answer, "dev")


def test_an_answer_with_a_malformed_object_id_is_refused() -> None:
    answer = _pkt("not-a-sha refs/heads/dev\n") + b"0000"
    with pytest.raises(LabDevBuildError, match="object id"):
        parse_ls_refs(answer, "dev")


# ---- the pinned extras -------------------------------------------------------------------------------------


def test_extras_keep_only_the_commits_whose_pin_has_not_ended() -> None:
    text = f"# a pin\n{EXTRA} 2026-12-19T12:50:58Z\n{'d' * 40} 2026-12-19T09:00:00Z\n\n"
    assert parse_extras(text, NOW) == (EXTRA,)


@pytest.mark.parametrize(
    "line",
    [
        "short 2026-12-19T12:50:58Z",
        f"{EXTRA} tomorrow",
        f"{EXTRA}",
        f"{EXTRA} 2026-12-19T12:50:58Z extra-word",
    ],
)
def test_a_malformed_extras_line_is_refused_not_skipped(line: str) -> None:
    with pytest.raises(LabDevBuildError):
        parse_extras(line, NOW)


def test_the_extras_fingerprint_is_order_free_and_dash_when_empty() -> None:
    assert extras_fingerprint(()) == "-"
    assert extras_fingerprint(("b" * 40, "a" * 40)) == extras_fingerprint(
        ("a" * 40, "b" * 40)
    )
    assert extras_fingerprint((EXTRA,)) != "-"


# ---- the registry read -------------------------------------------------------------------------------------


class FakeRegistry:
    """Tags of one repository with their labels; records the label reads."""

    def __init__(self, labels: dict[str, dict[str, str]]) -> None:
        self.labels = labels
        self.reads: list[str] = []

    def tags(self, repository: str) -> tuple[str, ...]:
        return tuple(self.labels)

    def image_labels(self, repository: str, tag: str) -> Mapping[str, str]:
        self.reads.append(tag)
        return self.labels[tag]


def test_the_base_is_the_newest_tag_none_of_our_builds_made_and_the_walk_stops_there() -> (
    None
):
    registry = FakeRegistry(
        {
            "20261217T000000Z-11111111": {},
            BASE: {"com.omninode.omnimarket_vcs_ref": "unknown"},
            BUILT: _builder_labels(OLD_HEAD),
            "20261219T011818Z-7eb306d3-mkt-56366d2d9e": {},
        }
    )
    found = read_registry(registry, "ns/runtime")
    assert found.base_tag == BASE
    assert found.newest_build is not None
    assert found.newest_build.tag == BUILT
    assert found.newest_build.head == OLD_HEAD
    assert "20261217T000000Z-11111111" not in registry.reads
    assert "20261219T011818Z-7eb306d3-mkt-56366d2d9e" not in registry.reads


def test_a_registry_with_no_base_tag_is_refused() -> None:
    registry = FakeRegistry({BUILT: _builder_labels(OLD_HEAD)})
    with pytest.raises(LabDevBuildError, match="base"):
        read_registry(registry, "ns/runtime")


# ---- the build decision ------------------------------------------------------------------------------------


def _decide(
    *,
    head: str = HEAD,
    extras: tuple[str, ...] = (),
    newest: ModelDevBuild | None = None,
    base: str = BASE,
    api_tags: tuple[str, ...] = (BASE,),
    demand: ModelLabDevBuildDemand | None = None,
    now: datetime = NOW,
) -> ModelLabDevBuildDecisionResult:
    return HandlerLabDevBuildDecision().handle(
        ModelLabDevBuildDecisionRequest(
            head=head,
            extras=extras,
            base_tag=base,
            newest_build=newest,
            api_tags=api_tags,
            now=now,
            demand=demand,
        )
    )


def test_a_head_never_built_is_built_under_a_tag_the_lab_rollout_ranks() -> None:
    decision = _decide()
    assert decision.action is EnumDevBuildAction.BUILD
    assert decision.tag == f"20261219T103000Z-{HEAD[:8]}"
    assert decision.base_tag == BASE
    # The lab rollout node's own parser reads a build time from it, so the rollout ranks it.
    assert build_time(decision.tag) == NOW
    assert re.match(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$", decision.tag)


def test_a_head_built_with_the_same_extras_and_base_is_skipped() -> None:
    newest = ModelDevBuild(tag=BUILT, head=HEAD, extras="-", base=BASE)
    assert _decide(newest=newest).action is EnumDevBuildAction.WAIT
    decision = _decide(newest=newest, now=NOW + timedelta(hours=4))
    assert decision.action is EnumDevBuildAction.SKIP
    assert decision.tag == BUILT
    assert "already built" in decision.reason


def test_a_new_dev_head_is_built_after_an_older_one() -> None:
    newest = ModelDevBuild(tag=BUILT, head=OLD_HEAD, extras="-", base=BASE)
    assert _decide(newest=newest).action is EnumDevBuildAction.WAIT
    due = NOW + timedelta(hours=3, minutes=30)
    assert _decide(newest=newest, now=due).action is EnumDevBuildAction.BUILD


def test_a_new_pinned_commit_rebuilds_the_same_head() -> None:
    newest = ModelDevBuild(tag=BUILT, head=HEAD, extras="-", base=BASE)
    assert _decide(newest=newest, extras=(EXTRA,)).action is EnumDevBuildAction.WAIT
    demand = ModelLabDevBuildDemand(source="lab-update", head=HEAD)
    decision = _decide(newest=newest, extras=(EXTRA,), demand=demand)
    assert decision.action is EnumDevBuildAction.BUILD
    assert decision.extras == (EXTRA,)


def test_an_ended_pin_rebuilds_the_same_head_without_the_commit() -> None:
    newest = ModelDevBuild(
        tag=BUILT, head=HEAD, extras=extras_fingerprint((EXTRA,)), base=BASE
    )
    assert _decide(newest=newest, extras=()).action is EnumDevBuildAction.WAIT
    decision = _decide(newest=newest, extras=(), now=NOW + timedelta(hours=4))
    assert decision.action is EnumDevBuildAction.BUILD
    assert decision.extras == ()


def test_a_newer_base_rebuilds_the_same_head() -> None:
    newest = ModelDevBuild(
        tag=BUILT, head=HEAD, extras="-", base="20261218T000000Z-0000000a"
    )
    assert _decide(newest=newest).action is EnumDevBuildAction.WAIT
    demand = ModelLabDevBuildDemand(source="runtime-image-change", head=HEAD)
    assert _decide(newest=newest, demand=demand).action is EnumDevBuildAction.BUILD


def test_a_base_without_an_onex_api_tag_holds_the_build() -> None:
    decision = _decide(api_tags=("20261218T000000Z-0000000a",))
    assert decision.action is EnumDevBuildAction.HOLD
    assert "onex-api" in decision.reason


def test_a_head_that_is_not_a_commit_is_refused() -> None:
    with pytest.raises(ValueError, match="head"):
        _decide(head="dev")


# ---- the shell answer --------------------------------------------------------------------------------------


def test_the_environment_file_holds_only_shell_safe_words() -> None:
    decision = _decide(extras=(EXTRA,))
    text = render_env(decision)
    values = dict(line.split("=", 1) for line in text.splitlines())
    assert text.splitlines()[0] == "ACTION=build"
    assert values["HEAD"] == HEAD
    assert values["TAG"] == decision.tag
    assert values["BASE_TAG"] == BASE
    assert values["EXTRAS"] == EXTRA
    assert values["EXTRAS_FINGERPRINT"] == extras_fingerprint((EXTRA,))
    assert all(
        all(ch.isalnum() or ch in "-_.:," for ch in value) for value in values.values()
    )


def test_a_skip_names_no_build() -> None:
    newest = ModelDevBuild(tag=BUILT, head=HEAD, extras="-", base=BASE)
    decision = _decide(newest=newest, now=NOW + timedelta(hours=4))
    assert render_env(decision).splitlines()[0] == "ACTION=skip"


def test_a_clock_before_the_pin_end_is_not_the_decisions_business() -> None:
    # The pins were already filtered by parse_extras against the same clock.
    assert _decide().tag.startswith(
        (NOW + timedelta(seconds=0)).strftime("%Y%m%dT%H%M%SZ")
    )


def test_build_on_request_newer_base_does_not_hide_the_last_dev_build() -> None:
    latest_base = "20261219T102500Z-22222222"
    registry = FakeRegistry(
        {BASE: {}, BUILT: _builder_labels(OLD_HEAD), latest_base: {}}
    )
    reading = read_registry(registry, "ns/runtime")
    assert reading.base_tag == latest_base
    assert reading.newest_build is not None
    assert reading.newest_build.tag == BUILT
    assert registry.reads == [latest_base, BUILT]
    assert (
        _decide(
            newest=reading.newest_build, base=latest_base, api_tags=(latest_base,)
        ).action
        is EnumDevBuildAction.WAIT
    )


def test_build_on_request_six_unasked_builds_a_day_with_continuous_merges() -> None:
    newest = ModelDevBuild(
        tag="20261219T0630Z-bbbbbbbb", head=OLD_HEAD, extras="-", base=BASE
    )
    starts = []
    for minute in range(0, 24 * 60, 10):
        head = f"{minute:040x}"
        tick = NOW + timedelta(minutes=minute)
        decision = HandlerLabDevBuildDecision().handle(
            ModelLabDevBuildDecisionRequest(
                head=head,
                extras=(),
                base_tag=BASE,
                newest_build=newest,
                api_tags=(BASE,),
                now=tick,
            )
        )
        if decision.action is EnumDevBuildAction.BUILD:
            starts.append(minute)
            assert decision.head == head
            assert build_time(decision.tag) == tick
            newest = ModelDevBuild(tag=decision.tag, head=head, extras="-", base=BASE)
        else:
            assert decision.action is EnumDevBuildAction.WAIT
            assert decision.tag == ""
    assert starts == [0, 240, 480, 720, 960, 1200]


def test_build_on_request_does_not_guess_the_age_of_an_invalid_tag() -> None:
    newest = ModelDevBuild(
        tag="20260230T103000Z-aaaaaaaa", head=OLD_HEAD, extras="-", base=BASE
    )
    with pytest.raises(LabDevBuildError, match="time"):
        _decide(newest=newest)


def test_build_on_request_uses_the_latest_build_even_with_multiple_bases() -> None:
    registry = FakeRegistry(
        {
            BASE: {},
            "20261219T090000Z-11111111": _builder_labels(HEAD),
            BUILT: _builder_labels(OLD_HEAD),
        }
    )
    reading = read_registry(registry, "ns/runtime")
    assert reading.newest_build is not None
    assert reading.newest_build.tag == BUILT
    assert reading.base_tag == BASE
    assert registry.reads == [BUILT, "20261219T090000Z-11111111", BASE]

    older_base = "20261219T101000Z-11111111"
    latest_base = "20261219T102000Z-22222222"
    bases = FakeRegistry(
        {older_base: {}, latest_base: {}, BUILT: _builder_labels(HEAD)}
    )
    assert read_registry(bases, "ns/runtime").base_tag == latest_base


def test_build_on_request_clock_must_be_aware_and_a_future_build_waits() -> None:
    newest = ModelDevBuild(tag=BUILT, head=OLD_HEAD, extras="-", base=BASE)
    with pytest.raises(ValueError, match="now"):
        _decide(newest=newest, now=NOW.replace(tzinfo=None))
    future = newest.model_copy(update={"tag": "99991231T235959Z-bbbbbbbb"})
    assert _decide(newest=future).action is EnumDevBuildAction.WAIT
    assert (
        _decide(newest=newest, now=NOW - timedelta(hours=1)).action
        is EnumDevBuildAction.WAIT
    )


def test_build_on_request_does_not_bypass_the_infra_wait() -> None:
    request = ModelLabDevBuildDecisionRequest(
        head=HEAD,
        extras=(),
        base_tag=BASE,
        newest_build=None,
        api_tags=(BASE,),
        now=NOW,
        demand=ModelLabDevBuildDemand(source="runtime-image-change", head=HEAD),
        infra=ModelInfraBaseReading(
            head=OLD_HEAD, head_committed_at=NOW, base_tags=(), wait_seconds=600
        ),
    )
    handler = HandlerLabDevBuildDecision()
    assert handler.handle(request).action is EnumDevBuildAction.WAIT
    after = request.model_copy(update={"now": NOW + timedelta(seconds=600)})
    assert handler.handle(after).action is EnumDevBuildAction.BUILD
