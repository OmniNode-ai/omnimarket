# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The in-memory dependencies the recorded trial's bindings name (OMN-28227).

Each factory takes the run's ``BindingContext``. A "tripwire" double raises on a
write the case says must not happen, so a node that does it turns the case red.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from omnimarket.events.pr_landing.model_pr_landing_state import ModelPrLandingState
from omnimarket.handlers.chain_scenarios.doubles import BindingContext
from tests.chains.scenarios.recorded_trial.sets import github_wire
from tests.unit.nodes.node_pr_landing_orchestrator._builders import passing_gate_facts

_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

# ---- goal verification orchestrator


def _goal(number: int) -> UUID:
    return UUID(f"00000000-0000-4000-9000-{number:012d}")


def _revision(number: int) -> UUID:
    return UUID(f"00000000-0000-4000-9100-{number:012d}")


def goal_engine(_ctx: BindingContext) -> Any:
    from omnibase_core.enums.ticket.enum_dod_check_type import EnumDodCheckType
    from omnibase_core.models.contracts.ticket.model_dod_evidence_check import (
        ModelDodEvidenceCheck,
    )
    from omnibase_core.models.ticket.model_contract_dod_item import (
        ModelContractDodItem,
    )

    from omnimarket.nodes.node_goal_verification_orchestrator.handlers import (
        handler_goal_verification as handler,
    )
    from omnimarket.nodes.node_goal_verification_orchestrator.handlers.store_goal_verification_inmemory import (
        StoreGoalVerificationInMemory,
    )
    from omnimarket.nodes.node_goal_verification_orchestrator.models import (
        model_goal_verification as models,
    )

    store = StoreGoalVerificationInMemory()

    def preload(number: int, attempts: int, age_s: int, exhausted: bool) -> None:
        at = _NOW - timedelta(seconds=age_s)
        goal, revision = _goal(number), _revision(number)
        store.record_close(
            models.ModelGoalClosure(
                goal_id=goal,
                contract_revision=revision,
                closing_event_id=UUID(int=900 + number),
                source=models.EnumGoalClosureSource.RESULT,
                observed_at=at,
            )
        )
        for _ in range(attempts):
            store.mark_attempt(goal, revision, at)
        if exhausted:
            store.mark_exhausted(goal, revision, "verifier_attempts_exhausted")

    preload(2, 1, 60, False)
    preload(6, 3, 5000, True)
    preload(7, 1, 1000, False)
    preload(8, 3, 1000, False)

    writes: list[tuple[str, str]] = []
    engine_box: list[Any] = []

    def record(target: str, goal: object) -> None:
        if not engine_box[0].skip_writes:
            writes.append((target, str(goal)))

    def recording(inner: Callable[..., Any], target: str) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            result = inner(*args, **kwargs)
            record(target, getattr(args[0], "goal_id", args[0]))
            return result

        return call

    for method, target in (
        ("record_close", "close_recorded"),
        ("mark_attempt", "attempt"),
        ("record_disposition", "disposition_recorded"),
        ("mark_verdict", "verdict_recorded"),
        ("mark_exhausted", "exhausted"),
    ):
        setattr(store, method, recording(getattr(store, method), target))

    class Reader:
        def read(self, goal_id: UUID, contract_revision: UUID) -> Any:
            if goal_id == _goal(3):
                return None
            check = ModelDodEvidenceCheck(
                check_type=EnumDodCheckType.DISPOSITION, check_value="lane-verdict"
            )
            return models.ModelGoalContractRevision(
                goal_id=goal_id,
                revision_id=contract_revision,
                ticket_id="OMN-20033",
                level="workflow_lane",
                contract_schema_version="1.0.0",
                dod_evidence=(
                    ModelContractDodItem(
                        id="goal-disposition",
                        description="Calling lane records its disposition",
                        checks=[check],
                    ),
                ),
            )

        def find_by_delegation_correlation(self, _correlation: object) -> None:
            return None

    class Publisher:
        def publish(self, command: Any) -> None:
            if command.goal_id not in (_goal(1), _goal(7)):
                raise RuntimeError(f"tripwire: run started for {command.goal_id}")
            record("verifier_start", command.goal_id)

    engine: Any = handler.HandlerGoalVerification(
        store=store,
        contract_reader=Reader(),
        publisher=Publisher(),
        clock=lambda: _NOW,
    )
    engine.writes, engine.skip_writes, engine.calls = writes, False, 0
    engine_box.append(engine)
    return engine


# ---- pr landing orchestrator


def plo_store(_ctx: BindingContext) -> Any:
    """A row store that holds PR 7004 in CHECKS_PENDING."""
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
        ModelPrLandingWorkflowRow,
    )
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
        InMemoryPrLandingRowStore,
        encode_row,
    )

    repository = "OmniNode-ai/omnimarket"
    entered = _NOW - timedelta(minutes=5)
    landing = ModelPrLandingState(
        repository=repository,
        pr_number=7004,
        state="CHECKS_PENDING",
        head_sha="4" * 40,
        base_ref="dev",
        ticket_ids=("OMN-20866",),
        source_seq=1,
        seq=3,
        entered_state_at=entered,
    )
    row = ModelPrLandingWorkflowRow(
        repository=repository,
        pr_number=7004,
        landing_key=f"{repository}#7004",
        landing=landing,
        reads_issued=1,
        reads_answered=1,
        updated_at=entered,
    )
    store = InMemoryPrLandingRowStore()
    store._rows[f"{repository}#7004"] = (encode_row(row), 1)
    return store


def plo_gate(_ctx: BindingContext) -> Any:
    return passing_gate_facts()


# ---- delegation check transition effect

_EFFECT = "omnimarket.nodes.node_delegation_check_transition_effect"


def _effect_module(name: str) -> Any:
    return importlib.import_module(f"{_EFFECT}.{name}")


def eff_settings(_ctx: BindingContext) -> Any:
    """The node's default settings, watching the checks the cases name."""
    models = _effect_module("models.model_regression")
    root = Path(models.__file__).parents[1]
    path = root / "overlay.defaults.yaml"
    if not path.is_file():
        path = root / "overlay.example.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["checks"] = [
        {
            "check_id": check,
            "repository": "OmniNode-ai/omnibase_infra",
            "workflow": f"{check}.yml",
            "interval_seconds": 3600,
        }
        for check in ("C11", "C12", "C15", "C16", "C28", "C29", "C30")
    ]
    data["merge_sources"] = []
    return models.ModelRegressionSettings.model_validate(data)


def eff_runs(_ctx: BindingContext) -> Any:
    models = _effect_module("models.model_regression")
    adapters = _effect_module("adapters.inmemory_adapters")

    def probe(number: int, verdict: str, day: int, hour: int) -> Any:
        at = datetime(2026, 12, day, hour, 0, tzinfo=UTC)
        return models.ModelProbeRun(
            run_id=str(number), at=at, verdict=verdict, ref=f"run/{number}"
        )

    def green_then_red(base: int) -> tuple[Any, Any]:
        return probe(base, "pass", 20, 10), probe(base + 1, "fail", 20, 11)

    return adapters.InMemoryRunSource(
        {
            "C11": green_then_red(110),
            "C12": green_then_red(120),
            "C28": green_then_red(280),
            "C15": (
                probe(151, "pass", 20, 1),
                probe(152, "fail", 20, 3),
                probe(153, "pass", 20, 4),
                probe(154, "pass", 20, 5),
                probe(155, "fail", 20, 9),
                probe(156, "pass", 20, 10),
            ),
            "C16": (
                probe(161, "pass", 20, 8),
                probe(162, "fail", 20, 9),
                probe(163, "pass", 20, 10),
            ),
            "C29": (
                probe(291, "pass", 18, 10),
                probe(292, "fail", 18, 11),
                probe(293, "fail", 20, 11),
            ),
        }
    )


def eff_changes(_ctx: BindingContext) -> Any:
    return _effect_module("adapters.inmemory_adapters").InMemoryChangeSource()


def eff_claims(_ctx: BindingContext) -> Any:
    adapters = _effect_module("adapters.inmemory_adapters")
    return adapters.InMemoryClaims({"C12": "lane-holding-c12"})


def eff_seen(_ctx: BindingContext) -> Any:
    return _effect_module("adapters.inmemory_adapters").InMemorySeenStore()


class _EffectPublisher:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str]] = []
        self.calls = 0
        self.skip_writes = False

    def publish(self, topic: str, key: object, payload: Any) -> None:
        self.calls += 1
        if "scan-completed" in topic:
            return
        blob = payload.model_dump_json()
        if "regression-detected" in topic:
            row = ("regression_detected", payload.check_id)
        elif "fix-lane" in topic:
            row = ("fix_lane", payload.check_id)
        else:
            row = ("alarm", payload.condition)
        forbidden = (
            '"C28"' in blob
            or row == ("fix_lane", "C12")
            or (row == ("alarm", "delegation_check_flap") and "C16" in blob)
        )
        if forbidden:
            raise RuntimeError(f"tripwire: forbidden publish {row}")
        if not self.skip_writes:
            self.writes.append(row)


def eff_publisher(_ctx: BindingContext) -> _EffectPublisher:
    return _EffectPublisher()


# ---- pr landing github effect


class _Transport:
    """Answers with the recorded exchanges of the case its first send names."""

    def __init__(self) -> None:
        self.calls = 0
        self.case: dict[str, Any] | None = None
        self.index = 0

    async def send(self, request: Any) -> Any:
        from omnimarket.github_landing.model_github_http_exchange import (
            ModelGithubHttpResponse,
        )

        self.calls += 1
        wire = request.model_dump(mode="json")
        method, path, body = wire["method"], wire["path"], wire.get("body")
        query = str((body or {}).get("query", "")).lstrip()
        reads = method == "GET" or (path == "/graphql" and query.startswith("query"))
        if self.case is None:
            sent = [method, path, body]
            self.case = next((c for c in github_wire() if c["first"] == sent), None)
            if self.case is None:
                raise RuntimeError(f"no recorded exchange for {method} {path}")
        forbid = self.case["forbid"]
        if forbid == "any" or (forbid == "mutation" and not reads):
            raise RuntimeError(f"tripwire: forbidden send {method} {path}")
        exchange = self.case["exchanges"][self.index]
        recorded = exchange["request"]
        if (method, path) != (recorded["method"], recorded["path"]):
            raise RuntimeError("exchange order mismatch")
        self.index += 1
        return ModelGithubHttpResponse.model_validate(exchange["response"])


def gh_transport(_ctx: BindingContext) -> _Transport:
    return _Transport()


def gh_gate_factory(_ctx: BindingContext) -> Any:
    """Passing gate facts, with a ledger hold on the case that states one."""
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
        ModelPrLandingLedgerHold,
    )

    held = {c["pr"] for c in github_wire() if c["gate"] == "hold"}

    class Gate:
        async def read(
            self, repository: str, pr_number: int, head_sha: str, read_at: datetime
        ) -> Any:
            facts = await passing_gate_facts().read(
                repository, pr_number, head_sha, read_at
            )
            if pr_number not in held:
                return facts
            short = repository.split("/")[1]
            hold_id = "2026-12-20T11:00:00Z-trial"
            hold = ModelPrLandingLedgerHold(
                hold_id=hold_id,
                repo=short,
                pr=f"{short}#{pr_number}",
                raw_row=(
                    f"2026-12-20T11:00:00Z | HOLD | lane=trial | id={hold_id} | "
                    f"to=all | repo={short} | pr={short}#{pr_number} | hold it"
                ),
            )
            return facts.model_copy(update={"holds": (hold,)})

    return lambda _config: Gate()


def gh_pending(_ctx: BindingContext) -> Any:
    async def pending(_command: object, _policy_read: object) -> bool:
        return True

    return pending
