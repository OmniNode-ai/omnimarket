# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R8 and R9 ledger append answers before the scenario's limit kills it (OMN-27963).

The append command waits for its receipt for ``--timeout-s`` seconds (default 60) and then answers pending with exit
75. The scenarios gave the command 60 seconds in all, so a late receipt killed it first and the tick reported
``append-command-failed:TimeoutExpired``. Their contracts now declare a shorter receipt wait; no limit is raised.
"""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr

from omnimarket.handlers.delegation_readiness_scenario import (
    ModelReadinessRuntime,
    with_receipt_wait,
)
from omnimarket.handlers.delegation_scenario_settings import ProtocolSettingStore
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    build_runner as build_r8_runner,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    load_runtime as load_r8_runtime,
)
from omnimarket.nodes.node_delegation_scenario_r9_effect.handlers.handler_scenario_r9 import (
    build_runner as build_r9_runner,
)
from omnimarket.nodes.node_delegation_scenario_r9_effect.handlers.handler_scenario_r9 import (
    load_runtime as load_r9_runtime,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)

pytestmark = pytest.mark.unit

REQUEST_ID = "6f2c1c0e-7d52-5a3e-9b0b-2f7c1d0a4e11"
ROW = "2026-12-25T20:00:00Z | STATUS | lane=node_delegation_scenario_r9 | scenario=R9\n"

# A stand-in append command: it starts late, waits the --timeout-s it was given (default 60), answers pending.
_LATE_RECEIPT = (
    "import sys, time\n"
    "args = sys.argv[1:]\n"
    "wait = float(args[args.index('--timeout-s') + 1]) if '--timeout-s' in args else 60.0\n"
    "time.sleep(0.2 + wait)\n"
    'print(\'{"status": "pending"}\')\n'
    "sys.exit(75)\n"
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


@pytest.mark.parametrize("load_runtime", [load_r8_runtime, load_r9_runtime])
def test_scenario_ledger_append_timeout_wait_ends_inside_the_limit(
    load_runtime: Callable[[], ModelReadinessRuntime],
) -> None:
    runtime = load_runtime()
    argv = with_receipt_wait(["append"], runtime.ledger_append_receipt_wait_seconds)
    assert argv == ["append", "--timeout-s", "40"]
    assert runtime.ledger_append_timeout_seconds == 60


@pytest.mark.parametrize(
    ("wait", "status"), [(1, "pending"), (None, "error")], ids=["declared", "default"]
)
def test_scenario_ledger_append_timeout_late_receipt(
    wait: int | None, status: str
) -> None:
    argv = with_receipt_wait([sys.executable, "-c", _LATE_RECEIPT], wait)
    outcome = CommandLedgerAppender(argv, "lane", "h-test", 3).append(ROW, REQUEST_ID)
    assert outcome.status == status, outcome.message


@pytest.mark.parametrize("own", [["--timeout-s", "5"], ["--timeout-s=5"]])
def test_scenario_ledger_append_timeout_command_own_wait_is_kept(
    own: list[str],
) -> None:
    assert with_receipt_wait(["append", *own], 40) == ["append", *own]


def test_scenario_ledger_append_timeout_wait_at_the_limit_is_refused() -> None:
    declared = load_r9_runtime().model_dump()
    declared["ledger_append_receipt_wait_seconds"] = 60
    with pytest.raises(ValueError, match="must be below"):
        ModelReadinessRuntime.model_validate(declared)


@pytest.mark.parametrize("which", ["r8", "r9"])
def test_scenario_ledger_append_timeout_runner_passes_the_wait(
    which: str, tmp_path: Path
) -> None:
    recorded: Path = tmp_path / "argv.json"
    env: dict[str, str] = {
        "OMNI_HOME": str(tmp_path),
        "ONEX_LEDGER_BUS_APPEND_COMMAND": shlex.join(
            [sys.executable, "-c", _RECORDING_APPEND, str(recorded)]
        ),
    }
    if which == "r8":
        handler = build_r8_runner(
            env, settings_store=_EmptySettingsStore(), settings_home=tmp_path
        )
    else:
        handler = build_r9_runner(env)
    handler._append(ROW)
    argv: list[str] = json.loads(recorded.read_text(encoding="utf-8"))
    assert argv[:2] == ["--timeout-s", "40"], argv
