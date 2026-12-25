# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25, AC167: the one way a customer onex CLI command fails.

Failure modes this catches:
1. The raw text (an exception's message, an errno, a path inside it, another program's output)
   reaches the shown line.
2. The raw text is lost instead of kept for support in ~/.onex/logs/onex.log, with the time and
   the command.
3. A secret in the raw text reaches the log file unredacted.
4. A log that cannot be written turns the plain failure into a crash.
5. A path under the home folder is shown with the person's home folder spelled out.
"""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from omnimarket.handlers import cli_failure
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

_RAW = "[Errno 13] Permission denied: '/srv/x/settings.json' token=fixture-value"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_fail_shows_only_the_onex_sentence(home: Path) -> None:
    with pytest.raises(click.ClickException) as raised:
        cli_failure.fail(
            "cli_failed_try_doctor", command="onex settings set", detail=_RAW
        )
    shown = raised.value.message
    assert shown == tui_design().words["cli_failed_try_doctor"]
    for raw in ("Errno", "Permission denied", "/srv/x", "fixture-value"):
        assert raw not in shown


def test_the_raw_text_is_logged_with_the_command_and_redacted(home: Path) -> None:
    with pytest.raises(click.ClickException):
        cli_failure.fail(
            "cli_failed_try_doctor", command="onex settings set", detail=_RAW
        )
    log = (home / ".onex" / "logs" / "onex.log").read_text(encoding="utf-8")
    assert "onex settings set" in log
    assert "Permission denied" in log
    assert "fixture-value" not in log


def test_a_log_that_cannot_be_written_still_fails_plainly(home: Path) -> None:
    (home / ".onex").write_text("a file where the folder should be", encoding="utf-8")
    with pytest.raises(click.ClickException) as raised:
        cli_failure.fail("cli_failed_try_doctor", command="onex plugins", detail=_RAW)
    assert raised.value.message == tui_design().words["cli_failed_try_doctor"]


def test_words_take_values(home: Path) -> None:
    sentence = cli_failure.say("cli_failed_read_file", file="~/.onex/config.yaml")
    assert "~/.onex/config.yaml" in sentence


def test_home_paths_are_shown_from_the_home_folder(home: Path) -> None:
    assert (
        cli_failure.shown_path(home / ".onex" / "config.yaml") == "~/.onex/config.yaml"
    )
    assert str(home) not in cli_failure.shown_path(home / ".onex" / "x")
    assert cli_failure.shown_path(Path("/srv/x/settings.json")) == "settings.json"
