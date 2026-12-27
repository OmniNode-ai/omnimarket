# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command-line entry point for the statement rule (OMN-15797).

SYNC: ci.yml job ``lint``, step "RLS tenant-seam gate (OMN-15797)".
"""

from __future__ import annotations

import argparse
import sys

from .handlers.handler_rls_read_tenant_seam_check import HandlerRlsReadTenantSeamCheck
from .models.model_rls_read_tenant_seam_check import ModelRlsReadTenantSeamCheckRequest


def main(argv: list[str] | None = None) -> int:
    """Run the handler, print what is open and what is out of step."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--repo", action="append", default=[], metavar="NAME=PATH")
    args = parser.parse_args(argv)
    handler = HandlerRlsReadTenantSeamCheck()
    result = handler.handle(
        ModelRlsReadTenantSeamCheckRequest(
            repo_root=args.repo_root,
            repositories=dict(item.split("=", 1) for item in args.repo),
        )
    )
    for line in result.open_lines:
        sys.stdout.write(f"{line}\n")
    for name in result.not_read:
        sys.stdout.write(f"NOT READ: {name} (pass --repo {name}=<path>)\n")
    for line in result.new:
        sys.stderr.write(f"names no customer and is not registered: {line}\n")
    for line in result.stale:
        sys.stderr.write(f"registered as open but gone, delete the entry: {line}\n")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
