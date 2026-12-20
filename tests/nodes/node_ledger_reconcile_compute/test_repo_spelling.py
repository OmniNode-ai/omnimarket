# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cited handle names one repository whichever way it spells the hyphen or underscore."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ledger_reconcile_compute.handlers.evidence import (
    extract_evidence,
    resolve_repo,
)

pytestmark = pytest.mark.unit

ALIASES = {"infra": "omnibase_infra", "sr": "sample-repo-name"}


@pytest.mark.parametrize(
    ("raw", "clones", "expected"),
    [
        ("sample_repo_name", ("sample-repo-name",), "sample-repo-name"),
        ("sample-repo-name", ("sample-repo-name",), "sample-repo-name"),
        ("other_repo_name", ("other-repo-name",), "other-repo-name"),
        ("omnibase-infra", ("omnibase_infra",), "omnibase_infra"),
        ("exact_name", ("exact_name",), "exact_name"),
        ("absent_name", ("omnibase_infra",), None),
        ("foo", ("omnibase_infra",), None),
    ],
)
def test_spelling_resolves_to_the_clone_name(
    raw: str, clones: tuple[str, ...], expected: str | None
) -> None:
    assert resolve_repo(raw, clones, ALIASES) == expected


def test_internal_repo_handle_reaches_verification() -> None:
    evidence = extract_evidence(
        "landed sample_repo_name#1527", ("sample-repo-name",), ALIASES
    )
    assert [(p.repo, p.number) for p in evidence.prs] == [("sample-repo-name", 1527)]
