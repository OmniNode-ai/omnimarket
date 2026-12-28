# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The long-running waker of one agent, run by its host unit (OMN-28238).

``python -m omnimarket.nodes.node_agent_message_client_effect.runtime_agent_wake --settings <file>
--workspace-root <dir>`` (the root holding the bus lane declaration, which the unit passes in)

It takes the agent message topic from its end with no consumer group, so a record addressed to the agent wakes
it at once; the record is only the signal, and the answer is decided by one pass over the client's own read. A
pass also runs at start (what arrived while it was down), when a held or failed message is due again, and every
``safety_pass_seconds``. One process per state file. A restart clears a tripped stop; the stop itself exits 0,
so a unit that restarts on failure leaves it stopped.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import functools
import json
import os
import sys
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path

import yaml

from omnimarket.delegated_test_loop.lane_bus import open_lab_run_bus
from omnimarket.handlers.bus_binding.select import positional_opener
from omnimarket.nodes.node_agent_message_client_effect.adapter_agent_turn import (
    AgentTurnSocket,
)
from omnimarket.nodes.node_agent_message_client_effect.adapter_bus_node import (
    bus_runtime,
)
from omnimarket.nodes.node_agent_message_client_effect.agent_wake_settings import (
    load_agent_wake_config,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
    AgentWakeRefusalError,
    HandlerAgentWake,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_wake import (
    ModelAgentWakeConfig,
    ModelAgentWakeReport,
    ModelAgentWakeRequest,
    ModelAgentWakeState,
)
from omnimarket.nodes.node_agent_message_client_effect.runtime import BusSettings
from omnimarket.nodes.node_agent_message_effect.container.container_agent_message_effect import (
    create_directory,
)
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    decode_message,
    load_contract,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.protocol_ungrouped_bus import (
    require_ungrouped,
)
from omnimarket.protocols.protocol_agent_sender_registry import (
    ProtocolAgentSenderRegistry,
)

_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_agent_message_client_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["agent_wake_bounds"]
_MAX_BACKOFF_SECONDS: float = _BOUNDS["max_backoff_seconds"]


def read_state(path: Path) -> ModelAgentWakeState:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ModelAgentWakeState()
    return ModelAgentWakeState.model_validate_json(text)


def write_state(path: Path, state: ModelAgentWakeState) -> None:
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(state.model_dump_json())
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def is_addressed_to(value: bytes, name: str) -> bool:
    try:
        return decode_message(value).to == name
    except ValueError:
        return False


def run_pass(
    config: ModelAgentWakeConfig,
    *,
    handler: HandlerAgentWake,
    workspace_root: Path | None,
) -> ModelAgentWakeReport:
    path = Path(config.state_file)
    state = read_state(path)
    if state.unreported_replies:
        # Flush before a second interruption can replace the checkpoint.
        # Repeated diagnostics share the inbound id. Never repeat a send.
        _log(
            {"failed": [f.model_dump(mode="json") for f in state.interrupted_replies()]}
        )
        state = state.model_copy(update={"unreported_replies": ()})
    return handler.handle(
        ModelAgentWakeRequest(config=config, state=state),
        runtime=bus_runtime(
            BusSettings(bus_lane=config.bus_lane, omnibase_path=workspace_root)
        ),
        turn=AgentTurnSocket(
            config.turn_address, timeout_seconds=config.turn_timeout_seconds
        ),
        checkpoint=lambda state: write_state(path, state),
    )


def _log(line: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


async def _public_lookup(
    config: ModelAgentWakeConfig, directory: Callable[[], ProtocolAgentSenderRegistry]
) -> str:
    """Check the configured public records only. This never authorizes a turn."""
    try:
        async with asyncio.timeout(config.retry_delay_seconds):
            registry = directory()
            for sender in config.allowed_senders:
                if await registry.lookup(sender) is None:
                    return "unresolved"
    except Exception:  # An unavailable reader is a status, not a bus reconnect.
        return "unavailable"
    return "resolved"


async def _listen(
    config: ModelAgentWakeConfig,
    one_pass: Callable[[ModelAgentWakeConfig], ModelAgentWakeReport],
    workspace_root: Path | None = None,
    *,
    directory: Callable[[], ProtocolAgentSenderRegistry] | None = None,
) -> int:
    topic = str(load_contract()["event_bus"]["publish_topics"][0])
    open_bus = positional_opener(open_lab_run_bus)
    async with open_bus("kafka", config.bus_lane, None, workspace_root) as bus:
        wake = asyncio.Event()
        wake.set()

        async def on_record(record: object) -> None:
            if is_addressed_to(getattr(record, "value", b""), config.agent_name):
                wake.set()

        unsubscribe = await require_ungrouped(bus).subscribe_ungrouped(topic, on_record)
        _log({"listening": config.agent_name})
        waiting_for_directory = 0
        last_lookup = ""
        next_lookup = 0.0
        clock = asyncio.get_running_loop().time
        wait = config.safety_pass_seconds
        try:
            while True:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=wait)
                wake.clear()
                report = await asyncio.to_thread(one_pass, config)
                if report.awaiting_registration != waiting_for_directory:
                    waiting_for_directory = report.awaiting_registration
                    _log({"awaiting_registration": waiting_for_directory})
                for refusal in report.refused:
                    _log(
                        {
                            "refused": refusal.message_id,
                            "sender": refusal.sender,
                            "thread": refusal.thread,
                            "reason": refusal.reason.value,
                        }
                    )
                if report.answered or report.failed or report.held or report.stopped:
                    _log(report.model_dump(mode="json", exclude={"state", "refused"}))
                if report.stopped:
                    sys.stderr.write(
                        f"ALARM: waker for {config.agent_name} stopped: "
                        f"{report.state.stopped_reason}\n"
                    )
                    return 0
                if directory is not None and clock() >= next_lookup:
                    status = await _public_lookup(config, directory)
                    if last_lookup != status:
                        _log(
                            {"agent": config.agent_name, "public_sender_lookup": status}
                        )
                        last_lookup = status
                    next_lookup = clock() + config.safety_pass_seconds
                wait = min(
                    report.retry_after_seconds or config.safety_pass_seconds,
                    config.safety_pass_seconds,
                )
        finally:
            await unsubscribe()


async def serve(
    config: ModelAgentWakeConfig,
    *,
    handler: HandlerAgentWake,
    workspace_root: Path | None,
) -> int:
    backoff = config.retry_delay_seconds
    while True:
        try:
            one_pass = functools.partial(
                run_pass, handler=handler, workspace_root=workspace_root
            )
            return await _listen(
                config, one_pass, workspace_root, directory=create_directory
            )
        except AgentWakeRefusalError:
            raise
        except Exception as exc:  # the service boundary: a lost bus is waited out
            sys.stderr.write(
                f"bus unavailable ({type(exc).__name__}); again in {backoff:.0f}s\n"
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="runtime_agent_wake")
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--workspace-root", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        config = load_agent_wake_config(args.settings)
        if not config.state_file:
            raise AgentWakeRefusalError("state_file is unset")
        state_path = Path(config.state_file)
        lock = os.open(f"{state_path}.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.stderr.write("refused: another waker holds this state file\n")
            return 75
        state = read_state(state_path)
        if state.stopped_reason or state.consecutive_failures:
            write_state(
                state_path,
                state.model_copy(
                    update={"stopped_reason": "", "consecutive_failures": 0}
                ),
            )
        handler = HandlerAgentWake()
        return asyncio.run(
            serve(config, handler=handler, workspace_root=args.workspace_root)
        )
    except AgentWakeRefusalError as refusal:
        sys.stderr.write(f"refused: {refusal}\n")
        return refusal.exit_code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
