# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line of the lab copy lease: by default it logs in as the pod's service account.

Exit 0: every copy was judged. Exit 1: a reading or a write failed for some copy, which was
left alone.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx

from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.handler_lab_copy_lease import (
    HandlerLabCopyLease,
)
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.kube_api import KubeApi
from omnimarket.nodes.node_lab_copy_lease_effect.models import (
    EnumLabCopyAction,
    ModelLabCopyLeaseRequest,
)
from omnimarket.nodes.node_lab_copy_lease_effect.overlay import load_settings

_SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
_FAILED = {
    EnumLabCopyAction.HOLD_UNREADABLE,
    EnumLabCopyAction.USE_UNREADABLE,
    EnumLabCopyAction.WRITE_FAILED,
}


def kube_client(
    api_server: str,
    token_file: str | None,
    ca_file: str | None,
    timeout_seconds: float,
) -> httpx.Client:
    """A client for the named API server; the files default to the pod's service account."""
    token_file = token_file or str(_SERVICE_ACCOUNT / "token")
    ca_file = ca_file or str(_SERVICE_ACCOUNT / "ca.crt")
    token = Path(token_file).read_text(encoding="utf-8").strip()
    return httpx.Client(
        base_url=api_server,
        verify=httpx.create_ssl_context(verify=ca_file),
        headers={"Authorization": f"Bearer {token}"},
        timeout=timeout_seconds,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_lab_copy_lease_effect")
    parser.add_argument("operation", choices=("run", "renew"))
    parser.add_argument("--execute", action="store_true", help="write the decisions")
    parser.add_argument("--namespace", help="this copy only")
    parser.add_argument("--holder", help="who a renewed lease is for")
    parser.add_argument("--api-server", required=True)
    parser.add_argument("--token-file")
    parser.add_argument("--ca-file")
    args = parser.parse_args(argv)
    request = ModelLabCopyLeaseRequest(
        operation=args.operation,
        execute=args.execute,
        namespace=args.namespace,
        holder=args.holder,
    )
    settings = load_settings()
    with kube_client(
        args.api_server,
        args.token_file,
        args.ca_file,
        settings.api_timeout_seconds,
    ) as client:
        handler = HandlerLabCopyLease(
            kube=KubeApi(client),
            rows=lambda since, kinds: read_ledger_rows_range_via_node(
                settings.ledger_reader_name, since, kinds=tuple(kinds)
            ),
            settings=settings,
            clock=lambda: datetime.now(UTC),
        )
        result = handler.handle(request)
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return 1 if any(copy.action in _FAILED for copy in result.copies) else 0
