# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reader on a host with no PR watcher file answers from the pr_state projection (OMN-26316).

The watcher's state file lives on one host. A host without it asks the
``pr_state`` projection, through node_pr_state_read_effect's typed read, and the
answer names ``projection`` as its source. A stale or absent projection row is
never served as an answer.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.events.pr_state import EnumPrState
from omnimarket.handlers.scm.handler_scm_local_state import HandlerScmLocalState
from omnimarket.models.pr_state.model_pr_state_read_result import (
    ModelPrStateReadAbsent,
    ModelPrStateReadFresh,
    ModelPrStateReadResult,
    ModelPrStateReadStale,
    ModelPrStateReadUnavailable,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.scm import EnumScmLocalRead, ModelScmLocalReadRequest

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
NOW = datetime(2026, 12, 9, 23, 0, tzinfo=UTC)


def _row() -> ModelPrStateRow:
    return ModelPrStateRow(
        repo=REPO,
        pr_number=7,
        state=EnumPrState.OPEN,
        head_sha="a" * 40,
        base="dev",
        head_ref="omn-1-x",
        title="t",
        draft=False,
        author="ada",
        author_is_bot=False,
        labels=("l",),
        armed=True,
        queued=False,
        watcher_class="green",
        required_verdict="GREEN",
        red_contexts=(),
        pending_contexts=(),
        ci_read_at="2026-12-09T22:59:00Z",
        merged_at="",
        observed_at=NOW,
    )


def _fresh(repo: str, number: int) -> ModelPrStateReadResult:
    return ModelPrStateReadResult(
        result=ModelPrStateReadFresh(row=_row(), row_age_seconds=3.0)
    )


def _request(read: EnumScmLocalRead, path: str | None) -> ModelScmLocalReadRequest:
    return ModelScmLocalReadRequest(
        read=read, repo=REPO, pr_number=7, watcher_state_path=path
    )


@pytest.mark.parametrize("read", [EnumScmLocalRead.PR_VIEW, EnumScmLocalRead.PR_STATUS])
def test_no_watcher_file_answers_from_projection(read: EnumScmLocalRead) -> None:
    handler = HandlerScmLocalState(now=NOW, projection_reader=_fresh)
    answer = handler.handle(_request(read, None))
    assert answer.answered is True
    assert answer.source == "projection"
    assert answer.result["head_sha"] == "a" * 40
    assert answer.result["state"] in ("open", "OPEN")
    assert answer.result["armed"] is True


def test_unreadable_watcher_file_answers_from_projection(tmp_path) -> None:  # type: ignore[no-untyped-def]
    handler = HandlerScmLocalState(now=NOW, projection_reader=_fresh)
    answer = handler.handle(
        _request(EnumScmLocalRead.PR_STATUS, str(tmp_path / "absent.json"))
    )
    assert answer.source == "projection"


def test_no_watcher_file_and_no_projection_reader_stays_unanswered() -> None:
    answer = HandlerScmLocalState(now=NOW).handle(
        _request(EnumScmLocalRead.PR_VIEW, None)
    )
    assert answer.answered is False


@pytest.mark.parametrize(
    "outcome",
    [
        ModelPrStateReadAbsent(repo=REPO, pr_number=7, window_truncated=False),
        ModelPrStateReadStale(
            repo=REPO,
            pr_number=7,
            observed_at=NOW,
            row_age_seconds=9999.0,
            max_row_age_seconds=600,
        ),
        ModelPrStateReadUnavailable(status_code=0, error="projection_unreachable"),
    ],
)
def test_stale_absent_or_unavailable_projection_is_unanswered(outcome: object) -> None:
    def reader(repo: str, number: int) -> ModelPrStateReadResult:
        return ModelPrStateReadResult(result=outcome)  # type: ignore[arg-type]

    answer = HandlerScmLocalState(now=NOW, projection_reader=reader).handle(
        _request(EnumScmLocalRead.PR_VIEW, None)
    )
    assert answer.answered is False
    assert answer.unanswered_reason is not None
    assert "projection" in answer.unanswered_reason


def test_pr_view_on_a_host_with_no_watcher_file_prints_the_projection_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:  # type: ignore[no-untyped-def]
    """``onex scm pr-view --source local`` with no watcher file and a projection reader."""
    import json

    from click.testing import CliRunner

    from omnimarket.handlers.scm import scm_cli

    monkeypatch.delenv("ONEX_PR_WATCHER_STATE", raising=False)
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setattr(scm_cli, "_projection_reader_for", lambda _watcher: _fresh)
    result = CliRunner().invoke(
        scm_cli.scm_group, ["pr-view", f"{REPO}#7", "--source", "local"]
    )
    assert result.exit_code == 0, result.output
    answer = json.loads(result.stdout)
    assert answer["source"] == "projection"
    assert answer["result"]["head_sha"] == "a" * 40


def test_projection_reader_is_not_built_when_the_watcher_file_exists(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from omnimarket.handlers.scm import scm_cli

    present = tmp_path / "state.json"
    present.write_text("{}", encoding="utf-8")
    assert scm_cli._projection_reader_for(present) is None
