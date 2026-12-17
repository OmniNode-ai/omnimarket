# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: per-check single flight for probe-provenance delegation requests.

On 2026-12-12 from 20:10Z the automated delegation check sent 26 identical
requests a minute (against 1 to 13 an hour before), each holding a lab slot up
to 300 s, and real lane work queued behind them until it ended
``queue_budget_exhausted``. A request whose provenance is synthetic is a probe:
for one check (source surface, task type, prompt) it starts one run per minimum
interval, and only while no organic request is in flight. Organic requests are
never gated.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import yaml
from omnibase_core.models.delegation.wire import EnumDelegationTrafficClass
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)

PROBE_NOT_ADMITTED_PREFIX = "probe_not_admitted"
_DEFAULT_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"
_KEY = "probe_admission"
# OMN-27805: the workflow gateway forwards only prompt, task_type, source and max_tokens, so a
# gateway-delivered delegation check carries no provenance. Its own prompt template
# (gateway_checks.CHECK_PROMPT) is the one marker it does carry; the source value
# ("external-client") and the tenant principal are shared with organic traffic.
_GATEWAY_CHECK_PROMPT = re.compile(
    r"Reply with exactly the word: alive\. Automated [A-Za-z0-9]+ delegation check\."
)


class ModelProbeAdmissionVerdict(BaseModel):
    """Whether one probe request may start a run, and why not when it may not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admitted: bool
    reason: str | None = None


class ModelProbeAdmissionConfig(BaseModel):
    """Contract-declared minimum interval between runs of one probe check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_interval_seconds: int = Field(strict=True, ge=1)


def load_probe_admission_config(
    contract_path: Path = _DEFAULT_CONTRACT_PATH,
) -> ModelProbeAdmissionConfig:
    """Load the probe admission interval, refusing a contract that declares none."""
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get(_KEY), dict):
        raise ValueError(f"{contract_path} missing {_KEY} mapping")
    return ModelProbeAdmissionConfig.model_validate(raw[_KEY])


def is_probe(request: ModelDelegateSkillRequest) -> bool:
    """A probe is synthetic by typed provenance, or a gateway-delivered delegation check."""
    provenance = request.provenance
    if provenance is not None:
        return provenance.traffic_class is EnumDelegationTrafficClass.SYNTHETIC
    return _GATEWAY_CHECK_PROMPT.fullmatch(request.prompt) is not None


def probe_check_key(request: ModelDelegateSkillRequest) -> str:
    """One key per check: producer surface, task type and prompt digest."""
    provenance = request.provenance
    surface = provenance.source_surface if provenance is not None else None
    digest = hashlib.sha256(request.prompt.encode("utf-8")).hexdigest()[:16]
    return f"{surface}|{request.task_type}|{digest}"


class ProbeAdmission:
    """Admit at most one run per check per interval, and none behind lane work."""

    def __init__(
        self,
        min_interval_seconds: int | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._min_interval = (
            load_probe_admission_config().min_interval_seconds
            if min_interval_seconds is None
            else min_interval_seconds
        )
        self._clock = clock
        self._lock = threading.Lock()
        self._last_start: dict[str, float] = {}
        self._organic_in_flight = 0

    @contextmanager
    def organic_flight(self) -> Iterator[None]:
        """Mark one organic request as running for the span of the block."""
        with self._lock:
            self._organic_in_flight += 1
        try:
            yield
        finally:
            with self._lock:
                self._organic_in_flight -= 1

    def admit(self, request: ModelDelegateSkillRequest) -> ModelProbeAdmissionVerdict:
        if not is_probe(request):
            return ModelProbeAdmissionVerdict(admitted=True)
        key = probe_check_key(request)
        with self._lock:
            if self._organic_in_flight > 0:
                return ModelProbeAdmissionVerdict(
                    admitted=False, reason="organic_work_in_flight"
                )
            now = self._clock()
            last = self._last_start.get(key)
            if last is not None and now - last < self._min_interval:
                return ModelProbeAdmissionVerdict(
                    admitted=False, reason="check_ran_within_minimum_interval"
                )
            self._last_start[key] = now
            return ModelProbeAdmissionVerdict(admitted=True)


__all__ = [
    "PROBE_NOT_ADMITTED_PREFIX",
    "ProbeAdmission",
    "is_probe",
    "load_probe_admission_config",
    "probe_check_key",
]
