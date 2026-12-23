# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A saved review attaches to its delegation receipt by correlation id."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    build_start,
)
from tests.agent_performance_review.golden_support import GoldenChain, apr_chain

__all__ = ["apr_chain"]

pytestmark = pytest.mark.unit

RATINGS = {"run_overall": 5, "quality": 4, "speed": 3, "resource_efficiency": 2}


@pytest.fixture
def state_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "onex_state"
    monkeypatch.setenv("ONEX_STATE_DIR", str(root))
    return root


def _receipt(root: Path, correlation_id: UUID) -> tuple[str, str]:
    """Write a receipt in the layout `onex delegate` leaves under its state root."""
    run_id, receipt_id = str(uuid4()), str(uuid4())
    run = root / "runs" / run_id
    run.mkdir(parents=True)
    (run / "receipt.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "receipt_id": receipt_id,
                "correlation_id": str(correlation_id),
            }
        )
    )
    return run_id, receipt_id


def _review(chain: GoldenChain, correlation_id: UUID | None) -> dict:
    request = chain.start_request().model_copy(
        update={"delegation_correlation_id": correlation_id}
    )
    started = build_start(settings_path=chain.settings_path).handle(request)
    finished = chain.finish(started.task_id)
    status, body = chain.http(
        finished.review_url,
        "api/submit",
        {
            "goal_met": "yes",
            "failure_reasons": [],
            "ratings": RATINGS,
            "revision": finished.revision,
        },
    )
    assert status == 200, body
    replay = chain.finish(started.task_id)
    return replay.model_dump(mode="json")


def test_review_attaches_to_the_receipt_with_its_correlation_id(
    apr_chain: GoldenChain, state_root: Path
) -> None:
    correlation_id = uuid4()
    _receipt(state_root, uuid4())
    run_id, receipt_id = _receipt(state_root, correlation_id)

    reply = _review(apr_chain, correlation_id)

    assert reply["delegation_receipt"] == {
        "run_id": run_id,
        "receipt_id": receipt_id,
        "correlation_id": str(correlation_id),
    }


@pytest.mark.parametrize("delegated", [True, False])
def test_review_with_no_receipt_is_stored_unattached(
    apr_chain: GoldenChain, state_root: Path, delegated: bool
) -> None:
    _receipt(state_root, uuid4())
    correlation_id = uuid4() if delegated else None

    reply = _review(apr_chain, correlation_id)

    assert reply["status"] == "reviewed"
    assert reply["review"]["ratings"] == RATINGS
    assert reply["delegation_receipt"] is None
    assert reply["delegation_correlation_id"] == (
        str(correlation_id) if correlation_id else None
    )


def test_review_is_stored_when_no_state_root_is_configured(
    apr_chain: GoldenChain, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    monkeypatch.delenv("ONEX_STATE_ROOT", raising=False)

    reply = _review(apr_chain, uuid4())

    assert reply["status"] == "reviewed"
    assert reply["delegation_receipt"] is None
