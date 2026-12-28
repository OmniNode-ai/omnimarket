# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue door reads the umbrella ticket set from its one setting; these tests set it in the environment."""

from __future__ import annotations

import importlib.util
import sys
import types
from collections.abc import Mapping
from typing import Any
from unittest.mock import MagicMock

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)

# On a tree without these modules the folder must still be collected, so that a test fails there on
# what the pass does and not on an import. Where a module exists, nothing is replaced.
_NODE = "omnimarket.nodes.node_lab_fill_temporal_effect"
_NEW_MODULES = (
    f"{_NODE}.handlers.handler_record_reading",
    f"{_NODE}.handlers.handler_sent_lines",
    f"{_NODE}.models.model_send_reading",
    f"{_NODE}.models.model_sent_line",
)
_NEW_NAMES = {
    f"{_NODE}.handlers.lane_queue": ("SendReader", "LineReader", "LastLook"),
    f"{_NODE}.runtime_lane_queue_fill": ("_end_identity",),
}


def _stand_in(name: str) -> types.ModuleType:
    def missing(attribute: str) -> MagicMock:
        if attribute.startswith("__"):
            raise AttributeError(attribute)
        return MagicMock(name=f"{name}.{attribute}")

    module = types.ModuleType(name)
    module.__dict__["__getattr__"] = missing
    return module


for _name in _NEW_MODULES:
    if importlib.util.find_spec(_name) is None:
        sys.modules[_name] = _stand_in(_name)
for _name, _wanted in _NEW_NAMES.items():
    _module = importlib.import_module(_name)
    for _attribute in _wanted:
        if not hasattr(_module, _attribute):
            setattr(_module, _attribute, MagicMock(name=f"{_name}.{_attribute}"))


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ONEX_UMBRELLA_TICKETS", "OMN-17427,OMN-19998,OMN-20655,OMN-22478"
    )


@pytest.fixture(autouse=True)
def _queue_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that gives no settings store gets a stored limit; one that gives a store reads it."""
    real = runtime_lane_queue_fill.read_queue_limits

    def read(
        overlay_id: str, environ: Mapping[str, str], store: Any = None
    ) -> ModelLaneQueueLimits:
        if store is None:
            return ModelLaneQueueLimits(max_parallel=20)
        return real(overlay_id, environ, store=store)

    monkeypatch.setattr(runtime_lane_queue_fill, "read_queue_limits", read)


@pytest.fixture(autouse=True)
def _resend_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """queue-place reads each line's newest TERMINAL from the ledger store; here the store holds none (OMN-28304)."""
    monkeypatch.setattr(
        runtime_lane_queue_fill,
        "resend_reader",
        lambda *_: None,
        raising=False,
    )
