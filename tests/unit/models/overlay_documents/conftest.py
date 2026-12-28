# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the tests that read the lane list's readers run (OMN-24239).

A hosted job that holds no checkout of omnibase_infra cannot read them, so there the tests marked
``lane_list_reader`` are deselected. The CI job that checks it out names the directory in
``LANE_LIST_READER_CHECKOUT``; a run that names it, or asks for the marker with ``-m``, is never deselected.
Outside GitHub Actions they are collected and fail without a checkout.
"""

from __future__ import annotations

import os

import pytest

from tests.unit.models.overlay_documents.lane_list_reader_files import (
    CHECKOUT_MARKER,
    ROOT_ENV,
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{CHECKOUT_MARKER}: reads the readers of the lab proof lane list under {ROOT_ENV}",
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
