# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled tick entry for the host retention node.

A registry-module tick the host retention systemd unit runs on a timer. It
prints one sorted-key JSON line for its pass and returns the exit code the unit
records. The default pass (no ``--class``) then asks the list-only folder read once,
which prints one more line; neither it nor a failure of the read changes the pass
or its exit code. The probe flag answers before anything is loaded; the overlay
comes only from the deployment overlay, never from this module.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Never

import yaml
from pydantic import ValidationError

from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.tick_unit_arguments import write_tick_heartbeat
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_folder_read_report import (
    HandlerHostFolderReadReport,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
    RefusalError,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    use_idle_io,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    ModelHostFolderReadReportRequest,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention import (
    NODE,
    ProtocolAlarmPublisher,
    failure_topic,
)

EXIT_REFUSED = 2
EXIT_INDETERMINATE = 3

# The unit takes no arguments, so this is its pass: the ended lanes' run folders (the lane_results classes on a
# declared lane run root), the runner work, tmp and cache mounts, the pre-commit store, the uv cache, then the superseded cache folders. The cheapest class with the largest gain runs
# first, and each class has its own time budget, so one slow class cannot starve the ones after it. The uv cache
# gets the most: on h105's full APFS volume its size walk alone took 593 s, then a prune and a second size walk follow,
# and the cap scans after them. The budgets
# add up to less than the unit's 3600 s limit. Naming a class with --class runs that class alone, whole.
_DEFAULT_CLASSES = (
    "lane_results",
    "runner_work",
    "pre_commit_store",
    "uv_cache",
    "superseded_cache",
)
_CLASS_BUDGET_SECONDS = {
    "lane_results": 500.0,
    "runner_work": 600.0,
    "pre_commit_store": 300.0,
    "uv_cache": 2100.0,
    "superseded_cache": 90.0,
}

_CLASS_CHOICES = (
    "lane_scratch",
    "lane_results",
    "runner_work",
    "uv_cache",
    "pre_commit_store",
    "cold_store",
    "superseded_cache",
)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError(f"unknown argument: {message}")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="host-retention-tick", description=__doc__)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--omni-home", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument(
        "--class",
        dest="classes",
        action="append",
        default=None,
        choices=_CLASS_CHOICES,
        help="restrict which classes run",
    )
    parser.add_argument(
        "--age-class",
        dest="age_classes",
        action="append",
        default=None,
        help="restrict the age classes that run to those of this name",
    )
    parser.add_argument(
        "--budget-seconds",
        type=float,
        default=None,
        help="the most one named class may spend (default: the class's own budget, or none when --class names it)",
    )
    return parser


def _log(event: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(event, sort_keys=True) + "\n")
    sys.stdout.flush()


def _log_removed(class_name: str, path: str, size: int) -> None:
    """One run-log line per removed item, written when it is removed so a killed run still leaves its list."""
    _log({"event": "removed", "class": class_name, "path": path, "bytes": size})


def _log_would_remove(class_name: str, path: str, size: int, action: str) -> None:
    """One dry-run line per proposed item, so a dry run names every path a real run would act on."""
    _log(
        {
            "event": "would_remove",
            "class": class_name,
            "path": path,
            "bytes": size,
            "action": action,
        }
    )


def _merge_counts(counts: Iterable[Mapping[str, int]]) -> dict[str, int]:
    merged: Counter[str] = Counter()
    for one in counts:
        merged.update(one)
    return dict(sorted(merged.items()))


def run_once(
    *,
    host_name: str,
    dry_run: bool,
    classes: tuple[str, ...],
    lane_run_roots_only: bool = False,
    age_class_names: tuple[str, ...] = (),
    handler: HandlerHostRetention | None = None,
    budgets: Mapping[str, float] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int, dict[str, object]]:
    """Run one retention pass, class by class in the order given, and return the exit code and the line to print."""
    handler = handler or HandlerHostRetention()
    handler.on_removed = _log_removed
    budgets = budgets if budgets is not None else {}
    status = "ok"
    refusals: list[str] = []
    errors: list[str] = []
    absent: list[str] = []
    left: list[str] = []
    removed = 0
    kept = 0
    host = host_name
    per_class: list[dict[str, object]] = []
    for class_name in classes:
        started = clock()
        result = handler.handle(
            ModelHostRetentionRequest(
                host_name=host_name,
                dry_run=dry_run,
                classes=(class_name,),
                lane_run_roots_only=lane_run_roots_only,
                age_class_names=age_class_names,
                class_budget_seconds=budgets.get(class_name, 0.0),
            )
        )
        host = result.host
        # A listing-only row is named in every run's log, so it can be read before the row says remove.
        for item in result.items:
            if dry_run or item.action == "list":
                _log_would_remove(item.class_name, item.path, item.bytes, item.action)
        left.extend(k.path for k in result.kept if k.reason == "not_removable")
        class_errors = [str(error) for error in result.errors]
        class_removed = sum(totals.removed_count for totals in result.totals)
        removed += class_removed
        kept += sum(totals.kept_count for totals in result.totals)
        errors.extend(e for e in class_errors if e not in errors)
        absent.extend(a for a in result.absent if a not in absent)
        refusals.extend(r for r in result.refusals if r not in refusals)
        if result.status == "refused":
            status = "refused"
        elif result.status == "failed" and class_errors and status == "ok":
            status = "failed"
        per_class.append(
            {
                "class": class_name,
                "status": result.status,
                "removed": class_removed,
                "freed_bytes": sum(totals.freed_bytes for totals in result.totals),
                "sources": {
                    totals.class_name: {
                        "would_move_count": totals.would_remove_count,
                        "would_move_bytes": totals.would_remove_bytes,
                        "moved_count": totals.removed_count,
                        "kept_count": totals.kept_count,
                    }
                    for totals in result.totals
                }
                if class_name == "cold_store"
                else {},
                "kept_by_reason": _merge_counts(
                    totals.kept_by_reason for totals in result.totals
                ),
                "seconds": round(clock() - started, 3),
                "errors": class_errors,
            }
        )
    line: dict[str, object] = {
        "status": status,
        "host": host,
        "classes": list(classes),
        "per_class": per_class,
        "removed": removed,
        "kept": kept,
        "refusals": refusals,
        "errors": errors,
        "absent": absent,
        # What another user holds: the pass could not remove it and left it (OMN-28189).
        "left": sorted(set(left)),
    }
    if status == "refused":
        code = EXIT_REFUSED
    elif errors:
        code = EXIT_INDETERMINATE
    else:
        code = 0
    return code, line


def raise_alarm(
    host: str, code: int, line: dict[str, object], publisher: ProtocolAlarmPublisher
) -> bool:
    """Put a failed tick (any non-zero exit) on the contract's declared failure topic; a refused delivery is said on stderr."""
    try:
        delivered = publisher.publish(
            topic=failure_topic(),
            event_type="host_retention_failed",
            payload={"exit_code": code, "host": host, **line},
            event_id=str(uuid.uuid4()),
            partition_key=host or None,
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        sys.stderr.write(f"ALARM-UNDELIVERED {type(exc).__name__}: {exc}\n")
        return False
    if not delivered:
        sys.stderr.write("ALARM-UNDELIVERED the bus refused the failure event\n")
    return delivered


def main(
    argv: list[str],
    handler: HandlerHostRetention | None = None,
    publisher: ProtocolAlarmPublisher | None = None,
) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(list(argv))
    except ValueError as exc:
        sys.stderr.write(f"INDETERMINATE: {exc}\n")
        return EXIT_INDETERMINATE
    if args.probe:
        _log({"status": "probe_ok"})
        return 0
    host = args.host or os.environ.get("ONEX_HOST_NAME", "")
    if not host:
        line: dict[str, object] = {"status": "host_unnamed"}
        write_tick_heartbeat(args.state_dir, code=EXIT_INDETERMINATE, line=line)
        raise_alarm(
            "", EXIT_INDETERMINATE, line, publisher or DeclaredBrokerPublisher(NODE)
        )
        _log(line)
        return EXIT_INDETERMINATE
    if handler is None:
        use_idle_io()
    classes = tuple(args.classes) if args.classes else _DEFAULT_CLASSES
    lane_run_roots_only = not args.classes
    started = time.monotonic()
    try:
        code, line = run_once(
            host_name=host,
            dry_run=args.dry_run,
            classes=classes,
            lane_run_roots_only=lane_run_roots_only,
            age_class_names=tuple(args.age_classes or ()),
            handler=handler,
            budgets=(
                dict.fromkeys(classes, args.budget_seconds)
                if args.budget_seconds is not None
                else _CLASS_BUDGET_SECONDS
                if not args.classes
                else None
            ),
        )
    except (
        NodeOverlayError,
        ValidationError,
        RefusalError,
        ValueError,
        OSError,
        yaml.YAMLError,
    ) as exc:
        code = EXIT_INDETERMINATE
        line = {"status": "indeterminate", "detail": f"{type(exc).__name__}: {exc}"}
    write_tick_heartbeat(args.state_dir, code=code, line=line)
    _log(line)
    if code != 0:
        raise_alarm(host, code, line, publisher or DeclaredBrokerPublisher(NODE))
    # A caller that supplies its own pass handler reads no folder of this machine.
    if handler is None and not args.classes:
        report = HandlerHostFolderReadReport()
        report.handle(
            ModelHostFolderReadReportRequest(
                host_name=host,
                started=started,
                entry_seconds=sum(_CLASS_BUDGET_SECONDS.values()),
            )
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
