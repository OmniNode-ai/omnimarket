# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared event models for cross-node event contracts within omnimarket."""

from __future__ import annotations

from importlib import import_module
from typing import Any

# OMN-26336: the public names resolve on first access, so importing one submodule of this
# package (or the package root) no longer imports every event module on the importing thread.
_MODULE_NAMES: dict[str, str] = {
    "omnimarket.events.runtime_deployment": (
        "DEFAULT_PREVIOUS_IMAGE EnumBuildSource EnumOccGateState EnumPromotionClass "
        "EnumRedeployPhase EnumRedeployScope EnumRedeployStatus "
        "ModelDeployRebuildCommand ModelDeployRebuildCompleted "
        "ModelProdPromotionGateDecision ModelProdPromotionInputs "
        "ModelReadinessProjectionFact ModelRedeployCommand ModelRedeployCompletedEvent "
        "ModelRedeployResult ModelRedeployRolledBackEvent ModelRedeployState "
        "ModelRuntimeDeploymentProof ModelRuntimeImageBuilt RuntimeLaneLike "
        "evaluate_prod_digest_gate evaluate_prod_promotion_gate lane_target "
    ),
    "omnimarket.events.emit_client": ("EmitClient default_socket_path "),
    "omnimarket.events.pr_arm_gate": (
        "EnumArmActionMode EnumArmDecision ModelArmCandidate ModelArmGateDecision "
        "ModelArmGatePolicy ModelArmGateRequest "
    ),
    "omnimarket.events.knowledge_context": (
        "EnumBundleStatus EnumFragmentSource ModelKnowledgeContextBundle "
        "ModelKnowledgeContextFragment ModelKnowledgeContextState "
    ),
    "omnimarket.events.delegation_judge_verdict": (
        "EnumDelegationJudgeVerdict ModelDelegationJudgeVerdictEvent "
        "build_delegation_judge_verdict_event sha256_json sha256_text "
    ),
    "omnimarket.events.repo_health": (
        "EnumFailureOrigin EnumRepoHealthStage ModelRepoHealthClassification "
        "ModelRepoHealthClassifyRequest ModelRepoHealthFailureEnvelope "
        "ModelRepoHealthFailureEvidence ModelRepoHealthRefusal "
    ),
    "omnimarket.events.generation": (
        "EnumGoldenChainGenerationStatus EnumTestGenerationStatus "
        "ModelDeferredChainWarning ModelGeneratedTestFile "
        "ModelGoldenChainGenerationRequest ModelGoldenChainGenerationResult "
        "ModelTestGenerationRequest ModelTestGenerationResult "
    ),
    "omnimarket.events.checkpoint": ("ModelCheckpointRequest "),
    "omnimarket.events.daemon_health_probe": ("ModelDaemonHealthProbeResult "),
    "omnimarket.events.evidence_dashboard": ("ModelDashboardProjectionEvent "),
    "omnimarket.models.delegation_acceptance_judge.model_delegation_acceptance_judged_event": (
        "ModelDelegationAcceptanceJudgedEvent judged_acceptance_event_id_for "
    ),
    "omnimarket.intelligence.events": (
        "ModelIntentClassifiedEnvelope ModelIntentDriftDetectedEnvelope "
        "ModelIntentOutcomeLabeledEnvelope ModelIntentPatternPromotedEnvelope "
    ),
    "omnimarket.events.ledger": ("ModelLedgerAppendedEvent ModelLedgerHashComputed "),
    "omnimarket.events.llm_delegation_call": ("ModelLlmDelegationCallRequest "),
    "omnimarket.events.design_to_plan": (
        "ModelPlanToTicketsCompletedEvent ModelPlanToTicketsStartCommand "
    ),
    "omnimarket.events.swarm_fanout": ("ModelSwarmFanoutResult "),
    "omnimarket.events.topic_activity": (
        "ModelTopicActivitySample ModelTopicActivitySampleEvent "
    ),
}
_EXPORTS: dict[str, str] = {
    name: module for module, names in _MODULE_NAMES.items() for name in names.split()
}
__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_EXPORTS})
