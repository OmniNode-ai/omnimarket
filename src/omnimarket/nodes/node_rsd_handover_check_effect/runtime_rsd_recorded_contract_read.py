# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read recorded contracts, one request per line of standard input, one record per line out.

``python -m omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_recorded_contract_read``
"""

from __future__ import annotations

import sys
from collections.abc import Iterable

from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_recorded_contract_read import (
    HandlerRsdRecordedContractRead,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_recorded_contract_read import (
    ModelRsdRecordedContractRequest,
)


def main(lines: Iterable[str], handler: HandlerRsdRecordedContractRead) -> int:
    for line in lines:
        if line.strip():
            request = ModelRsdRecordedContractRequest.model_validate_json(line)
            sys.stdout.write(handler.handle(request).model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.stdin, HandlerRsdRecordedContractRead()))
