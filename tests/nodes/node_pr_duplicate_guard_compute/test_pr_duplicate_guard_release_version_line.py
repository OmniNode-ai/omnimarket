# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The release version line every omnimarket change writes is not shared intent (OMN-26917).

The release-identity hook makes each omnimarket change bump the package version in ``pyproject.toml`` and the matching
``uv.lock`` line. Two unrelated changes therefore add the same version line (and remove the same old one). The guard
leaves those lines out of the comparison, added and removed alike; a real code line two changes share still counts.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.model_pr_duplicate_guard import (
    EnumDuplicateEvidence,
    ModelOpenPr,
    ModelPrDuplicateGuardRequest,
    ModelPrDuplicateGuardResult,
    ModelPrTouch,
)
from omnimarket.nodes.node_pr_duplicate_guard_compute.handlers.handler_pr_duplicate_guard import (
    HandlerPrDuplicateGuard,
)
from omnimarket.nodes.node_pr_duplicate_snapshot_effect.handlers.handler_pr_duplicate_snapshot import (
    parse_diff,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 4, 21, 30, tzinfo=UTC)
REPO = "OmniNode-ai/omnimarket"


def bump_diff() -> str:
    return (
        "diff --git a/pyproject.toml b/pyproject.toml\n--- a/pyproject.toml\n+++ b/pyproject.toml\n"
        '@@ -7 +7 @@ [project]\n-version = "0.4.336"\n+version = "0.4.337"\n'
        "diff --git a/uv.lock b/uv.lock\n--- a/uv.lock\n+++ b/uv.lock\n"
        '@@ -3154 +3154 @@\n-version = "0.4.336"\n+version = "0.4.337"\n'
    )


def code_diff(path: str, body: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -10 +10 @@ def f():\n-    return old_value_here()\n+    {body}\n"
    )


def verdict(
    mine: str, theirs: str, *, other_ticket: str
) -> ModelPrDuplicateGuardResult:
    other = ModelOpenPr(
        number=7349,
        head_ref="other-change",
        base="dev",
        title=f"{other_ticket}: the other change",
        touch=parse_diff(theirs, repo=REPO),
    )
    return HandlerPrDuplicateGuard().handle(
        ModelPrDuplicateGuardRequest.model_validate(
            {
                "now": NOW,
                "repo": REPO,
                "head_ref": "new-change",
                "base": "dev",
                "title": "OMN-1001: the new change",
                "touch": parse_diff(mine, repo=REPO),
                "open_prs": (other,),
            }
        )
    )


def digests(touch: ModelPrTouch) -> dict[str, tuple[str, ...]]:
    return {f.path: f.digest for f in touch.files}


@pytest.mark.parametrize("other_ticket", ["OMN-1001", "OMN-1002"])
def test_release_version_line_only_common_line_is_clear(other_ticket: str) -> None:
    mine = bump_diff() + code_diff(
        "src/a/one.py", "return first_distinct_change_alpha()"
    )
    theirs = bump_diff() + code_diff(
        "src/b/two.py", "return second_unrelated_thing_beta()"
    )

    result = verdict(mine, theirs, other_ticket=other_ticket)

    assert result.state == "clear"


def test_release_version_line_is_left_out_of_the_digest_added_and_removed() -> None:
    touch = parse_diff(bump_diff(), repo=REPO)

    assert digests(touch) == {"pyproject.toml": (), "uv.lock": ()}


def test_release_version_line_a_dependency_version_in_another_file_still_counts() -> (
    None
):
    diff = (
        "diff --git a/src/x/versions.py b/src/x/versions.py\n--- a/src/x/versions.py\n+++ b/src/x/versions.py\n"
        '@@ -1 +1 @@\n-version = "0.4.336"\n+version = "0.4.337"\n'
    )

    assert len(digests(parse_diff(diff, repo=REPO))["src/x/versions.py"]) == 2


def test_release_version_line_a_shared_real_code_line_is_still_reported() -> None:
    shared = "return the_very_same_code_line_two_changes_share()"
    mine = bump_diff() + code_diff("src/a/one.py", shared)
    theirs = bump_diff() + code_diff("src/a/one.py", shared)

    result = verdict(mine, theirs, other_ticket="OMN-1002")

    assert result.state == "adopt"
    assert result.adopt_pr == "omnimarket#7349"
    assert result.evidence[0].kind is EnumDuplicateEvidence.LINES
    detail = result.evidence[0].detail
    assert "src/a/one.py" in detail
    assert "pyproject.toml" not in detail
    assert "uv.lock" not in detail
