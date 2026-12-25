# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_history_import_effect`` reads one JSON request on stdin."""

import sys

from omnimarket.nodes.node_work_ledger_history_import_effect.handlers.handler_history_import import (
    HandlerHistoryImport,
)
from omnimarket.nodes.node_work_ledger_history_import_effect.models.model_history_import import (
    ModelHistoryImportRequest,
)


def main() -> int:
    request = ModelHistoryImportRequest.model_validate_json(sys.stdin.read())
    result = HandlerHistoryImport().handle(request)
    sys.stdout.write(result.model_dump_json() + "\n")
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
