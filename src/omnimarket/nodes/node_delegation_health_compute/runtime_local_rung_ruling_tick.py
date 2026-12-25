# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One timer tick of the local rung ruling check, the unit the host installer renders (OMN-26905).

RULING 2026-12-04T17:21:31Z rules that ordinary local delegation is answered by the ruled local model, a name the settings
store holds. The delegation-health node judges that (finding ``local_rung_wrong_model``) over the rendered routing's
rungs; this tick is what runs it. It reads the routing overlay's local endpoints and the ruled model, asks the node and,
when the first ordinary local rung names another model, appends one STATUS row whose ``actor=`` is the tick's own unit.

Exit codes: 0 the local rung names the ruled model; 1 it does not (the row is appended and the unit shows failed);
2 the routing overlay names no local rung or the ruled model is empty, so nothing can be judged (never read as OK);
stderr, which the unit appends to its error log, names the unread input, and the store read's exception when it raised.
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
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)

EXIT_OK = 0
EXIT_WRONG_MODEL = 1
EXIT_UNREADABLE = 2

EVIDENCE_FILE = "last-run.json"
#: The settings-store document (and overlay node id) that holds the ruled local model.
RULED_MODEL_OVERLAY_ID = "node_delegation_health_compute"
#: The ``actor=`` the ledger row carries: the host unit's own label, so the ruling audit derives it from the unit.
ACTOR = "timer:onex-local-rung-ruling"
ROW_TICKET = "OMN-26905"
CELL_SEPARATOR = " | "
LANE = "local-rung-ruling-tick"
#: The two inputs the tick judges, as its stderr and evidence name them when one cannot be read.
RULED_MODEL_INPUT = (
    f"ruled local model (settings store overlay {RULED_MODEL_OVERLAY_ID}, "
    "key required_local_model)"
)
ROUTING_INPUT = "local rung (delegation routing overlay, local_endpoints backends)"
ROW_NAMESPACE = uuid.UUID("6f1c1e0e-5b3a-5d0e-9d6a-26905a0c1e01")


def _say_unread(detail: str) -> None:
    """One line on stderr naming the input the tick could not read."""
    sys.stderr.write(
        f"local rung ruling tick: unread input: {' '.join(detail.split())}\n"
    )


def read_ruled_model() -> str:
    """The ruled local model the settings store's document names; empty when the store holds none (read as UNREADABLE)."""
    try:
        document = read_overlay(RULED_MODEL_OVERLAY_ID).document
    except Exception as exc:
        _say_unread(f"{RULED_MODEL_INPUT}: {type(exc).__name__}: {exc}")
        return ""
    return str(document.get("required_local_model") or "")


def local_rungs(overlay: ModelDelegationRoutingOverlay) -> tuple[ModelRung, ...]:
    """The overlay's local endpoints as the node's expected rungs, in declared order."""
    rows = overlay.local_endpoint_backend_rows()
    return tuple(
        ModelRung(
            tier=str(row.get("tier") or ""),
            backend_id=str(row["backend_id"]),
            provider=str(row.get("provider") or ""),
            model=str(row.get("model_name") or ""),
        )
        for row in rows
        if row.get("tier") and row.get("provider") and row.get("model_name")
    )


def judge(
    overlay: ModelDelegationRoutingOverlay, ruled_model: str, now: datetime
) -> ModelDelegationHealthVerdict:
    """Ask the delegation-health node whether the overlay's local rung names the ruled model.

    The caller read no delegation counts: ``total_rows`` is the rung count (the one fact read) and no lane is
    running, so the node judges the ruled model alone and says what else it did not judge.
    """
    rungs = local_rungs(overlay)
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest(
            correlation_id=f"local-rung-ruling-{stamp}",
            quiet_minutes=1,
            total_rows=max(len(rungs), 1),
            expected_rungs=rungs,
            required_local_model=ruled_model,
            lanes_running=0,
        )
    )


def _text(value: str) -> str:
    """A ledger cell holds no separator and no line break."""
    return " ".join(value.replace(CELL_SEPARATOR, "; ").split())


def ledger_row(
    verdict: ModelDelegationHealthVerdict, now: datetime, *, lane: str
) -> str | None:
    """The STATUS row for a wrong-model finding, or None when the local rung names the ruled model."""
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
    ruled_model: str,
    now: datetime,
    state_dir: Path,
    append: Callable[[str], None],
    lane: str = LANE,
) -> int:
    """Judge once, append the row when the rung is wrong, write the evidence file, return the exit code."""
    reading: dict[str, object] = {"at": now.astimezone(UTC).isoformat()}
    row: str | None = None
    if not ruled_model.strip():
        code, reading["verdict"] = EXIT_UNREADABLE, "UNREADABLE"
        reading["reason"] = f"no value read for the {RULED_MODEL_INPUT}"
    elif not local_rungs(overlay):
        code, reading["verdict"] = EXIT_UNREADABLE, "UNREADABLE"
        reading["reason"] = f"no value read for the {ROUTING_INPUT}"
    else:
        verdict = judge(overlay, ruled_model, now)
        reading["verdict"] = verdict.verdict.value
        reading["summary"] = verdict.summary
        row = ledger_row(verdict, now, lane=lane)
        code = (
            EXIT_OK
            if verdict.verdict is EnumDelegationHealthVerdict.OK
            else EXIT_WRONG_MODEL
        )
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
    ruled = read_ruled_model()
    return run_tick(
        overlay=load_delegation_routing_overlay(),
        ruled_model=ruled,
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
