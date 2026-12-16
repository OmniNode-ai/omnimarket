# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger-durability probe names a read command whose executable is absent (OMN-23588).

A unit that sets the read command to a binary the host lacks used to read UNKNOWN on a file error
every hour (``durable-read-failed-read-command-failed-filenotfounderror``). The probe now names the
path (``read-command-binary-absent:<path>``, source-unreadable) before it appends anything, and
uses the registry root's dispatch venv copy of the executable when the declared one is absent
(the interpreter fallback of the ledger rows reader, OMN-26387).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnimarket.models.model_host_reading import (
    EnumHostProbe,
    ModelHostReadingCommand,
    ModelProbeReading,
)
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_host_reading_effect.handlers.handler_host_reading import (
    HandlerHostReading,
)
from omnimarket.nodes.node_host_reading_effect.handlers.probe_ledger_durability import (
    read_durability,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_host_reading_effect.host_reading_support import (
    LEDGER_HOST,
    RUN_AT,
    World,
)
from tests.nodes.node_host_reading_effect.test_ledger_durability_probe import (
    ACTOR,
    Clock,
    LateStore,
    durability_overlay,
    settings,
)

pytestmark = pytest.mark.unit

READ_ENV = "ONEX_LEDGER_BUS_READ_COMMAND"


def _absent_probe(path: str) -> tuple[InMemoryLedger, Clock, ModelProbeReading]:
    clock = Clock()
    store = InMemoryLedger()
    reading = read_durability(
        settings(),
        host=LEDGER_HOST,
        actor=ACTOR,
        appender=store,
        reader=store,
        clock=clock,
        sleep=clock.sleep,
        read_binary_absent=path,
    )
    return store, clock, reading


def test_a_probe_with_a_missing_executable_names_the_path_and_appends_nothing() -> None:
    store, clock, reading = _absent_probe("/nowhere/bin/onex")
    assert reading.verdict is EnumReadingVerdict.UNKNOWN
    assert reading.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
    assert reading.reasons == ("read-command-binary-absent:/nowhere/bin/onex",)
    assert store.lines == []
    assert clock.slept == []


def test_the_absent_binary_reading_never_carries_the_old_reason() -> None:
    _store, _clock, reading = _absent_probe("/nowhere/bin/onex")
    assert not reading.reasons[0].startswith("durable-read-failed")


def test_without_an_absent_binary_the_probe_reads_as_before() -> None:
    clock = Clock()
    store = LateStore(clock, lag=0)
    reading = read_durability(
        settings(),
        host=LEDGER_HOST,
        actor=ACTOR,
        appender=store,
        reader=store,
        clock=clock,
        sleep=clock.sleep,
    )
    assert reading.verdict is EnumReadingVerdict.WORKING
    assert len(store.lines) == 1


def _handler(
    world: World, environ: dict[str, str], store: InMemoryLedger
) -> HandlerHostReading:
    # The clock moves only when the probe sleeps, so a handler that polls past the deadline ends
    # at once instead of looping on a frozen clock (a frozen clock hung the control at the base).
    clock = Clock(RUN_AT)
    return HandlerHostReading(
        overlay=durability_overlay(),
        host=LEDGER_HOST,
        files=world.files,
        appender=None,
        clock=clock,
        sleep=clock.sleep,
        environ=environ,
        probe_appender=store,
        durable_reader=store,
    )


def _durability() -> ModelHostReadingCommand:
    return ModelHostReadingCommand(
        correlation_id="c", probes=(EnumHostProbe.LEDGER_DURABILITY,), write=False
    )


def test_the_handler_names_the_declared_executable_when_no_fallback_exists(
    tmp_path: Path,
) -> None:
    world = World("memory", tmp_path)
    missing = tmp_path / "nowhere" / "bin" / "onex"
    environ = {**world.environ, READ_ENV: f"{missing} ledger query --stdin"}
    store = InMemoryLedger()
    result = _handler(world, environ, store).handle(_durability())
    assert result.probes[0].verdict is EnumReadingVerdict.UNKNOWN
    assert result.probes[0].outcome is EnumReadingOutcome.SOURCE_UNREADABLE
    assert result.probes[0].reasons == (f"read-command-binary-absent:{missing}",)
    assert store.lines == []


def test_the_registry_root_copy_of_the_executable_is_used_when_the_declared_one_is_absent(
    tmp_path: Path,
) -> None:
    from omnimarket.handlers.ledger_read_command_route import (
        resolve_read_command,
    )

    world = World("memory", tmp_path)
    venv_bin = Path(world.environ["OMNI_HOME"]) / ".onex-dispatch-venv" / "bin"
    venv_bin.mkdir(parents=True)
    fallback = venv_bin / "onex"
    fallback.write_text("#!/bin/sh\n", encoding="utf-8")
    fallback.chmod(0o755)
    missing = tmp_path / "nowhere" / "bin" / "onex"
    environ = {**world.environ, READ_ENV: f"{missing} ledger query --stdin"}
    durability = durability_overlay().durability
    assert durability is not None
    route = durability.read
    resolved = resolve_read_command(route.command_env, environ)
    assert resolved.absent is None
    assert resolved.environ[READ_ENV] == f"{fallback} ledger query --stdin"
    # a declared executable that exists is left as declared
    present = {**world.environ, READ_ENV: "/bin/true ledger query --stdin"}
    assert resolve_read_command(route.command_env, present).environ == present
    # a fallback that is not executable is not used
    fallback.chmod(0o644)
    assert os.access(fallback, os.X_OK) is False
    refused = resolve_read_command(route.command_env, environ)
    assert refused.absent == str(missing)
