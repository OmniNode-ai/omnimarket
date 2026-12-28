# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a caller of the work-ledger query node reads from that node's contract."""

from datetime import timedelta
from importlib import resources
from typing import Any

import yaml

from omnimarket.models.scm import ModelScmTopics


def _query_contract() -> dict[str, Any]:
    package = resources.files("omnimarket.nodes.node_work_ledger_query_effect")
    loaded: dict[str, Any] = yaml.safe_load(
        (package / "contract.yaml").read_text(encoding="utf-8")
    )
    return loaded


def work_ledger_query_max_window() -> timedelta:
    """The longest window one read may ask for, as the query node's contract declares it.

    The node's settings document may lower it; a caller then reads the number its refusal names.
    """
    return timedelta(
        days=_query_contract()["work_ledger_query"]["rows_max_window_days"]
    )


def work_ledger_query_topics() -> ModelScmTopics:
    """The work-ledger query node's command and terminal topics, as its contract declares them."""
    dispatch = _query_contract()["runtime_dispatch"]
    return ModelScmTopics(
        command=str(dispatch["command_topic"]),
        success=str(dispatch["terminal_events"]["success"]),
    )
