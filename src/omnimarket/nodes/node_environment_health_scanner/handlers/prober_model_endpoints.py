"""Model inference endpoint prober.

For every LLM_*_URL env var, check GET /v1/models returns HTTP 200 with at least one model.
"""

from __future__ import annotations

import os
import re

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_environment_health_scanner.handlers.handler_environment_health_scanner import (
    EnumHealthFindingSeverity,
    EnumSubsystem,
    ModelHealthFinding,
    ModelSubsystemResult,
    aggregate_status,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.transport import (
    probe_served_models,
)
from omnimarket.nodes.node_platform_readiness.handlers.handler_platform_readiness import (
    EnumReadinessStatus,
)

_LLM_URL_PATTERN = re.compile(r"^LLM_.+_URL$")
_DEFAULT_TIMEOUT = 5.0


class ModelEndpointSpec(BaseModel):
    """Spec for a single model inference endpoint to probe."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    env_var: str
    url: str


def probe_model_endpoints(
    specs: list[ModelEndpointSpec] | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT,
) -> ModelSubsystemResult:
    findings: list[ModelHealthFinding] = []

    if specs is None:
        specs = _collect_specs_from_env()

    for spec in specs:
        models_url = spec.url.rstrip("/") + "/v1/models"
        # The delegation call node reads the list; None covers no reply, a
        # non-2xx reply, a body with no list and an empty list.
        if probe_served_models(spec.url, timeout_seconds=timeout_seconds) is None:
            findings.append(
                ModelHealthFinding(
                    subsystem=EnumSubsystem.MODEL_ENDPOINTS,
                    severity=EnumHealthFindingSeverity.FAIL,
                    subject=spec.env_var,
                    message=f"Endpoint {spec.env_var} ({models_url}) listed no models",
                    evidence=f"GET {models_url}",
                )
            )

    status = aggregate_status(findings) if findings else EnumReadinessStatus.PASS
    return ModelSubsystemResult(
        subsystem=EnumSubsystem.MODEL_ENDPOINTS,
        status=status,
        check_count=len(specs),
        valid_zero=True,
        findings=findings,
        evidence_source="GET /v1/models per LLM_*_URL env var",
    )


def _collect_specs_from_env() -> list[ModelEndpointSpec]:
    specs = []
    for key, val in os.environ.items():
        if _LLM_URL_PATTERN.match(key) and val.startswith("http"):
            specs.append(ModelEndpointSpec(env_var=key, url=val))
    return specs
