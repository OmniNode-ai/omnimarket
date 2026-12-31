# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hidden-checks harness seam of the next-step checks (OMN-28839).

The frame of node_rsd_delivery_observe_compute is unfilled on this branch, so
every test that asks for an answer is red for that one reason. The worker who
writes the decision body, and the hidden planted runs of this lane, point the
environment variable OMN_28839_BODY at one Python module that defines the two
decisions; this conftest then binds them in place of the unfilled frame. With
the variable unset nothing is patched and the frame stays unfilled.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_delivery_observe_compute.handlers import (
    handler_rsd_delivery_observe_compute as handler_module,
)

_BODY = os.environ.get("OMN_28839_BODY")


@pytest.fixture(autouse=True)
def _planted_body() -> Iterator[None]:
    if not _BODY:
        yield
        return
    path = Path(_BODY)
    spec = importlib.util.spec_from_file_location("omn_28839_planted_body", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    kept = (
        handler_module.decide_next_step,
        handler_module.answer,
    )
    handler_module.decide_next_step = module.decide_next_step
    handler_module.answer = module.answer
    yield
    handler_module.decide_next_step, handler_module.answer = kept
