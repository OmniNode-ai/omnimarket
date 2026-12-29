# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A live close by close-once with an owner list that matches nobody is refused before the grant is claimed."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer as runtime

pytestmark = pytest.mark.unit


def test_close_once_owner_list_that_matches_nobody_claims_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached: list[str] = []

    async def read_limits(_store: object) -> None:
        reached.append("claim path")
        raise AssertionError("the claim path was reached")

    sources = SimpleNamespace(
        bus_lane="dev", linear=SimpleNamespace(state_dir=tmp_path)
    )
    monkeypatch.setattr(runtime, "live_sources_from_env", lambda _root: sources)
    monkeypatch.setattr(runtime, "_claim_store", lambda: object())
    monkeypatch.setattr(runtime, "read_claim_limits", read_limits)
    monkeypatch.setenv("KAFKA_MAX_RETRY_ATTEMPTS", "0")
    monkeypatch.setenv(str(runtime.load_config()["owner_assignees_env"]), "")

    with pytest.raises(ValidationError, match="empty in a live run"):
        runtime.main(
            ["close-once", "--live", "--ticket", "OMN-1", "--omni-home", str(tmp_path)]
        )
    assert reached == []
