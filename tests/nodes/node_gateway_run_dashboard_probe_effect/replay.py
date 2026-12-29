# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One probe run against the replay gateway, with the real ``onex``, dashboard and Chrome."""

from __future__ import annotations

import os
import shutil
import sys
import uuid
from enum import StrEnum
from pathlib import Path

import pytest

from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.handlers.handler_gateway_run_dashboard_probe_scheduled import (
    GatewayRunProber,
)
from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.models.model_gateway_run_dashboard_probe import (
    ModelProbeProfile,
    ModelProbeReading,
)
from tests.nodes.node_gateway_run_dashboard_probe_effect.replay_gateway import (
    ReplayGateway,
)

_RECORDED = "projection_cursor = (SELECT min(projection_cursor) FROM delegation_events)"
OTHER_TENANT_WORKFLOW = "0b7e5c52-6f0e-4a4e-9d59-3f3d5a1f8c11"
#: Total and latency are those of a real gateway run; the model, the split and the cost are made up.
RECEIPT: dict[str, object] = {
    "tenant_id": "11111111-1111-4111-8111-111111111111",
    "workflow_type": "delegation-inference",
    "status": "completed",
    "submitted_at": "2026-12-28T06:53:00Z",
    "completed_at": "2026-12-28T06:53:08Z",
    "terminal_model_used": "vendor/replayed-model",
    "terminal_total_tokens": 1106,
    "terminal_latency_ms": 3015,
    "route": "byok-openrouter",
    "provider": "openrouter",
    "result_content": "ok",
    "prompt_tokens": 1041,
    "completion_tokens": 65,
    "cost_usd": 0.0001301,
    "event_count": 1,
    "projection_row_hash": "31266a6d",
    "terminal_event_hash": "9fe84da7",
    "verifier": "replay",
}


class PlantedFault(StrEnum):
    """One fault in the store the page reads, as the statement that plants it.

    The recorded run has the lowest cursor; the check's own copy under another tenant has the highest.
    """

    MISSING_ROW = f"DELETE FROM delegation_events WHERE {_RECORDED}"
    WRONG_MODEL = (
        f"UPDATE delegation_events SET model_name = 'planted' WHERE {_RECORDED}"
    )
    WRONG_TOKENS_IN = (
        f"UPDATE delegation_events SET tokens_input = 999001 WHERE {_RECORDED}"
    )
    WRONG_TOKENS_OUT = (
        f"UPDATE delegation_events SET tokens_output = 999002 WHERE {_RECORDED}"
    )
    WRONG_COST = f"UPDATE delegation_events SET cost_usd = 9.99 WHERE {_RECORDED}"
    UNKNOWN_COST = f"UPDATE delegation_events SET cost_usd = NULL WHERE {_RECORDED}"
    OTHER_TENANT_SHOWN = (
        "UPDATE delegation_events SET tenant_id = "
        f"(SELECT tenant_id FROM delegation_events WHERE {_RECORDED}) WHERE NOT {_RECORDED}"
    )


def _spoiled_onex(tmp_path: Path, fault: PlantedFault) -> Path:
    """A folder whose ``onex`` is the real one, except that it plants the fault just before the dashboard starts."""
    folder = tmp_path / "spoiled-bin"
    folder.mkdir()
    real = Path(str(onex_bin_dir())) / "onex"
    onex = folder / "onex"
    onex.write_text(
        f"""#!{sys.executable}
import os, pathlib, sqlite3, sys
if sys.argv[1:3] == ["dashboard", "start"]:
    store = pathlib.Path(os.environ["HOME"], ".omninode/delegation/delegation.sqlite")
    with sqlite3.connect(store) as db:
        assert db.execute({fault.value!r}).rowcount == 1, "the fault changed nothing"
os.execv({str(real)!r}, [{str(real)!r}, *sys.argv[1:]])
"""
    )
    onex.chmod(0o755)
    return folder


def onex_bin_dir() -> str | None:
    """The installed ``onex`` under test: ``WF_ONEX`` or the one on PATH."""
    found = os.environ.get("WF_ONEX") or shutil.which("onex")
    return str(Path(found).resolve().parent) if found else None


def chrome_binary() -> str | None:
    return shutil.which("google-chrome") or shutil.which("chromium")


#: Hosted runners have no installed onex, so the Tests job deselects these and the Release Proof job selects them. With
#: ONEX_E2E_REQUIRE_COMPLETE=1 a missing onex or Chrome fails them instead of skipping them.
NEEDS_ONEX_AND_CHROME = (
    pytest.mark.release_proof,
    pytest.mark.skipif(
        (onex_bin_dir() is None or chrome_binary() is None)
        and os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") != "1",
        reason="needs an installed onex (WF_ONEX or PATH) and Chrome",
    ),
)


def probe(
    tmp_path: Path,
    *,
    fault: PlantedFault | None = None,
    receipt: dict[str, object] | None = None,
) -> tuple[ModelProbeReading, str, ReplayGateway]:
    """Run the whole path once; return the reading, the test key and the gateway that answered."""
    key = f"onxk_replay_{uuid.uuid4().hex}"
    key_file = tmp_path / "customer.key"
    key_file.touch(mode=0o600)
    key_file.write_text(key, encoding="utf-8")
    with ReplayGateway(
        api_key=key,
        receipt=RECEIPT | (receipt or {}),
        tenant_b_workflow_id=OTHER_TENANT_WORKFLOW,
    ) as gateway:
        prober = GatewayRunProber(
            ModelProbeProfile(
                base_url=gateway.base_url,
                api_key_file=str(key_file),
                onex_bin_dir=str(
                    _spoiled_onex(tmp_path, fault) if fault else onex_bin_dir()
                ),
                chrome_binary=str(chrome_binary()),
                other_tenant_workflow_id=OTHER_TENANT_WORKFLOW,
                onex_timeout_seconds=300,
                page_timeout_seconds=20,
                page_poll_seconds=0.1,
            ),
            evidence_dir=tmp_path,
        )
        return prober.run_probe(), key, gateway
