# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Collect a shard's test files in folder order and start them longest first (OMN-19684).

pytest binds a folder's conftest fixtures to the folder node it collects first.
A file argument makes pytest collect its parent folder again, with new child
nodes, so a later file of a subfolder no longer sees that subfolder's fixtures.
Sorted arguments keep each subtree together and do not hit this. The plan lists
files longest recorded first, so pytest is handed the sorted list to collect,
and the collected tests are put back in plan order. ``--dist loadfile
--no-loadscope-reorder`` then hands files to workers in that order.

Load it as a plugin: ``pytest -p <this module> <files in plan order>``.
pytest is not imported at run time, so the runtime image can load this module.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from omnimarket.nodes.node_merge_test_durations.models import (
    ModelTestOrderRequest,
    ModelTestOrderResult,
)

if TYPE_CHECKING:
    import pytest

_PLANNED = "_omn19684_planned_files"


def order_tests(request: ModelTestOrderRequest) -> ModelTestOrderResult:
    """Folder order to collect the files in, plan order to start the tests in."""
    rank = {
        os.path.normpath(name.split("::", 1)[0]): index
        for index, name in enumerate(request.planned_files)
    }
    files = [os.path.normpath(name) for name in request.item_files]
    # Stable: tests of one file keep their order; a file outside the plan goes last.
    order = sorted(range(len(files)), key=lambda i: rank.get(files[i], len(rank)))
    return ModelTestOrderResult(
        collection_files=tuple(sorted(request.planned_files)),
        item_order=tuple(order),
    )


class HandlerMergeTestDurations:
    """``handle(ModelTestOrderRequest) -> ModelTestOrderResult``. Pure."""

    def handle(self, request: ModelTestOrderRequest) -> ModelTestOrderResult:
        return order_tests(request)


def pytest_configure(config: pytest.Config) -> None:
    planned = tuple(config.args)
    setattr(config, _PLANNED, planned)
    result = order_tests(ModelTestOrderRequest(planned_files=planned))
    config.args[:] = result.collection_files


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    root = config.invocation_params.dir
    result = order_tests(
        ModelTestOrderRequest(
            planned_files=getattr(config, _PLANNED),
            item_files=tuple(os.path.relpath(item.path, root) for item in items),
        )
    )
    items[:] = [items[index] for index in result.item_order]
