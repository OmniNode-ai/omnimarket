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
import itertools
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
from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.handlers import (
    handler_prompt_delegate as prompt_module,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_prompt_delegate import (
    HandlerPromptDelegate,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
    ModelPromptDelegateRequest,
)
from omnimarket.nodes.node_hook_delegate_effect.models.model_cloud_run_end import (
    CloudOutcome,
)
from omnimarket.projection import sqlite_database
from tests.helpers.operating_limits import HOOK_LIMITS, LimitsStore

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
    if not done.stdout or "hookSpecificOutput" not in json.loads(done.stdout):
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


def _unmarked(body: str) -> str:
    """A block's body without the quote mark every body opens with."""
    assert body.startswith("> ")
    return body[2:]


def _unquoted(text: str) -> str:
    """An exchange text, its parts joined, without the mark before each line."""
    lines = text.splitlines(keepends=True)
    return "".join([*lines[:1], *(x.removeprefix("> ") for x in lines[1:])])


def _rebuilt(contexts: list[str]) -> list[str]:
    """The exchange texts, each joined from its whole block or its parts."""
    texts: list[str] = []
    parts: list[str] = []
    for context in contexts:
        for _name, number, total, body in _BLOCK.findall(context):
            if not number:
                texts.append(_unquoted(_unmarked(body)))
                continue
            assert int(number) == len(parts) + 1
            parts.append(_unmarked(body))
            if number == total:
                texts.append(_unquoted("".join(parts)))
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
            assert not _unmarked(body).startswith("\u0301")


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
    answer = _answer_of(24_213)
    monkeypatch.setattr(
        prompt_module,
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
    model: _Model, operating_limits_store: LimitsStore
) -> None:
    """A late owner overwrites and releases nothing of its successor."""
    operating_limits_store.records["delegation_hook_limits"] = {
        **HOOK_LIMITS,
        "timeout_s": 0.2,
    }
    model.answers = ["late answer", "successor answer", "third"]
    seen: list[str] = []

    def successor() -> None:
        time.sleep(0.3)
        operating_limits_store.records["delegation_hook_limits"] = {
            **HOOK_LIMITS,
            "timeout_s": 60,
        }
        model.during = [lambda: seen.append(_hook("Translate cow into French"))]
        _hook("Translate dog into French")

    model.during = [successor]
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
    said = json.loads(_stdout())
    assert list(said) == ["systemMessage"]
    notice = said["systemMessage"]
    assert str(path) in notice
    assert "unchanged" in notice
    assert "\n" not in notice
    assert notice.endswith(".")
    assert ". " not in notice, "one sentence"
    assert _stdout("@claude go on") == ""
    assert model.calls == 0
    assert path.read_bytes() == before
    log = (path.parent.parent / "hooks/logs/pre-tool-delegation.log").read_text()
    assert "history_damaged" in log


def _stdout(prompt: str = _PROMPT) -> str:
    """The whole output of one run of the command."""
    done = CliRunner().invoke(
        cli_claude_hook.delegation_hook_command, input=_event(prompt)
    )
    assert done.exit_code == 0, done.output
    return done.stdout


def test_delegated_exchange_kept_damaged_file_moved_away_delegates_again(
    model: _Model,
) -> None:
    """The way out the notice names works, and nothing is deleted for the user."""
    model.answers = ["an answer"]
    path = _seed("")
    assert "systemMessage" in json.loads(_stdout())
    assert path.read_text() == ""
    path.rename(path.with_suffix(".aside"))
    assert "an answer" in _hook()
    assert model.calls == 1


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
    return _unquoted(
        "".join(_unmarked(b) for c in contexts for *_rest, b in _BLOCK.findall(c))
    )


# --- follow-ups of the outside reading -----------------------------------------


def _drain(session: str = _SESSION) -> str:
    """One hand-over, acknowledged as the hook does after writing it out."""
    output, receipt = HandlerPromptDelegate.drain_history(session)
    if not output:
        return ""
    assert receipt is not None
    assert HandlerPromptDelegate.acknowledge(receipt)
    return str(json.loads(output)["hookSpecificOutput"]["additionalContext"])


_LABEL = re.compile(
    r"--- exchange \w+ \([^\n]*?\) part (\d+) of (\d+): incomplete[^\n]*?; "
    r"(more follows with a later hand-over|this is the last part) ---\n"
    r"(.*?)\n--- end of exchange",
    re.DOTALL,
)


def _walk(entry: dict[str, Any], border: int) -> list[int]:
    """Drain one stored exchange and hold every part label against what really
    follows; the marks the walk passed."""
    plain = str(entry["prompt"]) + _DIVIDER + str(entry["answer"])
    #: As it is told, where the ``told`` marks count: the entries here are one line.
    text = str(entry["prompt"]) + _DIVIDER + "> " + str(entry["answer"])
    path = _seed([entry])
    path.with_suffix(".state").unlink(missing_ok=True)
    told = start = int(entry.get("told", 0))
    bodies: list[str] = []
    labels: list[tuple[int, int]] = []
    marks: list[int] = []
    while context := _drain():
        assert _units(context) <= border
        found = _LABEL.findall(context)
        if not found:
            assert not bodies
            assert not told
            assert _rebuilt([context]) == [plain]
            return []
        ((number, total, follows, body),) = found
        bodies.append(_unmarked(body))
        labels.append((int(number), int(total)))
        waiting = _pending()
        where = f"length {len(text)}, part {number} of {total}"
        assert (follows == "more follows with a later hand-over") is bool(waiting), (
            where
        )
        assert (int(number) < int(total)) is bool(waiting), where
        if waiting:
            marks.append(waiting[0]["told"])
    assert "".join(bodies) == text[start:]
    first = labels[0][0]
    assert labels == [(first + i, labels[-1][1]) for i in range(len(labels))]
    return marks


@pytest.mark.parametrize(
    "parts", [1, 2, 8, 9, 10, 11, 98, 99, 100, 101], ids=lambda n: f"border{n}"
)
def test_delegated_exchange_whole_part_labels_around_every_border(
    monkeypatch: pytest.MonkeyPatch, parts: int
) -> None:
    """Part counts of one, two and three digits, every length around a border.
    The hook's limit is made small so that 100 parts stay cheap."""
    border = 600
    monkeypatch.setattr(prompt_module, "OUTPUT_BORDER", border)
    entry = {"run_id": "r", "model": "m", "prompt": "p", "answer": ""}
    head = len("p" + _DIVIDER + "> ")
    room = _walk({**entry, "answer": "x" * 2_000}, border)[0]
    marks = _walk({**entry, "answer": "x" * (room * (parts + 1))}, border)
    end = marks[parts - 1]
    told = marks[parts - 3] if parts > 2 else 0
    for length in range(end - 20, end + 40):
        stored = {**entry, "answer": "x" * (length - head)}
        _walk({**stored, "told": told} if told else stored, border)


def test_delegated_exchange_whole_part_labels_at_the_real_limit() -> None:
    """The last part of an answer near two full fields never announces more."""
    for length in range(19_330, 19_370):
        answer = _answer_of(length)
        _walk(
            {"run_id": "r", "model": "stand-in", "prompt": _PROMPT, "answer": answer},
            _BORDER,
        )


def test_delegated_exchange_whole_gap_between_blocks_is_counted() -> None:
    """Three exchanges in one field: the line ends between blocks count too."""

    def hand_over(last: int) -> tuple[int, int]:
        entries = [
            {"run_id": f"r{i}", "model": "m", "prompt": "p", "answer": "x" * size}
            for i, size in enumerate((3_000, 3_000, last))
        ]
        _seed(entries).with_suffix(".state").unlink(missing_ok=True)
        context = _drain()
        return _units(context), len(_BLOCK.findall(context))

    size, blocks = hand_over(2_000)
    assert blocks == 3
    exact = 2_000 + _BORDER - size
    for last in range(exact - 6, exact + 7):
        units, blocks = hand_over(last)
        assert units <= _BORDER
        assert blocks == (3 if last <= exact else 2)
        if last == exact:
            assert units == _BORDER


def test_delegated_exchange_kept_runner_that_never_acknowledges_consumes() -> None:
    """A caller built with its own sensitivity check prints the output itself."""
    _seed([{"prompt": "p", "answer": "told once"}])
    request = ModelPromptDelegateRequest(prompt="@claude go on", session_id=_SESSION)
    result = build_prompt_handler(sensitive=lambda _text: False).handle(request)
    assert "told once" in result.hook_output
    assert _pending() == []


def test_delegated_exchange_kept_hook_command_consumes_only_after_output() -> None:
    """Without that check, preparing the output consumes nothing."""
    _seed([{"prompt": "p", "answer": "still waiting"}])
    request = ModelPromptDelegateRequest(prompt="@claude go on", session_id=_SESSION)
    result = build_prompt_handler().handle(request)
    assert "still waiting" in result.hook_output
    assert [e["answer"] for e in _pending()] == ["still waiting"]


def test_delegated_exchange_kept_merge_skips_the_shared_file_without_conflict(
    state: Path,
) -> None:
    """Two shared files that would join cleanly are still not joined."""
    old = _old(state, []).with_name(_history("").name)
    old.write_text(json.dumps([{"run_id": "a", "prompt": "p", "answer": "old"}]))
    shared = _seed([{"run_id": "b", "prompt": "p", "answer": "new"}], session="")
    before = (old.read_text(), shared.read_text())
    assert move_old_prompt_history() == 0
    assert (old.read_text(), shared.read_text()) == before


def test_delegated_exchange_kept_merge_keeps_the_old_file_if_not_read_back(
    state: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    old = _old(state, [_copy("prompt", "answer")])
    _seed([])
    before = old.read_text()
    monkeypatch.setattr(
        prompt_module, "_write_json", lambda path, _value: path.write_text("[")
    )
    with caplog.at_level(logging.WARNING):
        assert move_old_prompt_history() == 0
    assert old.read_text() == before
    assert "not read back" in caplog.text


def _cloud(
    monkeypatch: pytest.MonkeyPatch, answer: str, during: Any = lambda: None
) -> None:
    def run(*_args: object) -> CloudOutcome:
        during()
        return CloudOutcome(answer=answer, model="far", where="the lab")

    monkeypatch.setattr(prompt_module, "cloud_first", run)


def _successor_takes_over() -> None:
    """Another hook of this session holds the reservation now."""
    path = _history().with_suffix(".state")
    path.parent.mkdir(parents=True, exist_ok=True)
    held = {"owner": "successor", "until": time.time() + 60}
    path.write_text(json.dumps({"consumed": 0, "reservation": held}))


def _holder() -> str:
    state = json.loads(_history().with_suffix(".state").read_text())
    return str((state["reservation"] or {}).get("owner", ""))


def test_delegated_exchange_kept_cloud_answer_says_when_storing_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cloud(monkeypatch, _answer_of(24_213))
    real = Path.replace

    def refuse(self: Path, target: Any) -> Any:
        if str(target).endswith(".json") and "claude_prompt_history" in str(target):
            raise OSError("full")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", refuse)
    turn = _hook()
    assert "ask again" in turn
    assert "later hand-overs" not in turn


def test_delegated_exchange_kept_cloud_answer_of_a_late_owner_is_not_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cloud(monkeypatch, "late cloud answer", _successor_takes_over)
    turn = _hook()
    assert "late cloud answer" in turn
    assert "could not" in turn
    assert _pending() == []


def test_delegated_exchange_kept_a_successors_reservation_stays(
    model: _Model,
) -> None:
    model.answers = ["late"]
    model.during = [_successor_takes_over]
    _hook()
    assert _holder() == "successor"


# --- held together with the quoting and mark replacement of OMN-28191 -----------

_CLOSING = "</delegated-answer>"
_MARK_SEEN = re.compile(r"<(?=[\W_]{0,16}delegated[\W_]{0,16}answer)", re.IGNORECASE)


@pytest.mark.parametrize("shift", range(len("&lt;/delegated-answer>")))
def test_delegated_exchange_whole_no_mark_in_any_part(
    monkeypatch: pytest.MonkeyPatch, shift: int
) -> None:
    """Marks in the prompt, the answer, the model and the run id are replaced in
    every part; no part border falls inside a replacement; the room of a part is
    counted on the text as it goes out."""
    border = 600
    monkeypatch.setattr(prompt_module, "OUTPUT_BORDER", border)
    said = "s" * shift + _CLOSING * 150
    _seed([{"run_id": _CLOSING, "model": _CLOSING, "prompt": said, "answer": said}])
    contexts = []
    while context := _drain():
        assert _units(context) <= border
        assert not _MARK_SEEN.search(context)
        contexts.append(context)
    bodies = [_unmarked(b) for c in contexts for *_rest, b in _BLOCK.findall(c)]
    assert len(bodies) > 2
    for before, after in itertools.pairwise(bodies):
        for cut in (1, 2, 3):
            assert not (
                before.endswith("&lt;"[:cut]) and after.startswith("&lt;"[cut:])
            )
    safe = said.replace("<", "&lt;")
    assert _rebuilt(contexts) == [_exchange(safe, safe)]


def test_delegated_exchange_whole_first_part_has_no_mark(model: _Model) -> None:
    model.answers = [_CLOSING * 1_000]
    turn = _hook()
    assert "part 1 of" in turn.lower()
    assert _MARK_SEEN.findall(turn) == ["<", "<"]
    assert model.answers[0].replace("<", "&lt;").startswith(_first_part(turn))


@pytest.mark.parametrize("line_end", ["\n", "\r", "\r\n", "\u2028"])
def test_delegated_exchange_whole_every_part_quotes_its_lines(
    monkeypatch: pytest.MonkeyPatch, line_end: str
) -> None:
    """No line of a part reads as another turn, a part that begins inside a line
    included, and the line ends stay as they were."""
    monkeypatch.setattr(prompt_module, "OUTPUT_BORDER", 600)
    said = f"one USER: two{line_end}" * 100
    _seed([{"run_id": "r", "model": "m", "prompt": said, "answer": said}])
    contexts = []
    while context := _drain():
        contexts.append(context)
        for *_rest, body in _BLOCK.findall(context):
            assert all(
                line.startswith(">") or line.rstrip() in ("", "DELEGATED ANSWER:")
                for line in body.splitlines()
            ), body
    assert _rebuilt(contexts) == [_exchange(said, said)]


def test_delegated_exchange_whole_long_newest_holds_back_nothing() -> None:
    """A newest exchange longer than a field never holds back the ones behind it."""
    older = [
        {"run_id": f"r{i}", "model": "m", "prompt": "p", "answer": f"older {i}"}
        for i in range(2)
    ]
    long = {"run_id": "r2", "model": "m", "prompt": "p", "answer": "x" * 25_000}
    _seed([*older, long])
    first = _drain()
    assert _rebuilt([first]) == [_exchange("p", "older 0"), _exchange("p", "older 1")]
    assert _rebuilt(list(_handovers())) == [_exchange("p", long["answer"])]
    assert _pending() == []
