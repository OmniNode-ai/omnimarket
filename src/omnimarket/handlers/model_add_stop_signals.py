# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Stops that end an add or an update as Ctrl-C does, so its put-back runs (OMN-26620 AC52,
AC228)."""

from __future__ import annotations

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_STOP_SIGNALS = tuple(
    getattr(signal, name)
    for name in ("SIGINT", "SIGTERM", "SIGHUP")
    if hasattr(signal, name)
)


@contextmanager
def stops_put_back() -> Iterator[None]:
    """SIGTERM and SIGHUP end an add as Ctrl-C does, so its ``finally`` runs.

    OMN-26620 Amendment 23 fixer f10, item 3: an add stopped during its test (a
    ``timeout``, a closed terminal) kept the untested key. The first stop raises
    ``KeyboardInterrupt``; later ones are ignored until the old key is back.
    A signal that is ignored stays so: ``nohup`` asks for that.
    Only the main thread can take signals; elsewhere nothing changes.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(signum: int, frame: object) -> None:
        for each in _STOP_SIGNALS:
            signal.signal(each, signal.SIG_IGN)
        raise KeyboardInterrupt

    before = {each: signal.getsignal(each) for each in _STOP_SIGNALS}
    for each, handler in before.items():
        if handler is not signal.SIG_IGN:
            signal.signal(each, stop)
    try:
        yield
    finally:
        for each, handler in before.items():
            signal.signal(each, handler)
