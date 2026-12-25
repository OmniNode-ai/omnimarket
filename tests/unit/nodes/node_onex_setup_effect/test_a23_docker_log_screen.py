"""The Docker tab's "Last start log" screen (OMN-26620, Amendment 23).

Operator ruling 2026-12-07, "do docker in best way": the screen opens on onex's
own summary of the last start (each service's state, or the cause and its fix),
then shows docker's own output under its own heading, because a log screen is
where a person goes to read the log. The output is capped at its last lines,
with onex saying how many are shown.

Failure modes this file catches:
1. the screen opens on docker's text with no onex summary above it;
2. a known failure cause is missing from the screen, so its fix is not shown;
3. docker's own lines are dropped, so the log screen holds no log;
4. a long log is shown whole, or cut with no word that it was cut;
5. when docker printed nothing, onex's sentence is shown twice, or under a
   docker heading.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_stack import plain_start_lines
from omnimarket.nodes.node_onex_setup_effect.cli_tui import DockerLogScreen, _say

_STARTED_NOTE = "The stack started."

_RUNNING_LOG = "\n".join(
    [
        " Network onex_default  Created",
        " Container onex-postgres-1  Started",
        " Container onex-redpanda-1  Started",
        " Container onex-postgres-1  Running",
        " Container onex-redpanda-1  Running",
    ]
)

_PORT_LOG = "\n".join(
    [
        " Container onex-postgres-1  Starting",
        "Error response from daemon: driver failed programming external connectivity"
        " on endpoint onex-postgres-1: Bind for 0.0.0.0:5432 failed: port is already"
        " allocated",
    ]
)


def _body(log: str, note: str) -> str:
    return DockerLogScreen(log, note).body().plain


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def test_the_screen_opens_on_onexs_summary_before_dockers_lines() -> None:
    lines = _lines(_body(_RUNNING_LOG, _STARTED_NOTE))
    summary_at = lines.index(_say("docker_log_summary"))
    raw_at = lines.index(_say("docker_log_raw"))
    assert summary_at == 0
    assert summary_at < raw_at
    between = lines[summary_at + 1 : raw_at]
    # The summary is onex's own per-service lines, exactly as the Docker tab
    # says them, and none of docker's own words.
    assert between == plain_start_lines(_RUNNING_LOG, _STARTED_NOTE)
    assert len(between) == 2
    assert all("Container" not in line for line in between)


def test_a_known_cause_is_said_with_its_fix_above_the_log() -> None:
    text = _body(_PORT_LOG, "The stack did not start.")
    lines = _lines(text)
    raw_at = lines.index(_say("docker_log_raw"))
    port_line = next(
        i for i, line in enumerate(lines) if "Port 5432 is already in use" in line
    )
    assert port_line < raw_at


def test_dockers_own_lines_are_shown_under_their_heading() -> None:
    lines = _lines(_body(_PORT_LOG, "The stack did not start."))
    raw_at = lines.index(_say("docker_log_raw"))
    assert any("port is already allocated" in line for line in lines[raw_at + 1 :])


def test_a_long_log_shows_its_last_lines_and_says_so() -> None:
    log = "\n".join(f" step {n:04d}" for n in range(1, 501))
    text = _body(log, _STARTED_NOTE)
    assert "step 0500" in text
    assert "step 0301" in text
    assert "step 0300" not in text
    assert _say("docker_log_cut", shown=200, total=500) in text


def test_a_short_log_is_not_called_cut() -> None:
    text = _body(_RUNNING_LOG, _STARTED_NOTE)
    assert _say("docker_log_cut", shown=5, total=5) not in text
    assert "lines." not in text.split(_say("docker_log_raw"))[-1].splitlines()[0]


def test_with_no_docker_output_onexs_sentence_is_shown_once() -> None:
    note = "Docker is not running or not installed."
    text = _body(note, note)
    assert text.count(note) == 1
    assert _say("docker_log_raw") not in text


@pytest.mark.parametrize("log", ["", "   \n"])
def test_with_no_start_yet_the_screen_says_so(log: str) -> None:
    assert _say("docker_log_empty") in _body(log, "")
