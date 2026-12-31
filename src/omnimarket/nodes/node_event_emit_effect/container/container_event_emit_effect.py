# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the packaged contract reader to the emitter's test-run policy."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Final

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)

READ_TEST_RUN_PROVENANCE: Final[Callable[[], object]] = partial(
    load_packaged_contract_section, "node_event_emit_effect", "test_run_provenance"
)
