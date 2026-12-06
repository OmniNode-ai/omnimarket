# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 integration (f35): the re-check of the screen-review fixes.

Orchestrator decisions 2026-12-06 after the independent re-check of f31's work.

Failure modes:
  I1a  a failed Docker start shows Docker's own text ("Bind for", "Error
       response from daemon") on the Docker page or in its toast.
  I1b  a failed start with a cause onex knows (a port in use, a full disk, no
       internet, a download limit, an image it cannot find, an old copy in the
       way) does not say that cause and its fix in one plain line.
  I1c  "did not start" is shown when the cause is known, or is missing when it
       is not.
  I2a  a real onex CLI command typed in the TUI is called unknown instead of an
       onex CLI command to run in a terminal, or loses the words after the first.
  I2b  a word that is no command at all is called an onex CLI command.
  I3   Settings' values start in different columns in different panels.
  I4   a two-cell icon (Delegation's) pushes its command out of the column the
       other commands start in, in /help or in the / list.
  I5   a Settings value is cut ("…") or loses its end at 80x24 or 120x40.
  I6   the Last 7 days chart stays drawn for the width it had before the
       layout settled, so its right days are cut or a gap is left beside it
       (seen once in the final run, Sat counted 3 bars).
"""

from __future__ import annotations

import json
import re

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_stack
from omnimarket.nodes.node_onex_setup_effect.cli_stack import plain_start_lines
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    panels,
    replies,
    screen_lines,
    settle,
    start,
    text_in,
    usage,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZES = [(80, 24), (120, 40)]
#: Docker's own words, which never reach the person.
_DOCKER_RAW = re.compile(
    r"Error response|daemon|Bind for|allocated|Container |onex-self-hosted|"
    r"manifest|toomanyrequests|TLS|no space left|Conflict\.|errno",
    re.IGNORECASE,
)

_PORT = (
    " Network onex-self-hosted_default  Created\n"
    " Container onex-self-hosted-postgres-1  Error\n"
    "Error response from daemon: driver failed programming external connectivity "
    "on endpoint onex-self-hosted-postgres-1 (3f9c0a): Bind for 0.0.0.0:5432 "
    "failed: port is already allocated\n"
)
_CAUSES = {
    "port": (
        _PORT,
        "Port 5432 is already in use. Stop the program using it, then start again.",
    ),
    "port-listen": (
        "Error response from daemon: Ports are not available: exposing port TCP "
        "0.0.0.0:19092 -> 0.0.0.0:0: listen tcp 0.0.0.0:19092: bind: address already in use\n",
        "Port 19092 is already in use. Stop the program using it, then start again.",
    ),
    "disk": (
        " Container onex-self-hosted-redpanda-1  Error\n"
        "Error response from daemon: write /var/lib/docker/tmp/x: no space left on device\n",
        "Your disk is full. Free some space, then start again.",
    ),
    "network": (
        'Error response from daemon: Get "https://registry-1.docker.io/v2/": '
        "net/http: TLS handshake timeout\n",
        "Docker could not download the stack. Check your internet connection, then start again.",
    ),
    "limit": (
        "Error response from daemon: toomanyrequests: You have reached your pull rate limit.\n",
        "Docker Hub is limiting downloads. Wait a few minutes, then start again.",
    ),
    "image": (
        "Error response from daemon: manifest for redpandadata/redpanda:v0 not found: "
        "manifest unknown\n",
        "Part of the stack could not be downloaded. Run onex update, then start again.",
    ),
    "conflict": (
        "Error response from daemon: Conflict. The container name "
        '"/onex-self-hosted-postgres-1" is already in use by container "ab12".\n',
        "An old copy of the stack is in the way. Stop the stack, then start again.",
    ),
}
_UNKNOWN = (
    " Container onex-self-hosted-postgres-1  Error\n"
    "Error response from daemon: something docker never said before\n"
)
_FAILED = tui_design().docker.failed


@pytest.mark.parametrize("cause", sorted(_CAUSES))
def test_i1_a_known_cause_is_one_plain_line(cause: str) -> None:
    """I1a, I1b."""
    raw, said = _CAUSES[cause]
    lines = plain_start_lines(raw, _FAILED)
    assert lines == [said], lines
    assert not _DOCKER_RAW.search(" ".join(lines)), lines


def test_i1_an_unknown_cause_says_did_not_start_and_nothing_of_docker() -> None:
    """I1a, I1c."""
    lines = plain_start_lines(_UNKNOWN, _FAILED)
    assert [line.split() for line in lines] == [["Database", "did", "not", "start"]]
    assert not _DOCKER_RAW.search(" ".join(lines)), lines


def test_i1_an_unknown_cause_with_no_service_line_says_onex_words() -> None:
    """I1a: Docker's text alone is never shown; onex's own sentence is."""
    lines = plain_start_lines("Error response from daemon: who knows\n", _FAILED)
    assert lines == [_FAILED], lines


def test_i1_a_known_cause_never_says_did_not_start() -> None:
    """I1c."""
    lines = plain_start_lines(_PORT, _FAILED)
    assert "did not start" not in " ".join(lines), lines


async def test_i1_the_docker_page_and_toast_say_the_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I1a, I1b through a real start that fails."""

    async def failed_start() -> tuple[int, str, str]:
        return 1, _PORT, ""

    monkeypatch.setattr(cli_stack, "start_stack", failed_start)
    stack = {"stack": [{"name": "postgres", "state": "exited"}]}
    made = app(
        Backend(by_command={**replies(), ("stack", "status"): json.dumps(stack)})
    )
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await made.docker_start()
        await settle(pilot, 4)
        said = " ".join(str(n.message) for n in made._notifications)
        await command(pilot, "docker")
        await settle(pilot, 12)
        page = text_in(made, panels(made)["Self-hosted stack"])
    flat = " ".join(page.replace("│", " ").split())
    assert (
        "Port 5432 is already in use. Stop the program using it, then start again."
        in flat
    ), page
    assert not _DOCKER_RAW.search(flat), page
    assert "Port 5432 is already in use" in said, said
    assert not _DOCKER_RAW.search(said), said


@pytest.mark.parametrize("size", _SIZES)
async def test_i1_the_cause_is_said_once_on_the_page(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """I1d (screen check): pressing s on a failed start says the cause once,
    not as the start's outcome and again as the last start."""

    async def failed_start() -> tuple[int, str, str]:
        return 1, _PORT, ""

    monkeypatch.setattr(cli_stack, "start_stack", failed_start)
    stack = {"stack": [{"name": "postgres", "state": "exited"}]}
    made = app(
        Backend(by_command={**replies(), ("stack", "status"): json.dumps(stack)})
    )
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 8)
        await pilot.press("s")
        await settle(pilot, 20)
        page = text_in(made, panels(made)["Self-hosted stack"])
        await pilot.press("r")
        await settle(pilot, 20)
        again = text_in(made, panels(made)["Self-hosted stack"])
    for shown in (page, again):
        flat = " ".join(shown.replace("│", " ").split())
        assert flat.count("Port 5432 is already in use") == 1, shown


# --- I2: commands the TUI does not run ------------------------------------------


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        (
            "models list",
            "That is an onex CLI command: run onex models list in a terminal.",
        ),
        ("nosuchthing", "No command called /nosuchthing. Type / to see the list."),
    ],
)
async def test_i2_the_answer_is_on_screen_at_80x24(typed: str, said: str) -> None:
    """I2c (screen check): the welcome keeps no answer out of sight."""
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, typed)
        shown = " ".join("\n".join(screen_lines(made)).split())
    assert said in shown, shown


@pytest.mark.parametrize("typed", ["models list", "models"])
async def test_i2_a_real_cli_command_is_sent_to_the_terminal(typed: str) -> None:
    """I2a: the full command, as before the screen review."""
    made = app()
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await command(pilot, typed)
        shown = " ".join("\n".join(screen_lines(made)).split())
    assert f"That is an onex CLI command: run onex {typed} in a terminal." in shown, (
        shown
    )
    assert "No command called" not in shown, shown


async def test_i2_a_word_that_is_no_command_is_unknown() -> None:
    """I2b."""
    made = app()
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await command(pilot, "nosuchthing")
        shown = " ".join("\n".join(screen_lines(made)).split())
    assert "No command called /nosuchthing. Type / to see the list." in shown, shown
    assert "onex CLI command" not in shown, shown


# --- I3, I5: Settings ------------------------------------------------------------

_ROW = re.compile(r"^(Theme|Notifications|Motion|Dashboard|Environment)(\s+)(\S.*)$")
_LONG = {
    "account": "sample.person.with.a.long.name@example.test",
    "environment": "prod",
    "environment_label": "OmniNode Cloud",
    "dashboard": "https://dash.omninode.ai",
    "environments": ["dev", "prod"],
}


async def _settings(size: tuple[int, int]) -> dict[str, str]:
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await settle(pilot, 12)
        return {
            title: "\n".join(
                line.strip().strip("│").strip()
                for line in text_in(made, widget).splitlines()
            )
            for title, widget in panels(made).items()
        }


@pytest.fixture
def long_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "settings_view", lambda _env, _say: dict(_LONG))


@pytest.mark.parametrize("size", _SIZES)
async def test_i3_settings_values_share_one_column_in_every_panel(
    size: tuple[int, int], long_values: None
) -> None:
    """I3."""
    both = await _settings(size)
    starts = {
        (title, m.group(1)): m.start(3)
        for title in ("Account", "Look")
        for m in map(_ROW.match, both[title].splitlines())
        if m
    }
    assert {name for _, name in starts} >= {
        "Theme",
        "Notifications",
        "Motion",
        "Dashboard",
        "Environment",
    }, both
    assert len(set(starts.values())) == 1, (starts, both)


@pytest.mark.parametrize("size", _SIZES)
async def test_i5_no_settings_value_is_cut(
    size: tuple[int, int], long_values: None
) -> None:
    """I5: every value is whole, nothing ends in an ellipsis."""
    both = await _settings(size)
    shown = "\n".join(both.values())
    assert "…" not in shown, shown
    flat = " ".join(shown.split())
    for value in (
        _LONG["account"],
        _LONG["dashboard"],
        "prod (OmniNode Cloud)",
    ):
        assert value in flat or value in shown.replace("\n", ""), (value, shown)


# --- I4: icons --------------------------------------------------------------------


@pytest.mark.parametrize("size", _SIZES)
@pytest.mark.parametrize("where", ["help", "palette"])
async def test_i4_every_command_starts_in_one_column(
    size: tuple[int, int], where: str
) -> None:
    """I4: the two-cell Delegation icon included."""
    from rich.cells import cell_len

    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        if where == "help":
            await command(pilot, "help")
        else:
            await pilot.press("slash")
            await settle(pilot, 6)
        lines = screen_lines(made)
    names = ("/config", "/model", "/delegation", "/dashboard", "/docker", "/doctor")
    columns = {}
    for line in lines:
        for name in names:
            found = re.search(rf"(?<![\w/]){re.escape(name)}\b", line)
            if found and name not in columns and line[: found.start()].strip():
                columns[name] = cell_len(line[: found.start()])
    assert {"/config", "/delegation"} <= set(columns), "\n".join(lines)
    assert len(set(columns.values())) == 1, (columns, "\n".join(lines))


@pytest.mark.parametrize("width", ["60%", "100%"])
async def test_i6_the_week_chart_is_drawn_for_its_own_width(width: str) -> None:
    """I6: when the chart's width changes after it was drawn, it is drawn again
    for the new width, so every day is on screen and the chart ends where its
    panel does."""
    shown = usage()
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        chart = the_app.screen.query_one("#week-chart")
        chart.styles.width = "40%"
        await settle(pilot)
        chart.styles.width = width
        await settle(pilot)
        room = chart.content_size.width
        said = text_in(the_app, chart)
    days = [f"{day.day:%a}" for day in shown.days]
    labels = next((line for line in said.splitlines() if "Sat" in line), "")
    assert all(day in labels for day in days), said
    slot = room // len(days)
    # The last day's label sits in the middle of the last slot of this width.
    assert abs(labels.rindex(days[-1]) - (slot * 6 + slot // 2)) <= 2, (room, said)
