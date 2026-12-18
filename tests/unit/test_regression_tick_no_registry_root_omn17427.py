# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scan tick whose overlay names no registry_root refuses once an hour and raises nothing (OMN-17427).

In the dev runtime pod no overlay is served for the node, so the packaged defaults load, and they leave
``registry_root`` unset on purpose (it is host specific). The runtime tick fires once a second; the handler raised
``NodeOverlayError`` on every one, and each raise was a handler error and a dead-letter row: 86400 a day. A missing ledger
route already refuses once an hour (OMN-26963); a missing registry root is the same absence of a deployment setting.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
    handler_delegation_check_regression as module,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionScanRequest,
)
from tests.unit.regression_support import settings

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_refusals() -> Iterator[None]:
    module.REFUSED_AT.clear()
    yield
    module.REFUSED_AT.clear()


def test_a_tick_with_no_registry_root_raises_nothing_and_logs_one_line_per_hour(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = settings(registry_root=None)
    monkeypatch.setattr(module, "load_settings", lambda: cfg)
    handler = module.HandlerDelegationCheckRegression()
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        for second in range(0, 3600, 1):
            result = handler.handle(
                ModelRegressionScanRequest(now=NOW + timedelta(seconds=second))
            )
            assert result.events == ()
            assert result.publish_failures == ()
        assert (
            len([r for r in caplog.records if "registry_root" in r.getMessage()]) == 1
        )
        handler.handle(ModelRegressionScanRequest(now=NOW + timedelta(minutes=61)))
        assert (
            len([r for r in caplog.records if "registry_root" in r.getMessage()]) == 2
        )
