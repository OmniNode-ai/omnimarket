# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Clauses that could pass for the wrong reason, without a browser.

Failure modes: a gateway that is down, or whose answer only carries the digits 404, reads as a refusal; a run the gateway
refused shows on the page under an id nobody asked about.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.handlers.handler_gateway_run_dashboard_probe_scheduled import (
    GatewayRunProber,
    grade_refused_runs,
)
from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.models.model_gateway_run_dashboard_probe import (
    ModelProbeProfile,
    ModelRunsPageReading,
    ModelRunsPageRow,
)

pytestmark = pytest.mark.unit
OP = "fetch the delegation receipt"


@pytest.mark.parametrize(
    ("said", "code", "refused"),
    [
        (f"the gateway refused the request to {OP} with 404. Gateway detail: no", 1, True),
        ("a warning first " * 30 + f"the gateway refused the request to {OP} with 404. Gateway detail: no", 1, True),
        (f"could not reach the gateway at http://gw.example.com:14404 to {OP}", 1, False),
        (f"the gateway failed to {OP} with 500. Gateway detail: trace 7f404a", 1, False),
        (f"the gateway refused the request to {OP} with 409. Gateway detail: with 404.", 1, False),
        (f"the gateway refused the request to {OP} with 404. Gateway detail: no", 0, False),
    ],
)  # fmt: skip
def test_only_the_gateways_own_404_is_a_refusal(
    tmp_path: Path, said: str, code: int, refused: bool
) -> None:
    onex = tmp_path / "onex"
    onex.write_text(f"#!/bin/sh\necho 'Error: {said}' >&2\nexit {code}\n")
    onex.chmod(0o755)
    prober = GatewayRunProber(
        ModelProbeProfile(
            base_url="https://gateway.example.com",
            api_key_file=str(tmp_path / "key"),
            onex_bin_dir=str(tmp_path),
            chrome_binary="/usr/bin/true",
            other_tenant_workflow_id="w",
            onex_timeout_seconds=300,
            page_timeout_seconds=20,
            page_poll_seconds=0.1,
        )
    )
    assert prober._refused(tmp_path, "refuses", "w").ok is refused


def _page(*run_ids: str, served: tuple[str, ...]) -> ModelRunsPageReading:
    return ModelRunsPageReading(
        rows=tuple(
            ModelRunsPageRow(run_id=r, model="m", tokens_title="", cost_text="")
            for r in run_ids
        ),
        served=tuple({"correlation_id": r} for r in served),
    )


@pytest.mark.parametrize(
    ("page", "ok"),
    [
        (_page("mine", served=("mine",)), True),
        (_page("mine", "planted", served=("mine", "planted")), True),
        (_page("mine", "theirs", served=("mine",)), False),
        (_page("mine", served=("mine", "theirs")), False),
    ],
)
def test_a_refused_run_shows_under_whatever_id_the_page_gives_it(
    page: ModelRunsPageReading, ok: bool
) -> None:
    clause = grade_refused_runs(("unknown", "other"), {"mine", "planted"}, page)
    assert clause.ok is ok
    assert ("theirs" in clause.detail) is not ok
