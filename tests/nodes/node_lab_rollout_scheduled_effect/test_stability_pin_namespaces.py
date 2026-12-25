# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rollout that follows another one reads CronJob pins only in namespaces its own settings name (OMN-28116 AC17)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
)

from .test_follower_pin_omn28116 import (
    PROVEN,
    T0,
    Proven,
    Reader,
    Runner,
    _store,
    _tick,
)

pytestmark = pytest.mark.unit

FACTORY_NAMESPACES = ["lab-mac-jobs", "lab-landing", "lab-checks", "lab-factory"]


@dataclass
class NamespacedLogin(Runner):
    """A login that may read CronJobs only in ``readable``; every other namespace answers forbidden."""

    readable: tuple[str, ...] = ()
    asked: list[str] = field(default_factory=list)

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        if argv[0] == "kubectl" and "cronjobs" in argv:
            namespace = argv[argv.index("--namespace") + 1]
            self.asked.append(namespace)
            if namespace not in self.readable:
                return ModelCommandResult(returncode=1, stderr="Error: forbidden\n")
        return super().run(argv, env=env, stdin=stdin)


def _outcome(
    runner: NamespacedLogin, *, follows: Proven | None, **store: str
) -> tuple[str, str]:
    handler = create_handler(
        reader=Reader(_store(**store)),
        runner=runner,
        proven=Proven(PROVEN),
        follows=follows,
    )
    event = handler.handle(_tick(T0))
    assert event is not None
    return event.outcome, event.detail


def test_a_following_rollout_with_no_declared_namespace_reads_no_pin() -> None:
    runner = NamespacedLogin()
    outcome, detail = _outcome(runner, follows=Proven(PROVEN))
    assert runner.asked == []
    assert outcome == "completed", detail
    assert "unread" not in detail


def test_a_following_rollout_reads_the_namespace_its_settings_name() -> None:
    runner = NamespacedLogin(readable=("lab-checks",))
    outcome, detail = _outcome(
        runner, follows=Proven(PROVEN), pin_namespaces="lab-checks"
    )
    assert runner.asked == ["lab-checks"]
    assert outcome == "completed", detail


def test_a_declared_namespace_the_login_cannot_read_still_fails_the_run() -> None:
    runner = NamespacedLogin()
    outcome, detail = _outcome(
        runner, follows=Proven(PROVEN), pin_namespaces="lab-checks"
    )
    assert outcome == "failed"
    assert "lab-checks" in detail


def test_the_first_rollout_still_reads_the_factory_namespaces() -> None:
    runner = NamespacedLogin(readable=tuple(FACTORY_NAMESPACES))
    _outcome(runner, follows=None)
    assert runner.asked == FACTORY_NAMESPACES
