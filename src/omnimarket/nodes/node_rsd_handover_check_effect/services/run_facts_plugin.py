# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pytest plugin that records how far a run got and what each failure raised (OMN-28559).

The record file holds how many tests were collected (after deselection) and how many have a
result. Each failed test case carries, in its properties of the JUnit report, the class of what
was raised and its place (the function and source statement of the test file and of the line
that raised, never a line number), and the chain of what caused it. It is copied into a scratch
folder and loaded with ``-p``, so it imports the standard library only.
"""

from __future__ import annotations

import json
import linecache
from pathlib import Path
from typing import Any

PROPERTY = "rsd_raised"
CAUSES_PROPERTY = "rsd_causes"
COUNT_FILE = "count.json"
_COUNT = {"collected": 0, "finished": 0}


def pytest_collection_finish(session: Any) -> None:
    _COUNT["collected"] = len(session.items)


def pytest_runtest_logfinish(nodeid: str, location: Any) -> None:
    _COUNT["finished"] += 1


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    # Beside this copy of the plugin: every run is given a folder of its own.
    Path(__file__).with_name(COUNT_FILE).write_text(
        json.dumps(_COUNT), encoding="utf-8"
    )


def _place(entry: Any) -> list[str]:
    """One frame as its function and its whole source statement, without line numbers."""
    statement = str(entry.statement)
    text = " ".join(line.strip() for line in statement.splitlines())
    if not text:
        text = linecache.getline(str(entry.path), entry.lineno + 1).strip()
    return [str(entry.name), text]


def _causes(error: BaseException) -> str:
    """The class and text of every exception behind the one that failed the test."""
    said: list[str] = []
    seen = {id(error)}
    while True:
        behind = error.__cause__
        if behind is None and not error.__suppress_context__:
            behind = error.__context__
        if behind is None or id(behind) in seen:
            return "\n".join(said)
        error = behind
        seen.add(id(error))
        try:
            text = str(error)
        except Exception as exc:
            text = f"<str raised {type(exc).__name__}>"
        kind = type(error)
        said.append(f"caused by {kind.__module__}.{kind.__qualname__}: {text}")


def pytest_runtest_makereport(item: Any, call: Any) -> None:
    if call.excinfo is None:
        return
    kind = call.excinfo.type
    entries = list(call.excinfo.traceback)
    in_test = [e for e in entries if str(e.path) == str(item.path)]
    places = [_place(e) for e in (*in_test[-1:], *entries[-1:])]
    raised = [f"{kind.__module__}.{kind.__qualname__}", places]
    item.user_properties.append((PROPERTY, json.dumps(raised)))
    causes = _causes(call.excinfo.value)
    if causes:
        item.user_properties.append((CAUSES_PROPERTY, causes))
