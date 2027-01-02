# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every verb of the token pool's command line parses to its values (OMN-27099)."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_pool_command_line import (
    HandlerPoolCommandLine,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool_command_line import (
    ModelPoolCommandLineRequest,
)

pytestmark = pytest.mark.unit


def parsed(*argv: str) -> dict[str, str | float | bool | None]:
    return (
        HandlerPoolCommandLine().handle(ModelPoolCommandLineRequest(argv=argv)).values
    )


STATUS_DEFAULTS = {
    "verb": "status",
    "json": False,
    "show_labels": False,
    "usage": False,
    "entries": False,
}


@pytest.mark.parametrize(
    ("argv", "values"),
    [
        (("add", "--label", "l"), {"label": "l", "force": False}),
        (("add", "--label", "l", "--force"), {"label": "l", "force": True}),
        (("resolve",), {"drain_labels": "", "lanes": None}),
        (
            ("resolve", "--drain-labels", "a,b", "--lanes", "a=1"),
            {"drain_labels": "a,b", "lanes": "a=1"},
        ),
        (("export", "--label", "l"), {"label": "l", "name": None}),
        (("export", "--label", "l", "--name", "N"), {"label": "l", "name": "N"}),
        (
            ("mark-limited", "--label", "l", "--seconds", "5"),
            {
                "label": "l",
                "actor": None,
                "seconds": 5.0,
                "exact": False,
                "hold": False,
            },
        ),
        (
            ("mark-limited", "--label", "l", "--seconds", "5", "--hold"),
            {
                "label": "l",
                "actor": None,
                "seconds": 5.0,
                "exact": False,
                "hold": True,
            },
        ),
        (
            (
                "mark-limited",
                "--label",
                "l",
                "--seconds",
                "5",
                "--actor",
                "who",
                "--exact",
            ),
            {
                "label": "l",
                "actor": "who",
                "seconds": 5.0,
                "exact": True,
                "hold": False,
            },
        ),
        (
            ("record-usage", "--label", "l", "--window", "five_hour"),
            {
                "label": "l",
                "window": "five_hour",
                "utilization": None,
                "resets_at": None,
            },
        ),
        (
            (
                "record-usage",
                "--label",
                "l",
                "--window",
                "seven_day",
                "--utilization",
                "0.5",
                "--resets-at",
                "100",
            ),
            {
                "label": "l",
                "window": "seven_day",
                "utilization": 0.5,
                "resets_at": 100.0,
            },
        ),
        (
            ("mark-revoked", "--label", "l"),
            {"label": "l", "actor": None, "evidence_stdin": False},
        ),
        (
            ("mark-revoked", "--label", "l", "--actor", "who", "--evidence-stdin"),
            {"label": "l", "actor": "who", "evidence_stdin": True},
        ),
        (("reorder", "--labels", "a,b"), {"labels": "a,b"}),
        (("release",), {}),
        (("tick", "--host", "h"), {"host": "h", "dry_run": False}),
        (("tick", "--host", "h", "--dry-run"), {"host": "h", "dry_run": True}),
        (
            ("assign", "--host", "h", "--label", "l"),
            {"host": "h", "label": "l", "dry_run": False},
        ),
        (
            ("assign", "--host", "h", "--label", "l", "--dry-run"),
            {"host": "h", "label": "l", "dry_run": True},
        ),
        (("login", "--host", "h"), {"host": "h", "record": False}),
        (("login", "--host", "h", "--record"), {"host": "h", "record": True}),
        (("status",), STATUS_DEFAULTS),
        (
            ("status", "--json", "--labels", "--usage", "--entries"),
            {
                "json": True,
                "show_labels": True,
                "usage": True,
                "entries": True,
            },
        ),
    ],
)
def test_each_verb_of_the_command_line_parses_to_its_values(
    argv: tuple[str, ...], values: dict[str, object]
) -> None:
    assert parsed(*argv) == {"verb": argv[0], **values}


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("add",),
        ("export",),
        ("mark-limited", "--seconds", "5"),
        ("mark-limited", "--label", "l"),
        ("record-usage", "--window", "seven_day"),
        ("record-usage", "--label", "l"),
        ("record-usage", "--label", "l", "--window", "monthly"),
        ("mark-revoked",),
        ("reorder",),
        ("tick",),
        ("assign", "--label", "l"),
        ("assign", "--host", "h"),
        ("login",),
    ],
)
def test_a_call_the_command_line_cannot_parse_is_refused(
    argv: tuple[str, ...],
) -> None:
    with pytest.raises(SystemExit):
        parsed(*argv)
