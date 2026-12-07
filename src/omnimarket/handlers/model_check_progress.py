# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check that runs in a thread and says "still checking" while it does (OMN-26620 A23)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


def while_checking(
    work: Callable[[], Any], echo: Callable[[str], None], seconds: float
) -> Any:
    """``work()`` in a thread; "still checking…" every seconds."""
    done = threading.Event()
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = work()
        except BaseException as error:  # handed back to the caller below
            outcome["error"] = error
        finally:
            done.set()

    threading.Thread(target=run, daemon=True, name="model-check").start()
    while not done.wait(seconds):
        echo("still checking\u2026")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]
