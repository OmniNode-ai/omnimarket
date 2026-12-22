# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory hold of a cloud run's prompt between its request and its terminal.

OMN-27474 AC5. Measured on cloud dev 2026-12-22T15:41Z (run
c9feea41-83ad-4344-8a87-fa2d247cbe0a): ``prompt_text`` was null for every cloud
run while ``response_text`` was present, because the canonical terminal never
carries the prompt and must not (policy MD-42: the cloud never receives a local
prompt, and local terminals are forwarded unscrubbed). The prompt is only on
the run's ``delegation-request.v1`` command, so the writer keeps it here,
keyed by (tenant, run), until that tenant's terminal row is built.

Nothing is persisted: a restart, or a terminal that lands first, leaves
``prompt_text`` null, which reads as "Not recorded" and is never guessed.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Final

DEFAULT_MAX_ENTRIES: Final[int] = 10_000
DEFAULT_TTL_S: Final[float] = 3600.0


def _key(tenant: str, correlation_id: str) -> tuple[str, str]:
    return tenant.strip().lower(), correlation_id.strip().lower()


class CloudRunPromptStore:
    """Bounded, expiring map of (tenant, run) to prompt; oldest dropped first."""

    def __init__(
        self,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        ttl_s: float = DEFAULT_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_entries = max_entries
        self._ttl_s = ttl_s
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], tuple[float, str]] = OrderedDict()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def put(self, tenant: str, correlation_id: str, prompt: str) -> None:
        key = _key(tenant, correlation_id)
        with self._lock:
            self._entries.pop(key, None)
            self._entries[key] = (self._clock(), prompt)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def get(self, tenant: str, correlation_id: str) -> str | None:
        key = _key(tenant, correlation_id)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self._clock() - entry[0] > self._ttl_s:
                del self._entries[key]
                return None
            return entry[1]

    def discard(self, tenant: str, correlation_id: str) -> None:
        with self._lock:
            self._entries.pop(_key(tenant, correlation_id), None)


# One per process: the runtime host keeps its runner for the process, but the
# sync handler is built per delivery, so the hold lives here, not on either.
CLOUD_RUN_PROMPTS: Final[CloudRunPromptStore] = CloudRunPromptStore()


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def capture_request_prompt(
    data: dict[str, object], envelope_tenant: str | None
) -> None:
    """Keep a request's prompt when the request names a tenant (always on, operator decision 2026-12-23).

    A request with no tenant is ignored. The payload's own ``tenant_id`` wins;
    the producer's envelope tenant is the fallback.
    """
    tenant = _text(data.get("tenant_id")) or envelope_tenant
    correlation_id = _text(data.get("correlation_id"))
    prompt = data.get("prompt")
    if tenant is None or correlation_id is None:
        return
    if not isinstance(prompt, str) or not prompt.strip():
        return
    CLOUD_RUN_PROMPTS.put(tenant, correlation_id, prompt)


def held_prompt_for_terminal(row: dict[str, object]) -> str | None:
    """The prompt held for this terminal's (tenant, run), or None.

    Only a blank ``prompt_text`` is filled: a terminal that carries its own
    (the local path) keeps it.
    """
    existing = row.get("prompt_text")
    if isinstance(existing, str) and existing.strip():
        return None
    tenant = _text(row.get("tenant_id"))
    correlation_id = _text(row.get("correlation_id"))
    if tenant is None or correlation_id is None:
        return None
    return CLOUD_RUN_PROMPTS.get(tenant, correlation_id)
