# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""R1 to R7 and the green-days reading give the ledger append a receipt wait below its limit (OMN-27963).

The append command waits for its receipt for ``--timeout-s`` seconds (default 60) and then answers pending with exit
75. A tick that gives the command 60 seconds in all, and no shorter wait, kills it before it can answer. Each tick here
is driven through its own production ``build_runner``, so a declaration the wiring drops is caught.
"""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr

from omnimarket.handlers.delegation_scenario_settings import ProtocolSettingStore
from omnimarket.nodes.node_delegation_scenario_days_effect.handlers import (
    handler_scenario_days_run as days,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect import scenario_r1_cli as r1
from omnimarket.nodes.node_delegation_scenario_r2_effect.handlers import (
    handler_scenario_r2 as r2,
)
from omnimarket.nodes.node_delegation_scenario_r3_effect.handlers import (
    handler_scenario_r3 as r3,
)
from omnimarket.nodes.node_delegation_scenario_r4_effect.handlers import (
    handler_scenario_r4 as r4,
)
from omnimarket.nodes.node_delegation_scenario_r5_effect.handlers import (
    handler_scenario_r5 as r5,
)
from omnimarket.nodes.node_delegation_scenario_r6_effect.handlers import (
    handler_scenario_r6 as r6,
)
from omnimarket.nodes.node_delegation_scenario_r7_effect.handlers import (
    handler_scenario_r7 as r7,
)

pytestmark = pytest.mark.unit

ROW = (
    "2026-12-25T20:00:00Z | STATUS | lane=node_delegation_scenario | scenario=R1..R7\n"
)

# Records the argv it was given and answers accepted.
_RECORDING_APPEND = (
    "import json, sys\n"
    "with open(sys.argv[1], 'w', encoding='utf-8') as handle:\n"
    "    handle.write(json.dumps(sys.argv[2:]))\n"
    'print(\'{"status": "accepted"}\')\n'
)


class _EmptySettingsStore(ProtocolSettingStore):
    async def read(self, folder: str, name: str) -> SecretStr | None:
        return None


Append = Callable[[str], None]


def _r1(env: dict[str, str], home: Path) -> Append:
    handler = r1.build_runner(
        env, settings_store=_EmptySettingsStore(), settings_home=home
    )
    return handler._wiring.appender


def _r2(env: dict[str, str], home: Path) -> Append:
    return r2.build_runner(env)._append


def _r3(env: dict[str, str], home: Path) -> Append:
    return r3.build_runner(
        env, settings_store=_EmptySettingsStore(), settings_home=home
    )._append


def _r4(env: dict[str, str], home: Path) -> Append:
    return r4.build_runner(env)._append


def _r5(env: dict[str, str], home: Path) -> Append:
    return r5.build_runner(
        env, settings_store=_EmptySettingsStore(), settings_home=home
    )._append


def _r6(env: dict[str, str], home: Path) -> Append:
    return r6.build_runner(env)._append


def _r7(env: dict[str, str], home: Path) -> Append:
    return r7.build_runner(env)._append


def _days(env: dict[str, str], home: Path) -> Append:
    return days.build_runner(env)._append


_TICKS: dict[
    str,
    tuple[Callable[[dict[str, str], Path], Append], Callable[[], BaseModel]],
] = {
    "r1": (_r1, r1.load_runtime),
    "r2": (_r2, r2.load_runtime),
    "r3": (_r3, r3.load_runtime),
    "r4": (_r4, r4.load_runtime),
    "r5": (_r5, r5.load_runtime),
    "r6": (_r6, r6.load_runtime),
    "r7": (_r7, r7.load_runtime),
    "days": (_days, days.load_runtime),
}


@pytest.mark.parametrize("tick", sorted(_TICKS))
def test_scenario_ledger_append_timeout_tick_passes_its_wait(
    tick: str, tmp_path: Path
) -> None:
    recorded = tmp_path / "argv.json"
    command = shlex.join([sys.executable, "-c", _RECORDING_APPEND, str(recorded)])
    env = {
        "OMNI_HOME": str(tmp_path),
        "HOME": str(tmp_path),
        "ONEX_LEDGER_BUS_APPEND_COMMAND": command,
        "ONEX_LEDGER_BUS_READ_COMMAND": command,
    }

    build, _ = _TICKS[tick]
    build(env, tmp_path)(ROW)

    argv: list[str] = json.loads(recorded.read_text(encoding="utf-8"))
    assert argv[:2] == ["--timeout-s", "40"], argv
    assert argv.count("--timeout-s") == 1, argv


@pytest.mark.parametrize(
    ("wait", "refusal"),
    [(0, "greater than or equal to 1"), (60, "must be below"), (61, "must be below")],
)
@pytest.mark.parametrize("tick", sorted(_TICKS))
def test_scenario_ledger_append_timeout_tick_refuses_a_wait_outside_the_limit(
    tick: str, wait: int, refusal: str
) -> None:
    _, load_runtime = _TICKS[tick]
    runtime = load_runtime()
    declared = {**runtime.model_dump(), "ledger_append_receipt_wait_seconds": wait}

    with pytest.raises(ValueError, match=refusal):
        type(runtime).model_validate(declared)


@pytest.mark.parametrize("tick", sorted(_TICKS))
def test_scenario_ledger_append_timeout_tick_without_a_wait_keeps_the_default(
    tick: str,
) -> None:
    _, load_runtime = _TICKS[tick]
    runtime = load_runtime()
    declared = runtime.model_dump()
    del declared["ledger_append_receipt_wait_seconds"]

    loaded = type(runtime).model_validate(declared)

    assert loaded.model_dump()["ledger_append_receipt_wait_seconds"] is None


@pytest.mark.parametrize("tick", sorted(_TICKS))
def test_scenario_ledger_append_timeout_tick_refuses_a_limit_of_zero(
    tick: str,
) -> None:
    _, load_runtime = _TICKS[tick]
    runtime = load_runtime()
    declared = {
        **runtime.model_dump(),
        "ledger_append_timeout_seconds": 0,
        "ledger_append_receipt_wait_seconds": None,
    }

    with pytest.raises(ValueError, match="greater than or equal to 1"):
        type(runtime).model_validate(declared)
