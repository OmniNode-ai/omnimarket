# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime-ready probe's source: one GET of the /ready body of the runtime the overlay's variable names."""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Mapping


class HttpRuntimeReadySource:
    """Reads the /ready body over HTTP. A refused or timed-out connection and an unset address raise OSError.

    The runtime answers /ready with a 503 while it is not ready and still serves the body, so an
    HTTP error status is read for its body rather than refused.
    """

    def __init__(
        self,
        url_env: str,
        timeout_seconds: int,
        environ: Mapping[str, str],
    ) -> None:
        self._url_env = url_env
        self._timeout = timeout_seconds
        self._environ = environ

    def read(self) -> str:
        url = self._environ.get(self._url_env, "").strip()
        if not url:
            raise OSError(f"{self._url_env} is not set")
        if not url.startswith(("http://", "https://")):
            raise OSError(f"{self._url_env} is not an http address")
        try:
            with (
                urllib.request.urlopen(  # no-contract-check: adapter boundary; the one /ready GET behind the injected RuntimeReadySource protocol
                    url, timeout=self._timeout
                ) as response
            ):
                return str(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return str(exc.read().decode("utf-8", errors="replace"))
        except urllib.error.URLError as exc:
            raise OSError(f"{type(exc.reason).__name__}") from exc
