# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Loaded last by the process that model calls are copied from (OMN-26620 AC198).

macOS stops a copy of a process that has a second thread, and a copy cannot tell any
more whether there was one. So the process notes it here, once its code is loaded.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from typing import Final

__all__ = ["ONE_THREAD"]


def _one_thread() -> bool:
    if threading.active_count() > 1:
        return False
    if sys.platform != "darwin":
        return True
    # This also knows of a thread that a library started without Python.
    return not ctypes.CDLL(None).pthread_is_threaded_np()


#: Whether this process had only its first thread once all its code was loaded.
ONE_THREAD: Final[bool] = _one_thread()
