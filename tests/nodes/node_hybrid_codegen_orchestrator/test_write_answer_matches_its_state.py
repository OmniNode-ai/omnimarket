# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A write answer ends completed only when it matches its own state (OMN-28669).

The answers here come from the real writer against a real folder; each refused
case then changes one thing in that genuine answer, or in what the writer finds
on disk. The comparison is against the files the answer's OWN state describes:
a whole, genuine answer of another run is not covered by these tests.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.codegen.models import (
    EnumCodegenStatus,
    ModelCodegenCompleted,
    ModelCodegenHandlerTestResult,
    ModelCodegenPipelineState,
    ModelFileWriteCommand,
)
from omnimarket.models.model_codegen_spec import ModelCodegenSpec
from omnimarket.nodes.node_codegen_file_writer_effect.handlers.handler_codegen_file_writer import (
    HandlerCodegenFileWriter,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.handler_hybrid_codegen_orchestrator import (
    HandlerHybridCodegenOrchestrator,
)

pytestmark = pytest.mark.unit

_MISMATCH = "write_receipt_mismatch"
_ORCHESTRATOR_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_hybrid_codegen_orchestrator/contract.yaml"
)


def _declared_answer_model() -> type:
    """The write-answer model the orchestrator's contract names.

    Read from the contract so these tests load wherever the model is defined.
    """
    contract = yaml.safe_load(_ORCHESTRATOR_CONTRACT.read_text())
    for entry in contract["handler_routing"]["handlers"]:
        declared = entry["event_model"]
        if declared["name"] == "ModelFileWriteResult":
            module = importlib.import_module(declared["module"])
            return getattr(module, declared["name"])
    raise AssertionError("the contract declares no write answer")


ModelFileWriteResult = _declared_answer_model()

_FILES_WRITTEN = "onex.evt.omnimarket.codegen-files-written.v1"
_COMPLETED = "onex.evt.omnimarket.hybrid-codegen-completed.v1"
_PACKAGE = "omnimarket/nodes/node_greeter_compute"
_HANDLER = f"{_PACKAGE}/handlers/handler_greeter_compute.py"
_MODELS = f"{_PACKAGE}/models/model_greeter_compute.py"
_EMPTY_ONE = f"{_PACKAGE}/models/__init__.py"
_EMPTY_TWO = f"{_PACKAGE}/tests/__init__.py"


def _state(
    target_root: str, *, correlation_id: str = "run-one"
) -> ModelCodegenPipelineState:
    spec = ModelCodegenSpec(
        inputs={"name": {"type": "str"}},
        outputs={"greeting": {"type": "str"}},
        rule="Greet by name.",
        node_name="NodeGreeterCompute",
        namespace="ns",
        archetype="compute",
        target_root=target_root,
        correlation_id=correlation_id,
        handler_test_source="def test_x() -> None:\n    assert True\n",
    )
    return ModelCodegenPipelineState(
        spec=spec,
        correlation_id=correlation_id,
        source_text="class NodeGreeterCompute:\n    pass\n",
        models_source="X = 1\n",
        contract_yaml="metadata: {}\n",
    )


def _command(state: ModelCodegenPipelineState) -> ModelFileWriteCommand:
    emitted = HandlerHybridCodegenOrchestrator().handle(
        ModelCodegenHandlerTestResult(
            state=state,
            real_outcome="passed",
            mutant_outcome="failed",
            grade_status="pass",
            accepted=True,
        )
    )
    assert isinstance(emitted, ModelFileWriteCommand)
    return emitted


def _write(state: ModelCodegenPipelineState) -> ModelFileWriteResult:
    return HandlerCodegenFileWriter().handle(_command(state))


def _end(answer: ModelFileWriteResult) -> ModelCodegenCompleted:
    emitted = HandlerHybridCodegenOrchestrator().handle(answer)
    assert isinstance(emitted, ModelCodegenCompleted)
    return emitted


def _assert_refused(answer: ModelFileWriteResult, *, path: str | None = None) -> None:
    end = _end(answer)
    assert end.status is EnumCodegenStatus.REJECTED_VALIDATION, "answer was counted"
    expected = (_MISMATCH,) if path is None else (_MISMATCH, path)
    assert end.issues == expected, "refusal does not name what differs"
    assert end.written_paths == (), "a refused run names a path"


def _assert_completed(answer: ModelFileWriteResult) -> None:
    end = _end(answer)
    assert end.status is EnumCodegenStatus.COMPLETED, end.issues
    assert end.written_paths == answer.written_paths
    assert end.written_paths, "completed without a path"


@pytest.fixture
def genuine(tmp_path: Path) -> ModelFileWriteResult:
    return _write(_state(str(tmp_path / "out")))


def _entry(answer: ModelFileWriteResult, relative_path: str) -> int:
    return [e.relative_path for e in answer.entries].index(relative_path)


def _with_entry(
    answer: ModelFileWriteResult, relative_path: str, **update: str
) -> ModelFileWriteResult:
    entries = list(answer.entries)
    index = _entry(answer, relative_path)
    entries[index] = entries[index].model_copy(update=update)
    return answer.model_copy(
        update={
            "entries": tuple(entries),
            "written_paths": tuple(e.absolute_path for e in entries),
        }
    )


# --- refused ---------------------------------------------------------------


def test_write_answer_matches_its_state_refuses_no_paths(tmp_path: Path) -> None:
    state = _state(str(tmp_path / "out"))
    end = _end(ModelFileWriteResult(state=state, written_paths=()))
    assert end.status is not EnumCodegenStatus.COMPLETED, "no paths ended completed"


def test_write_answer_matches_its_state_refuses_emptied_genuine_answer(
    genuine: ModelFileWriteResult,
) -> None:
    emptied = genuine.model_copy(update={"written_paths": (), "entries": ()})
    end = _end(emptied)
    assert end.status is EnumCodegenStatus.REJECTED_VALIDATION
    assert end.issues[0] == _MISMATCH


def test_write_answer_matches_its_state_refuses_old_wire_form(
    genuine: ModelFileWriteResult,
) -> None:
    wire = genuine.model_dump(mode="json")
    old = {"state": wire["state"], "written_paths": wire["written_paths"]}
    _assert_refused(ModelFileWriteResult.model_validate_json(json.dumps(old)))


async def test_write_answer_matches_its_state_refuses_old_form_off_the_bus(
    genuine: ModelFileWriteResult,
) -> None:
    wire = genuine.model_dump(mode="json")
    old = {"state": wire["state"], "written_paths": wire["written_paths"]}
    manifest = discover_contracts_from_paths([_ORCHESTRATOR_CONTRACT])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="write-answer", group="write-answer")
    await bus.start()
    ends: list[dict[str, object]] = []
    arrived = asyncio.Event()

    async def _collect(message: object) -> None:
        body = json.loads(bytes(getattr(message, "value", b"")))
        ends.append(body.get("payload", body))
        arrived.set()

    await bus.subscribe(_COMPLETED, on_message=_collect, group_id="probe")
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    engine.freeze()
    envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload=old, correlation_id=uuid4(), event_type=_FILES_WRITTEN
    )
    await bus.publish(
        _FILES_WRITTEN, None, envelope.model_dump_json().encode("utf-8"), None
    )
    await asyncio.wait_for(arrived.wait(), timeout=30)
    await bus.close()
    assert [e["status"] for e in ends] == ["rejected_validation"], ends
    assert ends[0]["issues"] == [_MISMATCH]


def test_write_answer_matches_its_state_refuses_changed_state_root(
    genuine: ModelFileWriteResult, tmp_path: Path
) -> None:
    spec = genuine.state.spec.model_copy(update={"target_root": str(tmp_path / "b")})
    state = genuine.state.model_copy(update={"spec": spec})
    _assert_refused(genuine.model_copy(update={"state": state}))


@pytest.mark.parametrize(
    "missing",
    [
        _HANDLER,
        f"{_PACKAGE}/.rsd_provenance.json",
        "omnimarket/__init__.py",
        "omnimarket/nodes/__init__.py",
    ],
)
def test_write_answer_matches_its_state_refuses_a_missing_file(
    genuine: ModelFileWriteResult, missing: str
) -> None:
    entries = tuple(e for e in genuine.entries if e.relative_path != missing)
    _assert_refused(
        genuine.model_copy(
            update={
                "entries": entries,
                "written_paths": tuple(e.absolute_path for e in entries),
            }
        ),
        path=missing,
    )


def test_write_answer_matches_its_state_refuses_an_extra_file(
    genuine: ModelFileWriteResult,
) -> None:
    extra = genuine.entries[0].model_copy(
        update={
            "relative_path": "extra.py",
            "absolute_path": f"{genuine.resolved_root}/extra.py",
        }
    )
    entries = (*genuine.entries, extra)
    _assert_refused(
        genuine.model_copy(
            update={
                "entries": entries,
                "written_paths": tuple(e.absolute_path for e in entries),
            }
        ),
        path="extra.py",
    )


def test_write_answer_matches_its_state_refuses_a_path_twice(
    genuine: ModelFileWriteResult,
) -> None:
    again = genuine.entries[_entry(genuine, _HANDLER)]
    entries = (*genuine.entries, again)
    _assert_refused(
        genuine.model_copy(
            update={
                "entries": entries,
                "written_paths": tuple(e.absolute_path for e in entries),
            }
        ),
        path=_HANDLER,
    )


def test_write_answer_matches_its_state_refuses_swapped_paths(
    genuine: ModelFileWriteResult,
) -> None:
    one = genuine.entries[_entry(genuine, _HANDLER)].absolute_path
    two = genuine.entries[_entry(genuine, _MODELS)].absolute_path
    swapped = _with_entry(
        _with_entry(genuine, _HANDLER, absolute_path=two),
        _MODELS,
        absolute_path=one,
    )
    _assert_refused(swapped, path=_HANDLER)


def test_write_answer_matches_its_state_refuses_two_empty_files_at_one_path(
    genuine: ModelFileWriteResult,
) -> None:
    one = genuine.entries[_entry(genuine, _EMPTY_ONE)].absolute_path
    _assert_refused(
        _with_entry(genuine, _EMPTY_TWO, absolute_path=one), path=_EMPTY_TWO
    )


def test_write_answer_matches_its_state_refuses_another_root(
    genuine: ModelFileWriteResult,
) -> None:
    other = f"{genuine.resolved_root}-other"
    entries = tuple(
        e.model_copy(update={"absolute_path": f"{other}/{e.relative_path}"})
        for e in genuine.entries
    )
    _assert_refused(
        genuine.model_copy(
            update={
                "resolved_root": other,
                "entries": entries,
                "written_paths": tuple(e.absolute_path for e in entries),
            }
        )
    )


@pytest.mark.parametrize("root", ["out", "/srv/a/../b", ""])
def test_write_answer_matches_its_state_refuses_an_unusable_root(
    genuine: ModelFileWriteResult, root: str
) -> None:
    entries = tuple(
        e.model_copy(
            update={"absolute_path": str(Path(root) / e.relative_path)},
        )
        for e in genuine.entries
    )
    _assert_refused(
        genuine.model_copy(
            update={
                "resolved_root": root,
                "resolved_spec_root": root,
                "entries": entries,
                "written_paths": tuple(e.absolute_path for e in entries),
            }
        )
    )


@pytest.mark.parametrize(
    "paths",
    [
        lambda _: (),
        lambda p: p[:-1],
        lambda p: (*p, p[0]),
        lambda p: (*p[:-1], "/srv/elsewhere.py"),
    ],
    ids=["empty", "one-short", "one-twice", "one-foreign"],
)
def test_write_answer_matches_its_state_refuses_contradicting_written_paths(
    genuine: ModelFileWriteResult,
    paths: Callable[[tuple[str, ...]], tuple[str, ...]],
) -> None:
    _assert_refused(
        genuine.model_copy(update={"written_paths": paths(genuine.written_paths)})
    )


def test_write_answer_matches_its_state_refuses_other_content(
    genuine: ModelFileWriteResult,
) -> None:
    other = genuine.entries[_entry(genuine, _MODELS)].sha256
    _assert_refused(_with_entry(genuine, _HANDLER, sha256=other), path=_HANDLER)


@pytest.mark.parametrize(
    "change",
    [lambda data: data + b"# late\n", lambda data: data.replace(b"\n", b"\r\n")],
    ids=["content-changed-before-readback", "line-end-changed"],
)
def test_write_answer_matches_its_state_refuses_what_disk_holds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[bytes], bytes],
) -> None:
    real = Path.write_bytes

    def _changed(self: Path, data: bytes) -> int:
        return real(
            self, change(data) if self.name == "model_greeter_compute.py" else data
        )

    monkeypatch.setattr(Path, "write_bytes", _changed)
    answer = _write(_state(str(tmp_path / "out")))
    _assert_refused(answer, path=_MODELS)


def test_write_answer_matches_its_state_refuses_an_unreadable_empty_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.read_bytes

    def _unreadable(self: Path) -> bytes:
        if self.parent.name == "models" and self.name == "__init__.py":
            raise OSError("cannot read back")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", _unreadable)
    answer = _write(_state(str(tmp_path / "out")))
    assert answer.entries[_entry(answer, _EMPTY_ONE)].sha256 == ""
    _assert_refused(answer, path=_EMPTY_ONE)


def test_write_answer_matches_its_state_refuses_linked_paths_with_other_content(
    tmp_path: Path,
) -> None:
    root = tmp_path / "out"
    handler, models = root / _HANDLER, root / _MODELS
    handler.parent.mkdir(parents=True)
    models.parent.mkdir(parents=True)
    handler.write_bytes(b"")
    os.link(handler, models)
    _assert_refused(_write(_state(str(root))), path=_HANDLER)


def test_write_answer_matches_its_state_refuses_unreadable_contract_text(
    genuine: ModelFileWriteResult,
) -> None:
    state = genuine.state.model_copy(update={"contract_yaml": "a: ["})
    _assert_refused(genuine.model_copy(update={"state": state}))


@pytest.mark.parametrize(
    ("state_run", "spec_run"),
    [("", ""), ("run-one", "run-two"), ("run-one", ""), ("", "run-one")],
)
def test_write_answer_matches_its_state_refuses_a_state_without_one_run(
    genuine: ModelFileWriteResult, state_run: str, spec_run: str
) -> None:
    spec = genuine.state.spec.model_copy(update={"correlation_id": spec_run})
    state = genuine.state.model_copy(update={"spec": spec, "correlation_id": state_run})
    _assert_refused(genuine.model_copy(update={"state": state}))


# --- right -----------------------------------------------------------------


def test_write_answer_matches_its_state_completes_a_genuine_write(
    genuine: ModelFileWriteResult,
) -> None:
    assert [e.sha256 for e in genuine.entries if e.relative_path == _EMPTY_ONE] != [""]
    _assert_completed(genuine)


def test_write_answer_matches_its_state_completes_the_same_request_twice(
    tmp_path: Path,
) -> None:
    state = _state(str(tmp_path / "out"))
    _assert_completed(_write(state))
    _assert_completed(_write(state))


def test_write_answer_matches_its_state_completes_in_any_order(
    genuine: ModelFileWriteResult,
) -> None:
    _assert_completed(
        genuine.model_copy(
            update={
                "entries": genuine.entries[::-1],
                "written_paths": genuine.written_paths[::-1],
            }
        )
    )


def test_write_answer_matches_its_state_completes_a_relative_asked_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _assert_completed(_write(_state("build/out")))


def test_write_answer_matches_its_state_completes_a_symlinked_root(
    tmp_path: Path,
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    _assert_completed(_write(_state(str(tmp_path / "link"))))


def test_write_answer_matches_its_state_completes_linked_paths_with_one_content(
    tmp_path: Path,
) -> None:
    root = tmp_path / "out"
    one, two = root / _EMPTY_ONE, root / _EMPTY_TWO
    one.parent.mkdir(parents=True)
    two.parent.mkdir(parents=True)
    one.write_bytes(b"")
    os.link(one, two)
    _assert_completed(_write(_state(str(root))))
