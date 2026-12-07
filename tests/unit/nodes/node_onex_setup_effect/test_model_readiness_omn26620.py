# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only saved Ready and Not tested entries can run (OMN-26620 AC86).

Failure modes: failed or catalogue entries count, or filtering loses the
order or identity of saved models.
"""

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import model_entry

pytestmark = pytest.mark.unit


def test_models_that_can_run_preserves_saved_order():
    from omnimarket.nodes.node_onex_setup_effect.model_readiness import (
        models_that_can_run,
    )

    entries = tuple(
        model_entry(status, status=status)
        for status in ("failed", "untested", "listed", "ready", "unavailable")
    )
    usable = tuple(models_that_can_run(iter(entries)))
    assert usable == (entries[1], entries[3])
    assert usable[0] is entries[1]


def test_no_entries_can_run():
    from omnimarket.nodes.node_onex_setup_effect.model_readiness import (
        models_that_can_run,
    )

    assert not models_that_can_run(())
