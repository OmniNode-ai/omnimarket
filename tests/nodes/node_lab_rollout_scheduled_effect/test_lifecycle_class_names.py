# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's own classes carry no non-canonical lifecycle type-word (OMN-14350 ratchet, OMN-27589)."""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.validators.no_noncanonical_lifecycle_classes import (
    validate_paths,
)

import omnimarket.nodes.node_lab_rollout_scheduled_effect as node_pkg

pytestmark = pytest.mark.unit


def test_node_package_has_no_hardfail_class_names() -> None:
    root = Path(node_pkg.__file__).parent
    findings = [
        f
        for f in validate_paths([root])
        if getattr(f, "severity", "hardfail") == "hardfail"
    ]
    assert findings == []
