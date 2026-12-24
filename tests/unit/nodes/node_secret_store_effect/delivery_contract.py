# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A copy of the node contract with one delivery declared, for the delivery operation's tests.

The node's own contract declares no delivery (OMN-24239), so the operation is exercised over this copy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_secret_store_effect/contract.yaml"
)


def delivery_contract(directory: Path) -> Path:
    """Write the copy under ``directory`` and return its path."""
    raw: dict[str, Any] = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    raw["env_file_deliveries"] = {
        "deploy_agent_dev_signing_key": {
            "key_id": "deploy_agent_dev_signing_key",
            "home_relative_path": ".omnibase/deploy-agent-dev-signing-key.env",
            "env_name": "DEPLOY_AGENT_HMAC_SECRET",
            "mode": "0600",
        }
    }
    directory.mkdir(parents=True, exist_ok=True)
    copy = directory / "delivery_contract.yaml"
    copy.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return copy
