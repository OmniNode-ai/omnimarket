# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start effect: one action per request through the injected transport, and the overlay it reads."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from omnibase_spi.contracts.services import (
    ModelLaneHostRef,
    ModelLaneReadEngineExitResult,
    ModelLaneStartEngineResult,
    ModelLaneStopEngineResult,
)
from omnibase_spi.protocols.lane import ProtocolLaneHostTransport

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_scripted_transport import (
    ScriptedLaneHostTransport,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_ssh_transport import (
    SshLaneHostTransport,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_effect import (
    EnumRemoteLaneStartAction as Action,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_effect import (
    EnumRemoteLaneStartOutcome as Outcome,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_effect import (
    ModelRemoteLaneStartRequest,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_overlay import (
    OVERLAY_ID,
    ModelRemoteLaneStartEffectOverlay,
)
from omnimarket.nodes.node_remote_lane_start_effect.operations.lane_host_operations import (
    LaneHostOperations,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.support import (
    SHA,
    install_overlay,
    overlay_values,
)

pytestmark = pytest.mark.unit

HOST = ModelLaneHostRef(name="host-a", target="host-a.example.test")
EFFECT_KEYS = tuple(ModelRemoteLaneStartEffectOverlay.model_fields)


def _effect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: ProtocolLaneHostTransport,
    **changes: object,
) -> LaneHostOperations:
    install_overlay(monkeypatch, tmp_path, **changes)
    return LaneHostOperations(
        transport,
        load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartEffectOverlay),
    )


def _request(action: Action, **fields: object) -> ModelRemoteLaneStartRequest:
    return ModelRemoteLaneStartRequest.model_validate(
        {"action": action, "lane": "l", "run_id": "r1", "host": HOST, **fields}
    )


def test_scripted_transport_satisfies_the_protocol() -> None:
    assert isinstance(ScriptedLaneHostTransport(), ProtocolLaneHostTransport)
    assert isinstance(
        SshLaneHostTransport(
            ["ssh", "{target}", "{command}"],
            "/x/{run_id}",
            local_argv=["sh", "-c"],
            detach_argv=["setsid"],
        ),
        ProtocolLaneHostTransport,
    )


def test_each_action_reaches_the_transport_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = ScriptedLaneHostTransport(
        exits=[ModelLaneReadEngineExitResult(running=False, exit_code=7)],
        log_batches=[["a", "b"]],
    )
    effect = _effect(tmp_path, monkeypatch, transport)
    prepared = effect.handle(
        _request(Action.PREPARE_WORKTREE, repo="r", owner="o", sha=SHA)
    )
    started = effect.handle(
        _request(Action.START_ENGINE, workdir="/w", model="sonnet", brief_path="/b.md")
    )
    read = effect.handle(_request(Action.READ_ENGINE_EXIT))
    tail = effect.handle(_request(Action.READ_LOG_TAIL))
    stopped = effect.handle(_request(Action.STOP_ENGINE))
    assert [r.outcome for r in (prepared, started, read, tail, stopped)] == [
        Outcome.OK
    ] * 5
    assert (read.running, read.exit_code) == (False, 7)
    assert tail.lines == ("a", "b")
    assert transport.calls == [
        "host:prepare_worktree",
        "host:start_engine_detached",
        "host:read_engine_exit",
        "host:read_log_tail",
        "host:stop_engine",
    ]


@pytest.mark.parametrize(
    ("start", "outcome"),
    [
        (ModelLaneStartEngineResult(state="failed", error="no engine"), Outcome.FAILED),
        (ModelLaneStartEngineResult(state="unresolved"), Outcome.UNRESOLVED),
    ],
)
def test_a_start_that_fails_or_does_not_settle_is_typed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    start: ModelLaneStartEngineResult,
    outcome: Outcome,
) -> None:
    effect = _effect(tmp_path, monkeypatch, ScriptedLaneHostTransport(start=start))
    assert (
        effect.handle(
            _request(Action.START_ENGINE, workdir="/w", model="m", brief_path="/b")
        ).outcome
        is outcome
    )


def test_a_survivor_of_the_stop_is_not_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effect = _effect(
        tmp_path,
        monkeypatch,
        ScriptedLaneHostTransport(
            stop=ModelLaneStopEngineResult(confirmed=False, detail="alive")
        ),
    )
    answer = effect.handle(_request(Action.STOP_ENGINE))
    assert (answer.outcome, answer.confirmed) == (Outcome.FAILED, False)


def test_an_action_missing_a_field_is_refused_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = ScriptedLaneHostTransport()
    effect = _effect(tmp_path, monkeypatch, transport)
    answer = effect.handle(_request(Action.START_ENGINE, workdir="/w"))
    assert answer.outcome is Outcome.REFUSED
    assert "model" in (answer.error or "")
    assert "brief_path" in (answer.error or "")
    assert transport.calls == []


def test_receipt_is_written_under_the_overlay_receipt_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effect = _effect(tmp_path, monkeypatch, ScriptedLaneHostTransport())
    answer = effect.handle(
        _request(Action.WRITE_RECEIPT, receipt_json=json.dumps({"status": "done"}))
    )
    assert answer.receipt_path == str(tmp_path / "receipts" / "l" / "r1.json")
    assert json.loads(Path(answer.receipt_path).read_text(encoding="utf-8")) == {
        "status": "done"
    }


# ---------------------------------------------------------------- G-NODE: no hard-coded value


def test_config_variation_engine_argv_and_timeouts_follow_the_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []
    for argv, start_timeout, grace, prep in (
        (["one", "{model}"], 11, 3, 101),
        (["two", "{model}", "{workdir}"], 22, 4, 202),
    ):
        transport = ScriptedLaneHostTransport()
        effect = _effect(
            tmp_path,
            monkeypatch,
            transport,
            engine_argv=argv,
            start_timeout_seconds=start_timeout,
            stop_grace_seconds=grace,
            prepare_timeout_seconds=prep,
            home_candidates=[f"{{home}}/{argv[0]}"],
        )
        effect.handle(
            _request(Action.START_ENGINE, workdir="/w", model="m", brief_path="/b")
        )
        effect.handle(_request(Action.STOP_ENGINE))
        effect.handle(_request(Action.PREPARE_WORKTREE, repo="r", owner="o", sha=SHA))
        start, stop, prepare = transport.requests
        seen.append(
            (
                start.engine_argv,
                start.timeout_seconds,
                stop.grace_seconds,
                prepare.timeout_seconds,
                prepare.registry_root_candidates,
            )
        )
    assert seen == [
        (("one", "m"), 11.0, 3.0, 101.0, ("{home}/one",)),
        (("two", "m", "/w"), 22.0, 4.0, 202.0, ("{home}/two",)),
    ]


def test_config_variation_receipt_dir_follows_the_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = []
    for name in ("first", "second"):
        effect = _effect(
            tmp_path,
            monkeypatch,
            ScriptedLaneHostTransport(),
            receipt_dir=str(tmp_path / name),
        )
        paths.append(
            effect.handle(
                _request(Action.WRITE_RECEIPT, receipt_json="{}")
            ).receipt_path
        )
    assert paths == [
        str(tmp_path / "first" / "l" / "r1.json"),
        str(tmp_path / "second" / "l" / "r1.json"),
    ]


def test_config_variation_ssh_argv_and_run_dir_follow_the_overlay() -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    for ssh_argv, run_dir in (
        (["s1", "{target}", "{command}"], "/a/{run_id}"),
        (["s2", "-x", "{target}", "{command}"], "/b/{run_id}"),
    ):
        transport = SshLaneHostTransport(
            ssh_argv, run_dir, local_argv=["sh", "-c"], detach_argv=["setsid"], run=run
        )
        transport.read_engine_exit(
            __import__(
                "omnibase_spi.contracts.services", fromlist=["x"]
            ).ModelLaneReadEngineExitRequest(host=HOST, run_id="r9")
        )
    assert calls[0][0] == "s1"
    assert "/a/r9/engine.exit" in calls[0][-1]
    assert calls[1][:2] == ["s2", "-x"]
    assert "/b/r9/engine.exit" in calls[1][-1]
    assert calls[0][1] == "host-a.example.test"


@pytest.mark.parametrize("key", EFFECT_KEYS)
def test_missing_key_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    from tests.node_overlay_support import install_node_overlay

    values = overlay_values(tmp_path)
    del values[key]
    install_node_overlay(monkeypatch, tmp_path / "overlays", OVERLAY_ID, values)
    with pytest.raises(NodeOverlayError, match=key):
        load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartEffectOverlay)


# ---------------------------------------------------------------- the ssh adapter's commands


def test_ssh_adapter_runs_the_engine_in_a_session_of_its_own_and_reads_exit_and_log() -> (
    None
):
    from omnibase_spi.contracts.services import (
        ModelLaneReadLogTailRequest,
        ModelLaneStartEngineRequest,
        ModelLaneStopEngineRequest,
    )

    commands: list[str] = []
    replies = iter(["STARTED 4242\n", "line one\nline two\npartial", "CONFIRMED\n"])

    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        commands.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, next(replies), "")

    transport = SshLaneHostTransport(
        ["ssh", "{target}", "{command}"],
        "/runs/{run_id}",
        local_argv=["sh", "-c"],
        detach_argv=["setsid"],
        run=run,
    )
    started = transport.start_engine_detached(
        ModelLaneStartEngineRequest(
            host=HOST,
            lane="l",
            run_id="r1",
            workdir="/w",
            engine_argv=("engine", "--flag"),
            timeout_seconds=5,
        )
    )
    tail = transport.read_log_tail(
        ModelLaneReadLogTailRequest(host=HOST, run_id="r1", offset=0)
    )
    stopped = transport.stop_engine(
        ModelLaneStopEngineRequest(host=HOST, run_id="r1", grace_seconds=2)
    )
    assert (started.state, started.session_id) == ("started", "4242")
    assert "setsid" in commands[0]
    assert "/runs/r1/engine.exit" in commands[0]
    assert tail.lines == ("line one", "line two")
    assert tail.next_offset == len("line one\nline two\n")
    assert stopped.confirmed is True
    assert "kill -TERM" in commands[2]


def test_ssh_adapter_start_timeout_is_unresolved() -> None:
    from omnibase_spi.contracts.services import ModelLaneStartEngineRequest

    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 1)

    transport = SshLaneHostTransport(
        ["ssh", "{target}", "{command}"],
        "/runs/{run_id}",
        local_argv=["sh", "-c"],
        detach_argv=["setsid"],
        run=run,
    )
    answer = transport.start_engine_detached(
        ModelLaneStartEngineRequest(
            host=HOST,
            lane="l",
            run_id="r1",
            workdir="/w",
            engine_argv=("e",),
            timeout_seconds=1,
        )
    )
    assert answer.state == "unresolved"


class _Container:
    """A container holding one service per protocol, as the runtime's boot container does."""

    def __init__(self, services: dict[object, object]) -> None:
        self.services = services

    def get_service(self, key: object) -> object:
        return self.services[key]


def test_boot_handler_resolves_the_transport_from_the_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_remote_lane_start_effect.handlers.handler_remote_lane_start import (
        HandlerRemoteLaneStart,
    )

    install_overlay(monkeypatch, tmp_path)
    transport = ScriptedLaneHostTransport()
    handler = HandlerRemoteLaneStart(
        cast(Any, _Container({ProtocolLaneHostTransport: transport}))
    )
    answer = handler.handle(_request(Action.READ_ENGINE_EXIT))
    assert answer.outcome is Outcome.OK
    assert transport.calls == ["host:read_engine_exit"]
