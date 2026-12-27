# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Merges that land in one window give one recreate of the lab dev runtime (OMN-27109 AC1).

The lab dev runtime is recreated by the lab rollout moving it to a new image tag. The window is one firing of the lab
dev build schedule: it reads the dev head as it is when it fires, so the merges before it are one build, and the
rollout tick rolls at most once, straight to the newest tag.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.lab_dev_build_decision import extras_fingerprint
from omnimarket.handlers.lab_dev_build_reads import LABEL_BASE, LABEL_EXTRAS, LABEL_HEAD
from omnimarket.models.lab_dev_build import (
    EnumDevBuildAction,
    ModelDevBuild,
    ModelLabDevBuildDecisionRequest,
    ModelLabDevBuildDecisionResult,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.handlers.handler_lab_dev_build_decision import (
    HandlerLabDevBuildDecision,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.runtime_lab_dev_build_decide import (
    main,
)
from omnimarket.nodes.node_lab_rollout_decision_compute.handlers.handler_lab_rollout_decision import (
    HandlerLabRolloutDecision,
)
from omnimarket.nodes.node_lab_rollout_decision_compute.models import (
    ModelLabRolloutDecisionRequest,
    ModelWorkloadImage,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
NAMESPACE = "lab-ns"
BASE = "20260615T0900Z-0000ba5e"
RUNNING = "20260615T1000Z-aaaa1111"
MERGED_HEADS = ("1" * 40, "2" * 40, "3" * 40)


def _build(
    head: str, newest_build: ModelDevBuild | None
) -> ModelLabDevBuildDecisionResult:
    return HandlerLabDevBuildDecision().handle(
        ModelLabDevBuildDecisionRequest(
            head=head,
            extras=(),
            base_tag=BASE,
            newest_build=newest_build,
            api_tags=(BASE,),
            now=NOW,
        )
    )


def _rolls_to(registry: tuple[str, ...], running: str) -> str | None:
    roll = (
        HandlerLabRolloutDecision()
        .handle(
            ModelLabRolloutDecisionRequest(
                registry_tags=registry,
                workload_images=(ModelWorkloadImage(image="runtime", tag=running),),
                now=NOW,
                namespace=NAMESPACE,
            )
        )
        .roll
    )
    return None if roll is None else roll.to_tag


def test_dev_redeploy_coalesces_merges_of_one_window_into_one_recreate() -> None:
    """Three merges before the schedule fires: one build of the newest head, one roll, then none."""
    built = _build(MERGED_HEADS[-1], None)
    assert built.action is EnumDevBuildAction.BUILD

    again = _build(
        MERGED_HEADS[-1],
        ModelDevBuild(
            tag=built.tag,
            head=MERGED_HEADS[-1],
            extras=extras_fingerprint(()),
            base=BASE,
        ),
    )
    assert again.action is EnumDevBuildAction.SKIP

    registry = (RUNNING, built.tag)
    assert _rolls_to(registry, RUNNING) == built.tag
    assert _rolls_to(registry, built.tag) is None


def test_dev_redeploy_coalesces_builds_waiting_for_one_tick_into_one_recreate() -> None:
    """Two builds pushed before the rollout ticks: one roll to the newest, none through the older one."""
    older = "20260615T1100Z-bbbb2222"
    newest = "20260615T1130Z-cccc3333"
    registry = (RUNNING, older, newest)

    assert _rolls_to(registry, RUNNING) == newest
    assert _rolls_to(registry, newest) is None


INFRA_HEAD = "f" * 40
INFRA_BASE_REPOSITORY = "ns/infra-base"
WAIT_SECONDS = 2400
INFRA_BASE_BEFORE = f"20260615T080000Z-{'e' * 40}"
INFRA_BASE_AFTER = f"20260615T115500Z-{INFRA_HEAD}"


class _Registry:
    """The lab registry: the runtime tags with their build labels, onex-api, and the infra bases."""

    def __init__(self) -> None:
        self.runtime: dict[str, dict[str, str]] = {BASE: {}}
        self.infra_bases: list[str] = [INFRA_BASE_BEFORE]

    def tags(self, repository: str) -> tuple[str, ...]:
        if repository == INFRA_BASE_REPOSITORY:
            return tuple(self.infra_bases)
        return tuple(self.runtime) if repository == "ns/runtime" else (BASE,)

    def image_labels(self, repository: str, tag: str) -> Mapping[str, str]:
        return self.runtime[tag]


def _poll(
    tmp_path: Path, registry: _Registry, *, now: datetime, committed_at: datetime
) -> tuple[int, str]:
    """One firing of the build schedule through the command the CronJob runs; the exit code and the action."""
    extras = tmp_path / "extras.txt"
    extras.write_text("", encoding="utf-8")
    printed: list[str] = []
    heads = {"omnimarket.invalid": MERGED_HEADS[0], "infra.invalid": INFRA_HEAD}
    code = main(
        [
            "--git-url=https://omnimarket.invalid",
            "--branch=dev",
            "--registry-url=http://registry.invalid",
            "--runtime-repository=ns/runtime",
            "--api-repository=ns/api",
            "--timeout-seconds=5",
            f"--extras-file={extras}",
            f"--out={tmp_path / 'decision.env'}",
            "--infra-git-url=https://infra.invalid",
            "--infra-branch=dev",
            f"--infra-base-repository={INFRA_BASE_REPOSITORY}",
            f"--infra-base-wait-seconds={WAIT_SECONDS}",
        ],
        fetch_head=lambda _branch, *, url, **_kw: heads[url.removeprefix("https://")],
        fetch_committed_at=lambda _oid, **_kw: committed_at,
        registry_factory=lambda _url, _fetch: registry,
        clock=lambda: now,
        write=printed.append,
    )
    return code, str(json.loads("".join(printed))["action"])


def test_dev_redeploy_coalesces_holds_build_while_base_builds(tmp_path: Path) -> None:
    """One merge in each repository inside one window: a wait, then one build and one roll."""
    registry = _Registry()
    merged = NOW - timedelta(minutes=2)
    actions: list[str] = []
    for tick, base_pushed in enumerate((False, True, True)):
        if base_pushed and INFRA_BASE_AFTER not in registry.infra_bases:
            registry.infra_bases.append(INFRA_BASE_AFTER)
        now = NOW + timedelta(minutes=10 * tick)
        code, action = _poll(tmp_path, registry, now=now, committed_at=merged)
        assert code == 0
        actions.append(action)
        if action == "build":
            tag = f"{now:%Y%m%dT%H%M%SZ}-{MERGED_HEADS[0][:8]}"
            registry.runtime[tag] = {
                LABEL_HEAD: MERGED_HEADS[0],
                LABEL_EXTRAS: "-",
                LABEL_BASE: BASE,
            }

    assert actions == ["wait", "build", "skip"]
    built = [tag for tag, labels in registry.runtime.items() if labels]
    assert len(built) == 1
    assert _rolls_to((RUNNING, *built), RUNNING) == built[0]
    assert _rolls_to((RUNNING, *built), built[0]) is None


def test_dev_redeploy_coalesces_holds_build_while_base_builds_and_no_longer(
    tmp_path: Path,
) -> None:
    """A base that never arrives (its build failed) holds the dev build only for the declared wait."""
    code, action = _poll(
        tmp_path,
        _Registry(),
        now=NOW,
        committed_at=NOW - timedelta(seconds=WAIT_SECONDS),
    )
    assert (code, action) == (0, "build")
