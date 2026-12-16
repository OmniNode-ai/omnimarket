# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled tick entry for the host retention node.

A registry-module tick the host retention systemd unit runs on a timer. It
prints one sorted-key JSON line and returns the exit code the unit records. The
probe flag answers before anything is loaded; the overlay comes only from the
deployment overlay, never from this module.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Never

import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.tick_unit_arguments import write_tick_heartbeat
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
    RefusalError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
)

EXIT_REFUSED = 2
EXIT_INDETERMINATE = 3

# The unit takes no arguments, so this is its pass: the ended lanes' run folders (the lane_results classes on a
# declared lane run root), the pre-commit store, then the uv cache. The cheapest class with the largest gain runs
# first, and each class has its own time budget, so one slow class cannot starve the ones after it. The uv cache
# gets the most: on h105's full APFS volume its size walk alone took 593 s, then a prune and a second size walk follow,
# and the cap scans after them. The budgets
# add up to less than the unit's 3600 s limit. Naming a class with --class runs that class alone, whole.
_DEFAULT_CLASSES = ("lane_results", "pre_commit_store", "uv_cache")
_CLASS_BUDGET_SECONDS = {
    "lane_results": 500.0,
    "pre_commit_store": 300.0,
    "uv_cache": 2700.0,
}

# Settings (OMN-22290): the budget of a class is ONEX_HOST_RETENTION_BUDGET_<CLASS> seconds (the class name upper-cased), and the
# most entries an age class judges in one pass is ONEX_HOST_RETENTION_MAX_ENTRIES. The pass saves where a bounded walk stopped in
# the state directory, so the next tick resumes there instead of judging the same oldest folders again.
_DEFAULT_MAX_ENTRIES = 100
_CURSOR_FILE_NAME = "host-retention-cursor.json"


def _budgets(environ: Mapping[str, str]) -> dict[str, float]:
    budgets = dict(_CLASS_BUDGET_SECONDS)
    for name in budgets:
        raw = environ.get(f"ONEX_HOST_RETENTION_BUDGET_{name.upper()}", "")
        if raw:
            value = float(raw)
            if value <= 0:
                raise ValueError(f"budget for {name} must be above 0: {raw}")
            budgets[name] = value
    return budgets


def _max_entries(environ: Mapping[str, str]) -> int:
    raw = environ.get("ONEX_HOST_RETENTION_MAX_ENTRIES", "")
    if not raw:
        return _DEFAULT_MAX_ENTRIES
    value = int(raw)
    if value < 0:
        raise ValueError(f"ONEX_HOST_RETENTION_MAX_ENTRIES must not be negative: {raw}")
    return value


_CLASS_CHOICES = (
    "lane_scratch",
    "lane_results",
    "runner_work",
    "uv_cache",
    "pre_commit_store",
    "cold_store",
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


def run_once(
    *,
    host_name: str,
    dry_run: bool,
    classes: tuple[str, ...],
    lane_run_roots_only: bool = False,
    handler: HandlerHostRetention | None = None,
    budgets: Mapping[str, float] | None = None,
    clock: Callable[[], float] = time.monotonic,
    max_entries_per_class: int = 0,
    cursor_file: Path | None = None,
) -> tuple[int, dict[str, object]]:
    """Run one retention pass, class by class in the order given, and return the exit code and the line to print."""
    handler = handler or HandlerHostRetention()
    handler.on_removed = _log_removed
    budgets = budgets if budgets is not None else {}
    status = "ok"
    refusals: list[str] = []
    errors: list[str] = []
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
                class_budget_seconds=budgets.get(class_name, 0.0),
                max_entries_per_class=max_entries_per_class,
                resume_cursor_file=str(cursor_file) if cursor_file else "",
            )
        )
        host = result.host
        if dry_run:
            for item in result.items:
                _log_would_remove(item.class_name, item.path, item.bytes, item.action)
        class_errors = [str(error) for error in result.errors]
        class_removed = sum(totals.removed_count for totals in result.totals)
        removed += class_removed
        kept += sum(totals.kept_count for totals in result.totals)
        errors.extend(e for e in class_errors if e not in errors)
        refusals.extend(r for r in result.refusals if r not in refusals)
        if result.status == "refused":
            status = "refused"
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
    }
    if status == "refused":
        code = EXIT_REFUSED
    elif errors:
        code = EXIT_INDETERMINATE
    else:
        code = 0
    return code, line


def main(argv: list[str], handler: HandlerHostRetention | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(list(argv))
    except ValueError as exc:
        sys.stderr.write(f"INDETERMINATE: {exc}\n")
        return EXIT_INDETERMINATE
    if args.probe:
        sys.stdout.write(json.dumps({"status": "probe_ok"}, sort_keys=True) + "\n")
        return 0
    host = args.host or os.environ.get("ONEX_HOST_NAME", "")
    if not host:
        line: dict[str, object] = {"status": "host_unnamed"}
        write_tick_heartbeat(args.state_dir, code=EXIT_INDETERMINATE, line=line)
        sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
        return EXIT_INDETERMINATE
    classes = tuple(args.classes) if args.classes else _DEFAULT_CLASSES
    lane_run_roots_only = not args.classes
    try:
        code, line = run_once(
            host_name=host,
            dry_run=args.dry_run,
            classes=classes,
            lane_run_roots_only=lane_run_roots_only,
            handler=handler,
            budgets=_budgets(os.environ) if not args.classes else None,
            max_entries_per_class=_max_entries(os.environ) if not args.classes else 0,
            cursor_file=(
                args.state_dir / _CURSOR_FILE_NAME
                if args.state_dir is not None and not args.classes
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
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
