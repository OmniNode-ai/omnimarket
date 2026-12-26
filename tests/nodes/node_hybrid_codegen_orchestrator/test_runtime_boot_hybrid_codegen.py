# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime boot: one hybrid-codegen-start command reaches hybrid-codegen-completed.

Loads the seven factory contracts from disk, boots them through
``wire_from_manifest`` (the call the runtime kernel makes), publishes a
``ModelCodegenSpec`` start command on the start topic and reads the terminal
event off the bus. Only the bus is in-memory and the inference call is pinned to
a deterministic stub; the contracts, the handler instances the resolver builds
(one per routing entry), the dispatch engine and the dispatch-result applier are
the runtime's own.

The older golden chain and the real-dispatch routing test hand-roll the
publish step (their adapter turns a handler's tuple into events), so they pass
while the runtime drops the tuple, publishes nothing and commits the start
command at lag 0. This test is the one that sees the runtime's own behaviour.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import NamedTuple, cast
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.inference.adapter_inference_bridge import ModelInferenceAdapter
from omnimarket.models.model_codegen_spec import ModelCodegenSpec
from omnimarket.nodes.node_llm_codegen_effect.handlers import handler_llm_codegen

pytestmark = pytest.mark.unit

NODES = Path(__file__).parents[3] / "src" / "omnimarket" / "nodes"
# The in-memory bus delivers a message to its subscribers inline, one after the
# other in subscription order, so the whole chain downstream of the orchestrator
# runs inside the orchestrator's delivery of codegen-llm-generated. The reducer
# is wired first so its seed of the run's state is delivered before the
# orchestrator's validate command can produce a verdict, which is the order the
# real consumers see in the ordinary case. Kafka does not enforce that order: the
# seed and the verdict are read by independent consumers.
FACTORY_NODES = (
    "node_codegen_outcome_reducer",
    "node_hybrid_codegen_orchestrator",
    "node_llm_codegen_effect",
    "node_generated_code_validator",
    "node_mypy_check_effect",
    "node_contract_serialize_compute",
    "node_codegen_handler_test_effect",
    "node_codegen_file_writer_effect",
)

T_START = "onex.cmd.omnimarket.hybrid-codegen-start.v1"
T_COMPLETED = "onex.evt.omnimarket.hybrid-codegen-completed.v1"
T_PROBED = (
    "onex.cmd.omnimarket.codegen-llm-generate.v1",
    "onex.evt.omnimarket.codegen-llm-generated.v1",
    "onex.cmd.omnimarket.generated-code-validation-requested.v1",
    "onex.evt.omnimarket.generated-code-validation-completed.v1",
    "onex.evt.omnimarket.codegen-validation-outcome.v1",
    "onex.cmd.omnimarket.mypy-check-requested.v1",
    "onex.evt.omnimarket.mypy-check-completed.v1",
    "onex.evt.omnimarket.codegen-typecheck-outcome.v1",
    "onex.cmd.omnimarket.contract-serialize-requested.v1",
    "onex.evt.omnimarket.contract-serialize-completed.v1",
    "onex.evt.omnimarket.codegen-serialize-outcome.v1",
    "onex.cmd.omnimarket.codegen-handler-test-requested.v1",
    "onex.evt.omnimarket.codegen-handler-test-completed.v1",
    "onex.cmd.omnimarket.codegen-file-write.v1",
    "onex.evt.omnimarket.codegen-files-written.v1",
    T_COMPLETED,
)

# Self-contained sources: the real type check runs on the text alone, so a base
# class imported from a package would be judged on that package's own generics.
_SIGNATURE = (
    "def decide(request: ModelUpperCaseTextRequest) -> ModelUpperCaseTextResult:\n"
)
_GOOD_SOURCE = (
    _SIGNATURE + "    return ModelUpperCaseTextResult(greeting=request.name.upper())\n"
)

# A stub body: the real validator rejects it.
_STUB_SOURCE = _SIGNATURE + "    ...\n"

# A real body that fails the real type check.
_TYPE_ERROR_SOURCE = _SIGNATURE + "    return 123\n"


class _FixedInference(ModelInferenceAdapter):
    """Deterministic stand-in for the lab model: only the inference call is faked."""

    def __init__(self, source_text: str) -> None:
        self._source_text = source_text

    async def infer(
        self,
        model_key: str,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float,
        temperature: float | None = None,
        response_format: object | None = None,
        protocol_selection: object | None = None,
    ) -> str:
        return self._source_text


_HANDLER_TEST_SOURCE = """\
from node_upper_case_text.handlers.handler_upper_case_text import (
    HandlerUpperCaseText,
)
from node_upper_case_text.models.model_upper_case_text import (
    ModelUpperCaseTextRequest,
)


def test_handle_upper_cases():
    request = ModelUpperCaseTextRequest(name="hi")
    assert HandlerUpperCaseText().handle(request).greeting == "HI"
"""


def _spec(target_root: Path, correlation_id: str) -> ModelCodegenSpec:
    return ModelCodegenSpec(
        inputs={"name": {"type": "str"}},
        outputs={"greeting": {"type": "str"}},
        rule="Greet by name.",
        node_name="UpperCaseText",
        namespace="demo.fictional.textutils",
        archetype="compute",
        command_topic="onex.cmd.omnimarket.sample-requested.v1",
        terminal_topic="onex.evt.omnimarket.sample-completed.v1",
        owner="OmniNode Platform Team",
        caller_ticket="OMN-28400",
        caller_criterion="AC5",
        base_class="NodeCompute",
        handler_method="handle",
        description="Upper-cases an input string.",
        target_root=str(target_root),
        correlation_id=correlation_id,
        handler_test_source=_HANDLER_TEST_SOURCE,
    )


class _Run(NamedTuple):
    """What one start command left on the bus."""

    seen: dict[str, list[dict[str, object]]]
    arrived: bool
    start_correlation_id: UUID
    completed_correlation_ids: list[str]


async def _drive(
    monkeypatch: pytest.MonkeyPatch,
    spec: ModelCodegenSpec,
    source_text: str,
    *,
    wait_seconds: float = 30,
) -> _Run:
    """Publish one start command and collect every probed topic's payloads."""
    monkeypatch.setattr(
        handler_llm_codegen,
        "build_lab_inference_adapter",
        lambda: _FixedInference(source_text),
    )
    manifest = discover_contracts_from_paths(
        [NODES / name / "contract.yaml" for name in FACTORY_NODES]
    )
    assert not manifest.errors, manifest.errors
    assert {c.name for c in manifest.contracts} == set(FACTORY_NODES)

    bus = EventBusInmemory(environment="hcodegen-boot", group="hcodegen-boot")
    await bus.start()
    seen: dict[str, list[dict[str, object]]] = {topic: [] for topic in T_PROBED}
    completed = asyncio.Event()
    completed_correlation_ids: list[str] = []

    def _collector(topic: str) -> Callable[[object], Awaitable[None]]:
        async def _collect(message: object) -> None:
            wire = json.loads(bytes(getattr(message, "value", b"")))
            seen[topic].append(wire.get("payload", wire))
            if topic == T_COMPLETED:
                completed_correlation_ids.append(str(wire.get("correlation_id")))
                completed.set()

        return _collect

    for topic in T_PROBED:
        await bus.subscribe(
            topic, on_message=_collector(topic), group_id=f"probe-{topic}"
        )

    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    assert report.total_wired == len(FACTORY_NODES)
    engine.freeze()

    start_correlation_id = uuid4()
    envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload=spec.model_dump(mode="json"), correlation_id=start_correlation_id
    )
    await bus.publish(T_START, None, envelope.model_dump_json().encode("utf-8"), None)
    arrived = False
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(completed.wait(), timeout=wait_seconds)
        arrived = True
    await bus.close()
    return _Run(seen, arrived, start_correlation_id, completed_correlation_ids)


def _stops_at(seen: dict[str, list[dict[str, object]]]) -> str:
    """The last probed topic that carried a message, for a readable failure."""
    reached = [topic for topic in T_PROBED if seen[topic]]
    return reached[-1] if reached else T_START


async def test_start_command_reaches_completed_with_files_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "generated"
    spec = _spec(target, correlation_id=str(uuid4()))

    run = await _drive(monkeypatch, spec, _GOOD_SOURCE)
    seen = run.seen

    assert run.arrived, (
        f"no hybrid-codegen-completed event; the chain stopped after {_stops_at(seen)}"
    )
    assert len(seen[T_COMPLETED]) == 1
    assert run.completed_correlation_ids == [str(run.start_correlation_id)]
    completed = seen[T_COMPLETED][0]
    assert completed["status"] == "completed", completed
    written = [Path(str(p)) for p in cast("list[object]", completed["written_paths"])]
    # OMN-21152: the canonical node package layout — six files under
    # <target>/omnimarket/nodes/node_upper_case_text/ and the files that live
    # outside the package; no package root, which is the target's own.
    pkg = target / "omnimarket" / "nodes" / "node_upper_case_text"
    assert {p.relative_to(target).as_posix() for p in written} == {
        "omnimarket/nodes/node_upper_case_text/__init__.py",
        "omnimarket/nodes/node_upper_case_text/contract.yaml",
        "omnimarket/nodes/node_upper_case_text/metadata.yaml",
        "omnimarket/nodes/node_upper_case_text/handlers/__init__.py",
        "omnimarket/nodes/node_upper_case_text/handlers/handler_upper_case_text.py",
        "omnimarket/nodes/node_upper_case_text/models/__init__.py",
        "omnimarket/nodes/node_upper_case_text/models/model_upper_case_text.py",
        "omnimarket/nodes/node_upper_case_text/tests/__init__.py",
        "omnimarket/nodes/node_upper_case_text/tests/test_handler_upper_case_text.py",
        "omnimarket/nodes/node_upper_case_text/.rsd_provenance.json",
        "repository/tests/nodes/node_upper_case_text/__init__.py",
        "repository/tests/nodes/node_upper_case_text/test_upper_case_text.py",
        "repository/config/test_file_durations.d/"
        "tests__nodes__node_upper_case_text__test_upper_case_text.json",
        "repository/pyproject.toml.entry-point",
    }
    assert all(p.is_file() and target in p.parents for p in written)
    handler = pkg / "handlers" / "handler_upper_case_text.py"
    assert "return ModelUpperCaseTextResult(" in handler.read_text()


async def test_every_hop_publishes_exactly_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec(tmp_path / "generated", correlation_id=str(uuid4()))

    run = await _drive(monkeypatch, spec, _GOOD_SOURCE)
    seen = run.seen

    assert run.arrived, f"the chain stopped after {_stops_at(seen)}"
    counts = {topic: len(seen[topic]) for topic in T_PROBED}
    assert counts == dict.fromkeys(T_PROBED, 1), counts


async def test_validation_failed_completes_rejected_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "generated"
    spec = _spec(target, correlation_id=str(uuid4()))

    run = await _drive(monkeypatch, spec, _STUB_SOURCE)
    seen = run.seen

    assert run.arrived, (
        f"no hybrid-codegen-completed event; the chain stopped after {_stops_at(seen)}"
    )
    completed = seen[T_COMPLETED][0]
    assert completed["status"] == "rejected_validation", completed
    assert completed["written_paths"] == []
    assert completed["issues"], "a rejection must say why"
    assert not target.exists() or not any(target.rglob("*"))
    assert seen["onex.cmd.omnimarket.mypy-check-requested.v1"] == []
    assert seen["onex.cmd.omnimarket.codegen-file-write.v1"] == []


async def test_typecheck_failed_completes_rejected_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "generated"
    spec = _spec(target, correlation_id=str(uuid4()))

    run = await _drive(monkeypatch, spec, _TYPE_ERROR_SOURCE)
    seen = run.seen

    assert run.arrived, (
        f"no hybrid-codegen-completed event; the chain stopped after {_stops_at(seen)}"
    )
    completed = seen[T_COMPLETED][0]
    assert completed["status"] == "rejected_typecheck", completed
    assert completed["written_paths"] == []
    assert completed["issues"], "a rejection must say why"
    assert not target.exists() or not any(target.rglob("*"))
    assert seen["onex.cmd.omnimarket.contract-serialize-requested.v1"] == []
    assert seen["onex.cmd.omnimarket.codegen-file-write.v1"] == []


async def test_generated_package_loads_through_contract_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-21152: the generated node package is a real loadable contract.

    The output the factory writes to a temp directory is loaded through the
    runtime's own contract loader (``discover_contracts_from_paths``, the same
    entry the boot test above uses for the factory's own contracts): the
    contract parses with the package name, and its ``handler_routing`` names
    the generated class at its canonical dotted module. The handler module
    itself is imported from the temp tree in a fresh interpreter (the test
    process already hosts the real ``omnimarket`` package, so the generated
    tree can only be imported cleanly in a child). Finally the omnibase_core
    provenance-stamp gate is run read-only against the generated tree and must
    exit 0.
    """
    import subprocess
    import sys

    target = tmp_path / "generated"
    spec = _spec(target, correlation_id=str(uuid4()))

    run = await _drive(monkeypatch, spec, _GOOD_SOURCE)
    assert run.arrived, "factory run did not complete; loader test has no tree"

    pkg_dir = target / "omnimarket" / "nodes" / "node_upper_case_text"
    # The package roots are the target's own, never the factory's: a scratch
    # target has none, so the loader probe writes them here.
    for root in (target / "omnimarket", target / "omnimarket" / "nodes"):
        (root / "__init__.py").write_text("", encoding="utf-8")
    manifest = discover_contracts_from_paths([pkg_dir / "contract.yaml"])
    assert not manifest.errors, manifest.errors
    assert len(manifest.contracts) == 1
    contract = manifest.contracts[0]
    assert contract.name == "node_upper_case_text"
    assert contract.node_type == "compute"
    routing = contract.handler_routing
    assert routing is not None
    assert routing.handlers[0].handler.name == "HandlerUpperCaseText"
    assert (
        routing.handlers[0].handler.module
        == "omnimarket.nodes.node_upper_case_text.handlers.handler_upper_case_text"
    )

    # The generated package imports from the temp tree and exposes the class.
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "import importlib; m = importlib.import_module(sys.argv[2]); "
            "assert hasattr(m, 'HandlerUpperCaseText'); "
            "r = importlib.import_module("
            "'omnimarket.nodes.node_upper_case_text.models.model_upper_case_text'); "
            "out = m.HandlerUpperCaseText().handle(r.ModelUpperCaseTextRequest(name='hi')); "
            "assert out.greeting == 'HI'",
            str(target),
            "omnimarket.nodes.node_upper_case_text.handlers.handler_upper_case_text",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert probe.returncode == 0, probe.stderr

    # The omnibase_core provenance-stamp gate (read-only sibling checkout, the
    # same ../omnibase_core location CI clones) accepts the generated tree:
    # the stamp's digests recompute clean.
    repo_root = Path(__file__).resolve().parents[3]
    gate = (
        repo_root.parent
        / "omnibase_core"
        / "scripts"
        / "ci"
        / "rsd_provenance_stamp.py"
    )
    if not gate.is_file():
        pytest.skip("no sibling omnibase_core checkout for the provenance gate")
    gate_run = subprocess.run(
        [
            sys.executable,
            str(gate),
            "--src-root",
            str(target),
            "--package",
            "omnimarket",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert gate_run.returncode == 0, gate_run.stdout + gate_run.stderr
    assert "checked 1 node(s)" in gate_run.stdout, gate_run.stdout
