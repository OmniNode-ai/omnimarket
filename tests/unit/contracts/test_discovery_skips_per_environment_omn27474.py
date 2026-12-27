# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No change may make the runtime's discovery skip another omnimarket contract (OMN-28028).

On 2026-12-21 at 05:13Z cloud dev rolled to a runtime build carrying omnimarket#8237, which
added onex.evt.omniintelligence.llm-call-completed.v1 to node_delegation_orchestrator's
publish_topics. Dev activates omnibase_infra and omnimarket only, and the runtime's
discovery gate skips any contract that publishes into an inactive domain. Every runtime pod
logged 34 "inactive runtime package domain" skips where the build before logged 33; the
extra one was the orchestrator, so onex.cmd.omnibase-infra.delegation-request.v1 had no
consumer and every delegation request went to the DLQ for three hours. Nothing in this
repository's CI ran the gate, so the change merged green.

This test runs the runtime's own discovery (``discover_contracts_from_paths``, the same
``_policy_skip`` the kernel applies) over every contract this package announces as an
``onex.nodes`` entry point, once for each package set a deployed runtime declares, and
compares the skipped set with ``KNOWN_SKIPS``: the omnimarket contracts the dev runtime
logged as skipped on the good build (fixtures/omn27474_discovery_skips, recorded
2026-12-21). A contract newly skipped fails the test: declare the topic it publishes into
an inactive domain in its ``compatibility_publish_topics``, never add it here. The list is
shrink-only: a listed contract that is no longer skipped fails until it is removed.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
import yaml
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.utils.util_runtime_packages import (
    get_active_runtime_packages,
    is_runtime_topic_active,
)

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[3]
_FIXTURES = _REPO_ROOT / "tests" / "fixtures" / "omn27474_discovery_skips"
_LINE = re.compile(
    r"Skipping contract '[^']+' from \S+/omnimarket/nodes/(?P<node>[^/]+)/contract\.yaml "
    r"because it targets an inactive runtime package domain"
)

# The package set each deployed runtime declares (ONEX_ACTIVE_RUNTIME_PACKAGES), read from
# the deployed runtimes on 2026-12-21: dev, staging and the lab runtimes run omnibase_infra
# and omnimarket; the production main runtime still runs omnibase_infra alone. A new
# deployed set goes here.
ENVIRONMENT_PACKAGE_SETS: dict[str, str] = {
    "dev, staging, lab and production effects and worker": "omnibase_infra,omnimarket",
    "production main runtime": "omnibase_infra",
}

# The omnimarket contracts discovery skips under omnibase_infra,omnimarket, recorded from
# the dev runtime's own log on the good build (sha256:d7a0a44f, 30 of its 33 skip lines;
# the other three are omnibase_infra contracts). Shrink-only.
KNOWN_SKIPS: frozenset[str] = frozenset(
    {
        "node_agent_coordinator_orchestrator",
        "node_agent_learning_retrieval_effect",
        "node_beacon_trace_capture_effect",
        "node_dispatch_outcome_bridge_effect",
        "node_emit_daemon",
        "node_extraction_rung_harness_compute",
        "node_filesystem_crawler_effect",
        "node_intent_event_consumer_effect",
        "node_intent_query_effect",
        "node_intent_storage_effect",
        "node_kreuzberg_parse_effect",
        "node_lane_brief_section_compute",
        "node_lane_gh_read_guard_effect",
        "node_memory_lifecycle_orchestrator",
        "node_memory_retrieval_effect",
        "node_memory_storage_effect",
        "node_navigation_history_reducer",
        "node_pattern_b_broker",
        "node_persona_builder_compute",
        "node_persona_lifecycle_orchestrator",
        "node_persona_retrieval_effect",
        "node_persona_storage_effect",
        "node_projection_agent_actions",
        "node_prompt_intent_classify_compute",
        "node_semantic_analyzer_compute",
        "node_similarity_compute",
        "node_tool_result_reduce_compute",
        "node_version_skew_detector",
    }
)


# Recorded as skipped on the good build and wired since: removed from KNOWN_SKIPS.
FIXED_SINCE_RECORDED: frozenset[str] = frozenset(
    {
        "node_context_compaction_orchestrator",  # OMN-21334
        "node_context_pack_orchestrator",  # OMN-21334
    }
)


def _recorded(build: str) -> set[str]:
    text = (_FIXTURES / f"dev_runtime_skip_lines_{build}.txt").read_text()
    return {m["node"] for m in _LINE.finditer(text)}


def _announced_contracts() -> list[Path]:
    """The contract of every onex.nodes entry point, which is what the runtime discovers."""
    project = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text())["project"]
    return sorted(
        {
            _REPO_ROOT / "src" / Path(*value.split(":")[0].split(".")) / "contract.yaml"
            for value in project["entry-points"]["onex.nodes"].values()
        }
    )


def test_known_skips_are_the_recorded_good_build_and_the_bad_build_adds_the_orchestrator() -> (
    None
):
    assert _recorded("d7a0a44f") - FIXED_SINCE_RECORDED == KNOWN_SKIPS
    assert _recorded("d7a0a44f") >= FIXED_SINCE_RECORDED
    assert _recorded("f3300500") - _recorded("d7a0a44f") == {
        "node_delegation_orchestrator"
    }


def _why(contract_path: Path, packages: str) -> str:
    """The topics that get a contract skipped, and the active topics it then stops serving."""
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    bus = raw.get("event_bus") or {}
    compat = set(raw.get("compatibility_publish_topics") or ())
    active = get_active_runtime_packages(packages)
    inactive = [
        t
        for t in bus.get("publish_topics") or ()
        if not is_runtime_topic_active(t, active) and t not in compat
    ]
    served = [
        t
        for t in bus.get("subscribe_topics") or ()
        if is_runtime_topic_active(t, active)
    ]
    return f"publishes into inactive {inactive}; its consumer topics {served} lose their dispatcher"


@pytest.mark.parametrize("packages", sorted(set(ENVIRONMENT_PACKAGE_SETS.values())))
def test_discovery_skips_no_contract_beyond_the_known_set(
    packages: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_ACTIVE_RUNTIME_PACKAGES", packages)
    manifest = discover_contracts_from_paths(_announced_contracts())
    assert manifest.errors == ()
    skipped = {s.contract_path.parent.name: s.contract_path for s in manifest.skips}
    new = sorted(set(skipped) - KNOWN_SKIPS)
    assert not new, (
        f"Under ONEX_ACTIVE_RUNTIME_PACKAGES={packages} the runtime's discovery now skips "
        f"{len(new)} more contract(s), which a deployed runtime never wires (OMN-28028):\n  "
        + "\n  ".join(f"{n}: {_why(skipped[n], packages)}" for n in new)
        + "\nPut each inactive publish topic in the contract's compatibility_publish_topics."
    )
    gone = sorted(KNOWN_SKIPS - set(skipped))
    assert not gone, (
        f"No longer skipped under {packages}; remove from KNOWN_SKIPS: {gone}"
    )
