# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load historical caller excerpts and the migrated placement handler by role."""

import importlib
import importlib.abc
import importlib.util
from pathlib import Path

from tests.nodes.node_landing_placement_effect.overlay_fixture import ROWS

FIXTURE_POOL = ROWS[:2]


class _ExistingModule(importlib.abc.Loader):
    def __init__(self, target):
        self.target = target

    def create_module(self, spec):
        return importlib.import_module(self.target)

    def exec_module(self, module):
        pass


def fixture_spec(name, path):
    stem = Path(path).stem
    if stem == "landing_placement":
        from omnimarket.nodes.node_landing_placement_effect.handlers import (
            handler_landing_placement,
        )

        return importlib.util.spec_from_file_location(
            "omnimarket.nodes.node_landing_placement_effect.handlers." + name,
            handler_landing_placement.__file__,
        )
    target = (
        "omnimarket.nodes.node_landing_placement_effect.handlers.handler_landing_placement"
        if stem == "landing_placement"
        else "tests.nodes.node_landing_placement_effect.caller_fixtures." + stem
    )
    return importlib.util.spec_from_loader(name, _ExistingModule(target))
