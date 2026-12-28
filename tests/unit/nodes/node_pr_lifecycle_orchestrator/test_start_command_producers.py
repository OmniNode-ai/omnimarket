# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every producer of the sweep's start command, through the real entry (OMN-28698).

Each one reaches the sweep with exactly the named changes, the one-pass choice
and the preview choice, and none sends an empty selection. The producers that
live outside this package are sent here in the form they build.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from omnimarket import market_skill_baseline
from omnimarket.models.merge_sweep.model_pr_info import ModelPRInfo
from omnimarket.models.merge_sweep.model_sweep_request import ModelMergeSweepRequest
from omnimarket.nodes.node_autopilot_orchestrator.handlers.handler_autopilot_orchestrator import (
    HandlerAutopilotOrchestrator,
)
from omnimarket.nodes.node_autopilot_orchestrator.models.model_autopilot_start_command import (
    ModelAutopilotStartCommand,
)
from omnimarket.nodes.node_e2e_orchestrator.handlers.handler_e2e_orchestrator import (
    _starts,
)
from omnimarket.nodes.node_merge_sweep_compute.handlers.handler_merge_sweep import (
    NodeMergeSweep,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_ci_red_triage import (
    HandlerCiRedTriage,
)
from tests.helpers import pr_sweep_start_world as world
from tests.unit.nodes.node_pr_lifecycle_orchestrator.test_ci_red_triage import (
    FakeFactsReader,
    claims,
    event,
    starts_of,
)


class _Published:
    def __init__(self) -> None:
        self.messages: list[bytes] = []

    async def publish(self, *, topic: str, key: Any, value: bytes) -> None:
        self.messages.append(value)


def _through_both(monkeypatch: pytest.MonkeyPatch, message: bytes) -> list[world.Arms]:
    """The message as sent, into the standalone reader and the module entry."""
    body = json.loads(message)["payload"]
    assert body.get("repos") != "", "empty selection"
    assert body.get("repos") != [], "empty selection"
    assert body.get("pr_numbers") != [], "empty selection"
    consumed, _, failed = world.run_consumer(monkeypatch, message)
    assert failed == [], failed
    moduled, code = world.run_module(monkeypatch, message.decode())
    assert code == 0
    return [consumed, moduled]


def _wrap(payload: dict[str, Any], correlation_id: str | None = None) -> bytes:
    body = {
        "correlation_id": correlation_id or str(uuid4()),
        "run_id": "producer-case",
        **payload,
    }
    return json.dumps(world.envelope(body)).encode()


def _assert_reaches(
    arms: world.Arms,
    repos: str,
    numbers: tuple[int, ...],
    *,
    one_pass: bool,
    preview: bool,
) -> None:
    [command] = arms.commands
    assert (command.repos, command.pr_numbers) == (repos, numbers)
    assert command.loop_until_done is (not one_pass)
    assert command.dry_run is preview
    if numbers:
        assert arms.enumerated == []
        assert arms.inventory == [(repos, numbers)]


@pytest.mark.unit
def test_market_skill_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    message = market_skill_baseline._pr_lifecycle_envelope_json().encode()

    for arms in _through_both(monkeypatch, message):
        _assert_reaches(arms, "", (), one_pass=False, preview=True)


@pytest.mark.unit
def test_autopilot_phase_b(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = _Published()
    autopilot = HandlerAutopilotOrchestrator(event_bus=bus)
    command = ModelAutopilotStartCommand(correlation_id=uuid4())

    asyncio.run(autopilot._dispatch("B", command))

    [message] = bus.messages
    for arms in _through_both(monkeypatch, message):
        _assert_reaches(arms, "", (), one_pass=False, preview=False)
        assert arms.commands[0].merge_only is True
        assert arms.commands[0].correlation_id == command.correlation_id


@pytest.mark.unit
def test_merge_sweep_planning_run(monkeypatch: pytest.MonkeyPatch) -> None:
    arms = world.use_recording(monkeypatch)

    async def record(self: Any, command: Any) -> None:
        arms.commands.append(command)

    monkeypatch.setattr(
        world.orchestrator_module.HandlerPrLifecycleOrchestrator, "handle", record
    )
    change = ModelPRInfo(
        number=7,
        title="invented change",
        repo=world.REPO,
        mergeable="MERGEABLE",
        merge_state_status="CLEAN",
        review_decision="APPROVED",
    )

    NodeMergeSweep().handle(
        ModelMergeSweepRequest(prs=[change], use_lifecycle_ordering=True)
    )

    [command] = arms.commands
    assert (command.repos, command.pr_numbers) == ("", ())
    assert command.merge_only is True
    again = world.StartCommand.model_validate_json(command.model_dump_json())
    assert again == command


@pytest.mark.unit
def test_ci_red_owner_start(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = HandlerCiRedTriage(
        facts_reader=FakeFactsReader(), act=True, claims=claims()
    )

    async def decide() -> list[Any]:
        return [await handler.handle(event(n, peers=True)) for n in (2606, 2607)]

    [start] = starts_of(asyncio.run(decide()))

    message = json.dumps(world.envelope(start.model_dump(mode="json"))).encode()
    for arms in _through_both(monkeypatch, message):
        _assert_reaches(
            arms,
            "OmniNode-ai/omniclaude",
            (2606, 2607, 2608),
            one_pass=False,
            preview=False,
        )
        assert arms.commands[0].fix_only is True


@pytest.mark.unit
@pytest.mark.parametrize("preview", [True, False], ids=["preview", "live"])
def test_e2e_bridge_one_start_per_repository(
    monkeypatch: pytest.MonkeyPatch, preview: bool
) -> None:
    starts = _starts(
        uuid4(),
        ("acme-test/widget#7", "acme-test/widget#8", "acme-test/gadget#9"),
        dry_run=preview,
    )
    assert [s.repos for s in starts] == [world.REPO, world.OTHER_REPO]

    for start in starts:
        message = json.dumps(world.envelope(start.model_dump(mode="json"))).encode()
        for arms in _through_both(monkeypatch, message):
            _assert_reaches(
                arms,
                start.repos,
                start.pr_numbers,
                one_pass=True,
                preview=preview,
            )


@pytest.mark.unit
def test_e2e_bridge_names_no_change_without_a_reference() -> None:
    assert _starts(uuid4(), ("not-a-reference",), dry_run=True) == []


# What the callers outside this package build when nothing is named.
_OUTSIDE = {
    "status-snapshot-skill": (
        {"dry_run": True, "inventory_only": True},
        "",
        False,
    ),
    "onex-skill-no-flags": (
        {
            "dry_run": False,
            "inventory_only": False,
            "fix_only": False,
            "merge_only": False,
            "verify": False,
            "loop_until_done": True,
        },
        "",
        False,
    ),
    "onex-skill-repos": (
        {"repos": ["widget", "gadget"], "dry_run": True},
        "OmniNode-ai/widget,OmniNode-ai/gadget",
        True,
    ),
    "codex-adapter-skill": (
        {"repos": "widget", "dry_run": True},
        "OmniNode-ai/widget",
        True,
    ),
}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fields", "repos", "preview"), _OUTSIDE.values(), ids=_OUTSIDE
)
def test_callers_outside_this_package(
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, Any],
    repos: str,
    preview: bool,
) -> None:
    for arms in _through_both(monkeypatch, _wrap(fields)):
        _assert_reaches(
            arms, repos, (), one_pass=False, preview=fields.get("dry_run", False)
        )
        assert isinstance(arms.commands[0].correlation_id, UUID)


@pytest.mark.unit
def test_producer_docs_name_no_empty_repository_list() -> None:
    repo_root = Path(market_skill_baseline.__file__).resolve().parents[2]
    for relative in (
        "src/omnimarket/adapters/codex/skills/merge-sweep/SKILL.md",
        "plugins/onex/skills/merge-sweep/SKILL.md",
    ):
        rows = [
            line
            for line in (repo_root / relative).read_text(encoding="utf-8").splitlines()
            if line.startswith("| `repos`")
        ]
        assert rows, f"{relative} tells a caller to send empty"
        assert '""' not in rows[0], f"{relative} tells a caller to send empty"
