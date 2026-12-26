# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A current event loop for each synchronous node test (OMN-14880).

Some node tests call ``asyncio.get_event_loop()``, which raises once an earlier
async test in the same process has closed and unset the loop.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def node_test_event_loop(request: pytest.FixtureRequest) -> Iterator[None]:
    """Set a fresh loop around a synchronous test under a node's folder."""
    node = request.node
    if not node.nodeid.startswith(
        "src/omnimarket/nodes/"
    ) or inspect.iscoroutinefunction(getattr(node, "obj", None)):
        yield
        return
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        yield
    finally:
        loop.close()
        asyncio.set_event_loop(None)
