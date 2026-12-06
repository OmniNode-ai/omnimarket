# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One timer tick of the C16 check trigger, the unit the host installer renders (OMN-26963).

The unit passes ``--omni-home`` and ``--state-dir`` and its environment file supplies ONEX_C16_BASE_URL,
ONEX_C16_CREDENTIAL_REF (the NAME of the variable holding the key), ONEX_C16_TERMINAL_TOPIC and ONEX_C16_RUNNER_IDENTITY, and
optionally ONEX_C16_BUDGET_SECONDS and ONEX_C16_TIMEOUT_SECONDS. A tick publishes one check command on the contract's
topic and writes ``<state-dir>/last-run.json``.

Exit codes: 0 the command was accepted by the bus; 1 the bus refused it; 3 a required input is missing or malformed, and
nothing was published (a tick that publishes nothing never reads as a pass). ``--probe`` prints one ``probe_ok`` line and
does nothing else.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.nodes.node_c16_check_trigger_effect.handlers.handler_c16_check_trigger import (
    HandlerC16CheckTrigger,
)
from omnimarket.nodes.node_c16_check_trigger_effect.models.model_c16_check_trigger import (
    ModelC16CheckTriggerRequest,
)
from omnimarket.nodes.node_c16_check_trigger_effect.protocols.protocol_c16_command_publisher import (
    ProtocolC16CommandPublisher,
)

NODE = "node_c16_check_trigger_effect"
EVIDENCE_FILE = "last-run.json"
PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
EXIT_REFUSED = 1
EXIT_MISSING_INPUT = 3
_REQUIRED = {
    "ONEX_C16_BASE_URL": "base_url",
    "ONEX_C16_CREDENTIAL_REF": "credential_ref",
    "ONEX_C16_TERMINAL_TOPIC": "terminal_topic",
    "ONEX_C16_RUNNER_IDENTITY": "runner_identity",
}
_OPTIONAL = {
    "ONEX_C16_BUDGET_SECONDS": "budget_seconds",
    "ONEX_C16_TIMEOUT_SECONDS": "timeout_seconds",
}


def request_from_environment(
    environ: Mapping[str, str],
) -> tuple[ModelC16CheckTriggerRequest | None, str]:
    """The request the environment names, or None and the reason it cannot be built."""
    missing = [name for name in _REQUIRED if not environ.get(name, "").strip()]
    if missing:
        return None, "missing " + ", ".join(missing)
    fields: dict[str, str] = {
        field: environ[name].strip() for name, field in _REQUIRED.items()
    }
    fields.update(
        {
            field: environ[name].strip()
            for name, field in _OPTIONAL.items()
            if environ.get(name, "").strip()
        }
    )
    try:
        return ModelC16CheckTriggerRequest.model_validate(fields), ""
    except ValidationError as exc:
        return None, f"malformed input: {exc.error_count()} field(s): {exc}"


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_suffix(path.suffix + ".tmp")
    held.write_text(text, encoding="utf-8")
    held.replace(path)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    publisher: ProtocolC16CommandPublisher | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog=f"{NODE}.tick", description=__doc__)
    parser.add_argument("--omni-home", dest="registry_root", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument(PROBE_FLAG, dest="probe", action="store_true")
    args = parser.parse_args(argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": PROBE_STATUS}) + "\n")
        return 0
    if args.state_dir is None:
        parser.error("--state-dir is required")
    env = os.environ if environ is None else environ
    ran_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    request, reason = request_from_environment(env)
    if request is None:
        reading: dict[str, object] = {
            "node": NODE,
            "ran_at": ran_at,
            "published": False,
            "reason": reason,
        }
        code = EXIT_MISSING_INPUT
        sys.stderr.write(f"{NODE}: nothing published: {reason}\n")
    else:
        result = HandlerC16CheckTrigger(
            publisher or DeclaredBrokerPublisher(NODE)
        ).handle(request)
        reading = {"node": NODE, "ran_at": ran_at, **result.model_dump()}
        code = 0 if result.published else EXIT_REFUSED
    _write_atomically(
        args.state_dir / EVIDENCE_FILE, json.dumps(reading, sort_keys=True) + "\n"
    )
    sys.stdout.write(json.dumps(reading, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
