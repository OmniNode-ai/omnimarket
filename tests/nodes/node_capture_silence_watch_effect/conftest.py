# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The watch reads its list from the process's store, so these tests name that store themselves (OMN-28247)."""

from __future__ import annotations

import pytest

from tests.nodes.node_capture_silence_watch_effect.support import use_process_store


@pytest.fixture(autouse=True)
def _process_store_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    use_process_store(monkeypatch)
