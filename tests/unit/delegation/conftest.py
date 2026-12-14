# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Shared delegation test fixtures.

Provides a bifrost-delegation config that mirrors the deployed stability-test
regression shape from OMN-12939: local and cheap_cloud tiers carry resolvable
endpoints; some tests verify the eligibility path when the ceiling is unavailable.

OMN-13215: the shelled ``cli_agents`` backends were removed from this fixture
along with the tier itself; the ceiling is the HTTP-backed ``claude`` tier.

OMN-13351: the claude-tier ceiling backend was repointed from the dead Anthropic
``cloud-sonnet`` to ``cloud-gemini-2-5-flash`` (empty endpoint_url here → ceiling
unroutable in tests that specifically need that shape).

OMN-13667: the ceiling was repointed again to GLM-5.2 z.ai direct (cloud-glm)
+ fallback openrouter-nemotron-ultra. BOTH ceiling backends carried NON-EMPTY
endpoints in this fixture because ``cloud-glm`` was also the primary model for the
``cheap_cloud`` tier (test/research tasks) — making it empty would have silently
broken cheap_cloud routability.

OMN-14625: cheap_cloud and the claude ceiling are repointed off z.ai GLM
(``cloud-glm``, DEAD from the .201 runtime) to Gemini (``cloud-gemini-2-5-flash``).
This fixture is swapped to match: ``cloud-gemini-2-5-flash`` now carries the
NON-EMPTY endpoint (it is the primary model for both cheap_cloud and the
claude ceiling), and ``cloud-glm`` is kept (empty) for contract completeness
only — it is no longer referenced by any routing tier. Tests that still need
an entirely-unroutable ceiling for a specific task type must use a task class
whose tier_order ends at cheap_cloud (e.g. document) or supply their own
fixture.
"""

from __future__ import annotations

import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.constants import MODEL_LOCAL_201_SERVED_ID

# OMN-13861: cloud-tier routability in the routing reducer consults
# ``api_key_ref_available(secret_ref)`` — now that the default secret store honors
# the logical-ref → ENV_VAR convention (``llm.glm.api_key`` → ``LLM_GLM_API_KEY``),
# a cloud tier that reads the REAL committed bifrost (with real ``secret_ref``s)
# becomes routable IFF the corresponding ``LLM_*_API_KEY`` is present in the
# ambient environment. Unit tests must not depend on whether the dev/CI box happens
# to carry a live cloud credential: escalation-decision tests were passing only
# because dotted refs were previously UNRESOLVABLE (the bug this ticket fixes).
# Clear the cloud secret env vars so cloud-tier routability is deterministic (the
# secrets are absent) for the whole delegation unit suite; a test that needs a
# specific key sets it explicitly via ``monkeypatch.setenv`` after this autouse
# fixture runs.
_CLOUD_SECRET_ENV_VARS = (
    "LLM_GLM_API_KEY",
    "LLM_GEMINI_API_KEY",
    "LLM_OPENROUTER_API_KEY",
    "LLM_VERTEX_ACCESS_TOKEN",
    "LLM_ANTHROPIC_API_KEY",
    # Legacy literal forms some paths may still read directly.
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    # OMN-13943: the bifrost contract's own ``api_key_env`` field is now a real
    # secret-resolution fallback (secret_store_resolver.resolve_api_key_async),
    # not dead config — a backend whose dotted secret_ref convention misses can
    # still resolve through its own literal env var. OPEN_ROUTER_API_KEY (with
    # underscore) is the canonical ~/.omnibase/.env name the openrouter backends
    # declare via api_key_env; clear it too so cloud-tier routability in this
    # suite stays independent of ambient credentials.
    "OPEN_ROUTER_API_KEY",
)


@pytest.fixture(autouse=True)
def _fresh_routing_config() -> None:
    """Route each test on the routing config its own environment resolves.

    The routing reducer caches its parsed tiers in a module global. A test
    elsewhere in the same process that built it under a temporary contract or
    tiers file would otherwise decide this suite's tier order.
    """
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )

    routing._config = None
    routing._config_spread_peers = None
    routing._config_spread_weights = None


@pytest.fixture(autouse=True)
def _isolate_cloud_secret_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make cloud-tier routability independent of ambient LLM credentials."""
    for name in _CLOUD_SECRET_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    # The convention default store caches ``_configured_secret_store``; drop it so a
    # sibling test that set ``ONEX_SECRET_RESOLVER_CONFIG_PATH`` cannot leak a lane
    # mapping into this suite's availability checks.
    monkeypatch.delenv("ONEX_SECRET_RESOLVER_CONFIG_PATH", raising=False)
    from omnimarket.inference.secret_store_resolver import (
        clear_secret_store_resolver_cache,
    )

    clear_secret_store_resolver_cache()


@pytest.fixture(autouse=True)
def _isolate_bifrost_file_overlay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """OMN-14746: neutralize the DEV-ONLY host bifrost file overlay.

    ``resolve_delegation_backend`` / ``load_bifrost_backends`` fall back to a
    DEV-ONLY local file overlay at ``~/.omninode/delegation/bifrost_overrides.yaml``
    when no secret store is supplied (OMN-13232). On a developer machine that
    overlay remaps ``cloud-glm`` off z.ai GLM to a local/Gemini backend, so the
    tests here that assert the COMMITTED contract values (``glm-5-turbo`` /
    ``llm.glm.api_key``) pass in CI (file absent) but FAIL locally under the
    pre-push full-suite escalation. Point the file overlay at a per-test path
    that is never created, so resolution is hermetic on every machine.

    Both functions bind ``overlay_path=_OVERLAY_PATH`` as a keyword-only default
    captured in ``__kwdefaults__`` at ``def`` time. The judge adapter
    (``adapter_routing_resolved_judge.resolved_model_id``) calls
    ``resolve_delegation_backend(..., backend_id=...)`` with NO ``overlay_path``
    passthrough, so patching the module attribute alone does not reach it — patch
    the module attribute AND both functions' ``__kwdefaults__``.
    """
    from omnimarket.handlers.routing import delegation_backend_resolution as d

    # Never created, so ``overlay_path.is_file()`` is False and resolution falls
    # through to the committed bifrost contract on any machine.
    absent_overlay = tmp_path / "no_bifrost_overrides.yaml"

    monkeypatch.setattr(d, "_OVERLAY_PATH", absent_overlay, raising=False)
    for fn_name in ("resolve_delegation_backend", "load_bifrost_backends"):
        kwdefaults = getattr(getattr(d, fn_name), "__kwdefaults__", None)
        if kwdefaults and "overlay_path" in kwdefaults:
            monkeypatch.setitem(kwdefaults, "overlay_path", absent_overlay)


@pytest.fixture
def declared_judge_credential_resolves(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand this machine up as one whose declared judge credential resolves.

    OMN-19198: the judge adapter keeps the declared judge (``cloud-gemini-judge``)
    only where its credential resolves -- the lab through its configured store,
    or a customer who stored that provider's key -- and otherwise reviews on the
    machine's own local model. The ``_isolate_cloud_secret_env`` fixture above
    removes every ambient credential, so a test pinning the DECLARED judge's
    identity (its recorded replay, its concrete model id) must say that it is
    modelling a machine that holds the credential. Only availability is faked;
    no value is supplied, so nothing can authenticate.
    """
    from omnimarket.nodes.node_delegation_quality_gate_reducer.judge import (
        adapter_routing_resolved_judge as judge_mod,
    )

    real_available = judge_mod.api_key_ref_available

    def _available(api_key_ref: str | None, **kwargs: Any) -> bool:
        if api_key_ref in {"llm.gemini.api_key", "llm.openrouter.api_key"}:
            return True
        return real_available(api_key_ref, **kwargs)

    monkeypatch.setattr(judge_mod, "api_key_ref_available", _available)


# Bifrost config covering every backend_id referenced by routing_tiers.yaml.
# OMN-14625: the claude ceiling and cheap_cloud tier now use cloud-gemini-2-5-flash
# (Gemini) as their primary/only model. cloud-glm carries an empty
# endpoint_url here for contract completeness only; it is no longer
# referenced by any routing tier (see OMN-14625 in routing_tiers.yaml).
BIFROST_FRONTIER_UNCONFIGURED = textwrap.dedent(
    """\
    config_version: "1.2.0"
    schema_version: "bifrost_delegation.v1"
    backends:
      - backend_id: local-coder
        provider: local
        endpoint_url: "http://local.test:8000/v1/chat/completions"
        model_name: qwen-coder
        tier: local
        timeout_ms: 30000
        capabilities: [code_generation]
      - backend_id: local-reasoner
        provider: local
        endpoint_url: "http://local.test:8001/v1/chat/completions"
        model_name: qwen-reasoner
        tier: local
        timeout_ms: 30000
        capabilities: [reasoning]
      - backend_id: local-heavy-reasoning
        provider: local
        endpoint_url: "http://local.test:8000/v1/chat/completions"
        model_name: qwen-heavy
        tier: local
        timeout_ms: 30000
        capabilities: [reasoning]
      - backend_id: local-embedding
        provider: local
        endpoint_url: "http://local.test:8100/v1/chat/completions"
        model_name: qwen-embed
        tier: local
        timeout_ms: 30000
        capabilities: [reasoning]
      - backend_id: local-fixture-sibling
        provider: local
        endpoint_url: "http://local.test:8101/v1/chat/completions"
        model_name: fixture-model-a
        tier: local
        timeout_ms: 30000
        capabilities: [reasoning]
      - backend_id: cloud-glm
        provider: glm
        endpoint_url: ""
        model_name: glm-5.2
        tier: cheap_cloud
        timeout_ms: 30000
        capabilities: [code_generation]
      - backend_id: cloud-gemini-flash
        provider: gemini
        endpoint_url: "https://cloud.test/gemini/v1/chat/completions"
        model_name: gemini-2.5-flash-lite
        tier: cheap_cloud
        timeout_ms: 30000
        capabilities: [documentation]
      - backend_id: openrouter-glm-flash
        provider: openrouter
        endpoint_url: "https://cloud.test/openrouter/v1/chat/completions"
        model_name: glm-flash
        tier: cheap_cloud
        timeout_ms: 30000
        capabilities: [documentation]
      - backend_id: openrouter-north-mini-code
        provider: openrouter
        endpoint_url: "https://cloud.test/openrouter/v1/chat/completions"
        model_name: cohere/north-mini-code:free
        tier: cheap_frontier
        placement:
          tier: cheap_frontier
          max_context_tokens: 256000
          use_for:
            - code_generation
            - reasoning
            - review
            - research
            - refactor
            - test
            - validator_generation
            - document
            - documentation
            - summarization
        timeout_ms: 30000
        capabilities: [code_generation]
      - backend_id: cloud-gemini-2-5-flash
        provider: gemini
        endpoint_url: "https://cloud.test/gemini-pro/v1/chat/completions"
        model_name: gemini-2.5-flash
        tier: frontier_api
        timeout_ms: 60000
        capabilities: [code_generation, documentation]
    routing_rules:
      - rule_id: "d4e5f6a7-0001-4000-8000-000000000001"
        priority: 10
        task_class: documentation
        task_class_contract_version: "1.0.0"
        backend_policy_version: "1.0.0"
        match_operation_types: [chat_completion]
        match_capabilities: [documentation]
        backend_ids: [cloud-glm, cloud-gemini-flash]
        fallback_policy:
          action: escalate_to_next_tier
          max_retries: 1
          on_exhaust: return_error
        shadow_policy_id: "e5f6a7b8-0001-4000-8000-000000000001"
    default_backends:
      - local-coder
    circuit_breaker:
      failure_threshold: 5
      window_seconds: 30
    failover:
      max_attempts: 3
      backoff_base_ms: 500
    shadow_mode:
      enabled: false
      policy_version: "unknown"
      log_sample_rate: 1.0
      comparison_logging_enabled: true
      max_shadow_latency_ms: 5.0
    """
)

# The two local rungs share one endpoint, so they declare one served id, as a
# lane overlay does now that the base contract carries none (OMN-17099).
BIFROST_FRONTIER_UNCONFIGURED = BIFROST_FRONTIER_UNCONFIGURED.replace(
    "model_name: qwen-coder", f"model_name: {MODEL_LOCAL_201_SERVED_ID}"
).replace("model_name: qwen-heavy", f"model_name: {MODEL_LOCAL_201_SERVED_ID}")


@pytest.fixture
def frontier_unconfigured_bifrost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[None]:
    """Point the routing reducer at a bifrost config used by delegation escalation
    tests (the deployed stability-test regression shape from OMN-12939).

    Local, cheap_cloud, and cheap_frontier backends carry resolvable endpoints.
    OMN-14625: cloud-gemini-2-5-flash (the current cheap_cloud + claude ceiling
    backend) has a NON-EMPTY endpoint_url, and cloud-glm (no longer referenced
    by any routing tier) has an empty one. Tests that specifically require the
    ceiling to be unroutable must use a task class whose tier_order ends at
    cheap_cloud (e.g. document) or add a local fixture. Backends here declare
    no api_key_ref, so they are usable in unit context purely on a non-empty
    endpoint_url — exactly the eligibility delta() applies.
    """
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )

    contract_path = tmp_path / "bifrost_delegation.yaml"
    contract_path.write_text(BIFROST_FRONTIER_UNCONFIGURED)
    monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(contract_path))
    monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)
    routing._load_bifrost_endpoints.cache_clear()
    try:
        yield
    finally:
        routing._load_bifrost_endpoints.cache_clear()


@pytest.fixture
def routing_tiers_with_local_sibling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[None]:
    """Bind the committed tier with a distinct synthetic retry sibling.

    The packaged chat backends share one physical endpoint. The synthetic
    bifrost contract above supplies the fixture sibling on a .test host, so
    these tests prove fallback mechanics without reviving a retired service.
    """
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )
    from tests.local_sibling_tiers import write_routing_tiers_with_local_sibling

    monkeypatch.setenv(
        "DELEGATION_ROUTING_TIERS_PATH",
        str(write_routing_tiers_with_local_sibling(tmp_path)),
    )
    routing._config = None
    try:
        yield
    finally:
        routing._config = None


@pytest.fixture
def _routing_is_never_consulted(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rungs-mode probe run, accepted or refused, never asks the routing contract.

    A faults-mode run is the opposite: it resolves the production ladder, so the
    faults-mode tests below do not take this fixture.
    """

    from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
        port_local_delegation_dispatch as port_mod,
    )

    def forbidden(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a probe-ladder run consulted the routing contract")

    for name in (
        "first_eligible_tier",
        "next_eligible_tier",
        "backend_id_for_tier",
        "sibling_backend_available_in_tier",
        "resolve_delegation_backend",
        "resolve_task_class_max_escalations",
    ):
        monkeypatch.setattr(port_mod, name, forbidden)
