# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No pull request is opened while a HOLD on the repository is in force, or unread (OMN-20548)."""

import asyncio
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers import pr_open_hold_check
from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
)
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRepoRowsReader,
)

pytestmark = pytest.mark.unit

_ID = "2026-12-16T04:00:00Z-orchestrator-a"
_HOLD = (
    f"2026-12-16T04:00:00Z | HOLD | lane=orchestrator-a | id={_ID} | to=all | "
    "repo=omnibase_infra | open no pull request here | until the roll ends"
)


def _release(extra: str = "") -> str:
    return (
        f"2026-12-16T04:30:00Z | RELEASE | lane=orchestrator-a | re={_ID}{extra} | done"
    )


class Reader:
    def __init__(self, rows: Sequence[str] = (), *, fault: str = "") -> None:
        self.rows, self.fault = tuple(rows), fault
        self.asked: list[tuple[str, str]] = []

    def repo_rows(
        self, *, reader: str, repo: str, window_hours: int
    ) -> tuple[str, ...]:
        self.asked.append((reader, repo))
        if self.fault:
            raise LedgerReadError(self.fault)
        return self.rows


class Opener:
    def __init__(self) -> None:
        self.created: list[str] = []

    def has_open_pr(self, repo: str, branch: str) -> bool:
        return False

    def create_pr(
        self,
        repo: str,
        branch: str,
        base: str | None,
        title: str,
        body_file: str,
        lane: str,
    ) -> tuple[int, str]:
        self.created.append(branch)
        return 0, "ok"


class Container:
    def __init__(self, opener: Opener, reader: Reader) -> None:
        self._opener, self._reader = opener, reader

    def get_service_optional(self, protocol: object) -> object:
        return (
            self._reader if protocol is ProtocolLedgerRepoRowsReader else self._opener
        )


def _open(tmp_path: Path, reader: Reader) -> tuple[ModelLanePrOpenResult, Opener]:
    body = tmp_path / "pr-body.md"
    body.write_text("Closes OMN-27110\n")
    raw = (
        "2026-12-16T05:00:00Z | MSG | from=q-lane | needs=pr-open | "
        f"repo=OmniNode-ai/omnibase_infra | branch=omn-27110-x | body={body} | pushed"
    )
    opener = Opener()
    handler = HandlerLanePrOpen(cast(ModelONEXContainer, Container(opener, reader)))
    result = asyncio.run(handler.handle(ModelLanePrOpenRequest(raw_row=raw)))
    return result, opener


def test_a_hold_on_the_repository_refuses_with_its_id_and_whole_text(
    tmp_path: Path,
) -> None:
    reader = Reader([_HOLD])
    result, opener = _open(tmp_path, reader)
    assert result.outcome is EnumLanePrOpenOutcome.REFUSED
    assert _ID in result.detail
    assert _HOLD in result.detail
    assert opener.created == []
    assert reader.asked == [("pause-check", "omnibase_infra")]


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param([], id="no-rows"),
        pytest.param([_HOLD, _release()], id="released"),
        pytest.param(
            [_HOLD.replace("| to=all |", "| until=2026-01-01T00:00:00Z |")],
            id="until-passed",
        ),
        pytest.param(
            [_HOLD.replace("repo=omnibase_infra", "repo=omnimarket")], id="other-repo"
        ),
        pytest.param(
            [_HOLD.replace("repo=omnibase_infra", "note=omnibase_infra")],
            id="named-but-no-repo-cell",
        ),
    ],
)
def test_a_repository_with_no_hold_in_force_opens(
    tmp_path: Path, rows: list[str]
) -> None:
    result, opener = _open(tmp_path, Reader(rows))
    assert result.outcome is EnumLanePrOpenOutcome.OPENED
    assert opener.created == ["omn-27110-x"]


@pytest.mark.parametrize(
    "hold",
    [
        pytest.param(
            _HOLD.replace("repo=omnibase_infra", "repo=OmniNode-ai/omnibase-infra"),
            id="owner-and-hyphen",
        ),
        pytest.param(
            _HOLD.replace("repo=omnibase_infra", "repos=omnimarket,omnibase_infra"),
            id="repos-list",
        ),
        pytest.param(
            _HOLD.replace("| to=all |", "| until=2999-01-01T00:00:00Z |"),
            id="until-ahead",
        ),
        pytest.param(
            _HOLD.replace("| to=all |", "| pr=omnibase_infra#5 |"), id="pr-named"
        ),
    ],
)
def test_a_hold_that_names_the_repository_refuses(tmp_path: Path, hold: str) -> None:
    result, opener = _open(tmp_path, Reader([hold]))
    assert result.outcome is EnumLanePrOpenOutcome.REFUSED
    assert opener.created == []


def test_a_partial_release_of_other_pull_requests_leaves_the_hold(
    tmp_path: Path,
) -> None:
    result, _ = _open(tmp_path, Reader([_HOLD, _release(" | pr=omnibase_infra#5")]))
    assert result.outcome is EnumLanePrOpenOutcome.REFUSED


def test_an_unanswered_read_refuses(tmp_path: Path) -> None:
    result, opener = _open(tmp_path, Reader(fault="reader pause-check exited 69"))
    assert result.outcome is EnumLanePrOpenOutcome.REFUSED
    assert "exited 69" in result.detail
    assert opener.created == []


def _done(
    code: int, rows: Sequence[str] = (), stderr: str = ""
) -> tuple[Callable[..., subprocess.CompletedProcess[str]], list[list[str]]]:
    seen: list[list[str]] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        out = Path(argv[argv.index("--out") + 1])
        out.write_text("".join(f"{row}\n" for row in rows), encoding="utf-8")
        return subprocess.CompletedProcess(argv, code, "rows=1", stderr)

    return run, seen


def test_the_adapter_asks_repo_rows_into_a_file_and_returns_every_row() -> None:
    run, seen = _done(0, [_HOLD, _release()])
    reader = SubprocessLedgerRowsReader(
        {"ONEX_LEDGER_READER_PYTHON": sys.executable}, run=run
    )
    rows = reader.repo_rows(reader="pause-check", repo="omnibase_infra", window_hours=1)
    assert rows == (_HOLD, _release())
    argv = seen[0]
    assert argv[argv.index("--query") + 1] == "repo-rows"
    assert argv[argv.index("--repo") + 1] == "omnibase_infra"


@pytest.mark.parametrize("code", [1, 3, 69])
def test_the_adapter_takes_a_stale_or_failed_read_as_unread(code: int) -> None:
    reader = SubprocessLedgerRowsReader(
        {"ONEX_LEDGER_READER_PYTHON": sys.executable},
        run=_done(code, [], "READER status=stale")[0],
    )
    with pytest.raises(LedgerReadError):
        reader.repo_rows(reader="pause-check", repo="omnimarket", window_hours=1)


def test_the_default_reader_runs_under_this_interpreter() -> None:
    reader = pr_open_hold_check.subprocess_repo_rows_reader({}, timeout_seconds=5)
    assert reader._interpreter() == sys.executable
