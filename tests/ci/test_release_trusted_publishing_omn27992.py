# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27992: the release workflows publish to PyPI through trusted publishing.

Each publishing workflow gives its job ``id-token: write`` and runs
``uv publish --trusted-publishing always`` with no PyPI token passed in.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
PUBLISHING = ["release", "release-cut", "release-omninode-onex"]


@pytest.mark.parametrize("name", PUBLISHING)
def test_publish_job_uses_trusted_publishing(name: str) -> None:
    text = (WORKFLOWS / f"{name}.yml").read_text("utf-8")
    assert "id-token: write" in text
    assert "--trusted-publishing always" in text


@pytest.mark.parametrize("name", PUBLISHING)
def test_publish_passes_no_pypi_token(name: str) -> None:
    text = (WORKFLOWS / f"{name}.yml").read_text("utf-8")
    assert "PYPI_TOKEN" not in text
    assert "UV_PUBLISH_TOKEN" not in text
    assert "--token" not in text
