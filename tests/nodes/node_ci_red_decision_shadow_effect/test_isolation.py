# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3: nothing writes the landing state and nothing that acts reads the shadow answers.

The contract scan covers this repository's contracts only.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_ci_red_decision_shadow_effect.models import (
    ModelCiRedDecisionShadowOverlay,
)
from tests.nodes.node_ci_red_decision_shadow_effect.conftest import overlay_document

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
SHADOW = "node_ci_red_decision_shadow_effect"
REPORT = "node_ci_red_shadow_report_effect"
COMMAND = "onex.cmd.omnimarket.ci-red-decision-shadow-requested.v1"
PREDICTED = "onex.evt.omnimarket.ci-red-decision-shadow-predicted.v1"


def contracts(root: Path) -> dict[str, dict[str, Any]]:
    loaded = {
        path.parent.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted(root.glob("*/contract.yaml"))
    }
    return {name: doc for name, doc in loaded.items() if isinstance(doc, dict)}


def subscribers(docs: dict[str, dict[str, Any]], topic: str) -> set[str]:
    found: set[str] = set()
    for name, doc in docs.items():
        bus = doc.get("event_bus") or {}
        routing = (doc.get("handler_routing") or {}).get("handlers") or []
        topics = [*(bus.get("subscribe_topics") or [])]
        topics += [entry.get("topic") for entry in routing]
        if topic in {t.get("topic") if isinstance(t, dict) else t for t in topics}:
            found.add(name)
    return found


def readers(docs: dict[str, dict[str, Any]], topic: str) -> set[tuple[str, str]]:
    """(node, principal) for every grant that lets a principal READ ``topic``."""
    found: set[tuple[str, str]] = set()
    for name, doc in docs.items():
        for block in doc.get("broker_acl_grants") or []:
            for grant in block.get("grants") or []:
                pattern = grant.get("name", "")
                covers = pattern == topic or (
                    grant.get("pattern") == "PREFIXED" and topic.startswith(pattern)
                )
                if (
                    grant.get("resource_type") == "TOPIC"
                    and grant.get("operation") in {"READ", "ALL"}
                    and (covers or pattern == "*")
                ):
                    found.add((name, block.get("principal", "")))
    return found


def test_only_the_shadow_node_and_the_report_node_subscribe() -> None:
    docs = contracts(NODES)
    assert len(docs) > 100
    assert subscribers(docs, COMMAND) == {SHADOW}
    assert subscribers(docs, PREDICTED) == {REPORT}


def test_read_on_the_predicted_topic_is_the_report_principal_only() -> None:
    docs = contracts(NODES)
    assert readers(docs, PREDICTED) == {(REPORT, "${ONEX_ACL_RUNTIME_PRINCIPAL}")}


def test_the_report_node_publishes_no_landing_action() -> None:
    docs = contracts(NODES)
    assert set(docs[REPORT]["event_bus"]["publish_topics"]) == {
        "onex.evt.omnimarket.ci-red-shadow-report-rendered.v1",
        "onex.evt.omnimarket.ci-red-shadow-projected.v1",
    }
    assert docs[SHADOW]["event_bus"]["publish_topics"] == [PREDICTED]


def test_the_scan_sees_a_planted_acting_consumer(tmp_path: Path) -> None:
    (tmp_path / "node_acting").mkdir()
    (tmp_path / "node_acting" / "contract.yaml").write_text(
        yaml.safe_dump(
            {
                "event_bus": {"subscribe_topics": [PREDICTED]},
                "broker_acl_grants": [
                    {
                        "principal": "acting",
                        "grants": [
                            {
                                "resource_type": "TOPIC",
                                "pattern": "PREFIXED",
                                "name": "onex.evt.omnimarket.ci-red",
                                "operation": "READ",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    docs = contracts(tmp_path)
    assert subscribers(docs, PREDICTED) == {"node_acting"}
    assert readers(docs, PREDICTED) == {("node_acting", "acting")}


@pytest.mark.parametrize(
    "tail",
    [
        ".local/state/omni/landing",
        ".local/state/omni/landing/adapter",
        "xdg/omni/landing/decisions.jsonl",
        ".local/state/omni/ci-red/../landing/adapter",
    ],
)
def test_the_overlay_refuses_a_path_under_the_landing_state(
    tmp_path: Path, tail: str
) -> None:
    with pytest.raises(ValidationError, match="landing state"):
        ModelCiRedDecisionShadowOverlay.model_validate(
            overlay_document(tmp_path, adapter_path=f"{tmp_path}/{tail}")
        )


def test_the_overlay_refuses_a_link_into_the_landing_state(tmp_path: Path) -> None:
    state = tmp_path / "state" / "omni" / "landing"
    state.mkdir(parents=True)
    link = tmp_path / "adapter"
    link.symlink_to(state, target_is_directory=True)
    with pytest.raises(ValidationError, match="landing state"):
        ModelCiRedDecisionShadowOverlay.model_validate(
            overlay_document(tmp_path, adapter_path=str(link))
        )


@pytest.mark.parametrize(
    "path", ["~/.local/state/omni/landing/a", "$HOME/adapter", "relative/adapter"]
)
def test_the_overlay_refuses_a_path_that_is_not_absolute(
    tmp_path: Path, path: str
) -> None:
    with pytest.raises(ValidationError):
        ModelCiRedDecisionShadowOverlay.model_validate(
            overlay_document(tmp_path, adapter_path=path)
        )


def test_the_overlay_accepts_a_path_beside_the_landing_state(tmp_path: Path) -> None:
    path = f"{tmp_path}/.local/state/omni/ci-red/landing-adapter"
    overlay = ModelCiRedDecisionShadowOverlay.model_validate(
        overlay_document(tmp_path, adapter_path=path)
    )
    assert overlay.adapter_path == path
