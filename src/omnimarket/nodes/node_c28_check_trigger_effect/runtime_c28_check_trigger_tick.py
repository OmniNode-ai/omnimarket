# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One timer tick of the C28 check trigger, the unit the host installer renders (OMN-26963).

The unit passes ``--omni-home`` and ``--state-dir``. The two required inputs, ``compose_project`` and ``base_url`` (the lane the probe
reads), are settings of the store's ``node_c28_check_trigger_effect`` record (OMN-27062); the environment file supplies only the
optional ONEX_C28_TIMEOUT_SECONDS. A tick publishes one check command on the contract's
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
from omnimarket.models.overlay_documents.model_c28_check_trigger_overlay import (
    C28_CHECK_TRIGGER_OVERLAY_ID,
    ModelC28CheckTriggerOverlay,
)
from omnimarket.nodes.node_c28_check_trigger_effect.handlers.handler_c28_check_trigger import (
    HandlerC28CheckTrigger,
)
from omnimarket.nodes.node_c28_check_trigger_effect.models.model_c28_check_trigger import (
    ModelC28CheckTriggerRequest,
)
from omnimarket.nodes.node_c28_check_trigger_effect.protocols.protocol_c28_command_publisher import (
    ProtocolC28CommandPublisher,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    SettingsSource,
    bootstrap_file_document,
    live_store_document,
)

NODE = "node_c28_check_trigger_effect"
EVIDENCE_FILE = "last-run.json"
PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
EXIT_REFUSED = 1
EXIT_MISSING_INPUT = 3
_REQUIRED = ("compose_project", "base_url")
_OPTIONAL = {
    "ONEX_C28_TIMEOUT_SECONDS": "timeout_seconds",
}


def declared_settings() -> ModelC28CheckTriggerOverlay:
    """The tick's required inputs from the settings store, the last document read, then the bootstrap file the overlay refresh keeps."""
    return SettingsSource(
        lambda: live_store_document(C28_CHECK_TRIGGER_OVERLAY_ID),
        lambda: bootstrap_file_document(overlay_id=C28_CHECK_TRIGGER_OVERLAY_ID),
        ModelC28CheckTriggerOverlay,
        C28_CHECK_TRIGGER_OVERLAY_ID,
    ).read()


def request_from_inputs(
    environ: Mapping[str, str], settings: ModelC28CheckTriggerOverlay
) -> tuple[ModelC28CheckTriggerRequest | None, str]:
    """The request the settings and the environment name, or None and the reason it cannot be built."""
    declared = settings.model_dump(include=set(_REQUIRED))
    missing = [name for name in _REQUIRED if not str(declared.get(name) or "").strip()]
    if missing:
        return None, f"missing setting of {C28_CHECK_TRIGGER_OVERLAY_ID}: " + ", ".join(
            missing
        )
    fields: dict[str, str] = {name: str(declared[name]).strip() for name in _REQUIRED}
    fields.update(
        {
            field: environ[name].strip()
            for name, field in _OPTIONAL.items()
            if environ.get(name, "").strip()
        }
    )
    try:
        return ModelC28CheckTriggerRequest.model_validate(fields), ""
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
    publisher: ProtocolC28CommandPublisher | None = None,
    settings: ModelC28CheckTriggerOverlay | None = None,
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
    request, reason = request_from_inputs(
        env, declared_settings() if settings is None else settings
    )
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
        result = HandlerC28CheckTrigger(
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
