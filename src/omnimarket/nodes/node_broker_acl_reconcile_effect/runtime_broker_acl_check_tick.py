# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One scheduled apply of the development broker's permission rows, the unit the host installer renders (OMN-24005).

The unit runs on the broker host and passes ``--omni-home`` and ``--state-dir``. The tick is the reconcile's apply
with the packaged driver run locally: no ssh, and the broker login is read by name from the env file the contract
declares on this host. It creates each declared or derived row the broker lacks and reads the broker back. It prints
one JSON line that names each row it created and each row still missing, keeps the same line in
``<state-dir>/last-run.json`` and exits 0 when no row is missing after the readback, 1 when one is, 2 when the broker
or the declared logins cannot be read. It only creates: it never removes a row and never runs the reconcile mode.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path

from omnimarket.models.broker_acl_reconcile import (
    ModelBrokerAclReconcileRequest,
    ModelBrokerAclReconcileResult,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers import driver_broker_acl
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
    HandlerBrokerAclReconcile,
    contract,
)

NODE = "node_broker_acl_reconcile_effect"
EXIT_OK = 0
EXIT_MISSING = 1
EXIT_UNREAD = 2


def check(
    environ: Mapping[str, str] | None, remote_runner: driver_broker_acl.RemoteRunner
) -> ModelBrokerAclReconcileResult:
    """The reconcile's apply as the broker host runs it: no ssh target and no command override."""
    handler = HandlerBrokerAclReconcile(
        environ=environ, remote_runner=remote_runner, on_broker_host=True
    )
    return handler.handle(ModelBrokerAclReconcileRequest(mode="apply"))


def reading(result: ModelBrokerAclReconcileResult) -> tuple[int, dict[str, object]]:
    """The exit code and the printed line. No derived row means no declared login was read, never "nothing missing"."""
    error = result.error if result.exit_code == EXIT_UNREAD else ""
    if not error and result.missing is None:
        error = "the broker listing could not be read"
    if not error and not result.derived:
        error = "no rows derived: the principals overlay was not read"
    if error:
        code, status = EXIT_UNREAD, "unread"
    elif result.missing:
        code, status = EXIT_MISSING, "missing"
    else:
        code, status = EXIT_OK, "ok"
    return code, {
        "check": "broker_acl_grants",
        "status": status,
        "declared": result.declared,
        "live": result.live,
        "missing": result.missing,
        "derived": result.derived,
        "missing_rows": list(result.missing_rows),
        "created_rows": list(result.created_rows),
        "error": error,
    }


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    remote_runner: driver_broker_acl.RemoteRunner | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog=f"{NODE}.check_tick", description=__doc__)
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
    timeout = float(contract()["broker_acl_reconcile"]["timeout_seconds"])

    def local(target: str, script: str) -> str:
        return driver_broker_acl.run_local(target, script, timeout=timeout)

    code, line = reading(check(environ, remote_runner or local))
    text = json.dumps(line, sort_keys=True) + "\n"
    sys.stdout.write(text)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    (args.state_dir / "last-run.json").write_text(text, encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
