# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gateway tests read no overlay document of the host they run on (OMN-26882).

The overlay resolver puts the host's own overlay store (under ``HOME``, ``OMNI_HOME``
and ``OMNIBASE_PATH``) and the roots ``ONEX_SKILL_OVERLAY_ROOTS`` names ahead of a test's
mount, so a lab host that holds a real ``node_workflow_gateway_effect`` overlay made the
no-overlay tests find it and answer 401 or "authentication unavailable" instead of 503.

Exemplar: tests/unit/delegation/test_response_contract_adds_code_checks_omn26656.py
(``_no_host_overlay_store``).
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _no_host_overlay_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
