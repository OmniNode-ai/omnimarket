# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory hold of a cloud run's prompt between its request and its terminal.

OMN-27474 AC5. Measured on cloud dev 2026-12-22T15:41Z (run
c9feea41-83ad-4344-8a87-fa2d247cbe0a): ``prompt_text`` was null for every cloud
run while ``response_text`` was present, because the canonical terminal never
carries the prompt and must not (policy MD-42: the cloud never receives a local
prompt, and local terminals are forwarded unscrubbed). The prompt is only on
the run's ``delegation-request.v1`` command, so the writer keeps it here,
keyed by (tenant, run), until that tenant's terminal row is built. Always on
(operator decision 2026-12-23).

The tenant in the key is the one the writer stamps rows with: the async writer
resolves both the request's and the terminal's tenant through its own registry
resolver (``HandlerCloudRunPrompt._hold_tenant``), so a slug on one side and the canonical UUID on the
other still match (review of omnimarket#8521).

Nothing is persisted, and the hold is per process: a restart, a terminal that
lands first, or a terminal consumed by another writer replica leaves
``prompt_text`` null, which reads as "Not recorded" and is never guessed. The
deployed delegation writer runs one replica today (2026-12-23).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Final

from omnimarket.models.model_projection_request_noop import ModelRequestNoopFacts

DEFAULT_MAX_ENTRIES: Final[int] = 10_000
DEFAULT_MAX_CHARS: Final[int] = 32_000_000
DEFAULT_TTL_S: Final[float] = 3600.0

_LOG = logging.getLogger(__name__)


def _key(tenant: str, correlation_id: str) -> tuple[str, str]:
    return tenant.strip().lower(), correlation_id.strip().lower()


class CloudRunPromptStore:
    """Bounded, expiring map of (tenant, run) to prompt; oldest dropped first.

    Bounded by entry count and by the total characters held, so a few very
    large prompts cannot hold unbounded memory; a prompt larger than the whole
    budget is not held at all (its run keeps no prompt, never a cut one).
    """

    def __init__(
        self,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        ttl_s: float = DEFAULT_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> None:
        self._max_entries = max_entries
        self._max_chars = max_chars
        self._ttl_s = ttl_s
        self._clock = clock
        self._lock = threading.Lock()
        self._chars = 0
        self._entries: OrderedDict[tuple[str, str], tuple[float, str]] = OrderedDict()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._chars = 0

    def _drop(self, key: tuple[str, str]) -> None:
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._chars -= len(entry[1])

    def put(self, tenant: str, correlation_id: str, prompt: str) -> bool:
        """Hold the prompt and say whether it is held once the bounds are applied."""
        key = _key(tenant, correlation_id)
        with self._lock:
            self._drop(key)
            if len(prompt) > self._max_chars:
                return False
            now = self._clock()
            while self._entries:
                oldest_key, (held_at, _) = next(iter(self._entries.items()))
                if now - held_at <= self._ttl_s:
                    break
                self._drop(oldest_key)
            self._entries[key] = (now, prompt)
            self._chars += len(prompt)
            while (
                len(self._entries) > self._max_entries or self._chars > self._max_chars
            ):
                self._drop(next(iter(self._entries)))
            return key in self._entries

    def get(self, tenant: str, correlation_id: str) -> str | None:
        key = _key(tenant, correlation_id)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self._clock() - entry[0] > self._ttl_s:
                self._drop(key)
                return None
            return entry[1]

    def discard(self, tenant: str, correlation_id: str) -> None:
        with self._lock:
            self._drop(_key(tenant, correlation_id))


# One per process: the runtime host keeps its runner for the process, but the
# sync handler is built per delivery, so the hold lives here, not on either.
CLOUD_RUN_PROMPTS: Final[CloudRunPromptStore] = CloudRunPromptStore()


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def request_tenant(data: dict[str, object], envelope_tenant: str | None) -> str | None:
    """The request's own ``tenant_id``; the producer's envelope tenant is the fallback."""
    return _text(data.get("tenant_id")) or _text(envelope_tenant)


def capture_request_prompt(
    data: dict[str, object], tenant: str | None
) -> ModelRequestNoopFacts:
    """Hold a request's prompt under ``tenant``; a request with no tenant is ignored.

    Returns what was found of the request and whether its prompt is now held.
    """
    correlation_id = _text(data.get("correlation_id"))
    prompt: Any = data.get("prompt")
    if _text(prompt) is None:
        prompt = None
    held = False
    if tenant is not None and correlation_id is not None and prompt is not None:
        held = CLOUD_RUN_PROMPTS.put(tenant, correlation_id, prompt)
    return ModelRequestNoopFacts(
        is_request=True,
        projected=False,
        has_tenant=tenant is not None,
        has_run_id=correlation_id is not None,
        has_prompt=prompt is not None,
        held=held,
    )


def held_prompt_for_terminal(row: dict[str, object], *tenants: object) -> str | None:
    """The prompt held for this terminal's run under any of ``tenants``, or None.

    Only a blank ``prompt_text`` is filled: a terminal that carries its own
    (the local path) keeps it.
    """
    existing = row.get("prompt_text")
    if isinstance(existing, str) and existing.strip():
        return None
    correlation_id = _text(row.get("correlation_id"))
    if correlation_id is None:
        return None
    for tenant in dict.fromkeys(t for t in map(_text, tenants) if t is not None):
        prompt = CLOUD_RUN_PROMPTS.get(tenant, correlation_id)
        if prompt is not None:
            return prompt
    _LOG.info("cloud run %s: no held prompt for its tenant", correlation_id)
    return None


def discard_held_prompt(row: dict[str, object], *tenants: object) -> None:
    """Drop the run's held prompt under each of ``tenants`` once its row is written."""
    correlation_id = _text(row.get("correlation_id"))
    if correlation_id is None:
        return
    for tenant in {t for t in map(_text, tenants) if t is not None}:
        CLOUD_RUN_PROMPTS.discard(tenant, correlation_id)
