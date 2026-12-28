# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex update`` (OMN-25070).

Amended 2026-12-08 (amendment 6, AC32): the installer's look. The installed
version, one bar, one closing line and the docs address; the package changes
and uv's own lines go to ~/.onex/install.log.

Amended 2026-12-24 (OMN-26620 AC228): the bar follows the real steps and names
them with the time. Ctrl-C stops the update, and the installed onex stays; so does the
end of the terminal, or of this program, unless nohup started it. While files arrive it
says how much is here, how fast it comes and how long it still takes (AC231).
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Iterator

import click
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.handlers.cli_failure import fail, log_detail, say
from omnimarket.handlers.design_colours import main_colour, terminal_colour
from omnimarket.handlers.load_in_words import (
    arrived,
    size_of,
    time_left,
    time_of,
)
from omnimarket.handlers.model_add_stop_signals import stops_put_back
from omnimarket.models.onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexUpdateRequest,
    ModelOnexUpdateStep,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    DOCS_URL,
    LOG_NAME,
    HandlerOnexUpdate,
    OnexUpdateRefusedError,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexDashboardAfterUpdate,
    ModelOnexUpdatePlan,
)

_BAR_WIDTH = 30
#: Beside the numbers of a load the bar is shorter in a narrow terminal: the longest of them,
#: "183 of 183 MB  ·  4.1 MB/s  ·  about 19 minutes left", fits into 80 columns.
_BAR_LEAST = 10
_NUMBERS_WIDTH = 52
#: The percentage, the blanks around it, and the last column, which stays empty.
_LABEL_WIDTH = 7


def _columns() -> int:
    return shutil.get_terminal_size().columns


def _term_is_dumb() -> bool:
    return os.environ.get("TERM", "").lower() == "dumb"


def _a_person_is_there() -> bool:
    """A terminal that can show a question: TERM=dumb cannot, so it counts as no
    terminal, the same as a stdin that is not one (OMN-25070 0.0.4, B2)."""
    if _term_is_dumb():
        return False
    return sys.stdin.isatty() and sys.stdout.isatty()


def _to_load(plan: ModelOnexUpdatePlan) -> str:
    """How much an update loads, and how long that takes where an earlier load has shown it.
    Empty where uv chooses the files."""
    if plan.exact is None:
        return ""
    rest = plan.exact.size - plan.here
    if rest <= 0:
        return say("update_all_here")
    said = say("update_size", size=size_of(rest))
    if plan.takes is not None:
        said += ", " + say("update_takes", time=time_of(plan.takes))
    return f"{said}."


def _beside(step: ModelOnexUpdateStep) -> Iterator[str]:
    """What can stand beside the bar, the longest first."""
    if step.everything:
        known = [arrived(step)]
        if step.speed == 0:
            known.append(say("update_still_short"))
        elif step.speed is not None:
            known.append(say("update_speed", size=size_of(step.speed)))
            if step.left is not None:
                known.append(time_left(step.left))
        while known:
            yield tui_design().drawing.wide_separator.join(known)
            known.pop()
    else:
        yield step.line


class ProgressBar:
    """The installer's bar: redrawn in place in a terminal, printed once at 100%
    anywhere else, and never moving backwards."""

    def __init__(self, *, numbers: bool = False) -> None:
        self._live = (
            sys.stdout.isatty() and not os.environ.get("CI") and not _term_is_dumb()
        )
        self._colour = self._live and not os.environ.get("NO_COLOR")
        self._full_colour = main_colour()
        self._empty_colour = terminal_colour("muted")
        encoding = (getattr(sys.stdout, "encoding", None) or "").lower()
        # A full cell and an empty one, read before the update replaces their file.
        cells = say("update_bar_colour" if self._colour else "update_bar_plain")
        self._full, self._empty = tuple(cells if "utf" in encoding else "#-")
        self._shown = -1
        self._waits = False
        self._width = _BAR_WIDTH
        if numbers:
            room = _columns() - _NUMBERS_WIDTH - _LABEL_WIDTH
            self._width = min(_BAR_WIDTH, max(_BAR_LEAST, room))

    def __call__(self, percent: int) -> None:
        """A percentage by itself, which only grows."""
        if percent > self._shown:
            self._draw(percent)

    def show(self, step: ModelOnexUpdateStep) -> None:
        """What an update does right now and for how long (OMN-26620 AC228)."""
        if step.note:  # above the bar, which is drawn again below it
            click.echo(f"\r\x1b[K{step.note}" if self._live else step.note)
        if not self._live and step.doing == say("update_step_waiting"):
            if not self._waits:  # once: without a terminal no bar shows it
                click.echo(f"{step.doing}.")
            self._waits = True
        # One line, or the next one would not be drawn over it.
        room = _columns() - self._width - _LABEL_WIDTH
        beside = next((x for x in _beside(step) if len(x) <= room), step.time)
        self._draw(max(self._shown, step.percent), f" {beside}\x1b[K")

    def _draw(self, percent: int, beside: str = "") -> None:
        self._shown = percent
        if not self._live:
            return
        filled = percent * self._width // 100
        done = self._full * filled
        rest = self._empty * (self._width - filled)
        if self._colour:
            done = click.style(done, fg=self._full_colour)
            rest = click.style(rest, fg=self._empty_colour)
            label = click.style(f"{percent:3d}%", fg=self._full_colour)
        else:
            label = f"{percent:3d}%"
        click.echo(f"\r{done}{rest} {label}{beside}", nl=False)

    def end(self, *, finished: bool) -> None:
        if self._live:
            if self._shown >= 0:
                click.echo("")
        elif finished:
            click.echo(f"{self._full * _BAR_WIDTH} 100%")


@click.command("update")
@click.option("--check", is_flag=True, help="Show the latest version and stop.")
@click.option("--to", "target", help="Update to this version instead of the latest.")
@click.option("--yes", "-y", is_flag=True, help="Do not ask before updating.")
@click.option("--index-url", hidden=True)
@click.option("--find-links", type=click.Path(exists=True), hidden=True)
def update_command(
    check: bool,
    target: str | None,
    yes: bool,
    index_url: str | None,
    find_links: str | None,
) -> None:
    """Update onex in place; your settings and login stay."""
    handler = HandlerOnexUpdate()
    request = ModelOnexUpdateRequest(
        index_url=index_url, find_links=find_links, target=target
    )
    try:
        plan = handler.plan(request)
        if plan.status is EnumOnexUpdateStatus.CURRENT:
            click.echo(f"Version {plan.installed} already installed")
            if not check:
                handler.remove_leftovers(loaded=target is None)
                _repair_delegation(handler)
            return
        click.echo(f"Installed version: onex {plan.installed}.")
        if plan.status is EnumOnexUpdateStatus.AHEAD:
            click.echo(
                f"onex {plan.installed} is newer than {plan.target}; nothing was changed."
            )
            if not check:
                handler.remove_leftovers(loaded=target is None)
            return
        if check:
            click.echo(f"Latest version:    onex {plan.target}.")
            click.echo("")
            click.echo("Run onex update to update.")
            return
        if first := handler.comes_first():
            click.echo(say("update_other_first", path=first, own=handler.launcher))
        if to_load := _to_load(plan):
            click.echo(to_load)
        click.echo("")
        if (
            not yes
            and _a_person_is_there()
            and not click.confirm(
                f"Update to onex {plan.target}?", default=True, prompt_suffix=" "
            )
        ):
            click.echo("Nothing was changed.")
            return
    except OnexUpdateRefusedError as error:
        log_detail("onex update", error.detail)
        raise click.ClickException(error.message) from error
    except ModelOnexError as error:
        fail("cli_failed_try_doctor", command="onex update", detail=error.message)
    click.echo(f"Updating onex to version: {plan.target}")
    bar = ProgressBar(numbers=plan.exact is not None)
    try:
        with stops_put_back():
            result = handler.apply(request, plan, progress=bar.show)
    except KeyboardInterrupt:
        bar.end(finished=False)
        click.echo(handler.stopped(plan), err=True)
        raise SystemExit(130) from None
    except OnexUpdateRefusedError as error:
        bar.end(finished=False)
        log_detail("onex update", error.detail)
        if not handler.uv_ran:
            raise click.ClickException(error.message) from error
        # uv's own lines are in install.log, so the failure points there (AC30, AC32).
        details = say("update_details_log", log=LOG_NAME)
        raise click.ClickException(f"{error.message}\n{details}") from error
    except ModelOnexError as error:
        bar.end(finished=False)
        fail("cli_failed_try_doctor", command="onex update", detail=error.message)
    bar.end(finished=True)
    click.echo("")
    click.echo(f"Updated to onex {plan.target}. Your settings and login stay.")
    if result.dashboard is EnumOnexDashboardAfterUpdate.RESTARTED:
        click.echo("Your dashboard was restarted on the new version.")
    elif result.dashboard is EnumOnexDashboardAfterUpdate.RESTART_FAILED:
        click.echo(
            "Your dashboard could not be restarted. Run `onex dashboard start`.",
            err=True,
        )
    click.echo(f"For what changed visit {DOCS_URL}")
    _repair_delegation(handler)


def _repair_delegation(handler: HandlerOnexUpdate) -> None:
    """Repair an older delegation setup, saying what ``delegation on`` said."""
    answer = handler.repair_delegation()
    if answer is None:
        return
    said = answer.get("restart_note" if answer.get("status") == "on" else "fix")
    if isinstance(said, str) and said:
        click.echo(said, err=answer.get("status") != "on")
