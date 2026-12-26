# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A task goes alone; one that starts with + follows the last answer (OMN-26620 AC201).

At first every task went with the answers before it. Operator, 2026-12-24: that must not
be, for a provider charges for text that nobody asked to send. A follow-up is asked for.

Failure modes, listed before the code:

T1  a follow-up is sent without the task before it, or without its answer
T2  a task that failed or was stopped goes along, so the model answers that one
T3  after /clear a follow-up still goes on from what was said before
T4  what was asked on this computer goes to OmniNode Cloud with a follow-up, or back
T5  the last answer is too long and is left out, and nobody is told
T6  nothing says that a follow-up is possible, or what goes along with one
T7  more goes along than onex delegate takes
T8  a task that was running when /clear was typed is answered later, and is followed
T9  what one person asked OmniNode Cloud goes along with the follow-up of the next one
T10 OmniNode Cloud takes less than onex: every later follow-up is refused until /clear, or
    the answer is left out and nobody is told
T11 a new task carries earlier ones: a provider charges for them, and the model answers
    something else
T12 a follow-up carries tasks that the last answer did not follow
T13 a follow-up that has nothing to follow, or no words, is sent, or its text is lost
T14 a run is not told who gave the earlier answers, or is told wrong, so that they reach a
    provider that did not give them
T15 the model reads the +, or the up key brings the task back without it
T16 a follow-up fails and nothing says that not every model was asked, or that is said of
    one that went alone, for its answer was too long
T17 the model that is asked first otherwise, and was passed over, is named as the one
    that failed, or marked as not working: no task goes there any more
T18 a follow-up in OmniNode Cloud fails, and that its answers were left out is not said
T19 a file is too long for OmniNode Cloud, nothing is sent, and the typed text is lost
T20 a refused follow-up counts as running for good, and no other task is taken: on Python
    3.12 and later Textual runs a task at once as far as it goes, so one that waits for
    nothing has ended before onex notes it as running
T21 every model's own limit keeps the task back: onex says that every model failed and
    to test them, and the text that has to be made shorter is lost
T22 OmniNode Cloud finds the task too long, and onex says how the model sees it, though
    no model got it
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable

import pytest
from textual.pilot import Pilot
from textual.widgets import Input

from omnimarket.handlers.gateway_prompt import TOO_LONG
from omnimarket.handlers.task_context import (
    FEWER,
    LEFT_OUT,
    STAYS,
    Exchange,
    TaskContext,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_prompt_size_bound import (
    load_prompt_size_bound,
)
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    HandlerModelSetup,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    ModelTuiStatus,
    OnexTui,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    FixedSelectionTui,
    model_entry,
    no_usage,
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root

pytestmark = pytest.mark.unit

__all__ = ["offline", "pytestmark"]

FIRST = Exchange("What does add do?", "It adds two numbers.")
SHORTER = Exchange("Make it shorter", "It adds.")
FAILS, STOPS, SLOW = "Write a poem", "Count the stars", "Read all of it"
#: Where the models stand that answer: one of the person's own, and a provider's.
OWN = "http://127.0.0.1:11434/v1/chat/completions"
THEIRS = "https://models.example.test/api/v1/chat/completions"
NOTHING_YET = "There is no answer to follow up on yet"


class _Models(Backend):
    """onex with one model; it notes what goes along with each task."""

    def __init__(self) -> None:
        super().__init__()
        self.answers = dict([_pair(FIRST), _pair(SHORTER)])
        self.sent: list[tuple[str, str, object]] = []
        #: Who answers a task, when it is not the person's own model.
        self.at: dict[str, str | None] = {}
        self.never = asyncio.Event()
        self.go_on = asyncio.Event()
        self.noted = ""  # what the cloud command says beside its result
        self.refused = ""
        self.why = "the model did not answer"
        self.report = ""  # what a failed run prints, as --json does

    async def capture(
        self, argv: tuple[str, ...], stdin: object = None
    ) -> tuple[int, str, str]:
        cloud = argv[:2] == ("cloud", "delegate")
        if not cloud and argv[:1] != ("delegate",):
            return await super().capture(argv, None)
        task = argv[2 if cloud else 1]
        self.sent.append(("cloud" if cloud else "here", task, stdin))
        if task == STOPS:
            await self.never.wait()
        if task == SLOW:
            await self.go_on.wait()
        if cloud and self.refused:
            return 1, "", self.refused
        if task == FAILS:
            return 1, self.report, self.why
        said = self.answers.get(task, "Yes.")
        if cloud:
            run = {"status": "completed", "response": said, "workflow_id": "w1"}
            return 0, json.dumps(run), self.noted
        result = {
            "response": said,
            "model_name": "house-model:8b",
            "provider": self.at.get(task, OWN),
        }
        return 0, json.dumps({"status": "success", "result": result}), ""


def _pair(one: Exchange) -> tuple[str, str]:
    return one.task, one.answer


def _after(*earlier: Exchange, at: str = "127.0.0.1:11434") -> TaskContext:
    return TaskContext(earlier=earlier, answered_at=at)


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> _Models:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    monkeypatch.setattr(cli_tui, "cloud_blocker", lambda *_: None)
    return _Models()


def _app(models: _Models, *, first: str = "") -> OnexTui:
    """onex with the person's own model, and before it ``first`` of a provider."""

    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(
            models=1,
            runnable_models=1,
            ready_models=1,
            delegation="off",
            model=first or None,
        )

    async def nothing_used() -> object:
        return no_usage()

    entries = [model_entry("house-model:8b", provider="local", status="ready")]
    if first:
        entries.insert(0, model_entry(first, provider="openrouter", status="ready"))
    return FixedSelectionTui(
        chosen=lambda: ModelTuiSelection(entries=tuple(entries)),
        root=_root,
        runner=models,
        load_status=status,
        load_usage=nothing_used,
    )


def _shown(pilot: Pilot[int]) -> str:
    return " ".join(screen_text(pilot.app).split())


async def _ask(pilot: Pilot[int], text: str, seen: Callable[[], bool]) -> None:
    prompt = pilot.app.screen.query_one("#prompt")
    prompt.focus()
    prompt.value = text
    await pilot.press("enter")
    assert await until(pilot, seen), screen_text(pilot.app)
    await settle(pilot, 8)


async def _answered(pilot: Pilot[int], models: _Models, text: str) -> None:
    said = models.answers.get(text.removeprefix("+").strip(), "Yes.")
    before = len(models.sent)
    await _ask(
        pilot,
        text,
        lambda: (
            len(models.sent) > before
            and pilot.app._active_task is None
            and said in screen_text(pilot.app)
        ),
    )


async def _not_sent(pilot: Pilot[int], models: _Models, text: str, *why: str) -> None:
    """``text`` is given back and the reason stands on the screen."""
    before = len(models.sent)
    await _ask(pilot, text, lambda: all(words in _shown(pilot) for words in why))
    assert await until(pilot, lambda: pilot.app._active_task is None)
    assert len(models.sent) == before
    assert pilot.app.screen.query_one("#prompt").value == text


@pytest.mark.parametrize("cloud", [False, True], ids=["here", "cloud"])
async def test_ac201_a_new_task_goes_alone(models: _Models, cloud: bool) -> None:
    """T11: whatever was answered before it."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        the_app._cloud = cloud
        for task in (FIRST.task, SHORTER.task, "Is that right?"):
            await _answered(pilot, models, task)
        assert "With the last" not in _shown(pilot)
    assert [along for _, _, along in models.sent] == [None, None, None]


async def test_ac201_a_follow_up_goes_with_the_answer_before_it(
    models: _Models,
) -> None:
    """T1, T2, T6, T15."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        prompt = the_app.query_one("#prompt")
        # Amended 2026-12-24 (AC217): with a model it offers a first task.
        assert "follow-up" not in prompt.placeholder
        await _answered(pilot, models, FIRST.task)
        assert "+" in prompt.placeholder
        assert "follow-up" in prompt.placeholder
        await _ask(pilot, f"+ {FAILS}", lambda: len(models.sent) == 2)
        assert await until(pilot, lambda: the_app._active_task is None)
        await _ask(pilot, f"+{STOPS}", lambda: len(models.sent) == 3)
        await pilot.press("ctrl+c")
        assert await until(pilot, lambda: the_app._active_task is None)
        await _answered(pilot, models, f"+ {SHORTER.task}")
        assert "With the last answer" in _shown(pilot)
        await _answered(pilot, models, "+ Is that right?")
        assert "With the last 2 answers" in _shown(pilot)
        await pilot.press("up")
        assert prompt.value == "+ Is that right?"
    assert models.sent == [
        ("here", FIRST.task, None),
        ("here", FAILS, _after(FIRST)),
        ("here", STOPS, _after(FIRST)),
        ("here", SHORTER.task, _after(FIRST)),
        ("here", "Is that right?", _after(FIRST, SHORTER)),
    ]


async def test_ac201_a_follow_up_follows_the_last_answer_only(models: _Models) -> None:
    """T12: a new task that was answered is the last one, and one that failed is not."""
    haiku = Exchange("Write a haiku", "Old pond, a frog jumps.")
    models.answers |= dict([_pair(haiku)])
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _answered(pilot, models, haiku.task)
        await _ask(pilot, FAILS, lambda: len(models.sent) == 3)
        assert await until(pilot, lambda: the_app._active_task is None)
        await _answered(pilot, models, f"+ {SHORTER.task}")
    assert models.sent[1:] == [
        ("here", haiku.task, None),
        ("here", FAILS, None),
        ("here", SHORTER.task, _after(haiku)),
    ]


@pytest.mark.parametrize("command", ["/clear", "/new"])
async def test_ac201_clear_starts_afresh(models: _Models, command: str) -> None:
    """T3, T13: and the text of the follow-up is there to send it as a task."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _ask(pilot, command, lambda: FIRST.answer not in screen_text(pilot.app))
        prompt = the_app.query_one("#prompt")
        assert prompt.placeholder == tui_design().prompt_placeholder
        await _not_sent(pilot, models, f"+ {SHORTER.task}", NOTHING_YET, "without +")
        await _answered(pilot, models, SHORTER.task)
    assert models.sent[-1] == ("here", SHORTER.task, None)


@pytest.mark.parametrize("typed", ["+", "+  "])
async def test_ac201_a_follow_up_needs_words(models: _Models, typed: str) -> None:
    """T13."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _ask(
            pilot, typed, lambda: "Type your question after the +" in _shown(pilot)
        )
        assert the_app._active_task is None
    assert len(models.sent) == 1


@pytest.mark.parametrize("cloud", [False, True])
async def test_ac201_after_a_refused_follow_up_the_next_task_is_taken(
    models: _Models, cloud: bool
) -> None:
    """T20: a refused one ends in the first step of its task (``tasks_begin_at_once``)."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        the_app._cloud = cloud
        await _not_sent(pilot, models, "+ make it shorter", NOTHING_YET)
        await _answered(pilot, models, FIRST.task)


async def test_ac201_here_and_the_cloud_hear_nothing_of_each_other(
    models: _Models,
) -> None:
    """T4: and it is said how to follow up where the answer was given."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        the_app._cloud = True
        await _not_sent(
            pilot, models, f"+ {SHORTER.task}", "does not go to OmniNode Cloud"
        )
        assert "shift+tab" in _shown(pilot)
        await _answered(pilot, models, SHORTER.task)
        await _answered(pilot, models, "+ Is that right?")
        the_app._cloud = False
        await _not_sent(
            pilot, models, "+ And now?", "came from OmniNode Cloud", "shift+tab"
        )
    assert models.sent[1:] == [
        ("cloud", SHORTER.task, None),
        ("cloud", "Is that right?", TaskContext(earlier=(SHORTER,))),
    ]


async def test_ac201_an_answer_that_is_too_long_is_left_out_and_said(
    models: _Models,
) -> None:
    """T5, T7."""
    sizes = tui_design().goes_along
    assert sizes.earlier < sizes.most < load_prompt_size_bound().max_prompt_bytes
    long = "word " * (sizes.most // 5)
    models.answers[FIRST.task] = f"{long}END"
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _ask(
            pilot, FIRST.task, lambda: bool(models.sent) and not the_app._active_task
        )
        await _answered(pilot, models, f"+ {SHORTER.task}")
        shown = _shown(pilot)
        assert "too long to send along" in shown
        assert "With the answer" not in shown
    assert models.sent[-1] == ("here", SHORTER.task, None)


@pytest.mark.parametrize("cloud", [False, True], ids=["here", "cloud"])
@pytest.mark.parametrize("command", ["/clear", "/new"])
async def test_ac201_clear_while_a_task_runs_starts_afresh(
    models: _Models, command: str, cloud: bool
) -> None:
    """T8."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        the_app._cloud = cloud
        await _ask(pilot, SLOW, lambda: len(models.sent) == 1)
        await _ask(pilot, command, lambda: SLOW not in screen_text(pilot.app))
        models.go_on.set()
        assert await until(pilot, lambda: the_app._active_task is None)
        prompt = the_app.query_one("#prompt")
        assert prompt.placeholder == tui_design().prompt_placeholder
        await _not_sent(pilot, models, f"+ {SHORTER.task}", NOTHING_YET)


@pytest.mark.parametrize("cloud", [False, True], ids=["here", "cloud"])
async def test_ac201_clear_while_the_files_are_read_starts_afresh(
    models: _Models, cloud: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T8, earlier: nothing is sent yet, and the task still belongs to what was cleared."""
    read_on, reading = threading.Event(), threading.Event()

    def slowly(task: str, chosen: object) -> tuple[tuple[()], dict[str, str]]:
        if task == FIRST.task:
            reading.set()
            read_on.wait(30)
        return (), {}

    monkeypatch.setattr(cli_tui, "files_of", slowly, raising=False)
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        the_app._cloud = cloud
        await _ask(pilot, FIRST.task, reading.is_set)
        await _ask(pilot, "/clear", lambda: FIRST.task not in screen_text(pilot.app))
        read_on.set()
        assert await until(
            pilot, lambda: bool(models.sent) and the_app._active_task is None
        )
        await _not_sent(pilot, models, f"+ {SHORTER.task}", NOTHING_YET)


async def test_ac201_the_next_person_sends_nothing_of_the_one_before(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T9: what was answered on this computer is not the account's, and can be followed."""
    person = ["one@example.test"]
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: person[0])
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        the_app._cloud = True
        await _answered(pilot, models, FIRST.task)
        person[0] = "two@example.test"
        await _not_sent(pilot, models, f"+ {SHORTER.task}", NOTHING_YET)
        the_app._cloud = False
        await _answered(pilot, models, SHORTER.task)
        person[0] = "three@example.test"
        the_app._cloud = True
        await _not_sent(pilot, models, "+ And now?", "does not go to OmniNode Cloud")
        the_app._cloud = False
        await _answered(pilot, models, "+ And here?")
    assert [along for _, _, along in models.sent] == [None, None, _after(SHORTER)]


@pytest.mark.parametrize(
    ("first", "second", "gave"),
    [
        (THEIRS, THEIRS, "models.example.test"),
        (THEIRS, THEIRS.replace("/api/v1", "/v2"), "models.example.test"),
        (OWN, OWN, "127.0.0.1:11434"),
        (OWN, THEIRS, ""),
        (THEIRS, OWN, ""),
        (THEIRS, None, ""),
        (None, None, ""),
    ],
)
async def test_ac201_a_run_is_told_who_gave_the_earlier_answers(
    models: _Models, first: str | None, second: str | None, gave: str
) -> None:
    """T14: nobody, once two of them did; a new task counts afresh."""
    models.at = {FIRST.task: first, SHORTER.task: second}
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "Is that right?")
        await _answered(pilot, models, FIRST.task)
        await _answered(pilot, models, f"+ {SHORTER.task}")
        await _answered(pilot, models, "+ And now?")
    assert models.sent[-1][2] == _after(FIRST, SHORTER, at=gave)


async def test_ac201_a_failed_follow_up_says_who_was_asked(models: _Models) -> None:
    """T16: a task that fails alone was given to every model, and nothing is added."""
    said = "A follow-up goes only to your own models"
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _ask(pilot, FAILS, lambda: len(models.sent) == 2)
        assert await until(pilot, lambda: the_app._active_task is None)
        await settle(pilot, 6)
        assert said not in _shown(pilot)
        await _ask(pilot, f"+ {FAILS}", lambda: said in _shown(pilot))
        assert "without +" in _shown(pilot)


async def test_ac201_a_follow_up_that_went_alone_could_go_to_every_model(
    models: _Models,
) -> None:
    """T16: the test before this one shows what is not said here."""
    models.answers[FIRST.task] = "word " * (tui_design().goes_along.most // 5) + "END"
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _ask(
            pilot, FIRST.task, lambda: bool(models.sent) and not the_app._active_task
        )
        await _ask(pilot, f"+ {FAILS}", lambda: len(models.sent) == 2)
        assert await until(pilot, lambda: the_app._active_task is None)
        await settle(pilot, 6)
        assert models.sent[-1] == ("here", FAILS, None)
        assert "too long to send along" in _shown(pilot)
        assert "did not run" in _shown(pilot) or "\u2717" in _shown(pilot)
        assert "A follow-up goes only to your own models" not in _shown(pilot)


async def test_ac201_a_follow_up_that_nobody_may_get_says_so(models: _Models) -> None:
    """T16: the run's own words name no model and no code, and what was typed stands in
    the prompt again, to send it without its +."""
    models.why = (
        f"Error: {STAYS}: their-model on byok-x did not give the answers before"
    )
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        await _ask(
            pilot, f"+ {FAILS}", lambda: "may get the earlier answer" in _shown(pilot)
        )
        shown = _shown(pilot)
        assert "without +" in shown
        assert STAYS not in shown
        assert "their-model" not in shown
        assert "A follow-up goes only to your own models" not in shown
        assert the_app.query_one("#prompt", Input).value == f"+ {FAILS}"


async def test_ac201_the_model_that_was_asked_is_named_and_marked(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T17."""

    def report(reason: str) -> str:
        payload = {
            "terminal_failure_reason": reason,
            "model_name": "their-model",
            "attempts": [{"model_id": "house-model:8b"}],
        }
        return json.dumps({"result": {"terminal_payload": payload}})

    marked: list[str] = []
    monkeypatch.setattr(
        HandlerModelSetup,
        "record_task_failure",
        lambda _self, _provider, model, *_, **__: marked.append(model),
    )
    the_app = _app(models, first="their-model")
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        models.report = report("no_rung_reachable")
        await _ask(pilot, f"+ {FAILS}", lambda: bool(marked))
        assert marked == ["house-model:8b"]
        assert await until(pilot, lambda: the_app._active_task is None)
        models.report = report("empty_response")
        await _ask(pilot, f"+ {FAILS}", lambda: "gave no answer" in _shown(pilot))
        assert "house-model:8b gave no answer" in _shown(pilot)


@pytest.mark.parametrize(
    ("typed", "why"),
    [
        (FAILS, "run: it is too long for your models. Shorten it"),
        (
            f"+ {FAILS}",
            "with the answers before it, it is too long for your models. Type it without",
        ),
    ],
)
@pytest.mark.parametrize("sent", [False, True])
@pytest.mark.parametrize("refused", [False, True])
async def test_ac201_a_task_too_long_for_every_model_can_be_changed(
    models: _Models, typed: str, why: str, sent: bool, refused: bool
) -> None:
    """T21: by the limit in the settings, or by the server's own (``refused``). As far as
    another model took it (``sent``), it is a failure like any other."""
    limit = {"http_status": 400} if refused else {"input_token_budget": 300}
    attempts: list[dict[str, object]] = [
        {"model_id": "house-model:8b", "failure_class": "context_too_large", **limit}
    ]
    if sent:
        attempts.append({"model_id": "their-model", "input_token_budget": None})
    payload = {"terminal_failure_reason": "every_rung_failed", "attempts": attempts}
    the_app = _app(models)
    async with the_app.run_test(size=(200, 40)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, FIRST.task)
        models.report = json.dumps({"result": {"terminal_payload": payload}})
        await _ask(pilot, typed, lambda: "did not run" in _shown(pilot))
        assert await until(pilot, lambda: the_app._active_task is None)
        await settle(pilot, 6)
        said = _shown(pilot)
        assert (why in said) is not sent
        assert ("every model failed" in said) is sent
        assert the_app.query_one("#prompt", Input).value == ("" if sent else typed)
        assert ("A follow-up goes only to" in said) is (sent and typed != FAILS)


@pytest.mark.parametrize(
    ("noted", "said"),
    [(LEFT_OUT, "too long to send along"), (FEWER, "the oldest of these answers")],
)
@pytest.mark.parametrize("fails", [False, True])
async def test_ac201_what_the_cloud_command_left_out_is_said(
    models: _Models, noted: str, said: str, fails: bool
) -> None:
    """T10, T18."""
    the_app = _app(models)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        the_app._cloud = True
        await _answered(pilot, models, FIRST.task)
        models.noted = f"submitted delegation w1\n{noted}\n"
        models.refused = models.noted if fails else ""
        await _ask(pilot, f"+ {SHORTER.task}", lambda: len(models.sent) == 2)
        assert await until(pilot, lambda: the_app._active_task is None)
        await settle(pilot, 6)
        assert said in _shown(pilot)
        assert (SHORTER.answer in _shown(pilot)) is not fails


@pytest.mark.parametrize("noted", ["", LEFT_OUT, FEWER])
async def test_ac202_a_task_the_cloud_finds_too_long_is_said_plainly(
    models: _Models, noted: str
) -> None:
    """T10, T19, T22: the command's own words name a contract; the reason and the fix
    are shown, and what was typed is there to be changed."""
    the_app = _app(models)
    long = f"Error: the prompt is 70000 characters and {TOO_LONG} 65536"
    models.refused = f"{noted}\n{long}"
    async with the_app.run_test(size=(120, 34)) as pilot:
        await settle(pilot, 6)
        the_app._cloud = True
        await _ask(pilot, FIRST.task, lambda: bool(models.sent))
        assert await until(pilot, lambda: the_app._active_task is None)
        await settle(pilot, 6)
        shown = _shown(pilot)
        assert "too long for OmniNode Cloud" in shown
        assert "65536" not in shown
        assert "too long to send along" not in shown
        assert "the oldest of these answers" not in shown
        assert the_app.query_one("#prompt", Input).value == FIRST.task
