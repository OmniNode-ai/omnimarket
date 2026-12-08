# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26725 -- a directory the verifier may not enter does not stop the contract lookup.

On the dev runtime ``$OMNI_HOME`` is ``/app``, so the sibling-clone scan
(OMN-26878) walks ``/`` and asks ``/root/.git``; ``Path.exists`` raised
PermissionError there and the closer verified nothing. The directory here is a
sibling of the registry root with mode 0, the same refusal.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.handlers.dod_evidence_local_source import (
    DodEvidenceLocalSource,
)
from tests.unit.nodes.node_dod_verify.omn_20886_repo_world import World, contract

pytestmark = pytest.mark.unit

_TICKET = "OMN-90725"


@pytest.fixture
def closed_sibling(tmp_path: Path) -> Iterator[tuple[World, Path]]:
    world = World(tmp_path)
    closed = world.registry.parent / "closed_dir"
    closed.mkdir()
    closed.chmod(0)
    if os.access(closed, os.X_OK):
        closed.chmod(0o700)
        pytest.fail("the process can enter a mode-0 directory; the control is void")
    yield world, closed
    closed.chmod(0o700)


def test_contract_lookup_skips_a_directory_it_may_not_enter(
    closed_sibling: tuple[World, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, _closed = closed_sibling
    world.sibling("omnisibling")
    world.merge(
        "omnisibling",
        31,
        f"feat({_TICKET}): contract",
        {f"contracts/{_TICKET}.yaml": contract(_TICKET, "dod-x", ["AC1"])},
    )
    world.install(monkeypatch)

    assert DodEvidenceLocalSource().contract_repositories(_TICKET) == [
        "OmniNode-ai/omnisibling"
    ]


def test_unreadable_directory_beside_the_registry_is_not_a_clone(
    closed_sibling: tuple[World, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_dod_verify.handlers.dod_evidence_local_source import (
        canonical_clone,
    )

    world, _closed = closed_sibling
    world.install(monkeypatch)
    assert canonical_clone("OmniNode-ai/closed_dir") is None
