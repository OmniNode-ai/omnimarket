# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Entry: ``python -m <this module> --overlay-json <J> --this-host <H> <command> [key]``.

This is the node's runtime-module form (the census node's form): the tick unit and the prompt-submit hook entry
both run it with the dispatch venv's interpreter. ``J`` is the overlay's ``floor_fill`` section wrapped as
``{"floor_fill": {...}}``; an empty or unreadable ``J`` prints ``UNKNOWN fill-state:overlay:unreadable`` and fails.

After a live ``tick`` the entry runs one alarm check (``node_floor_fill_alarm_effect``) when the overlay holds a
``floor_fill_alarm`` section: the check reads the rows the tick just stored, so it runs as often as the fill and sees every
run. A check that cannot run prints its refusal and fails the entry; it never changes what the tick did.

The entry holds no I/O of its own: the handler it builds takes every seam in its constructor. The
default profile is ``inmemory`` (scripted seams over an in-memory conditional store). ``--profile live`` binds the
store, the floor and plan reads, the ledger file, the process runner and the clock from the overlay's
``floor_fill_live`` section, and the pool, tickets, brake and stop-signal seams to their live readers (see
``container/container_live.py``); ``--check-live-binding`` with it builds the handler and refuses (exit 4) when a seam is
bound to an ``unbound`` stand-in, which the installer runs before the unit starts. Any other profile is refused naming it. The entry ends the process itself at ``floor_fill.command_timeout_seconds``, so a stalled
command leaves no process behind.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import find_node_overlay
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.handlers.overlay_store.tick_from_store import (
    EXIT_STORE_UNAVAILABLE,
    TickStoreUnavailableError,
    read_tick_overlays,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_command import (
    HandlerFloorFillCommand,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models import (
    EXIT_CODE_BY_STATUS,
    EnumFloorFillCommand,
    EnumFloorFillStatus,
    FloorFillConfigError,
    ModelFloorFillAnswer,
    ModelFloorFillCommandRequest,
    ModelFloorFillConfig,
    ModelFloorFillEntryResult,
    load_floor_fill_config,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_live_settings import (
    LIVE_OVERLAY_SECTION,
    load_floor_fill_live_settings,
)

OVERLAY_SECTION = "floor_fill"
ALARM_OVERLAY_SECTION = "floor_fill_alarm"
OVERLAY_NODE = "node_floor_fill_orchestrator"
UNKNOWN_PREFIX = "UNKNOWN "


def run_entry(
    argv: Sequence[str],
    overlay: Mapping[str, Any],
    *,
    host_id: str,
    hosts: Iterable[tuple[str, bool]],
    build_handler: Callable[[ModelFloorFillConfig], HandlerFloorFillCommand],
) -> ModelFloorFillEntryResult:
    """Parse the command, build the handler from the overlay and run it. A refused overlay prints and fails.

    ``hosts`` is the lab host table as ``(name, available)`` pairs. The configured ``host_id`` must be an available row of
    it before any handler is built, so an unlisted or unavailable host never reaches the local execution path.
    """
    parser = argparse.ArgumentParser(prog="node_floor_fill_orchestrator")
    parser.add_argument("command", choices=[c.value for c in EnumFloorFillCommand])
    parser.add_argument("key", nargs="?", default=None)
    args = parser.parse_args(list(argv))
    try:
        config = load_floor_fill_config(overlay.get(OVERLAY_SECTION, {}))
        config.check_fill_host(hosts)
    except FloorFillConfigError as error:
        return ModelFloorFillEntryResult(
            exit_code=EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED],
            stdout=f"UNKNOWN fill-state:overlay:{','.join(error.keys) or error}\n",
        )
    return build_handler(config).handle(
        ModelFloorFillCommandRequest(
            command=EnumFloorFillCommand(args.command), key=args.key, host_id=host_id
        )
    )


def run_alarm_after_tick(
    result: ModelFloorFillEntryResult,
    command: str,
    overlay: Mapping[str, Any],
    *,
    load_payload: Callable[[str], str | None],
    now: datetime | None = None,
    pool_clock: Callable[[], datetime] | None = None,
) -> ModelFloorFillEntryResult:
    """Run the alarm check over what a tick just stored, when the overlay carries the ``floor_fill_alarm`` section.

    Any command but ``tick``, or an overlay without the section, returns ``result`` unchanged. The check's own line is
    added after the tick's lines; a section the check refuses, or a ledger it cannot read or write, adds the refusal and
    fails the entry (the tick's own failure code stands when it failed).
    """
    section = overlay.get(ALARM_OVERLAY_SECTION)
    if command != EnumFloorFillCommand.TICK.value or section is None:
        return result
    from omnimarket.models.floor_fill import (
        FloorFillAlarmConfigError,
        load_floor_fill_alarm_settings,
    )
    from omnimarket.nodes.node_floor_fill_alarm_effect.container.container_live import (
        run_alarm_check,
    )

    failed = EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED]
    try:
        settings = load_floor_fill_alarm_settings(section)
    except FloorFillAlarmConfigError as error:
        return _with_alarm_line(
            result,
            f"UNKNOWN alarm-check:overlay:{','.join(error.keys) or error}",
            failed,
        )
    kwargs: dict[str, Any] = {"load_payload": load_payload, "now": now}
    if pool_clock is not None:
        kwargs["pool_clock"] = pool_clock
    try:
        outcome = run_alarm_check(settings, **kwargs)
    except Exception as error:
        return _with_alarm_line(
            result, f"UNKNOWN alarm-check:{type(error).__name__}:{error}", failed
        )
    return _with_alarm_line(
        result,
        f"NOTE alarm-check | alarms={outcome.alarms_found} rows_written={len(outcome.rows_written)} "
        f"sources_unread={','.join(outcome.sources_unread) or 'none'}",
        result.exit_code,
    )


def _with_alarm_line(
    result: ModelFloorFillEntryResult, line: str, exit_code: int
) -> ModelFloorFillEntryResult:
    stdout = (
        result.stdout
        if result.stdout.endswith("\n") or not result.stdout
        else result.stdout + "\n"
    )
    return result.model_copy(
        update={
            "stdout": stdout + line + "\n",
            "exit_code": result.exit_code or exit_code,
        }
    )


def answer_json_line(
    answer: ModelFloorFillAnswer | None, *, stdout: str = "", exit_code: int = 0
) -> str:
    """The one JSON line a scheduled caller reads after the entry's own lines (``--answer-json``).

    It carries the typed answer's counts: ``free_slots`` (None when the pool was not read), ``unowned_work``, the lanes
    this run placed, ``unread`` (each source that was not read) and ``why_none``, the first line of the answer when no lane
    was placed. An entry that has no typed answer (a refused overlay, an unset store DSN, an unreachable fill host) is
    reported from its printed first line and its exit code, so a refusal is read as a refusal and never as zero slots.
    """
    lines = list(answer.lines) if answer is not None else stdout.splitlines()
    first = lines[0] if lines else ""
    if answer is None:
        unread = (
            first.removeprefix(UNKNOWN_PREFIX)
            if first.startswith(UNKNOWN_PREFIX)
            else ""
        )
        record: dict[str, Any] = {
            "status": EnumFloorFillStatus.FAILED.value,
            "exit_code": exit_code,
            "free_slots": None,
            "unowned_work": None,
            "placed_lanes": [],
            "unread": unread,
            "why_none": first or "the fill printed nothing",
        }
        return json.dumps(record, sort_keys=True)
    placed = [r.lane for r in answer.key_results if r.kind == "started" and r.lane]
    unread = ",".join(answer.unread)
    if not unread and first.startswith(UNKNOWN_PREFIX):
        unread = first.removeprefix(UNKNOWN_PREFIX)
    record = {
        "status": answer.status.value,
        "exit_code": answer.exit_code,
        "free_slots": answer.free_slots,
        "unowned_work": answer.unowned_work,
        "placed_lanes": placed,
        "unread": unread,
        "why_none": "" if placed else (first or answer.status.value),
    }
    return json.dumps(record, sort_keys=True)


def _overlay_from_json(text: str | None) -> Mapping[str, Any] | None:
    try:
        loaded = json.loads(text or "")
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def overlay_from_roots() -> Mapping[str, Any] | None:
    """The entry's overlay as the deployment holds it: ``<root>/node_floor_fill_orchestrator/overlay.yaml`` under
    ``ONEX_SKILL_OVERLAY_ROOTS`` and the lab host table (the file's own ``lab_hosts`` rows when it carries them).

    ``None`` when no root supplies the overlay or it is not a mapping, so the caller prints the one overlay refusal.
    """
    found = find_node_overlay(OVERLAY_NODE)
    if found is None:
        return None
    loaded = yaml.safe_load(found.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return None
    if "lab_hosts" not in loaded:
        table = resolve_lab_hosts_table()
        loaded = {
            **loaded,
            "lab_hosts": [
                {"name": row.name, "available": row.available} for row in table.hosts
            ],
        }
    return loaded


STORE_MAX_STALENESS_SECONDS = 900.0
LAB_HOSTS_OVERLAY = "lab_hosts"


async def overlay_from_store(
    store: Any, *, now: datetime, max_staleness_seconds: float
) -> dict[str, Any]:
    """The entry's overlay as the injected settings store holds it: the orchestrator document plus the lab host rows.

    Raises ``TickStoreUnavailableError`` naming the overlay when the store does not answer, holds no such overlay or
    holds a stale one. No file or host copy is read.
    """
    documents = await read_tick_overlays(
        store,
        (OVERLAY_NODE, LAB_HOSTS_OVERLAY),
        now=now,
        max_staleness_seconds=max_staleness_seconds,
    )
    hosts = documents[LAB_HOSTS_OVERLAY].get("hosts")
    rows = [
        {"name": row["name"], "available": row["available"]}
        for row in (hosts if isinstance(hosts, list) else [])
        if isinstance(row, dict) and "name" in row and "available" in row
    ]
    return {**documents[OVERLAY_NODE], "lab_hosts": rows}


def _refused(line: str, *, answer_json: bool) -> int:
    code = EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED]
    sys.stdout.write(line + "\n")
    if answer_json:
        sys.stdout.write(
            answer_json_line(None, stdout=line + "\n", exit_code=code) + "\n"
        )
    return code


def read_env_file_value(path: str, name: str) -> str:
    """The value of ``name`` in a KEY=VALUE env file, or an empty string when the file or key is absent."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            return value.strip().strip("\"'")
    return ""


def lab_host_rows(overlay: Mapping[str, Any]) -> list[tuple[str, bool]]:
    """The ``lab_hosts`` rows the caller passes beside the overlay, as ``(name, available)``; none means no host is listed."""
    return [
        (str(row["name"]), bool(row["available"]))
        for row in overlay.get("lab_hosts", [])
        if "name" in row and "available" in row
    ]


def check_live_binding(
    overlay: Mapping[str, Any],
    build_handler: Callable[[ModelFloorFillConfig], HandlerFloorFillCommand],
) -> int:
    """The install-time check of the live profile: build the handler and refuse if any seam is bound to an ``unbound`` stand-in.

    Runs no command and reads no source: it answers whether the live profile can be installed, so an unbound seam is
    refused when the unit is installed and not at its first tick.
    """
    try:
        config = load_floor_fill_config(overlay.get(OVERLAY_SECTION, {}))
    except FloorFillConfigError as error:
        sys.stdout.write(
            f"UNKNOWN fill-state:overlay:{','.join(error.keys) or error}\n"
        )
        return EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED]
    unbound = build_handler(config).unbound_seams()
    if unbound:
        sys.stdout.write(
            f"UNKNOWN fill-state:live-binding-unbound:{','.join(unbound)}\n"
        )
        return EXIT_CODE_BY_STATUS[EnumFloorFillStatus.FAILED]
    sys.stdout.write("OK live-binding: pool, tickets, brake, stop-signal bound\n")
    return EXIT_CODE_BY_STATUS[EnumFloorFillStatus.OK]


def main(argv: Sequence[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    if arguments and arguments[0] == "schedule":
        from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_schedule import (
            main as schedule_main,
        )

        return schedule_main(arguments[1:])
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--overlay-json", default=None)
    parser.add_argument("--overlay-from-roots", action="store_true")
    parser.add_argument("--overlay-from-store", action="store_true")
    parser.add_argument("--this-host", default=None)
    parser.add_argument("--profile", default="inmemory")
    parser.add_argument("--answer-json", action="store_true")
    parser.add_argument("--check-live-binding", action="store_true")
    known, rest = parser.parse_known_args(arguments)
    if known.profile not in ("inmemory", "live"):
        return _refused(
            f"UNKNOWN fill-state:profile-unbound:{known.profile} (no binding of that name)",
            answer_json=known.answer_json,
        )
    overlay: Mapping[str, Any] | None
    if known.overlay_from_store:
        settings_store = resolve_declared_overlay_store(os.environ)
        if settings_store is None:
            return _refused(
                "UNKNOWN fill-state:store-undeclared (no settings store is declared for this process)",
                answer_json=known.answer_json,
            )
        try:
            overlay = asyncio.run(
                overlay_from_store(
                    settings_store,
                    now=datetime.now(UTC),
                    max_staleness_seconds=STORE_MAX_STALENESS_SECONDS,
                )
            )
        except TickStoreUnavailableError as error:
            sys.stdout.write(
                f"UNKNOWN fill-state:store-unavailable:{error} (degraded reading)\n"
            )
            return EXIT_STORE_UNAVAILABLE
    elif known.overlay_from_roots:
        overlay = overlay_from_roots()
    else:
        overlay = _overlay_from_json(known.overlay_json)
    if not isinstance(overlay, dict):
        return _refused(
            "UNKNOWN fill-state:overlay:unreadable", answer_json=known.answer_json
        )
    this_host = known.this_host or str(
        overlay.get(OVERLAY_SECTION, {}).get("host_id", "")
    )
    if not this_host:
        return _refused(
            "UNKNOWN fill-state:overlay:unreadable", answer_json=known.answer_json
        )
    if known.check_live_binding and known.profile != "live":
        return _refused(
            "UNKNOWN fill-state:check-live-binding:profile-not-live",
            answer_json=known.answer_json,
        )
    build_handler: Callable[[ModelFloorFillConfig], HandlerFloorFillCommand]
    load_payload: Callable[[str], str | None] | None = None
    if known.profile == "live":
        try:
            live_settings = load_floor_fill_live_settings(
                overlay.get(LIVE_OVERLAY_SECTION, {})
            )
        except FloorFillConfigError as error:
            return _refused(
                f"UNKNOWN fill-state:overlay:{','.join(error.keys) or error}",
                answer_json=known.answer_json,
            )
        dsn = os.environ.get(live_settings.store_dsn_env, "")
        if not dsn and live_settings.store_dsn_env_file:
            dsn = read_env_file_value(
                live_settings.store_dsn_env_file, live_settings.store_dsn_env
            )
        if not dsn:
            return _refused(
                f"UNKNOWN fill-state:store-dsn-unset:{live_settings.store_dsn_env}",
                answer_json=known.answer_json,
            )
        from omnimarket.nodes.node_floor_fill_alarm_effect.container.container_live import (
            store_payload_loader,
        )
        from omnimarket.nodes.node_floor_fill_orchestrator.container.container_live import (
            build_live_handler_factory,
            build_live_store,
        )

        store = build_live_store(live_settings, dsn=dsn)
        build_handler = build_live_handler_factory(live_settings, dsn=dsn, store=store)
        if known.check_live_binding:
            return check_live_binding(overlay, build_handler)
        load_payload = store_payload_loader(store)
    else:
        from omnimarket.nodes.node_floor_fill_orchestrator.container.container_inmemory import (
            build_inmemory_handler,
        )

        build_handler = build_inmemory_handler

    result = run_entry(
        rest,
        overlay,
        host_id=this_host,
        hosts=lab_host_rows(overlay),
        build_handler=build_handler,
    )
    if load_payload is not None and not result.timed_out:
        result = run_alarm_after_tick(
            result, rest[0] if rest else "", overlay, load_payload=load_payload
        )
    sys.stdout.write(result.stdout)
    if known.answer_json:
        sys.stdout.write(
            answer_json_line(
                result.answer, stdout=result.stdout, exit_code=result.exit_code
            )
            + "\n"
        )
    sys.stdout.flush()
    if result.timed_out:
        # The command is still running in a worker thread: end the process, so none remains.
        os._exit(result.exit_code)
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
