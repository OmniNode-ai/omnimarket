# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The compact live-state node: what a compact session start prints [OMN-27699].

Each case runs the handler (or the node's command line) with the reader call replaced, so no
bus is read. The rows are shaped as the work-ledger reader node prints them (read 2026-12-16).
"""

from __future__ import annotations

import io
import subprocess
from collections.abc import Sequence
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_compact_live_state_effect import (
    runtime_compact_live_state,
)
from omnimarket.nodes.node_compact_live_state_effect.handlers import (
    handler_compact_live_state,
)
from omnimarket.nodes.node_compact_live_state_effect.handlers.handler_compact_live_state import (
    HandlerCompactLiveState,
    LedgerRowsUnavailableError,
    read_ledger_rows,
)
from omnimarket.nodes.node_compact_live_state_effect.models.model_compact_live_state import (
    ModelCompactLiveStateRequest,
    ModelCompactLiveStateSettings,
)
from omnimarket.nodes.node_compact_live_state_effect.runtime_compact_live_state import (
    load_contract,
    main,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 16, 20, 0, 0, tzinfo=UTC)
_LANE = "orchestrator-test-swarm"


def _stamp(hours: float) -> str:
    return (_NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _active_work(tmp_path: Path, rows: int = 50) -> Path:
    lines = [
        "# Active work",
        "",
        "## Goal 0 (steering): a partial production release",
        "",
        "| step | what |",
        "| (a) | client fix ships |",
        "",
        "## Goals, in priority order",
        "",
        "1. NOT-IN-GOAL-ZERO goal text",
        "",
        f"## Open items ({rows})",
        "",
        "| id | goal | decision | ruling | ticket | PR | owner | state | next |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| A{n} | CLOUD | decision-{n} | r | OMN-{n} | - | lane | state-{n} | next |"
        for n in range(1, rows + 1)
    ]
    lines += ["", "## Done", "", "- DONE-SECTION-LINE"]
    path = tmp_path / "active-work.md"
    path.write_text("\n".join(lines) + "\n")
    return path


_ROWS = [
    f"{_stamp(30)} | RULING | lane=x | ticket=OMN-1 | kind=decision | OLD-RULING-WORDS",
    f"{_stamp(1)} | RULING | lane=x | ticket=OMN-2 | kind=decision | NEW-RULING-WORDS",
    f"{_stamp(1)} | MSG | from=peer | id=msg-open | to={_LANE} | ticket=OMN-3 | OPEN-MSG-TEXT",
    f"{_stamp(1)} | MSG | from=peer | id=msg-acked | to={_LANE} | ticket=OMN-3 | ACKED-MSG-TEXT",
    f"{_stamp(1)} | ACK | lane={_LANE} | re=msg-acked | ok",
    f"{_stamp(1)} | MSG | from=peer | id=msg-other | to=someone-else | OTHER-MSG-TEXT",
    f"{_stamp(1)} | MSG | from=peer | id=to-all | to=all | ALL-TEXT",
    f"{_stamp(30)} | MSG | from=peer | id=old | to={_LANE} | OLD-MSG-TEXT",
]


def _settings() -> ModelCompactLiveStateSettings:
    return ModelCompactLiveStateSettings.from_contract(load_contract())


def _reader(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[str],
    calls: list[tuple[object, ...]] | None = None,
) -> None:
    def reader(name: str, hours: int, kinds: Sequence[str], bound: float) -> list[str]:
        if calls is not None:
            calls.append((name, hours, tuple(kinds), bound))
        return rows

    monkeypatch.setattr(handler_compact_live_state, "read_ledger_rows", reader)


def _out(active_work: str = "", lane: str = _LANE) -> str:
    request = ModelCompactLiveStateRequest(
        settings=_settings(),
        active_work_path=active_work,
        orchestrator_lane=lane,
        now=_NOW,
    )
    handler = HandlerCompactLiveState()
    return handler.handle(request).render("[p]")


def test_contract_binds_the_limits_and_the_one_reader_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings()
    assert settings.active_work_rows == 40
    assert settings.inbox_cap == 20
    assert settings.window_hours == 24
    assert settings.active_work_env == "ONEX_ACTIVE_WORK_PATH"
    assert settings.lane_env == "ORCHESTRATOR_LANE"
    calls: list[tuple[object, ...]] = []
    _reader(monkeypatch, [], calls)
    _out()
    assert calls == [("ledger-msg-inbox", 24, ("MSG", "ACK", "RULING"), 51.0)]


def test_prints_goal_zero_rows_inbox_and_rulings_in_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _reader(monkeypatch, _ROWS)
    out = _out(str(_active_work(tmp_path)))
    order = [
        "a partial production release",
        "newest 40 open rows",
        "msg-open",
        "NEW-RULING-WORDS",
    ]
    positions = [out.find(item) for item in order]
    assert all(p >= 0 for p in positions), out
    assert positions == sorted(positions), out


def test_goal_zero_block_stops_at_the_next_heading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _reader(monkeypatch, [])
    out = _out(str(_active_work(tmp_path)))
    assert "client fix ships" in out
    assert "NOT-IN-GOAL-ZERO" not in out
    assert "DONE-SECTION-LINE" not in out


def test_prints_the_newest_forty_open_rows_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _reader(monkeypatch, [])
    out = _out(str(_active_work(tmp_path)))
    assert "  A50 CLOUD: decision-50 | state-50" in out
    assert "A11 " in out
    assert "A10 " not in out
    assert out.count("decision-") == 40


def test_inbox_lists_only_open_recent_messages_to_the_lane_or_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reader(monkeypatch, _ROWS)
    out = _out()
    assert "msg-open from=peer: OPEN-MSG-TEXT" in out
    assert "to-all from=peer: ALL-TEXT" in out
    for absent in ("ACKED-MSG-TEXT", "OTHER-MSG-TEXT", "OLD-MSG-TEXT"):
        assert absent not in out


def test_inbox_cap_keeps_the_newest_and_counts_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reader(
        monkeypatch,
        [
            f"{_stamp(2)} | MSG | from=peer | id=m{n:02d} | to=x,{_LANE} | TEXT-{n:02d}"
            for n in range(25)
        ],
    )
    out = _out()
    assert "(5 older open items not shown; run the ledger-msg inbox)" in out
    assert "TEXT-24" in out
    assert "TEXT-05" in out
    assert "TEXT-04" not in out


def test_rulings_are_the_window_with_the_quoted_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reader(
        monkeypatch,
        [
            *_ROWS,
            f'{_stamp(1)} | RULING | lane=o | ticket=OMN-7 | question=a long question | "THE WORDS" | req=r1',
            f"{_stamp(1)} | RULING | lane=o | ticket=OMN-8 | question=QUESTION ONLY | req=r2",
        ],
    )
    out = _out()
    assert "NEW-RULING-WORDS" in out
    assert "OLD-RULING-WORDS" not in out
    assert f'{_stamp(1)} OMN-7 "THE WORDS"' in out
    assert f"{_stamp(1)} OMN-8 QUESTION ONLY" in out


def test_each_unset_input_and_an_unanswered_reader_are_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reader(name: str, hours: int, kinds: Sequence[str], bound: float) -> list[str]:
        raise LedgerRowsUnavailableError(
            "the reader node timed out after its 51 s bound"
        )

    monkeypatch.setattr(handler_compact_live_state, "read_ledger_rows", reader)
    out = _out("", "")
    assert "active-work: UNSET: env var ONEX_ACTIVE_WORK_PATH" in out
    assert "inbox, rulings: UNREADABLE" in out
    assert "timed out after its 51 s bound" in out
    assert "inbox: UNSET: env var ORCHESTRATOR_LANE" in out


def test_unreadable_active_work_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _reader(monkeypatch, [])
    out = _out(str(tmp_path / "absent.md"))
    assert f"active-work: UNREADABLE: {tmp_path / 'absent.md'}" in out


def test_reader_exit_one_counts_only_with_an_answering_reader_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter(
        [
            subprocess.CompletedProcess(
                [], 1, "row-a\n", "READER reader=r query=rows status=no-match\n"
            ),
            subprocess.CompletedProcess(
                [], 1, "", "Traceback (most recent call last):\n"
            ),
        ]
    )
    monkeypatch.setattr(
        handler_compact_live_state.subprocess,
        "run",
        lambda *_args, **_kwargs: next(answers),
    )
    assert read_ledger_rows("r", 24, ["MSG"], 5.0) == ["row-a"]
    with pytest.raises(LedgerRowsUnavailableError, match="exited 1"):
        read_ledger_rows("r", 24, ["MSG"], 5.0)


def test_command_line_prints_after_the_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _reader(monkeypatch, _ROWS)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, _tz: object = None) -> datetime:  # type: ignore[override]
            return _NOW

    monkeypatch.setattr(runtime_compact_live_state, "datetime", _FrozenDatetime)
    buffer = io.StringIO()
    argv = ["--prefix", "[session-goal]", "--active-work-path"]
    argv += [str(_active_work(tmp_path)), "--lane", _LANE]
    with redirect_stdout(buffer):
        assert main(argv) == 0
    out = buffer.getvalue()
    assert out.startswith("[session-goal] --- live state (compact start) ---\n")
    assert "\n  msg-open from=peer: OPEN-MSG-TEXT\n" in out
