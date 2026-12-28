# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegated answer reaches Claude Code whole (OMN-28671).

Every case runs ``onex delegation-hook`` with a stand-in for ``onex delegate``
and invented text. Test ids name the criterion they prove:
``delegated_exchange_whole`` (stored whole, handed over whole or in numbered
parts, nothing dropped) and ``delegated_exchange_kept`` (consumed only after
output, bounded under two prompts, damaged history never written over).
"""

from __future__ import annotations

import io
import json
import logging
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.handlers.delegation_hook_history import move_old_prompt_history
from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_prompt_delegate import (
    HandlerPromptDelegate,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.projection import sqlite_database

pytestmark = pytest.mark.unit

#: Claude Code's limit for one hook output field, in UTF-16 code units.
_BORDER = 10_000
_SESSION = "session-kept"
_PROMPT = "Explain this text: a mutex has one owner; a semaphore counts permits."
_FACE = "\U0001f600"
_BLOCK = re.compile(
    r"--- exchange (\w+) \([^\n]*?\)(?: part (\d+) of (\d+)[^\n]*?)? ---\n"
    r"(.*?)\n--- end of exchange \1 ---",
    re.DOTALL,
)
_DIVIDER = "\nDELEGATED ANSWER:\n"


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


class _Model:
    """Stands in for ``onex delegate``: answers in turn and counts the runs."""

    def __init__(self) -> None:
        self.answers: list[str] = []
        self.calls = 0
        self.during: list[Any] = []
        self.run_id: str | None = None

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls += 1
        answer = self.answers[min(self.calls, len(self.answers)) - 1]
        run_id = f"run-{self.calls}" if self.run_id is None else self.run_id
        if self.during:
            self.during.pop(0)()
        document = {
            "run_id": run_id,
            "result": {"response": answer, "model_name": "stand-in"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(document)
        )


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    store = tmp_path / "evidence" / "delegation.sqlite"
    store.parent.mkdir()
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", store)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    for name in (
        "ONEX_HOOKS_MASK",
        "OMNIBASE_ENV_FILE",
        "OMNICLAUDE_HOOKS_DISABLED",
        "PRE_TOOL_DELEGATION_DISABLED",
        "ONEX_HOOK_DELEGATE_TIMEOUT_S",
        "CLAUDE_CODE_SESSION_ID",
        "XDG_STATE_HOME",
        "OMNI" + "_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "state"


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> _Model:
    made = _Model()
    monkeypatch.setattr(
        HandlerDelegateCli, "run", lambda _self, args, limit: made.run(args, limit)
    )
    return made


def _hook(prompt: str = _PROMPT, session: str | None = _SESSION) -> str:
    """The context one run of the command hands Claude, "" when it says nothing."""
    event: dict[str, str] = {"hook_event_name": "UserPromptSubmit", "prompt": prompt}
    if session is not None:
        event["session_id"] = session
    done = CliRunner().invoke(
        cli_claude_hook.delegation_hook_command, input=json.dumps(event)
    )
    assert done.exit_code == 0, done.output
    if not done.stdout:
        return ""
    context = str(json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"])
    assert _units(context) <= _BORDER, "a field Claude Code would cut"
    return context


def _history(session: str = _SESSION) -> Path:
    return HandlerPromptDelegate._history_file(session)


def _seed(entries: object, session: str = _SESSION) -> Path:
    path = _history(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(entries if isinstance(entries, str) else json.dumps(entries))
    return path


def _pending(session: str = _SESSION) -> list[dict[str, Any]]:
    path = _history(session)
    return json.loads(path.read_text()) if path.exists() else []


def _handovers(session: str | None = _SESSION) -> Iterator[str]:
    """What prompts that stay with Claude receive until nothing is pending."""
    for _ in range(40):
        context = _hook("@claude go on", session)
        if not context:
            return
        yield context
    raise AssertionError("the pending history never empties")


def _rebuilt(contexts: list[str]) -> list[str]:
    """The exchange texts, each joined from its whole block or its parts."""
    texts: list[str] = []
    parts: list[str] = []
    for context in contexts:
        for _name, number, total, body in _BLOCK.findall(context):
            if not number:
                texts.append(body)
                continue
            assert int(number) == len(parts) + 1
            parts.append(body)
            if number == total:
                texts.append("".join(parts))
                parts = []
    assert parts == []
    return texts


def _first_part(context: str) -> str:
    """The piece of the answer the original turn shows."""
    shown = context.split("<delegated-answer>\n", 1)[1]
    shown = shown.rsplit("\n\nDetails: run", 1)[0]
    return shown.split("again.\n\n", 1)[1]


def _exchange(prompt: str, answer: str) -> str:
    return prompt + _DIVIDER + answer


def _answer_of(length: int, letter: str = "a") -> str:
    return "".join(f"{letter}{i:05d} " for i in range(length // 7 + 1))[:length]


# --- AC1: stored whole, told whole or in parts, nothing dropped -----------------


@pytest.mark.parametrize("length", [1501, 9_300, 10_000, 10_001, 24_213, 30_001])
def test_delegated_exchange_whole_at_every_length(model: _Model, length: int) -> None:
    answer = _answer_of(length)
    model.answers = [answer]
    turn = _hook()
    assert _pending()[0]["answer"] == answer
    if length >= 10_000:
        assert "part 1 of" in turn.lower()
        assert "do not treat it as the whole answer" in turn
        assert answer.startswith(_first_part(turn))
    else:
        assert answer in turn
    assert _rebuilt(list(_handovers())) == [_exchange(_PROMPT, answer)]
    assert _pending() == []


def test_delegated_exchange_whole_border_is_exact(model: _Model) -> None:
    model.answers = ["a" * 100]
    frame = _units(_hook(session="probe")) - 100
    model.answers = ["a" * (_BORDER - frame)]
    at = _hook(session="at")
    assert _units(at) == _BORDER
    assert "part 1 of" not in at.lower()
    model.answers = ["a" * (_BORDER - frame + 1)]
    assert "part 1 of" in _hook(session="over").lower()


def test_delegated_exchange_whole_counts_utf16_units(model: _Model) -> None:
    model.answers = [_FACE * 5_005]
    assert "part 1 of" in _hook().lower()
    assert _rebuilt(list(_handovers())) == [_exchange(_PROMPT, model.answers[0])]


@pytest.mark.parametrize(
    "answer",
    [
        "\n\nbegins and ends with line ends\n\n",
        "  spaced  \r\n",
        _FACE * 12_000,
        "e\u0301" * 12_000,
        "x" * 9_900 + "\n" * 300 + "y" * 9_900,
    ],
    ids=["line-ends", "spaces", "pairs", "combined", "line-end-run"],
)
def test_delegated_exchange_whole_keeps_every_character(
    model: _Model, answer: str
) -> None:
    model.answers = [answer]
    turn = _hook()
    if _units(answer) < 9_000:
        assert f".\n\n{answer}\n\nDetails: run" in turn
    contexts = list(_handovers())
    assert _rebuilt(contexts) == [_exchange(_PROMPT, answer)]
    for context in contexts:
        for _name, _number, _total, body in _BLOCK.findall(context):
            assert not body.startswith("\u0301")


@pytest.mark.parametrize("shift", range(7))
def test_delegated_exchange_whole_splits_around_line_ends(
    model: _Model, shift: int
) -> None:
    """A part border falls before, inside and after a run of line ends."""
    answer = "s" * shift + "abc\n\n\n\n" * 3_000
    model.answers = [answer]
    _hook()
    assert _rebuilt(list(_handovers())) == [_exchange(_PROMPT, answer)]


@pytest.mark.parametrize("prompt_length", [9_000, 25_000])
def test_delegated_exchange_whole_long_prompt_then_its_answer(
    model: _Model, prompt_length: int
) -> None:
    prompt = "Translate into French: " + _answer_of(prompt_length, "p")
    model.answers = ["oui"]
    _hook(prompt)
    assert _rebuilt(list(_handovers())) == [_exchange(prompt, "oui")]


def test_delegated_exchange_whole_nine_short_exchanges(model: _Model) -> None:
    model.answers = [f"answer number {i}" for i in range(9)]
    for i in range(9):
        _hook(f"Translate {i} into French")
    assert model.calls == 9
    assert _rebuilt(list(_handovers())) == [
        _exchange(f"Translate {i} into French", f"answer number {i}") for i in range(9)
    ]


def test_delegated_exchange_whole_short_last_part_then_delegation(
    model: _Model,
) -> None:
    first = _answer_of(12_000)
    model.answers = [first, "second"]
    _hook()
    told = [_hook("@claude go on")]
    assert model.calls == 1
    _hook("Translate cat into French")
    assert model.calls == 2
    told += list(_handovers())
    assert _rebuilt(told) == [
        _exchange(_PROMPT, first),
        _exchange("Translate cat into French", "second"),
    ]


def test_delegated_exchange_whole_two_sessions(model: _Model) -> None:
    model.answers = [_answer_of(12_000, "x"), _answer_of(12_000, "y")]
    _hook(session="one")
    _hook(session="two")
    assert _rebuilt(list(_handovers("one"))) == [_exchange(_PROMPT, model.answers[0])]
    assert _rebuilt(list(_handovers("two"))) == [_exchange(_PROMPT, model.answers[1])]


def test_delegated_exchange_whole_cloud_answer_without_run_id(
    model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_hook_delegate_effect.handlers import (
        handler_prompt_delegate as module,
    )
    from omnimarket.nodes.node_hook_delegate_effect.handlers.cloud_route import (
        CloudOutcome,
    )

    answer = _answer_of(24_213)
    monkeypatch.setattr(
        module,
        "cloud_first",
        lambda *_args: CloudOutcome(answer=answer, model="far", where="the lab"),
    )
    assert "part 1 of" in _hook().lower()
    contexts = list(_handovers())
    assert _rebuilt(contexts) == [_exchange(_PROMPT, answer)]
    assert all(_BLOCK.search(context) for context in contexts)


@pytest.mark.parametrize("longest", [_BORDER // 6, _BORDER - 1_000])
def test_delegated_exchange_whole_old_and_merged_files(longest: int) -> None:
    entries = [
        {
            "run_id": f"run-{i}",
            "model": "m",
            "prompt": "p",
            "answer": "x" * (_BORDER // 6),
        }
        for i in range(6)
    ]
    entries[-1]["answer"] = "y" * longest
    _seed(entries)
    contexts = list(_handovers())
    assert len(contexts) > 1
    assert _rebuilt(contexts) == [_exchange("p", str(e["answer"])) for e in entries]


# --- AC2: consumed only after output -------------------------------------------


class _Broken(io.StringIO):
    def __init__(self, fail: str) -> None:
        super().__init__()
        self.fail = fail

    def write(self, text: str) -> int:
        if self.fail == "write":
            raise OSError("closed")
        return super().write(text)

    def flush(self) -> None:
        if self.fail == "flush":
            raise OSError("closed")


def _event(prompt: str) -> str:
    return json.dumps(
        {
            "hook_event_name": "UserPromptSubmit",
            "prompt": prompt,
            "session_id": _SESSION,
        }
    )


@pytest.mark.parametrize("fail", ["write", "flush"])
def test_delegated_exchange_kept_when_output_fails(
    model: _Model, monkeypatch: pytest.MonkeyPatch, fail: str
) -> None:
    model.answers = ["kept answer"]
    _hook()
    before = _pending()
    with monkeypatch.context() as patch:
        patch.setattr("sys.stdin", io.StringIO(_event("@claude go on")))
        patch.setattr("sys.stdout", _Broken(fail))
        cli_claude_hook.delegation_hook_command.callback()
    assert _pending() == before
    assert "kept answer" in _hook("@claude go on")
    assert _pending() == []


def test_delegated_exchange_kept_when_rewrite_after_output_fails(
    model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    model.answers = ["kept answer"]
    _hook()
    before = _history().read_text()
    real = Path.replace

    def refuse(self: Path, target: Any) -> Any:
        if str(target).endswith(".json"):
            raise OSError("full")
        return real(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", refuse)
        assert "kept answer" in _hook("@claude go on")
    assert _history().read_text() == before
    assert "kept answer" in _hook("@claude go on")


def test_delegated_exchange_kept_oversized_output_fails_then_switch_off(
    model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    model.answers = [_answer_of(24_213)]
    with monkeypatch.context() as patch:
        patch.setattr("sys.stdin", io.StringIO(_event(_PROMPT)))
        patch.setattr("sys.stdout", _Broken("write"))
        cli_claude_hook.delegation_hook_command.callback()
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    contexts = []
    while context := _hook(session=_SESSION):
        contexts.append(context)
    assert _rebuilt(contexts) == [_exchange(_PROMPT, model.answers[0])]
    assert model.calls == 1


@pytest.mark.parametrize("length", [20, 24_213])
def test_delegated_exchange_kept_answer_goes_out_when_storing_fails(
    model: _Model, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    model.answers = [_answer_of(length)]
    real = Path.replace

    def refuse(self: Path, target: Any) -> Any:
        if str(target).endswith(".json") and "claude_prompt_history" in str(target):
            raise OSError("full")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", refuse)
    turn = _hook()
    assert model.answers[0][:20] in turn
    assert "could not" in turn
    if length > _BORDER:
        assert "ask again" in turn
        assert "later hand-overs" not in turn


# --- AC2: two prompts and two drains at once ------------------------------------


def test_delegated_exchange_kept_second_prompt_while_one_runs(model: _Model) -> None:
    model.answers = ["first answer", "never"]
    meanwhile: list[str] = []
    model.during = [lambda: meanwhile.append(_hook("Translate dog into French"))]
    _hook()
    assert model.calls == 1
    assert meanwhile == [""]
    assert [e["answer"] for e in _pending()] == ["first answer"]


def test_delegated_exchange_kept_full_handover_waits(model: _Model) -> None:
    model.answers = [_answer_of(12_000), "never"]
    _hook()
    context = _hook("Translate dog into French")
    assert model.calls == 1
    assert _BLOCK.search(context)


def test_delegated_exchange_kept_reservation_ends_by_time(
    model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A late owner overwrites and releases nothing of its successor."""
    monkeypatch.setenv("ONEX_HOOK_DELEGATE_TIMEOUT_S", "0.2")
    model.answers = ["late answer", "successor answer", "third"]
    seen: list[str] = []

    def successor() -> None:
        time.sleep(0.3)
        monkeypatch.setenv("ONEX_HOOK_DELEGATE_TIMEOUT_S", "60")
        model.during = [lambda: seen.append(_hook("Translate cow into French"))]
        _hook("Translate dog into French")

    model.during = [successor]
    monkeypatch.setattr(cli_claude_hook, "GRACE_SECONDS", 30.0)
    turn = _hook()
    assert "could not" in turn
    assert seen == [""]
    assert model.calls == 2
    assert [e["answer"] for e in _pending()] == ["successor answer"]


def test_delegated_exchange_kept_killed_hook_reservation_ends(model: _Model) -> None:
    model.answers = ["an answer"]
    _history().parent.mkdir(parents=True)
    state_file = _history().with_suffix(".state")
    state_file.write_text(
        json.dumps(
            {
                "consumed": 0,
                "reservation": {"owner": "gone", "until": time.time() + 60},
            }
        )
    )
    _hook()
    assert model.calls == 0
    state_file.write_text(
        json.dumps(
            {"consumed": 0, "reservation": {"owner": "gone", "until": time.time() - 1}}
        )
    )
    _hook()
    assert model.calls == 1


def test_delegated_exchange_kept_two_drains_at_once() -> None:
    def arrive() -> None:
        assert HandlerPromptDelegate._record(_SESSION, "p", "same answer", "m", "")

    arrive()
    _first, late = HandlerPromptDelegate.drain_history(_SESSION)
    _second, early = HandlerPromptDelegate.drain_history(_SESSION)
    assert _pending(), "preparing alone leaves the history waiting"
    assert HandlerPromptDelegate.acknowledge(early)
    arrive()
    assert not HandlerPromptDelegate.acknowledge(late)
    assert [e["answer"] for e in _pending()] == ["same answer"]


def test_delegated_exchange_kept_second_delegation_then_claude(model: _Model) -> None:
    model.answers = ["one", "two"]
    model.run_id = "run-same"
    _hook()
    _hook("Translate dog into French")
    assert model.calls == 2
    assert _rebuilt(list(_handovers())) == [_exchange(_PROMPT, "one")]


# --- AC2: the session id --------------------------------------------------------


def test_delegated_exchange_kept_without_a_session_id(
    model: _Model, state: Path
) -> None:
    model.answers = ["never"]
    shared = _seed([{"prompt": "old", "answer": "shared"}], session="")
    before = shared.read_text()
    assert _hook(session=None) == ""
    assert _hook("@claude go on", session=None) == ""
    assert model.calls == 0
    assert shared.read_text() == before


def test_delegated_exchange_kept_environment_session_id(
    model: _Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", _SESSION)
    model.answers = ["from the environment"]
    _hook(session=None)
    assert [e["answer"] for e in _pending()] == ["from the environment"]
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    assert "from the environment" in _hook(session=None)
    assert _pending() == []


def test_delegated_exchange_kept_history_only_hook_writes_then_consumes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    _seed([{"prompt": "p", "answer": "env only"}])
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert HandlerPromptDelegate.history_hook(_SESSION) == ""
    assert "env only" in capsys.readouterr().out
    assert _pending() == []


# --- AC2: unreadable and damaged histories --------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        "{",
        '{"a": 1}',
        '["a string"]',
        "[null]",
        '[{"prompt": 1}]',
        '[{"prompt": "p", "answer": "a", "told": -1}]',
        '[{"prompt": "p", "answer": "a", "told": 9999}]',
        '[{"prompt": "p", "answer": "a", "told": true}]',
        "\udcff",
    ],
)
def test_delegated_exchange_kept_damaged_file_is_never_written_over(
    model: _Model, content: str
) -> None:
    model.answers = ["never"]
    path = _history()
    path.parent.mkdir(parents=True)
    path.write_bytes(content.encode("utf-8", "surrogateescape"))
    before = path.read_bytes()
    assert _hook() == ""
    assert _hook("@claude go on") == ""
    assert model.calls == 0
    assert path.read_bytes() == before
    log = (path.parent.parent / "hooks/logs/pre-tool-delegation.log").read_text()
    assert "history_damaged" in log


# --- the merge of old files -----------------------------------------------------


def _old(state: Path, entries: object) -> Path:
    path = (
        Path.home() / ".local/state/omniclaude/claude_prompt_history" / _history().name
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(entries if isinstance(entries, str) else json.dumps(entries))
    return path


def _copy(prompt: str, answer: str, told: int = 0) -> dict[str, object]:
    entry: dict[str, object] = {"run_id": "r", "prompt": prompt, "answer": answer}
    if told:
        entry["told"] = told
    return entry


@pytest.mark.parametrize("cut_in", ["source", "destination"])
def test_delegated_exchange_kept_merge_takes_the_longer_copy(
    state: Path, cut_in: str
) -> None:
    short = _copy("prompt", "answer", told=4)
    long = _copy("prompt longer", "answer longer", told=2)
    source, kept = (short, long) if cut_in == "source" else (long, short)
    old = _old(state, [source])
    new = _seed([kept])
    assert move_old_prompt_history() == 1
    assert not old.exists()
    assert json.loads(new.read_text()) == [_copy("prompt longer", "answer longer", 2)]


def test_delegated_exchange_kept_merge_never_marks_past_the_shared_text(
    state: Path,
) -> None:
    _old(state, [_copy("prompt", "answer", told=15)])
    new = _seed([_copy("prompt longer", "answer", told=20)])
    assert move_old_prompt_history() == 1
    assert json.loads(new.read_text()) == [_copy("prompt longer", "answer", 6)]


@pytest.mark.parametrize(
    "bad",
    [
        "{",
        '["a string"]',
        '[{"prompt": "p", "answer": "a", "told": 500}]',
        '[{"run_id": "r", "prompt": "other", "answer": "a"}]',
    ],
    ids=["unreadable", "damaged", "impossible-mark", "conflicting"],
)
@pytest.mark.parametrize("side", ["source", "destination"])
def test_delegated_exchange_kept_merge_leaves_both_files(
    state: Path, bad: str, side: str, caplog: pytest.LogCaptureFixture
) -> None:
    good = json.dumps([_copy("prompt", "answer")])
    old = _old(state, bad if side == "source" else good)
    new = _seed(bad if side == "destination" else good)
    before = (old.read_text(), new.read_text())
    with caplog.at_level(logging.WARNING):
        assert move_old_prompt_history() == 0
    assert (old.read_text(), new.read_text()) == before
    assert "left as it is" in caplog.text


def test_delegated_exchange_kept_merge_keeps_equal_unnamed_exchanges(
    state: Path,
) -> None:
    same = {"run_id": "", "prompt": "p", "answer": "a"}
    _old(state, [same])
    new = _seed([same])
    assert move_old_prompt_history() == 1
    assert json.loads(new.read_text()) == [same, same]


def test_delegated_exchange_kept_merge_leaves_the_shared_file(state: Path) -> None:
    name = _history("").name
    old = _old(state, [_copy("p", "old shared")]).with_name(name)
    old.write_text(json.dumps([_copy("p", "old shared")]))
    shared = _seed([_copy("p", "new shared")], session="")
    before = (old.read_text(), shared.read_text())
    assert move_old_prompt_history() == 1  # the session's own file still moves
    assert (old.read_text(), shared.read_text()) == before


def test_delegated_exchange_kept_merge_keeps_a_told_mark(state: Path) -> None:
    answer = _answer_of(24_213)
    _old(state, [{"run_id": "o", "prompt": "old", "answer": "older"}])
    _seed([{"run_id": "n", "prompt": _PROMPT, "answer": answer}])
    first = _hook("@claude go on")
    assert move_old_prompt_history() == 1
    assert _pending()[0]["answer"] == "older"
    assert _pending()[1]["told"] > 0
    texts = _rebuilt_loose([first, *_handovers()])
    assert texts.endswith(answer[-500:])


def _rebuilt_loose(contexts: list[str]) -> str:
    return "".join(body for c in contexts for *_rest, body in _BLOCK.findall(c))
