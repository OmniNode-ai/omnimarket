# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily unit's entry: one report over the ledger rows of the comparison window, its printed lines kept (OMN-28005).

    python -m omnimarket.nodes.node_rsd_arm_outcomes_compute.runtime_rsd_arm_outcomes_tick --omni-home <root> --state-dir <dir>

The host installer renders the unit (``rsd-arm-outcomes-systemd`` in ``node_host_installer_registry_units``). One pass reads the rows from
``history_margin_days`` before the baseline window (both from the contract's config) through the bus-fed reader, and reads the PR watcher state
at the path the contract's ``scheduled_report`` block names under the registry root when that file exists (a source not read prints ``unread``). It reads no ledger file; it keeps the read's closed days in the state directory's history cache and asks the store only for the days after them. The printed lines (header, baseline, one per arm, comparison, one per RSD version, the version verdict) replace the file the contract's ``scheduled_report``
block names under the registry root. A run that wrote its report then appends one STATUS row with the version lines and the version verdict
through the append command the environment declares under the contract's ``ledger_append`` block; a row not written is said on stderr and changes no
exit code. A run that fails leaves the last report in place, whose first line says when it was made, and records its
exit code in ``last-run.json`` in the state directory. ``--probe`` is the installer's start check: it prints ``probe_ok`` and reads and writes nothing.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import shlex
import socket
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.rsd_versions_row import rsd_versions_row
from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.runtime_rsd_arm_outcomes import (
    CONTRACT_PATH,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.runtime_rsd_arm_outcomes import (
    main as run_report,
)

PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
EVIDENCE_FILE = "last-run.json"
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class ModelScheduledReport(BaseModel):
    """The contract's ``scheduled_report`` block: paths relative to the registry root."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    report_relpath: str = Field(min_length=1)
    watcher_state_relpath: str = Field(min_length=1)
    history_cache_dirname: str = Field(min_length=1)


class ModelLedgerAppend(BaseModel):
    """The contract's ``ledger_append`` block: where the append command comes from and the lane the row is written as."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command_env: str = Field(min_length=1)
    host_env: str = Field(min_length=1)
    lane: str = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)


def _append_versions_row(printed: str, environ: Mapping[str, str]) -> str:
    """Append the version row of a printed report; answers one line that says whether it was written."""
    route = ModelLedgerAppend.model_validate(
        contract_section(CONTRACT_PATH, "ledger_append")
    )
    row = rsd_versions_row(printed.splitlines(), route.lane, datetime.now(UTC))
    command = shlex.split(environ.get(route.command_env, ""))
    if not row:
        refused = "the report has no version lines"
    elif not command:
        refused = f"{route.command_env} is not set"
    else:
        host = environ.get(route.host_env, "").strip() or socket.gethostname()
        result = CommandLedgerAppender(
            command, route.lane, host, route.timeout_seconds
        ).append(row, str(uuid5(NAMESPACE_URL, f"onex:rsd-versions:{row}")))
        if result.status in ("accepted", "duplicate"):
            return "rsd versions row written"
        refused = f"append {result.status}: {result.message}"
    return f"rsd versions row not written: {refused}"


def _scheduled_report() -> ModelScheduledReport:
    return ModelScheduledReport.model_validate(
        contract_section(CONTRACT_PATH, "scheduled_report")
    )


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_suffix(path.suffix + ".tmp")
    held.write_text(text, encoding="utf-8")
    held.replace(path)


def report_argv(registry_root: Path, state_dir: Path | None = None) -> list[str]:
    """The report command's arguments for one scheduled pass, from the contract's config and ``scheduled_report`` blocks.

    With ``state_dir`` the read keeps its closed days under it and asks the store only for the days after them."""
    config = load_rsd_arm_outcomes_config(CONTRACT_PATH)
    since = config.adoption_at - timedelta(
        days=config.baseline_days + config.history_margin_days
    )
    argv = ["--ledger-since", since.strftime(_STAMP_FORMAT)]
    if state_dir is not None:
        argv += [
            "--history-cache",
            str(state_dir / _scheduled_report().history_cache_dirname),
        ]
    watcher = registry_root / _scheduled_report().watcher_state_relpath
    if watcher.is_file():
        argv += ["--watcher-state", str(watcher)]
    return argv


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    parser = argparse.ArgumentParser(prog="node_rsd_arm_outcomes_compute.tick")
    parser.add_argument("--omni-home", dest="registry_root", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument(PROBE_FLAG, dest="probe", action="store_true")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.probe:
        out.write(json.dumps({"status": PROBE_STATUS}) + "\n")
        return 0
    if args.registry_root is None or args.state_dir is None:
        parser.error("--omni-home and --state-dir are required")
    ran_at = datetime.now(UTC).strftime(_STAMP_FORMAT)
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = run_report(report_argv(args.registry_root, args.state_dir))
    out.write(captured.getvalue())
    report: Path | None = None
    if code == 0:
        report = args.registry_root / _scheduled_report().report_relpath
        _write_atomically(report, captured.getvalue())
        env = process_environment() if environ is None else environ
        # stderr, so stdout stays the report's own lines
        sys.stderr.write(_append_versions_row(captured.getvalue(), env) + "\n")
    _write_atomically(
        args.state_dir / EVIDENCE_FILE,
        json.dumps(
            {
                "ran_at": ran_at,
                "exit_code": code,
                "report": str(report) if report else None,
            }
        )
        + "\n",
    )
    return code


if __name__ == "__main__":
    sys.exit(main())
