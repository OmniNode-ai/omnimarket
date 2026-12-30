# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One scheduled read-only check of the development broker's permission rows (OMN-24005 AC6).

The host installer renders the unit ``broker-acl-read-check-systemd`` for this module. The tick reads the broker's rows
over the network with the list-only login the contract's ``network_read`` block names, compares them with the declared,
derived and moved-write rows, and creates and removes nothing: it builds no script and runs no ssh, docker or kubectl.
It prints one JSON line that names each missing row, keeps the same line in ``<state-dir>/last-run.json`` and exits 0
when no row is missing, 1 when one is, 2 when the broker, the login or the declared logins cannot be read.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path

from omnimarket.models.broker_acl_reconcile import ModelBrokerAclReconcileRequest
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers import driver_broker_acl
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
    HandlerBrokerAclReconcile,
    contract,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.runtime_broker_acl_check_tick import (
    EXIT_OK,
    NODE,
    reading,
)


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    admin_factory: driver_broker_acl.AdminFactory = driver_broker_acl.kafka_admin,
) -> int:
    parser = argparse.ArgumentParser(
        prog=f"{NODE}.read_check_tick", description=__doc__
    )
    parser.add_argument("--omni-home", dest="registry_root", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument(
        "--probe",
        action="store_true",
        help="the installer's start check: import and exit, the broker is not read",
    )
    args = parser.parse_args(argv)
    if args.probe:
        return EXIT_OK
    if args.state_dir is None:
        parser.error("--state-dir is required")

    def live() -> frozenset[driver_broker_acl.AclGrant]:
        settings = driver_broker_acl.NetworkReadSettings.from_mapping(
            contract()["broker_acl_reconcile"].get("network_read")
        )
        return driver_broker_acl.list_live_network(
            driver_broker_acl.network_client_config(settings),
            settings.request_timeout_seconds,
            admin_factory,
        )

    handler = HandlerBrokerAclReconcile(environ=environ, live_reader=live)
    code, line = reading(handler.handle(ModelBrokerAclReconcileRequest(mode="dry_run")))
    text = json.dumps(line, sort_keys=True) + "\n"
    sys.stdout.write(text)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    (args.state_dir / "last-run.json").write_text(text, encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
