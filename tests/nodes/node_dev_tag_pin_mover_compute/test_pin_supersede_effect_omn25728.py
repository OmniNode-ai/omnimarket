# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25728: the train closes the pin updates its successor supersedes.

The handler decides; this proves the close effect runs it. Recorded case: 7148
(a hand repin) closes once the cascade update #7300 is published, and 7277
(infra 0.38.91) stays open while the cascade carries an older infra tag.
Every refusal has a positive control.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_dev_tag_pin_mover_compute.train_sources import (
    make_supersede,
)

pytestmark = pytest.mark.unit


def _pyproject(infra: str, core: str) -> str:
    return (
        "[tool.uv.sources]\n"
        f'omnibase-infra = {{ git = "https://github.com/OmniNode-ai/omnibase_infra.git", tag = "{infra}" }}\n'
        f'omnibase-core = {{ git = "https://github.com/OmniNode-ai/omnibase_core.git", tag = "{core}" }}\n'
    )


OLD = _pyproject("dev-20261101000000-aaaaaaaaaaaa", "dev-20261101000000-bbbbbbbbbbbb")
NEW = _pyproject("dev-20261105000000-cccccccccccc", "dev-20261105000000-dddddddddddd")
NEWER_INFRA = _pyproject(
    "dev-20261109000000-eeeeeeeeeeee", "dev-20261101000000-bbbbbbbbbbbb"
)


class FakeGh:
    """Records every gh call; answers the list and the per-PR pyproject read."""

    def __init__(self, prs: dict[int, tuple[str, str]], successor: str) -> None:
        self.prs = prs
        self.successor = successor
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        out = ""
        if args[:3] == ["gh", "pr", "list"]:
            out = json.dumps(
                [{"number": n, "headRefName": ref} for n, (ref, _t) in self.prs.items()]
            )
        elif args[:2] == ["gh", "api"]:
            ref = args[2].rsplit("ref=", 1)[1]
            out = next(t for r, t in self.prs.values() if r == ref)
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

    def closed(self) -> list[int]:
        return [int(c[3]) for c in self.calls if c[:3] == ["gh", "pr", "close"]]


def _supersede(gh: FakeGh, age: int | None = None) -> list[int]:
    port = make_supersede(
        Path("."), repo="OmniNode-ai/omnimarket", settle_seconds=900, run=gh
    )
    return port("bot/train", NEW, age)


def test_older_hand_repin_is_closed_with_a_comment_naming_the_successor() -> None:
    gh = FakeGh(
        {7148: ("chore/repin-core", OLD), 7300: ("bot/train", NEW)},
        successor="bot/train",
    )
    assert _supersede(gh) == [7148]
    assert gh.closed() == [7148]
    close = next(c for c in gh.calls if c[:3] == ["gh", "pr", "close"])
    assert "Superseded by #7300" in close[close.index("--comment") + 1]


def test_a_pin_update_newer_than_the_successor_stays_open() -> None:
    gh = FakeGh(
        {7277: ("chore/repin-infra", NEWER_INFRA), 7300: ("bot/train", NEW)},
        successor="bot/train",
    )
    assert _supersede(gh) == []
    assert gh.closed() == []


def test_nothing_closes_while_the_producer_stack_is_inside_the_settle_window() -> None:
    gh = FakeGh(
        {7148: ("chore/repin-core", OLD), 7300: ("bot/train", NEW)},
        successor="bot/train",
    )
    assert _supersede(gh, age=60) == []
    assert gh.closed() == []
