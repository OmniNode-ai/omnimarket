# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the tests that read the committed overlay documents run (OMN-25548).

The documents live in a private repository. A hosted job that holds no checkout of it cannot read them, so there the
tests marked ``overlay_documents`` are deselected. The CI job that checks it out names the directory in
``OVERLAY_DOCUMENTS_ROOT`` and asks for the marker with ``-m``; a run that asks for it is never deselected, so a
missing directory fails there. Outside GitHub Actions they are collected and fail without it.
"""

from __future__ import annotations

import os

import pytest

from tests.nodes.node_gateway_batch_ingest_effect.overlay_files import (
    CHECKOUT_MARKER,
    ROOT_ENV,
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{CHECKOUT_MARKER}: reads the committed overlay documents under {ROOT_ENV}",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if CHECKOUT_MARKER in config.getoption("markexpr"):
        return
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get(ROOT_ENV):
        return
    held = [item for item in items if item.get_closest_marker(CHECKOUT_MARKER)]
    if held:
        config.hook.pytest_deselected(items=held)
        items[:] = [item for item in items if item not in held]
