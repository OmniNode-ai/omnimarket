# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work ledger serve of a lab host, run by its registry_module_tick unit (work-ledger-serve-systemd, OMN-19609).

It is ``work-ledger serve --database-only`` with the host's facts filled in: the bus lane from the ``lab_serve``
block of this node's contract, the host's name from the variable that block names, and the operator's login from the
node's deployment overlay. The database's address comes from the settings store, read at start by the host store
reader that starts this module, and is in this process's environment only. Two hosts run it; each takes some of the
writers' commands from the one consumer group and takes the other's when that one dies. ``--probe`` checks every one
of those inputs and, when the database's address is in its environment, that the database answers; it takes no command.
The installer's start check runs it without the store reader, so there the address is not checked.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.work_ledger_consume.service_writers import (
    load_service_writers_policy,
    operator_principal,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    DB_URL_ENV,
    PostgresLedgerStore,
    WorkLedgerDbConfigError,
    projection_latest_row_types,
    resolve_db_url,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreUnavailableError,
)
from omnimarket.work_ledger_bus.bus import (
    WORK_LEDGER_APPEND_NODE,
    load_work_ledger_append_topics,
    node_contract,
)
from omnimarket.work_ledger_bus.cli import work_ledger_group

EXIT_CONFIG = 78
EXIT_UNAVAILABLE = 69


class ModelLabServe(BaseModel):
    """The ``lab_serve`` block of the append node's contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bus_lane: str = Field(min_length=1)
    host_name_env: str = Field(min_length=1)
    operator_capture: bool


def serve_argv(environ: Mapping[str, str]) -> list[str]:
    """The serve command of this host; ValueError names the input that is missing."""
    settings = ModelLabServe.model_validate(
        node_contract(WORK_LEDGER_APPEND_NODE)["lab_serve"]
    )
    host = environ.get(settings.host_name_env, "").strip()
    if not host:
        raise ValueError(f"{settings.host_name_env} is not set (no default)")
    operator = operator_principal(
        load_service_writers_policy(),
        load_work_ledger_append_topics().writer_principal_pattern,
        environ,
    )
    argv = ["serve", "--database-only", "--bus-lane", settings.bus_lane]
    argv += ["--host-name", host]
    argv += ["--writer-principal", operator, "--operator-principal", operator]
    if settings.operator_capture:
        argv.append("--operator-capture")
    return argv


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_work_ledger_serve")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--omni-home", default="")
    parser.add_argument("--state-dir", default="")
    args = parser.parse_args(argv)
    try:
        environ = process_environment()
        command = serve_argv(environ)
        dsn = (
            "" if args.probe and DB_URL_ENV not in environ else resolve_db_url(environ)
        )
    except (ValueError, OSError, WorkLedgerDbConfigError) as exc:
        sys.stderr.write(f"work-ledger serve: {exc}\n")
        return EXIT_CONFIG
    if args.probe and not dsn:
        sys.stdout.write(
            json.dumps({"probe": "ok", "database": "read at start", "serve": command})
            + "\n"
        )
        return 0
    if args.probe:
        store = PostgresLedgerStore(
            dsn, latest_row_types=projection_latest_row_types(), window_hours=1
        )
        try:
            head = store.head()
        except LedgerStoreUnavailableError as exc:
            sys.stderr.write(
                f"work-ledger serve: the database does not answer ({exc})\n"
            )
            return EXIT_UNAVAILABLE
        sys.stdout.write(
            json.dumps({"probe": "ok", "ledger_head": head, "serve": command}) + "\n"
        )
        return 0
    work_ledger_group.main(args=command, prog_name="work-ledger")
    return 0


if __name__ == "__main__":
    sys.exit(main())
