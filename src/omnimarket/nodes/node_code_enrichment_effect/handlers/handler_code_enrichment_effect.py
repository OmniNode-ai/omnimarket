# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Handler for LLM-based code entity enrichment.

Re-implements omniintelligence dispatch_handler_code_enrichment (deleted in PR #568)
as a proper omnimarket EFFECT node handler with contract-driven model routing.

Design invariants (from recovered source + OMN-5664 contract):
  - Primary LLM endpoint from LLM_CODER_URL env var — fail-fast if unset.
  - Fallback to LLM_FALLBACK_URL if primary returns a connection error.
  - Low confidence (<0.7, configurable via CODE_ENRICHMENT_CONFIDENCE_THRESHOLD)
    → classification stored as "other" (Invariant S5 — don't force an archetype label).
  - LLM failure is non-fatal: entity stays unenriched, retried on next run.
  - enrichment_version from CODE_ENRICHMENT_VERSION env var (default "1.0.0").
  - No hardcoded IPs, no hardcoded model IDs, no hardcoded topic literals.
  - correlation_id required on input and output.

[OMN-5657, OMN-5664]
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.nodes.contract_topics import contract_topic
from omnimarket.nodes.node_code_enrichment_effect.models.model_code_enrichment_request import (
    ModelCodeEnrichmentRequest,
)
from omnimarket.nodes.node_code_enrichment_effect.models.model_code_enrichment_result import (
    ModelCodeEnrichmentResult,
)
from omnimarket.nodes.node_llm_delegation_call_effect import HandlerLlmDelegationCall
from omnimarket.protocols.protocol_code_entity_repository import (
    ProtocolCodeEntityRepository,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

logger = logging.getLogger(__name__)

_PACKAGE = "omnimarket.nodes.node_code_enrichment_effect"

# Topic bindings from contract.yaml event_bus
_CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"
TOPIC_CODE_ENTITIES_EXTRACTED: str = contract_topic(
    _CONTRACT, "subscribe_topics", "code-entities-extracted.v1"
)
TOPIC_CODE_ENRICHED: str = contract_topic(
    _CONTRACT, "publish_topics", "code-enriched.v1"
)

DEFAULT_ENRICHMENT_BATCH_SIZE = 25
DEFAULT_CONFIDENCE_THRESHOLD = 0.7
DEFAULT_ENRICHMENT_VERSION = "1.0.0"

ENRICHMENT_CLASSIFICATIONS: list[str] = [
    "factory",
    "handler",
    "adapter",
    "model",
    "protocol",
    "utility",
    "effect",
    "compute",
    "orchestrator",
    "reducer",
    "repository",
    "middleware",
]

PROMPT_TEMPLATE: str = (
    "Given this Python class:\n"
    "Name: {entity_name}\n"
    "Base classes: {bases}\n"
    "Methods: {methods}\n"
    "Docstring: {docstring}\n\n"
    "1. Classify it as one of: {classifications}\n"
    "2. Write a 1-sentence description of what it does.\n"
    "3. What architectural pattern does it follow?\n\n"
    'If none fit confidently, use "other".\n'
    'Respond as JSON: {{"classification": "...", "confidence": 0.0-1.0, "description": "...", "pattern": "..."}}'
)


class HandlerCodeEnrichmentEffect:
    """EFFECT handler — enriches code entities with LLM classification and description.

    Container-driven DI (OMN-15229, following the OMN-13603 precedent in
    ``handler_ticket_query``): the constructor takes only the injectable
    ``container`` so the boot resolver
    (``tests/test_handler_routing_boot_resolvable.py`` / OMN-13551) can build
    this handler from known-injectable params alone. The
    ``ProtocolCodeEntityRepository`` (canonical declaration in
    ``omnimarket.protocols.protocol_code_entity_repository`` since OMN-15230,
    which merged this module's copy with the identically-named embedding-side
    copy) is resolved from the container at the effect boundary *inside*
    ``handle()`` — never at construction — and resolution failure is loud, never
    a silent empty result.

    ``handle()`` keeps the canonical definition-B shape: a single typed
    ``ModelCodeEnrichmentRequest`` payload in, ``ModelCodeEnrichmentResult``
    out — no envelope, no coercion; the runtime wraps.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _resolve_repository(self) -> ProtocolCodeEntityRepository:
        """Resolve ProtocolCodeEntityRepository from the container.

        Called at the effect boundary. Fails loud when no provider is
        registered: an enrichment EFFECT with no repository cannot do its job,
        so the caller must see the wiring gap rather than a zero-count result.
        """
        # NOTE(OMN-13603): mypy false-positive — a Protocol is the canonical DI
        # key for get_service; it is never instantiated here.
        return self._container.get_service(
            ProtocolCodeEntityRepository  # type: ignore[type-abstract]  # Protocol used as DI key
        )

    async def handle(
        self, payload: ModelCodeEnrichmentRequest
    ) -> ModelCodeEnrichmentResult:
        """Enrich a batch of unenriched code entities with LLM classification."""
        correlation_id = payload.correlation_id
        primary_endpoint = (
            payload.llm_endpoint_override
            or os.environ.get(  # contract-config-ok: config
                "LLM_CODER_URL", ""
            )
        )
        if not primary_endpoint:
            raise OSError(
                "LLM_CODER_URL is required but not set. "
                "Set this env var to the primary Qwen3-Coder OpenAI-compatible endpoint base URL."
            )

        fallback_endpoint = os.environ.get(  # contract-config-ok: config
            "LLM_FALLBACK_URL", ""
        )
        confidence_threshold = float(
            os.environ.get(  # contract-config-ok: config
                "CODE_ENRICHMENT_CONFIDENCE_THRESHOLD",
                str(DEFAULT_CONFIDENCE_THRESHOLD),
            )
        )
        enrichment_version = os.environ.get(  # contract-config-ok: config
            "CODE_ENRICHMENT_VERSION", DEFAULT_ENRICHMENT_VERSION
        )
        # batch_size <= 0 is rejected at payload construction (Field(gt=0) on
        # ModelCodeEnrichmentRequest) — no manual re-validation needed here.
        effective_batch_size = (
            payload.batch_size
            if payload.batch_size is not None
            else int(
                os.environ.get(  # contract-config-ok: config
                    "CODE_ENRICHMENT_BATCH_SIZE", str(DEFAULT_ENRICHMENT_BATCH_SIZE)
                )
            )
        )

        repository = self._resolve_repository()
        entities = await repository.get_entities_needing_enrichment(
            limit=effective_batch_size
        )
        if not entities:
            logger.info(
                "No entities needing enrichment (correlation_id=%s)", correlation_id
            )
            return ModelCodeEnrichmentResult(
                correlation_id=correlation_id,
                enriched_count=0,
                failed_count=0,
                batch_size_used=effective_batch_size,
                enrichment_version=enrichment_version,
            )

        enriched = 0
        failed = 0

        for entity in entities:
            try:
                result = await _enrich_single_entity(
                    primary_endpoint=primary_endpoint,
                    fallback_endpoint=fallback_endpoint,
                    entity=entity,
                )
                if result is not None:
                    raw_classification = result.get("classification", "other")
                    raw_confidence = result.get("confidence", 0.0)

                    try:
                        confidence = float(raw_confidence)
                    except (TypeError, ValueError):
                        logger.warning(
                            "LLM returned non-numeric confidence %r for %s — defaulting to 0.0",
                            raw_confidence,
                            entity.get("entity_name"),
                        )
                        confidence = 0.0

                    if (
                        raw_classification not in ENRICHMENT_CLASSIFICATIONS
                        or confidence < confidence_threshold
                    ):
                        classification = "other"
                    else:
                        classification = raw_classification

                    await repository.update_enrichment(
                        entity_id=str(entity["id"]),
                        classification=classification,
                        llm_description=result.get("description", ""),
                        architectural_pattern=result.get("pattern", ""),
                        classification_confidence=confidence,
                        enrichment_version=enrichment_version,
                    )
                    enriched += 1
                else:
                    failed += 1
            except Exception:
                logger.exception(
                    "Failed to enrich entity %s (correlation_id=%s)",
                    entity.get("entity_name"),
                    correlation_id,
                )
                failed += 1

        logger.info(
            "Enrichment complete: %d enriched, %d failed (correlation_id=%s)",
            enriched,
            failed,
            correlation_id,
        )
        return ModelCodeEnrichmentResult(
            correlation_id=correlation_id,
            enriched_count=enriched,
            failed_count=failed,
            batch_size_used=effective_batch_size,
            enrichment_version=enrichment_version,
        )


async def _enrich_single_entity(
    *,
    primary_endpoint: str,
    fallback_endpoint: str,
    entity: dict[str, Any],
) -> dict[str, Any] | None:
    """Call LLM for a single entity, falling back to fallback_endpoint only on connection error."""
    prompt = PROMPT_TEMPLATE.format(
        entity_name=entity.get("entity_name", ""),
        bases=", ".join(entity.get("bases") or []),
        methods=", ".join(m.get("name", "") for m in (entity.get("methods") or [])),
        docstring=entity.get("docstring") or "(none)",
        classifications=", ".join(ENRICHMENT_CLASSIFICATIONS),
    )

    result, primary_connect_error = await _call_llm(
        primary_endpoint, prompt, entity.get("entity_name", "")
    )
    if result is not None:
        return result

    if (
        primary_connect_error
        and fallback_endpoint
        and fallback_endpoint != primary_endpoint
    ):
        logger.warning(
            "Primary LLM unreachable (%s), trying fallback for %s",
            primary_endpoint,
            entity.get("entity_name"),
        )
        fallback_result, _ = await _call_llm(
            fallback_endpoint, prompt, entity.get("entity_name", "")
        )
        return fallback_result

    return None


async def _call_llm(
    endpoint: str,
    prompt: str,
    entity_name: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Send one call through the delegation node; return (result, connect_error_flag).

    connect_error_flag is True only when the endpoint gave no HTTP response,
    signalling that a fallback attempt is warranted. Non-connection errors (bad JSON,
    HTTP errors) return False so fallback is not triggered.
    """
    reply = await asyncio.to_thread(
        HandlerLlmDelegationCall().complete_chat,
        base_url=endpoint,
        # The endpoint's own model list names the model.
        model_id="",
        prompt=prompt,
        task_type="code_enrichment",
        max_tokens=int(packaged_contract_value(_PACKAGE, "limits", "max_tokens")),
        temperature=0.1,
        timeout_seconds=float(
            packaged_contract_value(_PACKAGE, "limits", "request_timeout_seconds")
        ),
    )
    if not reply.success:
        logger.warning("LLM enrichment failed at %s for %s", endpoint, entity_name)
        unreachable = (
            reply.failure_class is EnumDelegationFailureClass.MODEL_UNAVAILABLE
            and reply.http_status is None
        )
        return None, unreachable
    content = (reply.content or "").strip()
    if content.startswith("```"):
        content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    try:
        result: dict[str, Any] = json.loads(content)
    except json.JSONDecodeError:
        logger.warning("LLM enrichment failed at %s for %s", endpoint, entity_name)
        return None, False
    return result, False


__all__ = [
    "ENRICHMENT_CLASSIFICATIONS",
    "PROMPT_TEMPLATE",
    "HandlerCodeEnrichmentEffect",
    # Re-exported (OMN-15230): canonical declaration is in omnimarket.protocols.
    "ProtocolCodeEntityRepository",
]
