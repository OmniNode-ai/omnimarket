# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one credential drift command (JSON) from stdin and print the result; exit 1 when a row is undeclared."""

from __future__ import annotations

import sys

from omnimarket.nodes.node_host_credential_drift_compute.handlers.handler_host_credential_drift import (
    HandlerHostCredentialDrift,
)
from omnimarket.nodes.node_host_credential_drift_compute.models.model_host_credential_drift import (
    EnumCredentialDriftVerdict,
    ModelCredentialDriftCommand,
)


def main() -> int:
    command = ModelCredentialDriftCommand.model_validate_json(sys.stdin.read())
    result = HandlerHostCredentialDrift().handle(command)
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.verdict is EnumCredentialDriftVerdict.WORKING else 1


if __name__ == "__main__":
    raise SystemExit(main())
