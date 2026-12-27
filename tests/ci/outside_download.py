# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one way a test downloads a file of another repository (OMN-21901).

A short outage of the outside file host must fail no test, so every test reads
such a file through :func:`download_outside_file`. A test file that downloads
from the raw file host on its own is refused by
``tests/ci/test_outside_downloads_share_one_retry.py``.
"""

from __future__ import annotations

import ssl
import time
import urllib.request
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError

#: The waits before each further try of one download: eight, growing.
DOWNLOAD_WAITS_S = (1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0)
#: The answers of a file host that is briefly unable to serve.
TRANSIENT_DOWNLOAD_CODES = frozenset({429, 500, 502, 503, 504})


def download_outside_file(url: str) -> bytes:
    """One outside file, tried again past a short outage of the file host.

    A passing answer (``TRANSIENT_DOWNLOAD_CODES``) or a lost connection is tried
    again after each wait in ``DOWNLOAD_WAITS_S``. Every other failure, and the
    last one, is raised as it came, with a note naming the address.
    """
    waits = iter(DOWNLOAD_WAITS_S)
    while True:
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                body: bytes = response.read()
                return body
        except (OSError, IncompleteRead) as exc:
            wait = next(waits, None) if _is_transient_failure(exc) else None
            if wait is None:
                exc.add_note(f"download address: {url}")
                raise
            time.sleep(wait)


def _is_transient_failure(exc: BaseException) -> bool:
    """Whether another request may be answered where this one was not."""
    if isinstance(exc, HTTPError):
        return exc.code in TRANSIENT_DOWNLOAD_CODES
    cause = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(
        cause, (ConnectionError, TimeoutError, IncompleteRead, ssl.SSLEOFError)
    )
