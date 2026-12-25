# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19215: a lane process with no settings store still routes a placed backend.

The packaged local rungs carry no window; the customer-path read (OMN-27465,
``files=False``) takes it from the settings store only, so a lane process that
declares no store drops them. The placement of a lane-added backend then named
rungs the tier never offered and the whole load refused every call. A rung
dropped for an undeclared window is skipped with a log line; a rung the tiers
file never names still refuses; the customer read stays store-only; and the
lane delegate path (the in-process ``onex delegate`` caller) reads the overlay
files.
"""

from __future__ import annotations

import logging
import textwrap
from pathlib import Path

import pytest
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.routing.backend_placement import apply_backend_placements
from omnimarket.models.delegation import wire
from omnimarket.models.delegation.model_delegation_backend_placement import (
    ModelDelegationBackendPlacement,
    ModelPlacedDelegationBackend,
)
from omnimarket.models.delegation.wire import (
    parse_delegation_config_yaml,
    parse_delegation_config_yaml_reporting_unoffered,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_selection import (
    select_delegation_dispatch_port,
)
from tests.node_overlay_support import isolate_from_host_overlay_store

pytestmark = pytest.mark.unit

_TIERS_YAML = textwrap.dedent(
    """\
    tiers:
      - name: local
        cost_per_1k_tokens: 0.0
        models:
          - id: Qwen3.8-27B
            backend_id: local-coder
            use_for: [code_generation, test]
          - id: Qwen3.8-27B
            backend_id: local-heavy-reasoning
            use_for: [document, research]
          - id: Qwen3.8-27B
            backend_id: local-always
            max_context_tokens: 4096
            use_for: [document]
        eval_before_accept: false
        max_retries: 0
    """
)
_RUNGS = ("local-coder", "local-heavy-reasoning")


def _placed(fallback_for: tuple[str, ...]) -> ModelPlacedDelegationBackend:
    return ModelPlacedDelegationBackend(
        backend_id="local-omnipc2-chat",
        model_name="Qwen3.8-27B",
        placement=ModelDelegationBackendPlacement(
            tier="local", fallback_for=fallback_for, max_context_tokens=32768
        ),
    )


def _lane_process_declaring_no_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A lane process: no settings store, and only ``ONEX_SKILL_OVERLAY_ROOTS`` to read."""
    isolate_from_host_overlay_store(monkeypatch, tmp_path)

    def _none(_environ: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", _none)


def test_rung_dropped_for_an_undeclared_window_is_skipped_and_logged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _lane_process_declaring_no_store(monkeypatch, tmp_path)
    config, unoffered = parse_delegation_config_yaml_reporting_unoffered(_TIERS_YAML)
    assert unoffered == frozenset(_RUNGS)
    assert [m.backend_ref for m in config.tiers[0].models] == ["local-always"]

    with caplog.at_level(logging.WARNING):
        placed = apply_backend_placements(
            config, (_placed(_RUNGS),), unoffered_rungs=unoffered
        )

    assert [m.backend_ref for m in placed.tiers[0].models] == ["local-always"]
    for rung in _RUNGS:
        assert any(
            "local-omnipc2-chat" in r.getMessage() and rung in r.getMessage()
            for r in caplog.records
        )


def test_rung_the_tiers_file_never_names_still_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _lane_process_declaring_no_store(monkeypatch, tmp_path)
    config, unoffered = parse_delegation_config_yaml_reporting_unoffered(_TIERS_YAML)
    with pytest.raises(ProtocolConfigurationError, match="no-such-rung") as raised:
        apply_backend_placements(
            config,
            (_placed(("local-coder", "no-such-rung")),),
            unoffered_rungs=unoffered,
        )
    assert "local-omnipc2-chat" in str(raised.value)


def test_customer_read_stays_store_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code_budget_overlay_root: Path
) -> None:
    # A customer's clean install declares neither a settings store nor an overlay
    # root, so the overlay file that exists on disk is never reached (OMN-17427:
    # a process that does declare ONEX_SKILL_OVERLAY_ROOTS reads that root).
    assert (
        code_budget_overlay_root
        / "node_delegation_code_budget_compute"
        / "overlay.yaml"
    ).is_file()
    _lane_process_declaring_no_store(monkeypatch, tmp_path)
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    customer = parse_delegation_config_yaml(_TIERS_YAML)
    assert [m.backend_ref for m in customer.tiers[0].models] == ["local-always"]


def test_lane_read_with_files_offers_both_rungs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code_budget_overlay_root: Path
) -> None:
    _lane_process_declaring_no_store(monkeypatch, tmp_path)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(code_budget_overlay_root))
    config, unoffered = parse_delegation_config_yaml_reporting_unoffered(
        _TIERS_YAML, files=True
    )
    assert unoffered == frozenset()
    assert {m.backend_ref for m in config.tiers[0].models} >= set(_RUNGS)
    placed = apply_backend_placements(config, (_placed(_RUNGS),))
    assert [m.backend_ref for m in placed.tiers[0].models].count(
        "local-omnipc2-chat"
    ) == 2


def test_in_process_delegate_caller_reads_files_and_the_customer_runtime_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wire, "_lane_overlay_files", False)

    assert wire.lane_overlay_files_allowed() is False
    select_delegation_dispatch_port(None)
    assert wire.lane_overlay_files_allowed() is True
