# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ledger host judges a ``removed:`` cell only by a disk that could hold the worktree (OMN-20275).

The database serve runs where no writer's worktree is. Reading its own disk for another machine's
tree refused a relative path for the ledger host's own missing settings, so a finished lane could
not close its CLAIM.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    LEDGER_NAME,
    ReducerBusJudge,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    NoLedgerFile,
    load_append_if_absent_policy,
)

pytestmark = pytest.mark.unit

LEDGER_HOST = "ledger-host"
WRITER_HOST = "writer-host"
CLAIMED = "omni_worktrees/OMN-1/omnimarket"
CLAIM = (
    "2026-12-20T10:00:00Z | CLAIM | lane=done-lane | ticket=OMN-1 | actor=claude "
    f"| worktree={CLAIMED} | est ~1 lane-hours; displaces nothing; (OMN-1)"
)


class _Window:
    def window_text(self) -> str:
        return CLAIM + "\n"

    def has_friction_row(self, lane: str) -> bool:
        return False

    def ruling_stamps(self) -> frozenset[str]:
        return frozenset()

    def question_rows(self) -> str:
        return ""


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The ledger host as deployed: a registry root, no private clone and no repos setting."""
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setenv("OMNI_HOME", str(root))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "settings-root"))
    for name in ("OMNIBASE_PATH", "OMNIBASE_INTERNAL_HOME", "ONEX_WORKTREES_ROOT"):
        monkeypatch.delenv(name, raising=False)
    return root


def _declare_repos(tmp_path: Path) -> None:
    overlay = tmp_path / "settings-root" / "repos" / "overlay.yaml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text(
        "plugin_source: plugin-source\nprivate_data: private-data\n"
        "knowledge_base: knowledge-base\ndeploy: deploy\n"
        "private_data_home_envs: [OMNIBASE_INTERNAL_HOME]\n"
        "knowledge_base_home_env: KNOWLEDGE_BASE_PATH\n"
        "beside_root: [private_data, knowledge_base]\n",
        encoding="utf-8",
    )


def _close(cell: str, *, writer_host: str) -> ModelWorkLedgerAppendReceipt:
    handler = HandlerWorkLedgerAppendEffect(
        None,
        NoLedgerFile(),
        LEDGER_HOST,
        writer_principals=("developer",),
        append_if_absent=load_append_if_absent_policy(),
        fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
        bus_store=InMemoryBusLedgerStore(),
        bus_judge=ReducerBusJudge(_Window(), ledger_name=LEDGER_NAME),
    )
    request_id = uuid4()
    row = (
        "2026-12-20T11:00:00Z | TERMINAL | lane=done-lane | ticket=OMN-1 | actor=claude "
        "| friction=none | closes-CLAIM=2026-12-20T10:00:00Z | outcome=done "
        f"| {cell} | delegated=0 delegation_reason=not-attempted:done | req={request_id} | done"
    )
    return handler.handle(
        ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=row,
            requested_by_lane="done-lane",
            requesting_host=writer_host,
            requested_at=datetime.now(UTC),
        ),
        writer_principal="developer",
    )


@pytest.mark.parametrize(
    "cell",
    [
        f"worktree=removed:{CLAIMED}",
        f"worktree=removed:/elsewhere/{CLAIMED}",
        f"worktree=pinned-removed:{CLAIMED}@archive-ref",
    ],
)
def test_removed_cell_from_another_host_is_accepted(registry: Path, cell: str) -> None:
    receipt = _close(cell, writer_host=WRITER_HOST)

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message


def test_removed_cell_from_another_host_ignores_the_ledger_hosts_own_disk(
    registry: Path,
) -> None:
    """A tree of the same name on the ledger host is not the writer's tree."""
    (registry / CLAIMED).mkdir(parents=True)

    receipt = _close(f"worktree=removed:{CLAIMED}", writer_host=WRITER_HOST)

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message


@pytest.mark.parametrize(
    ("cell", "reason"),
    [
        ("worktree=removed:omni_worktrees/OMN-2/omnimarket", "is not the worktree"),
        ("worktree=none", "says worktree=none"),
        ("band=B1", "carries no worktree cell"),
    ],
)
def test_removed_cell_from_another_host_still_accounts_for_the_claimed_tree(
    registry: Path, cell: str, reason: str
) -> None:
    receipt = _close(cell, writer_host=WRITER_HOST)

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert reason in receipt.message


def test_removed_cell_of_the_ledger_hosts_own_tree_names_the_missing_setting(
    registry: Path,
) -> None:
    receipt = _close(f"worktree=removed:{CLAIMED}", writer_host=LEDGER_HOST)

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert "repos.private_data_home_envs" in receipt.message


def test_removed_cell_of_the_ledger_hosts_own_present_tree_is_refused(
    registry: Path, tmp_path: Path
) -> None:
    _declare_repos(tmp_path)
    (tmp_path / "private-data").mkdir()
    (registry / CLAIMED).mkdir(parents=True)

    receipt = _close(f"worktree=removed:{CLAIMED}", writer_host=LEDGER_HOST)

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert "still exists" in receipt.message


def test_removed_cell_from_another_host_needs_no_repos_setting_or_private_clone(
    registry: Path, tmp_path: Path
) -> None:
    """The repos setting alone does not help: a host with no private clone still cannot resolve."""
    _declare_repos(tmp_path)

    receipt = _close(f"worktree=removed:{CLAIMED}", writer_host=WRITER_HOST)

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message
