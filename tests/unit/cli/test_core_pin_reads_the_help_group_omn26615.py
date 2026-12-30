# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pinned omnibase_core reads the help group this package declares (OMN-26615).

The entries under ``[project.entry-points."onex.cli.help"]`` are only worth
declaring if the core that resolves ``onex --help`` reads that group. The reader
landed in omnibase_core#2369 and reached a dev tag this repository can pin on
2026-11-29; before that tag ``omnibase_core.cli.cli_commands`` never names the
group, so every declared line here is metadata nothing consumes.

Failure mode covered: the core pin moves backwards, or a resolve lands a core
without the reader, and the declared help table goes dead without a test saying so.
"""

from __future__ import annotations

import importlib
import inspect

import pytest

pytestmark = pytest.mark.unit

HELP_GROUP = "onex.cli.help"


def test_the_pinned_core_reads_the_help_entries_as_references() -> None:
    """The resolved omnibase_core loads the string each entry names (OMN-24239).

    A core that reads the entry value as the help text itself prints the reference
    as the help line, and importlib_metadata 8.x rejects help text as a value, so the
    declared references and the reader must come from the same core.
    """
    module = importlib.import_module("omnibase_core.models.cli.model_cli_help_lines")
    assert module.HELP_GROUP == HELP_GROUP
    source = inspect.getsource(module.declared_help_lines)
    assert "load()" in source, (
        "the resolved omnibase_core does not load the string a help entry names, so "
        "the help lines this package declares print as references; move the "
        "omnibase-core pin to a tag that carries the reference reader"
    )


def test_the_pinned_core_is_the_tag_that_carries_the_overlay_pr_needed_event() -> None:
    """The resolved omnibase_core is the repin's tag, not the one it replaces.

    The reader test above already passes on the core tag dev carries, so it cannot
    show the pin moved. omnibase_core#2386 added the ``overlay_pr_needed`` lane work
    event kind in the span this repin crosses; a core older than that tag lacks it.
    """
    from omnibase_core.enums.enum_lane_work_event import EnumLaneWorkEvent

    assert "overlay_pr_needed" in {member.value for member in EnumLaneWorkEvent}, (
        "the resolved omnibase_core lacks the overlay_pr_needed lane work event "
        "kind (omnibase_core#2386); the core pin did not move to "
        "dev-20261129034636-6b3bad5d9476 or later"
    )
