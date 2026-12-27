# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The polish dispatcher counts its live worker processes and refuses past a cap (OMN-27589 AC11)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_pr_lifecycle_fix_effect.handlers import (
    adapter_pr_polish_dispatch as adapter_module,
)
from omnimarket.nodes.node_pr_lifecycle_fix_effect.handlers.handler_pr_lifecycle_fix import (
    HandlerPrLifecycleFix,
)
from omnimarket.nodes.node_pr_lifecycle_fix_effect.models.model_fix_command import (
    EnumPrBlockReason,
    ModelPrLifecycleFixCommand,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

REPO = "OmniNode-ai/omnimarket"


class _Process:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.polls = 0

    def poll(self) -> int | None:
        self.polls += 1
        return self.returncode


class _Spawner:
    def __init__(self) -> None:
        self.started: list[_Process] = []

    def __call__(self, argv: list[str], **_: object) -> object:
        process = _Process()
        self.started.append(process)
        return process


class _Store:
    def __init__(self, document: Mapping[str, object] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        assert overlay_id == "pr_polish_dispatch"
        return None if self.document is None else {"document": dict(self.document)}


@pytest.fixture(autouse=True)
def _fresh_process_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        adapter_module, "_PROCESS_WORKER_POOL", adapter_module.PolishWorkerPool()
    )


def _adapter(
    tmp_path: Path, spawner: _Spawner, document: Mapping[str, object] | None
) -> adapter_module.PrPolishDispatchAdapter:
    return adapter_module.PrPolishDispatchAdapter(
        state_dir=tmp_path,
        spawner=spawner,
        settings_store=cast("ProtocolOverlayStore", _Store(document)),
    )


def _refused(result: object) -> bool:
    return type(result).__name__ == "ModelPolishDispatchRefused"


@pytest.mark.unit
async def test_five_dispatches_at_a_cap_of_two_start_two_processes(
    tmp_path: Path,
) -> None:
    spawner = _Spawner()
    adapter = _adapter(tmp_path, spawner, {"max_live_workers": 2})

    results = [await adapter.dispatch_review_fix(REPO, n, None) for n in range(1, 6)]

    assert len(spawner.started) == 2
    assert [_refused(r) for r in results] == [False, False, True, True, True]
    reported = [getattr(results[2], f) for f in ("pr_number", "cap", "live_workers")]
    assert reported == [3, 2, 2]
    assert len(list((tmp_path / "pr-polish").iterdir())) == 2


@pytest.mark.unit
async def test_an_ended_process_is_reaped_and_no_longer_counts(tmp_path: Path) -> None:
    spawner = _Spawner()
    adapter = _adapter(tmp_path, spawner, {"max_live_workers": 2})
    for number in (1, 2):
        await adapter.dispatch_review_fix(REPO, number, None)
    spawner.started[0].returncode = 1

    result = await adapter.dispatch_review_fix(REPO, 3, None)

    assert not _refused(result)
    assert len(spawner.started) == 3
    assert spawner.started[0].polls >= 1
    assert _refused(await adapter.dispatch_review_fix(REPO, 4, None))


@pytest.mark.unit
async def test_the_cap_holds_across_adapters_of_one_process(tmp_path: Path) -> None:
    spawner = _Spawner()
    for number in (1, 2, 3):
        adapter = _adapter(tmp_path, spawner, {"max_live_workers": 2})
        await adapter.dispatch_review_fix(REPO, number, None)

    assert len(spawner.started) == 2


@pytest.mark.unit
async def test_the_contract_default_applies_without_a_store_record(
    tmp_path: Path,
) -> None:
    contract = files("omnimarket.nodes.node_pr_lifecycle_fix_effect") / "contract.yaml"
    cap = yaml.safe_load(contract.read_text(encoding="utf-8"))["config"][
        "max_live_workers"
    ]
    spawner = _Spawner()
    adapter = _adapter(tmp_path, spawner, None)

    for number in range(cap + 2):
        await adapter.dispatch_review_fix(REPO, number + 1, None)

    assert len(spawner.started) == cap


@pytest.mark.unit
async def test_a_refused_start_is_a_fix_not_applied(tmp_path: Path) -> None:
    spawner = _Spawner()
    handler = HandlerPrLifecycleFix(
        agent_dispatch_adapter=_adapter(tmp_path, spawner, {"max_live_workers": 0})
    )

    result = await handler.handle(
        ModelPrLifecycleFixCommand(
            correlation_id=uuid4(),
            pr_number=7,
            repo=REPO,
            block_reason=EnumPrBlockReason.RECEIPT_FAILURE,
            requested_at=datetime.now(tz=UTC),
        )
    )

    assert result.fix_applied is False
    assert result.error is None
    assert "cap" in result.fix_action
    assert spawner.started == []


@pytest.mark.unit
async def test_the_sweep_counts_a_refused_start_as_skipped(tmp_path: Path) -> None:
    from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers import (
        handler_pr_lifecycle_orchestrator as orchestrator,
    )

    spawner = _Spawner()
    sweep = SimpleNamespace(
        _fix=HandlerPrLifecycleFix(
            agent_dispatch_adapter=_adapter(tmp_path, spawner, {"max_live_workers": 2})
        ),
        _pr_evidence_readback=SimpleNamespace(verify_fix_landed=_not_landed),
    )
    records = tuple(
        SimpleNamespace(repo=REPO, pr_number=n, ticket_ids=()) for n in range(1, 6)
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            orchestrator,
            "_block_reason_for_fix",
            lambda _: EnumPrBlockReason.RECEIPT_FAILURE,
        )
        results = (
            await orchestrator.HandlerPrLifecycleOrchestrator._dispatch_fix_parallel(
                cast(Any, sweep),
                fix_prs=cast(Any, records),
                correlation_id=uuid4(),
                dry_run=False,
                max_parallel=20,
            )
        )

    assert len(spawner.started) == 2
    assert sum(r.prs_skipped for r in results) == 5
    assert sum(r.prs_dispatched for r in results) == 0


async def _not_landed(*_: object) -> object:
    return SimpleNamespace(verified=False, reason="not landed")
