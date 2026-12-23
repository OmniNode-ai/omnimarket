# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory dependency doubles the recorded trial's scenario bindings name (OMN-28227).

A tripwire double raises on a send the case says must not happen, because a scenario
cannot state that nothing was sent.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from omnimarket.handlers.chain_scenarios.doubles import BindingContext

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_EXCHANGES = Path(__file__).parent / "github_exchanges.json"
_EFFECT = "omnimarket.nodes.node_delegation_check_transition_effect."


def _effect(name: str) -> Any:
    return importlib.import_module(_EFFECT + name)


# ---- delegation check transition effect


def eff_settings(_ctx: BindingContext) -> Any:
    model = _effect("models.model_regression")
    root = Path(model.__file__).parents[1]
    declared = root / "overlay.defaults.yaml"
    source = declared if declared.is_file() else root / "overlay.example.yaml"
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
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
    return model.ModelRegressionSettings.model_validate(data)


def eff_runs(_ctx: BindingContext) -> Any:
    model = _effect("models.model_regression")
    adapters = _effect("adapters.inmemory_adapters")

    def run(number: int, verdict: str, day: int, hour: int) -> Any:
        return model.ModelProbeRun(
            run_id=str(number),
            at=datetime(2026, 12, day, hour, 0, tzinfo=UTC),
            verdict=verdict,
            ref=f"run/{number}",
        )

    def green_then_red(base: int) -> tuple[Any, Any]:
        return run(base, "pass", 20, 10), run(base + 1, "fail", 20, 11)

    flapping = (
        run(151, "pass", 20, 1),
        run(152, "fail", 20, 3),
        run(153, "pass", 20, 4),
        run(154, "pass", 20, 5),
        run(155, "fail", 20, 9),
        run(156, "pass", 20, 10),
    )
    return adapters.InMemoryRunSource(
        {
            "C11": green_then_red(110),
            "C12": green_then_red(120),
            "C28": green_then_red(280),
            "C15": flapping,
            "C16": (
                run(161, "pass", 20, 8),
                run(162, "fail", 20, 9),
                run(163, "pass", 20, 10),
            ),
            "C29": (
                run(291, "pass", 18, 10),
                run(292, "fail", 18, 11),
                run(293, "fail", 20, 11),
            ),
        }
    )


def eff_changes(_ctx: BindingContext) -> Any:
    return _effect("adapters.inmemory_adapters").InMemoryChangeSource()


def eff_claims(_ctx: BindingContext) -> Any:
    adapters = _effect("adapters.inmemory_adapters")
    return adapters.InMemoryClaims({"C12": "lane-holding-c12"})


def eff_seen(_ctx: BindingContext) -> Any:
    return _effect("adapters.inmemory_adapters").InMemorySeenStore()


class _Publisher:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str]] = []
        self.calls = 0
        self.skip_writes = False

    def publish(self, topic: str, key: str, payload: Any) -> None:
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


def eff_publisher(_ctx: BindingContext) -> _Publisher:
    return _Publisher()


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

    base = "omnimarket.nodes.node_goal_verification_orchestrator."
    handler = importlib.import_module(base + "handlers.handler_goal_verification")
    stores = importlib.import_module(base + "handlers.store_goal_verification_inmemory")
    model = importlib.import_module(base + "models.model_goal_verification")
    store = stores.StoreGoalVerificationInMemory()

    def preload(number: int, attempts: int, age: int, exhausted: bool = False) -> None:
        at = NOW - timedelta(seconds=age)
        store.record_close(
            model.ModelGoalClosure(
                goal_id=_goal(number),
                contract_revision=_revision(number),
                closing_event_id=UUID(int=900 + number),
                source=model.EnumGoalClosureSource.RESULT,
                observed_at=at,
            )
        )
        for _ in range(attempts):
            store.mark_attempt(_goal(number), _revision(number), at)
        if exhausted:
            store.mark_exhausted(
                _goal(number), _revision(number), "verifier_attempts_exhausted"
            )

    preload(2, 1, 60)
    preload(6, 3, 5000, exhausted=True)
    preload(7, 1, 1000)
    preload(8, 3, 1000)
    built: list[Any] = []

    def record(target: str, goal: object) -> None:
        engine = built[0]
        if not engine.skip_writes:
            engine.writes.append((target, str(goal)))

    def recording(inner: Callable[..., Any], target: str) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            out = inner(*args, **kwargs)
            record(target, getattr(args[0], "goal_id", args[0]))
            return out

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
            return model.ModelGoalContractRevision(
                goal_id=goal_id,
                revision_id=contract_revision,
                ticket_id="OMN-20033",
                level="workflow_lane",
                contract_schema_version="1.0.0",
                dod_evidence=(
                    ModelContractDodItem(
                        id="goal-disposition",
                        description="Calling lane records its disposition",
                        checks=[
                            ModelDodEvidenceCheck(
                                check_type=EnumDodCheckType.DISPOSITION,
                                check_value="lane-verdict",
                            )
                        ],
                    ),
                ),
            )

        def find_by_delegation_correlation(self, _correlation: UUID) -> None:
            return None

    class Publisher:
        def publish(self, command: Any) -> None:
            if command.goal_id not in (_goal(1), _goal(7)):
                raise RuntimeError(f"tripwire: a run was started for {command.goal_id}")
            record("verifier_start", command.goal_id)

    engine = handler.HandlerGoalVerification(
        store=store,
        contract_reader=Reader(),
        publisher=Publisher(),
        clock=lambda: NOW,
    )
    engine.writes, engine.skip_writes, engine.calls = [], False, 0
    built.append(engine)
    return engine


# ---- pull request landing github effect


def _recorded_exchanges() -> list[dict[str, Any]]:
    loaded: list[dict[str, Any]] = json.loads(_EXCHANGES.read_text(encoding="utf-8"))
    return loaded


class _Transport:
    def __init__(self) -> None:
        self.calls = 0
        self.case: dict[str, Any] | None = None
        self.index = 0

    async def send(self, request: Any) -> Any:
        model = importlib.import_module(
            "omnimarket.github_landing.model_github_http_exchange"
        )
        self.calls += 1
        wire = request.model_dump(mode="json")
        query = str((wire.get("body") or {}).get("query", "")).lstrip()
        mutation = wire["method"] in ("PUT", "PATCH", "DELETE", "POST") and not (
            wire["path"] == "/graphql" and query.startswith("query")
        )
        if self.case is None:
            first = [wire["method"], wire["path"], wire.get("body")]
            self.case = next(
                (c for c in _recorded_exchanges() if c["first"] == first), None
            )
            if self.case is None:
                raise RuntimeError(
                    f"no recorded exchange for {wire['method']} {wire['path']}"
                )
        forbid = self.case["forbid"]
        if forbid == "any" or (forbid == "mutation" and mutation):
            raise RuntimeError(
                f"tripwire: forbidden send {wire['method']} {wire['path']}"
            )
        exchange = self.case["exchanges"][self.index]
        expected = exchange["request"]
        if (wire["method"], wire["path"]) != (expected["method"], expected["path"]):
            raise RuntimeError("exchange order mismatch")
        self.index += 1
        return model.ModelGithubHttpResponse.model_validate(exchange["response"])


def gh_transport(_ctx: BindingContext) -> _Transport:
    return _Transport()


def gh_gate_factory(_ctx: BindingContext) -> Callable[[object], Any]:
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
        ModelPrLandingLedgerHold,
    )
    from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
        passing_gate_facts,
    )

    held = {c["pr"] for c in _recorded_exchanges() if c["gate"] == "hold"}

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
            hold = ModelPrLandingLedgerHold(
                hold_id="2026-12-20T11:00:00Z-trial",
                repo=short,
                pr=f"{short}#{pr_number}",
                raw_row=(
                    "2026-12-20T11:00:00Z | HOLD | lane=trial | "
                    f"id=2026-12-20T11:00:00Z-trial | to=all | repo={short} | "
                    f"pr={short}#{pr_number} | hold it"
                ),
            )
            return facts.model_copy(update={"holds": (hold,)})

    return lambda _config: Gate()


def gh_pending(_ctx: BindingContext) -> Callable[..., Any]:
    async def pending(_command: object, _policy_read: object) -> bool:
        return True

    return pending


# ---- pull request landing orchestrator


def plo_store(_ctx: BindingContext) -> Any:
    from omnimarket.events.pr_landing.model_pr_landing_state import ModelPrLandingState
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
        ModelPrLandingWorkflowRow,
    )
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
        InMemoryPrLandingRowStore,
        encode_row,
    )

    repo = "OmniNode-ai/omnimarket"
    landing = ModelPrLandingState(
        repository=repo,
        pr_number=7004,
        state="CHECKS_PENDING",
        head_sha="4" * 40,
        base_ref="dev",
        ticket_ids=("OMN-20866",),
        source_seq=1,
        seq=3,
        entered_state_at=NOW - timedelta(minutes=5),
    )
    row = ModelPrLandingWorkflowRow(
        repository=repo,
        pr_number=7004,
        landing_key=f"{repo}#7004",
        landing=landing,
        reads_issued=1,
        reads_answered=1,
        updated_at=NOW - timedelta(minutes=5),
    )
    store = InMemoryPrLandingRowStore()
    store._rows[f"{repo}#7004"] = (encode_row(row), 1)
    return store


def plo_gate(_ctx: BindingContext) -> Any:
    from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
        passing_gate_facts,
    )

    return passing_gate_facts()
