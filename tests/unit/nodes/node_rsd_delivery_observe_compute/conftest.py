# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The planting seam of the next-step checks (OMN-28839, OMN-28849).

The seven word frames of node_rsd_delivery_observe_compute are unfilled on this
branch, so every test that asks a word or an answer is red for that one reason.
The worker who places the bodies, and the planted runs, point the environment
variable OMN_28849_BODY at one Python module that defines any of the seven
decisions; this conftest binds them in place of the frames. With the variable
unset nothing is patched.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_delivery_observe_compute.handlers import (
    handler_rsd_delivery_observe_compute as handler_module,
)

_BODY = os.environ.get("OMN_28849_BODY")
_DECISIONS = (
    "identity_word",
    "orders_word",
    "state_word",
    "checks_word",
    "readings_word",
    "named_check",
    "action_key",
)


@pytest.fixture(autouse=True)
def _planted_body(monkeypatch: pytest.MonkeyPatch) -> None:
    if not _BODY:
        return
    spec = importlib.util.spec_from_file_location("omn_28849_planted_body", Path(_BODY))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in _DECISIONS:
        if hasattr(module, name):
            monkeypatch.setattr(handler_module, name, getattr(module, name))
