# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An updater for the tests of the onex TUI: the test says what it finds and when each step
comes, and nothing is loaded or installed. It has the signatures of HandlerOnexUpdate, and
waits, stops and switches where that one does (OMN-26620 AC232, AC233)."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.handlers.exact_parts import Part
from omnimarket.models.onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexUpdateRequest,
    ModelOnexUpdateStep,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    ModelOnexExactParts,
    ModelOnexUpdatePlan,
    ModelOnexUpdateResult,
)

OLD, NEW = "0.0.10", "0.0.11"
MB = 1_000_000
NEWS = (
    "Answers from your own models start sooner",
    "A follow-up keeps the files you added with @",
    "Three small fixes",
)


def listing(seconds: int = 0) -> ModelOnexUpdateStep:
    return ModelOnexUpdateStep(
        percent=0, doing="Reading the package list", seconds=seconds
    )


def loading(
    there: float,
    *,
    of: float = 33,
    seconds: int = 6,
    speed: float | None = 4.1,
    left: float | None = 9.0,
    note: str = "",
) -> ModelOnexUpdateStep:
    """Bytes that arrive, in megabytes, as the real update tells them."""
    return ModelOnexUpdateStep(
        percent=1 + int(93 * there / of),
        doing="Downloading",
        seconds=seconds,
        there=int(there * MB),
        everything=int(of * MB),
        speed=None if speed is None else speed * MB,
        left=left,
        note=note,
    )


def together(seconds: int = 9) -> ModelOnexUpdateStep:
    return ModelOnexUpdateStep(percent=95, doing="Installing", seconds=seconds)


def ready(seconds: int = 12) -> ModelOnexUpdateStep:
    return ModelOnexUpdateStep(
        percent=98, doing="Ready to switch", seconds=seconds, ready=True
    )


def by_uv(
    percent: int, doing: str, seconds: int, note: str = ""
) -> ModelOnexUpdateStep:
    """A step where uv loads the packages: no bytes and no time left are known."""
    return ModelOnexUpdateStep(percent=percent, doing=doing, seconds=seconds, note=note)


class Updater:
    """Stands in for HandlerOnexUpdate."""

    def __init__(self) -> None:
        self.status = EnumOnexUpdateStatus.UPDATE
        #: What plan or apply ends with instead, once each.
        self.refused: list[ModelOnexError] = []
        self.plans: list[ModelOnexUpdateRequest] = []
        #: How often only the newest version was read.
        self.looks = 0
        self.applied = 0
        #: How often the new onex took the place of the old one.
        self.switched = 0
        self.was_stopped = threading.Event()
        #: The test has ended: nothing waits on.
        self.over = threading.Event()
        #: Cleared, the package index does not answer until it is set.
        self.answers = threading.Event()
        self.answers.set()
        #: Whether plan had to wait for the index to its end.
        self.waited = False
        self.cleared = 0
        #: A task that runs with this onex in another window.
        self.other_task = False
        #: Another onex that a terminal starts when onex is typed.
        self.first: Path | None = None
        # What the plan holds.
        self.exact = True
        self.size = 33 * MB
        self.here = 0
        self.takes: float | None = 10.0
        self.news: tuple[str, ...] = NEWS
        self.released: datetime | None = datetime.now(UTC)
        #: The steps that are still to be told.
        self._told: queue.Queue[ModelOnexUpdateStep | Exception] = queue.Queue()
        #: What was loaded ahead, and what ended that.
        self.ahead: list[ModelOnexUpdatePlan] = []
        self.ahead_stopped = threading.Event()
        #: Cleared, the quiet load goes on until it is set.
        self.ahead_ends = threading.Event()
        self.ahead_ends.set()
        #: What the quiet load ends with instead, once each.
        self.ahead_refused: list[Exception] = []

    launcher = Path("/opt/you/.local/bin/onex")

    def comes_first(self) -> Path | None:
        return self.first

    def say(self, *steps: ModelOnexUpdateStep | Exception) -> None:
        """The next steps of the running update, or what it ends with."""
        for step in steps:
            self._told.put(step)

    def _read_the_index(self) -> None:
        if not self.answers.is_set():
            self.answers.wait(20)
            self.waited = True
        if self.refused:
            raise self.refused.pop(0)

    def newer(self, request: ModelOnexUpdateRequest) -> str:
        self.looks += 1
        self._read_the_index()
        return NEW if self.status is EnumOnexUpdateStatus.UPDATE else ""

    def plan(self, request: ModelOnexUpdateRequest) -> ModelOnexUpdatePlan:
        self.plans.append(request)
        self._read_the_index()
        if self.status is EnumOnexUpdateStatus.CURRENT:
            return ModelOnexUpdatePlan(status=self.status, installed=NEW, target=NEW)
        if self.status is EnumOnexUpdateStatus.AHEAD:
            return ModelOnexUpdatePlan(status=self.status, installed=NEW, target=OLD)
        part = Part("omnimarket", "1.0", "https://files.example.test/a", self.size, "0")
        exact = ModelOnexExactParts(
            parts=(part,), missing=(part,), from_installed=True, news=self.news
        )
        return ModelOnexUpdatePlan(
            status=self.status,
            installed=OLD,
            target=NEW,
            exact=exact if self.exact else None,
            released=self.released,
            here=self.here if self.exact else 0,
            takes=self.takes if self.exact else None,
        )

    def apply(
        self,
        request: ModelOnexUpdateRequest,
        plan: ModelOnexUpdatePlan,
        progress: Callable[[ModelOnexUpdateStep], None] | None = None,
        stop: threading.Event | None = None,
        go: threading.Event | None = None,
    ) -> ModelOnexUpdateResult:
        assert progress is not None
        assert stop is not None
        assert go is not None, "the new onex took its place without being asked"
        self.applied += 1

        def look() -> None:
            if self.over.is_set():
                raise ModelOnexError("the test has ended")
            if stop.is_set():
                self.was_stopped.set()
                raise ModelOnexError(
                    f"The update was stopped. onex {plan.installed} is still installed."
                )

        while True:
            look()
            try:
                told = self._told.get(timeout=0.02)
            except queue.Empty:
                continue
            if isinstance(told, Exception):
                raise told
            progress(told)
            if not told.ready:
                continue
            looks = 0
            while self.other_task or not go.is_set():
                look()
                time.sleep(0.02)
                looks += 1
                if looks % 10 == 0:  # the real one says it again, and its clock goes on
                    later = told.seconds + looks // 10
                    progress(told.model_copy(update={"seconds": later}))
            self.switched += 1
            progress(ModelOnexUpdateStep(percent=100, doing="", seconds=told.seconds))
            return ModelOnexUpdateResult(plan=plan, applied=True)

    def task_runs(self) -> bool:
        return self.other_task

    def load_ahead(
        self, plan: ModelOnexUpdatePlan, stop: threading.Event | None = None
    ) -> None:
        assert stop is not None
        assert plan.exact is not None, "there is no list of what to load"
        self.ahead.append(plan)
        if self.ahead_refused:
            raise self.ahead_refused.pop(0)
        while not (self.ahead_ends.is_set() or self.over.is_set()):
            if stop.wait(0.02):
                self.ahead_stopped.set()
                return

    def remove_leftovers(self, *, loaded: bool = False) -> None:
        assert loaded, "files that no update needs any more stay behind"
        self.cleared += 1


@pytest.fixture
def updater(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Updater]:
    made = Updater()
    monkeypatch.setattr(cli_tui, "_updater", lambda: made)
    monkeypatch.setenv("HOME", str(tmp_path))
    yield made
    made.over.set()
    made.answers.set()
