# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The kept requests of an installed build hold the project's text and no planted secret.

They were recorded from an installed ``onex delegation-hook`` in a made-up project, with a
model server on the same machine.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_KEPT = (
    Path(__file__).resolve().parents[3]
    / "contracts/evidence/OMN-28191/installed-hook-requests.json"
)
_APP_TEXT = "welcome to heron-7741"
_NOTE = "onex hid this line"
_REFUSAL = "secret file or folder refused"
_PLANTED = "Tr0ub4dor-"


def _problems(kept: str) -> list[str]:
    """What the kept requests fail to show; empty when they show all of it."""
    last = json.loads(kept)["requests"][-1]["messages"]
    read = [one["content"] for one in last if one["role"] == "tool"]
    shown = {
        "the text of app.py": any(_APP_TEXT in one for one in read),
        "a note for the password, beside the rest of settings.py": any(
            _NOTE in one and "delta-north" in one for one in read
        ),
        "a refusal for .env": any(_REFUSAL in one for one in read),
        "no planted value": _PLANTED not in kept
        and _PLANTED not in json.dumps(json.loads(kept), ensure_ascii=False),
    }
    return [what for what, holds in shown.items() if not holds]


def test_the_kept_requests_show_the_project_and_no_planted_secret() -> None:
    assert _problems(_KEPT.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("old", "new", "missed"),
    [
        (_APP_TEXT, "", "the text of app.py"),
        (_NOTE, "", "a note for the password, beside the rest of settings.py"),
        (_REFUSAL, "", "a refusal for .env"),
        ("delta-north", "", "a note for the password, beside the rest of settings.py"),
        (_NOTE, f"{_NOTE} {_PLANTED}1", "no planted value"),
        (_NOTE, f"{_NOTE} \\u0054{_PLANTED[1:]}1", "no planted value"),
    ],
    ids=[
        "no_text",
        "no_note",
        "no_refusal",
        "no_rest",
        "planted_value",
        "planted_value_written_otherwise",
    ],
)
def test_requests_that_do_not_show_it_are_noticed(
    old: str, new: str, missed: str
) -> None:
    assert _problems(_KEPT.read_text(encoding="utf-8").replace(old, new)) == [missed]
