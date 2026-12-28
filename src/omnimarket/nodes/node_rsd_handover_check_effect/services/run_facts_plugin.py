# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pytest plugin that records how far a run got and what each failure raised (OMN-28559).

The record file holds how many tests were collected (after deselection) and how many have a
result. Each failed test case carries, in its properties of the JUnit report, the class of what
was raised and the source line of the test file it passed through. It is copied into a scratch
folder and loaded with ``-p``, so it imports the standard library only.
"""

from __future__ import annotations

import json
import linecache
from pathlib import Path
from typing import Any

PROPERTY = "rsd_raised"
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


def pytest_runtest_makereport(item: Any, call: Any) -> None:
    if call.excinfo is None:
        return
    kind = call.excinfo.type
    lines = [
        linecache.getline(str(entry.path), entry.lineno + 1).strip()
        for entry in call.excinfo.traceback
        if str(entry.path) == str(item.path)
    ]
    raised = [f"{kind.__module__}.{kind.__qualname__}", lines[-1] if lines else ""]
    item.user_properties.append((PROPERTY, json.dumps(raised)))
