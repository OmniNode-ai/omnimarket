# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One timer tick of the local rung model check, the unit the host installer renders (OMN-26905).

Each local route of the routing overlay declares the model it serves. This tick reads those rows and each endpoint's
model list, asks the delegation-health node (finding ``local_rung_wrong_model``) and, when a rung does not serve the
model its route declares or a route declares none, appends one STATUS row whose ``actor=`` is the tick's own unit.

Exit codes: 0 every local rung serves its declared model; 1 one does not (the row is appended and the unit shows
failed); 2 the routing overlay names no local rung or a rung's model list was not read, so it cannot be judged (never
read as OK); stderr, which the unit appends to its error log, names the unread input.
The evidence file ``<state-dir>/last-run.json`` is written for every code.
"""

from __future__ import annotations

import argparse
import faulthandler
import json
import sys
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.ledger_append_via_node import (
    HOST_BUS_APPEND_COMMAND_ENV,
    append_row_via_bus,
    request_id_for,
)
from omnimarket.handlers.routing.responder_json_read import read_responder_json
from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.nodes.node_delegation_health_compute.handlers.handler_delegation_health import (
    HandlerDelegationHealth,
    load_rules,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    EnumDelegationHealthFindingKind,
    EnumDelegationHealthVerdict,
    ModelDelegationHealthRequest,
    ModelDelegationHealthVerdict,
    ModelRung,
)

EXIT_OK = 0
EXIT_WRONG_MODEL = 1
EXIT_UNREADABLE = 2

EVIDENCE_FILE = "last-run.json"
#: The ``actor=`` the ledger row carries: the host unit's own label, so the ruling audit derives it from the unit.
ACTOR = "timer:onex-local-rung-ruling"
ROW_TICKET = "OMN-26905"
CELL_SEPARATOR = " | "
LANE = "local-rung-ruling-tick"
#: The routing input as stderr and the evidence file name it when it holds no local rung.
ROUTING_INPUT = "local rung (delegation routing overlay, local_endpoints backends)"
ROW_NAMESPACE = uuid.UUID("6f1c1e0e-5b3a-5d0e-9d6a-26905a0c1e01")


def _say_unread(detail: str) -> None:
    """One line on stderr naming the input the tick could not read."""
    sys.stderr.write(
        f"local rung ruling tick: unread input: {' '.join(detail.split())}\n"
    )


def local_rungs(
    overlay: ModelDelegationRoutingOverlay,
    read_models: Callable[[str], object | None],
) -> tuple[ModelRung, ...]:
    """The overlay's local endpoints as the node's expected rungs, in declared order, each with what it serves."""
    rows = overlay.local_endpoint_backend_rows()
    return tuple(
        ModelRung(
            tier=str(row.get("tier") or ""),
            backend_id=str(row["backend_id"]),
            provider=str(row.get("provider") or ""),
            model=str(row.get("model_name") or ""),
            served_models=HandlerDelegationHealth.served_model_ids(
                read_models(
                    HandlerDelegationHealth.models_url(
                        str(row.get("endpoint_url") or "")
                    )
                )
            ),
        )
        for row in rows
        if row.get("tier") and row.get("provider")
    )


def judge(rungs: tuple[ModelRung, ...], now: datetime) -> ModelDelegationHealthVerdict:
    """Ask the delegation-health node whether each local rung serves the model its route declares.

    The caller read no delegation counts: ``total_rows`` is the rung count (the one fact read) and no lane is
    running, so the node judges the rung models alone and says what else it did not judge.
    """
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest(
            correlation_id=f"local-rung-ruling-{stamp}",
            quiet_minutes=1,
            total_rows=max(len(rungs), 1),
            expected_rungs=rungs,
            lanes_running=0,
        )
    )


def _text(value: str) -> str:
    """A ledger cell holds no separator and no line break."""
    return " ".join(value.replace(CELL_SEPARATOR, "; ").split())


def ledger_row(
    verdict: ModelDelegationHealthVerdict, now: datetime, *, lane: str
) -> str | None:
    """The STATUS row for a wrong-model finding, or None when there is none."""
    wrong = [
        f
        for f in verdict.findings
        if f.kind is EnumDelegationHealthFindingKind.LOCAL_RUNG_WRONG_MODEL
    ]
    if not wrong:
        return None
    stamp = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    cells = (
        stamp,
        "STATUS",
        f"lane={lane}",
        f"actor={ACTOR}",
        "model=none",
        f"ticket={ROW_TICKET}",
        f"alarm={EnumDelegationHealthFindingKind.LOCAL_RUNG_WRONG_MODEL.value}",
        _text("; ".join(f"{f.reason}. FIX: {f.fix}" for f in wrong)),
    )
    return CELL_SEPARATOR.join(cells)


def run_tick(
    *,
    overlay: ModelDelegationRoutingOverlay,
    read_models: Callable[[str], object | None],
    now: datetime,
    state_dir: Path,
    append: Callable[[str], None],
    lane: str = LANE,
) -> int:
    """Judge once, append the row when a rung is wrong, write the evidence file, return the exit code."""
    reading: dict[str, object] = {"at": now.astimezone(UTC).isoformat()}
    row: str | None = None
    rungs = local_rungs(overlay, read_models)
    if not rungs:
        code, reading["verdict"] = EXIT_UNREADABLE, "UNREADABLE"
        reading["reason"] = f"no value read for the {ROUTING_INPUT}"
    else:
        verdict = judge(rungs, now)
        reading["verdict"] = verdict.verdict.value
        reading["summary"] = verdict.summary
        row = ledger_row(verdict, now, lane=lane)
        if verdict.verdict is not EnumDelegationHealthVerdict.OK:
            code = EXIT_WRONG_MODEL
        elif verdict.unread_rungs:
            code, reading["verdict"] = EXIT_UNREADABLE, "UNREADABLE"
            reading["reason"] = (
                f"no model list read for {', '.join(verdict.unread_rungs)}"
            )
        else:
            code = EXIT_OK
    reading["exit_code"] = code
    if code == EXIT_UNREADABLE:
        _say_unread(str(reading["reason"]))
    if row is not None:
        append(row)
        reading["row"] = row
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / EVIDENCE_FILE).write_text(
        json.dumps(reading, sort_keys=True) + "\n", encoding="utf-8"
    )
    return code


def bus_appender() -> Callable[[str], None]:
    """Append each row over the bus append command the unit's environment names (``ONEX_LEDGER_BUS_APPEND_COMMAND``).

    The request id is derived from the row, so a row retried on the next tick is one request the ledger host answers once.
    """

    def append(row: str) -> None:
        ok, detail = append_row_via_bus(
            row,
            lane=LANE,
            request_id=request_id_for(ROW_NAMESPACE, row),
            command_env=HOST_BUS_APPEND_COMMAND_ENV,
        )
        if not ok:
            raise RuntimeError(detail)

    return append


def main(argv: Sequence[str] | None = None) -> int:
    """The unit's entry: ``--omni-home`` and ``--state-dir`` as every registry tick takes them, ``--probe`` for the installer."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--omni-home", dest="registry_root", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args(argv)
    if args.probe:
        # The installer's pre-load check: the module imports and the rules load; no read, no bus, no write.
        sys.stdout.write(
            f"probe ok required_local_tier={load_rules().required_local_tier}\n"
        )
        return EXIT_OK
    if args.state_dir is None:
        parser.error("--state-dir is required")
    faulthandler.enable()
    timeout_s = load_rules().served_model_read_timeout_seconds
    return run_tick(
        overlay=load_delegation_routing_overlay(),
        read_models=lambda url: read_responder_json(url, timeout_s),
        now=datetime.now(UTC),
        state_dir=args.state_dir,
        append=bus_appender(),
    )


__all__ = [
    "ACTOR",
    "EXIT_OK",
    "EXIT_UNREADABLE",
    "EXIT_WRONG_MODEL",
    "judge",
    "ledger_row",
    "local_rungs",
    "main",
    "run_tick",
]

if __name__ == "__main__":
    sys.exit(main())
