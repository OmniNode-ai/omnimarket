# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pytest plugin that records, per failed test, what was raised and on which line (OMN-28559).

It is copied into a scratch folder and loaded with ``-p`` into a fault run, so it imports the
standard library only. The record rides in the test case's properties of the JUnit report.
"""

from __future__ import annotations

import json
from typing import Any

PROPERTY = "rsd_failure"


def pytest_runtest_makereport(item: Any, call: Any) -> None:
    """Read the raw traceback, which no ``__tracebackhide__`` has filtered."""
    if call.when != "call" or call.excinfo is None:
        return
    kind = call.excinfo.type
    name = kind.__name__
    # Only the built-in class is an assert statement's own exception.
    if name == "AssertionError" and kind is not AssertionError:
        name = f"{kind.__module__}.{name}"
    last = call.excinfo.traceback[-1]
    record = {"error_type": name, "path": str(last.path), "line": last.lineno + 1}
    item.user_properties.append((PROPERTY, json.dumps(record)))
