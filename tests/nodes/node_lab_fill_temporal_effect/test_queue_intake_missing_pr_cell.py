# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line whose pr cell is ``-`` is refused at intake while its ticket has an open operator change in its repository."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    handler_open_changes_of_ours,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_open_changes_of_ours import (
    HandlerOpenChangesOfOurs,
    watcher_open_changes_reader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    intake_problems,
)

pytestmark = pytest.mark.unit

CODE = (
    "proves: AC1\nticket-criteria: OMN-9\n"
    "> - [ ] AC1: isolated: it holds -- falsifier: uv run pytest tests/a.py\n\n"
    "fix-site: omnimarket@dev:src/omnimarket/a.py\n"
)
FIX = "put omnimarket#8215 in the pr cell and add continues-pr=omnimarket#8215"


def _open(ticket: str, repo: str) -> tuple[str, ...]:
    return ("omnimarket#8215",) if (ticket, repo) == ("OMN-9", "omnimarket") else ()


def _problems(brief: str, pr: str = "-", ticket: str = "OMN-9") -> tuple[str, ...]:
    return intake_problems(ticket, pr, brief, repo="omnimarket", open_changes=_open)


def test_intake_refuses_missing_pr_cell() -> None:
    (problem,) = _problems(CODE + "fix it")
    assert "omnimarket#8215" in problem
    assert FIX in problem


@pytest.mark.parametrize("token", ["cites-pr", "continues-pr", "supersedes-pr"])
def test_intake_passes_a_line_naming_the_change(token: str) -> None:
    pr = "omnimarket#8215" if token == "continues-pr" else "-"
    assert _problems(CODE + f"fix it\n{token}=omnimarket#8215", pr=pr) == ()


def test_intake_passes_a_ticket_with_no_open_change() -> None:
    assert _problems(CODE.replace("OMN-9", "OMN-10"), ticket="OMN-10") == ()


def test_intake_passes_a_line_with_a_pr_cell() -> None:
    assert _problems(CODE + "fix it", pr="omnimarket#8215") == ()


def test_intake_without_a_reader_refuses_nothing() -> None:
    assert intake_problems("OMN-9", "-", CODE + "fix it", repo="omnimarket") == ()


def test_queue_load_refuses_before_a_lane_is_built() -> None:
    row = "\t".join(
        [
            "lane-a",
            "OMN-9",
            "omnimarket",
            "-",
            "-",
            CODE.replace("\n", "\\n") + "fix it",
            "sonnet",
        ]
    )
    lines, refused = split_lines(row, None, open_changes=_open)
    assert lines == {}
    assert FIX in refused[0].reason


def _snapshot(tmp_path: Path, **pr: object) -> dict[str, str]:
    facts = {
        "state": "OPEN",
        "author": "op",
        "author_is_bot": False,
        "repo": "omnimarket",
        "title": "OMN-9: the thing",
        "head_ref": "omn-9-thing",
    } | pr
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps({"operator": "op", "prs": {"omnimarket#8215": {"facts": facts}}})
    )
    return {"ONEX_PR_WATCHER_STATE": str(path)}


def test_reader_names_the_open_operator_change(tmp_path: Path) -> None:
    reader = watcher_open_changes_reader(_snapshot(tmp_path))
    assert reader("OMN-9", "omnimarket") == ("omnimarket#8215",)
    assert reader("OMN-9", "other") == ()
    assert reader("OMN-90", "omnimarket") == ()
    longer = _snapshot(tmp_path, title="OMN-90: another", head_ref="omn-90-another")
    assert watcher_open_changes_reader(longer)("OMN-9", "omnimarket") == ()


@pytest.mark.parametrize(
    "override", [{"state": "MERGED"}, {"author": "someone"}, {"state": "CLOSED"}]
)
def test_reader_skips_changes_that_are_not_open_operator_changes(
    tmp_path: Path, override: dict[str, object]
) -> None:
    reader = watcher_open_changes_reader(_snapshot(tmp_path, **override))
    assert reader("OMN-9", "omnimarket") == ()


OUR_BOT = {"author": "app/writer-app", "author_is_bot": True}


@pytest.mark.parametrize("draft", [True, False])
@pytest.mark.parametrize("author", ["app/writer-app", "writer-app[bot]"])
def test_reader_names_an_open_change_of_our_bot_account(
    tmp_path: Path, author: str, draft: bool
) -> None:
    """A lane opens its change through the write node's bot account (OMN-28116)."""
    env = _snapshot(tmp_path, author=author, author_is_bot=True, draft=draft)
    reader = watcher_open_changes_reader(
        env, write_logins=lambda: frozenset({"Writer-App[bot]"})
    )
    assert reader("OMN-9", "omnimarket") == ("omnimarket#8215",)
    (problem,) = intake_problems(
        "OMN-9", "-", CODE, repo="omnimarket", open_changes=reader
    )
    assert FIX in problem


@pytest.mark.parametrize(
    "override",
    [
        OUR_BOT | {"state": "MERGED"},
        OUR_BOT | {"author_is_bot": False},
        OUR_BOT | {"author": "vendor-app[bot]"},
        OUR_BOT | {"author": ""},
    ],
)
def test_reader_skips_what_our_bot_account_did_not_open(
    tmp_path: Path, override: dict[str, object]
) -> None:
    reader = watcher_open_changes_reader(
        _snapshot(tmp_path, **override),
        write_logins=lambda: frozenset({"writer-app", ""}),
    )
    assert reader("OMN-9", "omnimarket") == ()


def test_a_missing_declaration_is_said_and_the_operator_still_counts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "bot").mkdir()
    nobody: frozenset[str] = frozenset()
    bots = watcher_open_changes_reader(
        _snapshot(tmp_path / "bot", **OUR_BOT), write_logins=lambda: nobody
    )
    assert bots("OMN-9", "omnimarket") == ()
    assert "1 open changes of bots are not counted" in caplog.text
    own = watcher_open_changes_reader(
        _snapshot(tmp_path), write_logins=lambda: pytest.fail("no bot, no read")
    )
    assert own("OMN-9", "omnimarket") == ("omnimarket#8215",)


@pytest.mark.parametrize("is_bot", [False, None, "true"])
def test_a_person_with_our_bot_login_is_not_ours(is_bot: object) -> None:
    facts = {"author": "writer-app", "author_is_bot": is_bot}
    ours = HandlerOpenChangesOfOurs().opened_by_us
    assert not ours(facts, "op", {"writer-app"})
    assert ours(facts | {"author_is_bot": True}, "op", {"writer-app"})


def test_a_read_only_line_passes_beside_an_open_change() -> None:
    assert _problems("kind: analysis\nread it") == ()
    for text in (
        "the text says kind: analysis in a sentence",
        "kind: analysis and edit",
        "lane kind: analysis",
        "```text\nkind: analysis\n```",
    ):
        (problem,) = _problems(CODE + text)
        assert FIX in problem, text


def test_the_logins_come_from_the_settings_store_of_the_given_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _snapshot(tmp_path, **OUR_BOT)
    asked: list[tuple[str, object]] = []

    def read(record: str, model: Any, environ: object, **_: object) -> Any:
        asked.append((record, environ))
        return model(comment_author_logins=("Writer-App[bot]",))

    monkeypatch.setattr(handler_open_changes_of_ours, "load_store_setting", read)

    assert watcher_open_changes_reader(env)("OMN-9", "omnimarket") == (
        "omnimarket#8215",
    )
    assert asked == [("node_github_repo_write_effect", env)]


def test_a_store_that_does_not_answer_leaves_the_bot_unjudged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_: object, **__: object) -> Any:
        raise NodeOverlayStoreUnansweredError("no answer", overlay_id="x")

    monkeypatch.setattr(handler_open_changes_of_ours, "load_store_setting", refuse)

    assert (
        watcher_open_changes_reader(_snapshot(tmp_path, **OUR_BOT))(
            "OMN-9", "omnimarket"
        )
        == ()
    )
    assert "write logins unreadable: NodeOverlayStoreUnansweredError" in caplog.text


def test_a_damaged_entry_hides_no_open_change(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    env = _snapshot(tmp_path)
    path = Path(env["ONEX_PR_WATCHER_STATE"])
    state = json.loads(path.read_text())
    state["prs"] = {"a": {"facts": "oops"}, "b": "oops", "c": None, "d": {}} | state[
        "prs"
    ]
    path.write_text(json.dumps(state))

    assert watcher_open_changes_reader(env)("OMN-9", "omnimarket") == (
        "omnimarket#8215",
    )
    assert "2 changes of the snapshot cannot be read" in caplog.text


def test_unreadable_snapshot_refuses_nothing(tmp_path: Path) -> None:
    assert watcher_open_changes_reader({})("OMN-9", "omnimarket") == ()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    reader = watcher_open_changes_reader({"ONEX_PR_WATCHER_STATE": str(bad)})
    assert reader("OMN-9", "omnimarket") == ()
