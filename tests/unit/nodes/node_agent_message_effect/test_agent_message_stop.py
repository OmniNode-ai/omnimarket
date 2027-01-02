# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stop switch of agent messages (OMN-28236), over the store a host really declares.

Each case builds the node as a host does: the store block in ``~/.onex/config.yaml``, the identity beside it, the
production sender directory and store reader. Only the store's HTTP server and the bus are fakes. The failure modes:

- a send or a read goes through while the stop row is there, or signs, queues or scans before it is refused;
- the answer of an earlier call is kept, so a stop or a start is seen late;
- a row whose value is empty, false or damaged reads as "go", or the value is echoed;
- a store that does not answer reads as "no row" (the store reader answers None for both), so a stop is lost;
- a host that reads the wrong folder, environment or store finds no stop row there and goes on during a stop;
- the client turns the refusal into a stack trace, a success, or an exit code that ends a relay for good.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.enums.enum_agent_message_operation import EnumAgentMessageOperation
from omnimarket.models.agent_message.model_agent_message_request import (
    ModelAgentMessageRequest,
)
from omnimarket.models.agent_message.model_agent_message_result import (
    ModelAgentMessageResult,
)
from omnimarket.nodes.node_agent_message_client_effect.adapter_bus_node import (
    agent_message_node_factory,
    open_bus_node,
)
from omnimarket.nodes.node_agent_message_client_effect.cli import agent_message_group
from omnimarket.nodes.node_agent_message_client_effect.runtime import (
    AgentMessageRuntime,
    BusSettings,
)
from omnimarket.nodes.node_agent_message_effect.container import (
    container_agent_message_effect as container,
)
from omnimarket.nodes.node_agent_message_effect.handlers import handler_agent_message
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    HandlerAgentMessage,
)
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import make_agent
from tests.unit.nodes.node_agent_message_effect.conftest import FakeBus, message_fields
from tests.unit.nodes.node_secret_store_effect.fake_infisical import (
    CLIENT_ID,
    CLIENT_SECRET,
    PLANTED,
    PROJECT,
    FakeState,
    running_fake_store,
)

pytestmark = pytest.mark.unit

#: Spelled here and not read from the contract: an operator writes this row by hand.
STOP_ROW = ("/agent-message/policy", "messaging_stopped")
STOP_READ = ("GET", "/api/v3/secrets/raw/messaging_stopped")
MARKER_ROW = ("/agent-message/policy", "messaging_store_marker")
MARKER_READ = ("GET", "/api/v3/secrets/raw/messaging_store_marker")
LOGIN = ("POST", "/api/v1/auth/universal-auth/login")
SEND = EnumAgentMessageOperation.SEND
READ = EnumAgentMessageOperation.READ
IDENTITY_NAMES = ("host-first-name", "host-second-name")


class _Bus(FakeBus):
    """The fake bus, counting the scans of the topic."""

    def __init__(self) -> None:
        super().__init__()
        self.scans = 0

    async def read_to_end(self, topic: str) -> list[bytes]:
        self.scans += 1
        return await super().read_to_end(topic)


class _Host:
    """One host with a declared store, one registered sender and that sender's key."""

    def __init__(self, home: Path, address: str, state: FakeState) -> None:
        self.home = home
        self.state = state
        self.bus = _Bus()
        self.spool = home / "spool"
        self.address = address
        self.declare(address)
        state.secrets[MARKER_ROW] = "here"
        agent = make_agent("lane-a", "User:test-a")
        state.secrets[("/agent-message/senders", agent.name)] = json.dumps(
            {
                "principal": agent.principal,
                "key_id": agent.key_id,
                "public_key": agent.public_key_b64,
            }
        )
        state.secrets[("/agent-message/keys", agent.name)] = json.dumps(
            {
                "key_id": agent.key_id,
                "seed": agent.signing_key().seed.get_secret_value(),
            }
        )
        self.handler = HandlerAgentMessage(
            emitter=HandlerEventEmitEffect(
                publish_adapter=self.bus, spool_dir=self.spool
            ),
            bus=self.bus,
            login_principal=lambda: None,
        )

    def declare(self, address: str, **changed: str) -> None:
        onex = self.home / ".onex"
        onex.mkdir(parents=True, exist_ok=True)
        first, second = IDENTITY_NAMES
        block = {
            "provider": "infisical",
            "address": address,
            "project_id": PROJECT,
            "environment": "dev",
            "client_id_ref": first,
            "client_secret_ref": second,
            **changed,
        }
        (onex / "config.yaml").write_text(json.dumps({"secret_store": block}))
        identity = onex / "credentials.json"
        identity.write_text(json.dumps({first: CLIENT_ID, second: CLIENT_SECRET}))
        identity.chmod(0o600)

    def stop(self, value: str = "{}") -> None:
        self.state.secrets[STOP_ROW] = value

    def start(self) -> None:
        del self.state.secrets[STOP_ROW]

    def call(self, operation: EnumAgentMessageOperation) -> ModelAgentMessageResult:
        request = (
            ModelAgentMessageRequest(operation=SEND, message=message_fields())
            if operation is SEND
            else ModelAgentMessageRequest(operation=READ, to="lane-b")
        )
        return asyncio.run(self.handler.handle(request))

    def spooled(self) -> list[Path]:
        return [p for p in self.spool.rglob("*") if p.is_file()]


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Host]:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "omnibase_infra.doctor.delegation_doctor_support.default_onex_home",
        lambda: home / ".onex",
    )
    with running_fake_store() as (address, state):
        yield _Host(home, address, state)


def _refused(result: ModelAgentMessageResult) -> str | None:
    assert result.accepted is False
    assert result.published is False
    assert result.messages == ()
    return None if result.refusal is None else result.refusal.value


# ---- AC9 ----


def test_a_send_during_a_stop_is_refused_and_signs_and_queues_nothing(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed: list[object] = []
    monkeypatch.setattr(
        handler_agent_message, "sign_message", lambda *a: signed.append(a)
    )
    host.stop()
    assert _refused(host.call(SEND)) == "messaging_stopped"
    assert signed == []
    assert host.spooled() == []
    assert host.bus.records == []


def test_a_read_during_a_stop_is_refused_before_the_topic_is_scanned(
    host: _Host,
) -> None:
    assert host.call(SEND).accepted
    host.stop()
    assert _refused(host.call(READ)) == "messaging_stopped"
    assert host.bus.scans == 0


@pytest.mark.parametrize(
    "value", ["", " ", "false", "0", "no", "null", "not json", '{"by": 7}', "[]"]
)
@pytest.mark.parametrize("operation", [SEND, READ])
def test_the_row_stops_whatever_its_value_is(
    host: _Host, value: str, operation: EnumAgentMessageOperation
) -> None:
    host.stop(value)
    assert _refused(host.call(operation)) == "messaging_stopped"


def test_the_refusal_says_who_stopped_when_and_why(host: _Host) -> None:
    host.stop(
        json.dumps(
            {
                "by": "operator-a",
                "at": "2026-12-31T17:39:47Z",
                "reason": "a loop on the lab",
                "note": PLANTED,
            }
        )
    )
    detail = host.call(SEND).detail or ""
    assert "operator-a" in detail
    assert "2026-12-31T17:39:47" in detail
    assert "a loop on the lab" in detail
    assert PLANTED not in detail


@pytest.mark.parametrize(
    "value",
    [
        PLANTED,
        json.dumps({"by": PLANTED}),
        json.dumps({"by": "operator-a", "at": PLANTED, "reason": "x"}),
        json.dumps(
            {
                "by": "operator-a",
                "at": "2026-12-31T17:39:47Z",
                "reason": f"x\n{PLANTED}",
            }
        ),
    ],
)
def test_a_value_that_does_not_parse_is_not_echoed(host: _Host, value: str) -> None:
    host.stop(value)
    result = host.call(READ)
    assert _refused(result) == "messaging_stopped"
    assert PLANTED not in (result.detail or "")


# ---- AC10 ----


@pytest.mark.parametrize("operation", [SEND, READ])
def test_one_running_node_sees_a_stop_and_a_start_on_the_next_call(
    host: _Host, operation: EnumAgentMessageOperation
) -> None:
    assert host.call(operation).accepted
    host.stop()
    assert _refused(host.call(operation)) == "messaging_stopped"
    host.start()
    assert host.call(operation).accepted
    host.stop()
    assert _refused(host.call(operation)) == "messaging_stopped"


# ---- AC11 ----


def _answers(status: int, call: tuple[str, str]) -> Callable[[_Host], None]:
    def arrange(host: _Host) -> None:
        host.state.forced[call] = status

    return arrange


def _no_server(host: _Host) -> None:
    host.declare("http://127.0.0.1:9")


def _no_store_declared(host: _Host) -> None:
    (host.home / ".onex" / "config.yaml").write_text("gateway: {}\n")


def _damaged_block(host: _Host) -> None:
    (host.home / ".onex" / "config.yaml").write_text("secret_store: 7\n")


@pytest.mark.parametrize("operation", [SEND, READ])
@pytest.mark.parametrize(
    "break_store",
    [
        pytest.param(_answers(500, STOP_READ), id="store-error"),
        pytest.param(_answers(403, STOP_READ), id="no-right-to-read-the-row"),
        pytest.param(_answers(500, MARKER_READ), id="marker-store-error"),
        pytest.param(_answers(403, MARKER_READ), id="no-right-to-read-the-marker"),
        pytest.param(_answers(401, LOGIN), id="login-refused"),
        pytest.param(_no_server, id="no-server"),
        pytest.param(_no_store_declared, id="no-store-declared"),
        pytest.param(_damaged_block, id="damaged-block"),
    ],
)
def test_a_store_that_cannot_be_read_refuses(
    host: _Host,
    break_store: Callable[[_Host], None],
    operation: EnumAgentMessageOperation,
) -> None:
    break_store(host)
    result = host.call(operation)
    assert _refused(result) == "stop_state_unknown"
    assert host.spooled() == []
    assert host.bus.scans == 0
    assert PLANTED not in (result.detail or "")


def test_a_directory_that_cannot_be_built_refuses(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise OSError(PLANTED)

    monkeypatch.setattr(container, "create_directory", broken)
    result = host.call(SEND)
    assert _refused(result) == "stop_state_unknown"
    assert host.spooled() == []
    assert PLANTED not in (result.detail or "")


def test_the_call_after_the_store_answers_again_passes(host: _Host) -> None:
    host.state.forced[STOP_READ] = 503
    assert _refused(host.call(SEND)) == "stop_state_unknown"
    host.state.forced.clear()
    assert host.call(SEND).accepted


# ---- AC15 ----


def _wrong_folder(host: _Host) -> None:
    host.declare(host.address, root_folder="/another-root")


def _wrong_environment(host: _Host) -> None:
    host.declare(host.address, environment="another")


def _local_store(host: _Host) -> None:
    host.declare(host.address, provider="local")


@pytest.mark.parametrize("operation", [SEND, READ])
@pytest.mark.parametrize("misdirect", [_wrong_folder, _wrong_environment, _local_store])
def test_a_host_that_reads_the_wrong_place_is_refused_during_a_stop(
    host: _Host,
    misdirect: Callable[[_Host], None],
    operation: EnumAgentMessageOperation,
) -> None:
    host.stop()
    misdirect(host)
    result = host.call(operation)
    assert _refused(result) == "stop_state_unknown"
    assert "messaging_store_marker" in (result.detail or "")
    assert host.spooled() == []
    assert host.bus.scans == 0


@pytest.mark.parametrize("operation", [SEND, READ])
def test_one_running_node_sees_the_marker_go_and_come_on_the_next_call(
    host: _Host, operation: EnumAgentMessageOperation
) -> None:
    assert host.call(operation).accepted
    del host.state.secrets[MARKER_ROW]
    assert _refused(host.call(operation)) == "stop_state_unknown"
    host.state.secrets[MARKER_ROW] = "here"
    assert host.call(operation).accepted


@pytest.mark.parametrize("value", ["", " ", "false", "0", "null"])
@pytest.mark.parametrize("operation", [SEND, READ])
def test_the_marker_counts_whatever_its_value_is(
    host: _Host, value: str, operation: EnumAgentMessageOperation
) -> None:
    host.state.secrets[MARKER_ROW] = value
    assert host.call(operation).accepted


def test_a_stop_is_named_as_a_stop_where_the_marker_is_missing(host: _Host) -> None:
    del host.state.secrets[MARKER_ROW]
    host.stop()
    assert _refused(host.call(SEND)) == "messaging_stopped"


def test_the_value_of_the_marker_is_not_echoed(host: _Host) -> None:
    host.state.secrets[MARKER_ROW] = PLANTED
    assert host.call(SEND).accepted
    host.stop()
    assert PLANTED not in (host.call(SEND).detail or "")


# ---- the command, through the client, the node, the store reader and the store's HTTP ----


@pytest.mark.parametrize(
    ("arrange", "reason"),
    [
        (_Host.stop, "messaging_stopped"),
        (_answers(500, STOP_READ), "stop_state_unknown"),
    ],
)
@pytest.mark.parametrize("command", ["send", "read"])
def test_the_command_names_the_refusal_and_exits_as_a_problem_to_wait_for(
    host: _Host, arrange: Callable[[_Host], None], reason: str, command: str
) -> None:
    runtime = AgentMessageRuntime(
        open_node=partial(
            open_bus_node,
            BusSettings(bus="inmemory"),
            agent_message_node_factory(lambda: host.handler),
        ),
        environ={},
    )
    arguments = [command, "--to", "lane-b", "--thread", "thread-1"]
    if command == "send":
        arguments += ["--kind", "message", "--platform", "claude", "--from", "lane-a"]
        arguments += ["--text", "hello"]
    going = CliRunner().invoke(agent_message_group, arguments, obj=runtime)
    assert going.exit_code == 0, going.output
    arrange(host)
    result = CliRunner().invoke(agent_message_group, arguments, obj=runtime)
    # 3 is a problem outside the request; the Concord relay waits on it, and ends on a 2.
    assert result.exit_code == 3
    assert f"{reason}:" in result.output
