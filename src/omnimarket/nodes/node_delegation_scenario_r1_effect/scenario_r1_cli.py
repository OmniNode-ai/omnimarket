# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_delegation_scenario_r1_effect <verb>``, and the wiring of one scenario R1 run.

``run``       run scenario R1 once, write its STATUS row and emit its result on the bus (``--manual`` marks the run manual,
              which never fills a schedule slot).
``schedule``  ``install`` or ``uninstall`` the node's hourly timer.

``build_runner`` is the production wiring: the registry home, the bus commands and the run's settings under their existing
names, bound into the one container the handler resolves its wiring from.
"""

from __future__ import annotations

import shlex
import socket
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from omnimarket.handlers.delegation_readiness_scenario import scenario_main
from omnimarket.handlers.delegation_scenario_runtime import (
    build_event_sink,
    bus_appender,
    process_environment,
)
from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    SecretStoreSettingsReader,
    fill_overlay_settings,
)
from omnimarket.models.model_delegation_scenario import EnumScenarioTrigger
from omnimarket.nodes.node_delegation_scenario_r1_effect.handlers.handler_scenario_r1 import (
    HandlerScenarioR1,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect.models.model_scenario_r1_wiring import (
    ModelScenarioR1Wiring,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect.scenario_r1_loading import (
    NODE_DIR,
    NODE_MODULE,
    load_runtime,
    load_schedule,
    load_terminal_topic,
)
from omnimarket.nodes.node_delegation_scenario_r2_effect.handlers.handler_scenario_r2 import (
    HandlerSubprocessCommand,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


class WiringContainer:
    """The one service this entry binds: the run's wiring, keyed by its model."""

    def __init__(self, wiring: ModelScenarioR1Wiring) -> None:
        self._wiring = wiring

    def get_service(self, key: Any) -> Any:
        if key is not ModelScenarioR1Wiring:
            raise LookupError(f"no service bound for {key!r}")
        return self._wiring


def container_for(wiring: ModelScenarioR1Wiring) -> ModelONEXContainer:
    """The handler's container argument, typed as the platform container it stands in for."""
    return cast("ModelONEXContainer", WiringContainer(wiring))


def build_runner(
    env: Mapping[str, str] | None = None,
    *,
    trigger: EnumScenarioTrigger = EnumScenarioTrigger.SCHEDULE,
    settings_store: ProtocolSettingStore | None = None,
    settings_home: Path | None = None,
) -> HandlerScenarioR1:
    runtime = load_runtime()
    environment = fill_overlay_settings(
        dict(process_environment() if env is None else env),
        runtime.settings_overlay_relpath,
        node_dir=NODE_DIR,
        store=settings_store,
        home=settings_home,
    )
    append_argv = shlex.split(environment.get(runtime.ledger_append_command_env, ""))
    if not append_argv:
        raise RuntimeError(
            f"{runtime.ledger_append_command_env} is not set; the result has no ledger route"
        )
    host = environment.get(runtime.host_env, "").strip() or socket.gethostname()
    home = Path(environment[runtime.home_env])
    wiring = ModelScenarioR1Wiring(
        runtime=runtime,
        home=home,
        environment=environment,
        runner=HandlerSubprocessCommand(environment),
        appender=bus_appender(
            CommandLedgerAppender(
                append_argv, runtime.lane, host, runtime.ledger_append_timeout_seconds
            )
        ),
        sink=build_event_sink(
            environment,
            command_env=runtime.bus_emit_command_env,
            journal=home / runtime.event_journal_relpath,
            requested_by=runtime.lane,
            timeout_seconds=runtime.bus_emit_timeout_seconds,
        ),
        terminal_topic=load_terminal_topic(),
        trigger=trigger,
        clock=lambda: datetime.now(UTC),
        sleeper=time.sleep,
    )
    return HandlerScenarioR1(container_for(wiring))


def build(trigger: EnumScenarioTrigger) -> HandlerScenarioR1:
    return build_runner(trigger=trigger, settings_store=SecretStoreSettingsReader())


def main(argv: Sequence[str] | None = None) -> int:
    return scenario_main(
        argv,
        prog="node_delegation_scenario_r1_effect",
        node_module=NODE_MODULE,
        scenario_id="R1",
        schedule=load_schedule(),
        build=build,
    )
