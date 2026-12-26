# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The old script's hold answers through the whole step, read from the live log (OMN-24233).

``test_pause_check_parity`` runs the old script's cases over the pure file handler. On a live read
the step replaces the file's HOLD findings with the hold verdict over the query node's ``holds``
lines, so the cases run here too: the rows are the live log (the real query node over the in-memory
reader) and the text copy, and each answer must come from ``source=node``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_pause_check_runtime_effect.runtime_pause_check import main
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from tests.unit.nodes.node_pause_check_findings_compute.test_pause_check_parity import (
    NOW,
    REPO_FIXER_HOLD,
    row,
)
from tests.unit.nodes.node_pause_check_findings_compute.test_runtime_pause_check import (
    env,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    FakeStateReader,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_chain_events import (
    QueryNodePointRead,
)

pytestmark = pytest.mark.unit

CLOCK = datetime.fromisoformat(NOW.replace("Z", "+00:00")).astimezone(UTC)


class LiveLogPointRead(QueryNodePointRead):
    """The real query node over an in-memory live log holding ``rows``."""

    def __init__(self, rows: list[str]) -> None:
        super().__init__(FakeStateReader())
        live = InMemoryWorkLedgerQueryReader(now=lambda: CLOCK)
        for number, raw in enumerate(rows):
            assert live.ingest({"row_id": f"row-{number}", "raw_row": raw})
        self._node = HandlerWorkLedgerQuery(reader=live, now=lambda: CLOCK)


def step(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    rows: list[str],
    repo: str = "repo-a",
) -> tuple[int, str]:
    """Exit code and stdout of the step for ``<repo>#123``, the answer read from the live log."""
    code = main(
        [
            "--pr",
            f"{repo}#123",
            "--lane",
            "caller",
            "--rules-json",
            str(tmp_path / "rules.json"),
            "--now",
            NOW,
        ],
        environ=env(tmp_path, file_rows=tuple(rows), fallback=True),
        point_read=LiveLogPointRead(rows),
        clock=lambda: CLOCK,
    )
    out = capsys.readouterr().out
    assert out.startswith("HOLDS source=node fallbacks=0 reads=1\n"), out
    return code, out


@pytest.mark.parametrize("hold_lane", ["peer", "caller"])
@pytest.mark.parametrize("release_owner", ["lane=caller", "lane=peer | from=caller"])
def test_live_own_release_clears_hold(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    hold_lane: str,
    release_owner: str,
) -> None:
    hold = row("HOLD", f"lane={hold_lane} | id=hold-1 | pr=repo-a#123")
    release = row("RELEASE", f"{release_owner} | re=hold-1")

    code, out = step(tmp_path, capsys, [hold])
    assert code == 3, out
    assert "HOLD hold-1:" in out

    code, out = step(tmp_path, capsys, [hold, release])
    assert code == 0, out
    assert "HOLD hold-1:" not in out


@pytest.mark.parametrize("owner", ["lane=caller", "lane=peer | from=caller"])
def test_live_own_msg_is_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], owner: str
) -> None:
    code, out = step(
        tmp_path,
        capsys,
        [row("MSG", f"{owner} | to=all | id=msg-1 | hold repo-a#123")],
    )
    assert code == 0, out
    assert "PR-ROW" not in out


def test_live_peer_msg_still_pauses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = step(
        tmp_path,
        capsys,
        [row("MSG", "lane=peer | to=all | id=msg-1 | hold repo-a#123")],
    )
    assert code == 3, out
    assert "PR-ROW 1:" in out


@pytest.mark.parametrize("hold_lane", ["peer", "caller"])
def test_live_own_unrelated_release_preserves_hold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], hold_lane: str
) -> None:
    code, out = step(
        tmp_path,
        capsys,
        [
            row("HOLD", f"lane={hold_lane} | id=hold-1 | pr=repo-a#123"),
            row("RELEASE", "lane=caller | re=another-hold"),
        ],
    )
    assert code == 3, out
    assert "HOLD hold-1:" in out


# The old script's two full-scan settings only change which file lines it reads, never the live read.
@pytest.mark.parametrize("repo", ["repo-a", "omnimarket", "repo-b"])
def test_live_repo_scoped_all_lanes_hold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], repo: str
) -> None:
    code, out = step(tmp_path, capsys, [REPO_FIXER_HOLD], repo=repo)
    assert code == (3 if repo == "repo-b" else 0), out


@pytest.mark.parametrize(
    "scope", ["repo=other", "repos=other", "repo=OmniNode-ai/other"]
)
@pytest.mark.parametrize("address", ["all", "caller", "peer,caller"])
def test_live_explicit_other_repo_prevents_lane_fallback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    scope: str,
    address: str,
) -> None:
    code, out = step(
        tmp_path, capsys, [row("HOLD", f"id=repo-hold | {scope} | to={address}")]
    )
    assert code == 0, out


@pytest.mark.parametrize("scope", ["", "repo=repo-a", "repos=other,repo-a"])
def test_live_global_or_matching_repo_hold_still_applies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], scope: str
) -> None:
    code, out = step(tmp_path, capsys, [row("HOLD", f"id=hold-1 | to=all | {scope}")])
    assert code == 3, out
    assert "HOLD hold-1:" in out


@pytest.mark.parametrize("scope", ["repos=repo-a", "repos=other, repo-a"])
def test_live_repos_hold_with_no_addressee_is_never_clear(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], scope: str
) -> None:
    """A repo-wide hold spelled ``repos=`` and addressed to nobody pauses, as in the old script."""
    code, out = step(tmp_path, capsys, [row("HOLD", f"id=hold-1 | {scope}")])
    assert code == 3, out
    assert "HOLD hold-1:" in out
