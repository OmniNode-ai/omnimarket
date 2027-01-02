# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hygiene pass removes no volume, on any engine, and takes no input that would (OMN-28934)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_lab_disk_hygiene_effect.test_lab_disk_hygiene_effect import (
    CONTAINERS,
    FakeDocker,
    _handle,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("version", ["20.10.24", "23.0.0", "29.8.1"])
def test_the_pass_commands_no_volume_removal(tmp_path: Path, version: str) -> None:
    docker = FakeDocker(CONTAINERS, version=version)

    result = _handle(tmp_path, docker)

    assert not result.errors
    assert not any("volume" in call for call in docker.calls)
    assert not any("--volumes" in call or "-v" in call for call in docker.calls)
    assert "volumes" not in {step.step for step in result.steps}


def test_no_request_field_turns_a_volume_prune_on(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="prune_anonymous_volumes"):
        _handle(tmp_path, FakeDocker(CONTAINERS), prune_anonymous_volumes=True)
