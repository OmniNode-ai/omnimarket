# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_ci_summary_registry_compute (OMN-23505): golden, parity and refusals.

The shipped registry files are resolved through the node. Each refusal test fails
when the handler's validation is removed (test_control_*).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_ci_summary_registry_compute.handlers import (
    handler_ci_summary_registry as handler_module,
)
from omnimarket.nodes.node_ci_summary_registry_compute.handlers.handler_ci_summary_registry import (
    HandlerCiSummaryRegistry,
)
from omnimarket.nodes.node_ci_summary_registry_compute.models.model_ci_summary_registry import (
    ModelCiSummaryRegistry,
    ModelCiSummaryRegistryRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
SHIPPED_EXCLUSIONS = REPO / "scripts" / "ci" / "ci_summary_sweep_exclusions.json"
SHIPPED_CONTRACT = (
    REPO / "scripts" / "ci" / "ci_summary_external_check_modes.contract.json"
)
SHIPPED_OVERLAY = REPO / "scripts" / "ci" / "ci_summary_external_check_modes.json"
CONTRACT = {
    "contract": "ci_summary_external_check_modes",
    "version": 1,
    "modes": {"advisory": ["neutral"], "blocking": []},
    "entry_fields": ["mode", "reason"],
}
GOOD = {
    "mode": "advisory",
    "reason": "the reviewer reports neutral as its normal outcome",
}
CONTRACT_V2 = {
    "contract": "ci_summary_external_check_modes",
    "version": 2,
    "modes": {"advisory": ["neutral"], "blocking": [], "outside_service": ["failure"]},
    "entry_fields": ["mode", "reason"],
    "mode_fields": {"outside_service": ["owner", "service"]},
    "overlay_fields": ["default_owner"],
}
OUTSIDE = {"mode": "outside_service", "reason": "r", "owner": "o", "service": "s"}


def _resolve(**fields: object) -> ModelCiSummaryRegistry:
    return HandlerCiSummaryRegistry().handle(
        ModelCiSummaryRegistryRequest.model_validate(fields)
    )


def _resolve_v2(overlay: dict[str, object]) -> ModelCiSummaryRegistry:
    return _resolve(
        sweep_exclusions={},
        check_modes_contract=CONTRACT_V2,
        check_modes_overlay=overlay,
    )


def test_golden_shipped_exclusions_match_the_old_loader() -> None:
    raw = json.loads(SHIPPED_EXCLUSIONS.read_text(encoding="utf-8"))
    result = _resolve(
        sweep_exclusions=raw, check_modes_contract=CONTRACT, check_modes_overlay={}
    )
    assert result.refusals == []
    assert set(result.exclusions) == set(raw)
    for name, fields in raw.items():
        assert result.exclusions[name].model_dump() == fields


def test_golden_declared_modes_add_their_conclusions() -> None:
    overlay = {
        "Tessl Reviewer": GOOD,
        "Hard Gate": {"mode": "blocking", "reason": "blocks"},
    }
    result = _resolve(
        sweep_exclusions={}, check_modes_contract=CONTRACT, check_modes_overlay=overlay
    )
    assert result.check_modes == {"Tessl Reviewer": ["neutral"], "Hard Gate": []}
    assert result.refusals == []


def test_parity_resolution_is_deterministic() -> None:
    raw = json.loads(SHIPPED_EXCLUSIONS.read_text(encoding="utf-8"))
    one = _resolve(
        sweep_exclusions=raw,
        check_modes_contract=CONTRACT,
        check_modes_overlay={"A": GOOD},
    )
    two = _resolve(
        sweep_exclusions=raw,
        check_modes_contract=CONTRACT,
        check_modes_overlay={"A": GOOD},
    )
    assert one == two


@pytest.mark.parametrize(
    "entry",
    [
        {"mode": "advisory"},
        {"mode": "advisory", "reason": "  "},
        {"mode": "bogus", "reason": "x"},
        "not-a-dict",
    ],
    ids=["missing-reason", "blank-reason", "undeclared-mode", "non-dict"],
)
def test_error_malformed_overlay_entry_refuses_and_admits_nothing(
    entry: object,
) -> None:
    result = _resolve(
        sweep_exclusions={},
        check_modes_contract=CONTRACT,
        check_modes_overlay={"Bad": entry, "Good": GOOD},
    )
    assert "Bad" not in result.check_modes
    assert result.check_modes == {"Good": ["neutral"]}
    assert result.refusals == [
        "check-modes: Bad: needs non-empty text mode, reason and a declared mode"
    ]


def test_error_malformed_contract_refuses() -> None:
    result = _resolve(
        sweep_exclusions={},
        check_modes_contract={"entry_fields": []},
        check_modes_overlay={"A": GOOD},
    )
    assert result.check_modes == {}
    assert result.refusals[0].startswith("check-modes: unreadable or malformed")


def test_error_unreadable_file_refuses_both_registries() -> None:
    result = _resolve(
        sweep_exclusions_error="x.json: missing", check_modes_error="y.json: missing"
    )
    assert result.exclusions == {}
    assert result.check_modes == {}
    assert [r.split(":")[0] for r in result.refusals] == [
        "sweep-exclusions",
        "check-modes",
    ]


def test_error_malformed_exclusion_entry_refuses() -> None:
    result = _resolve(
        sweep_exclusions={"X": {"reason": "untyped"}},
        check_modes_contract=CONTRACT,
        check_modes_overlay={},
    )
    assert result.exclusions == {}
    assert result.refusals[0].startswith("sweep-exclusions: unreadable or malformed")


def test_control_without_validation_the_refusal_test_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failing control: with the overlay validation removed, a malformed entry is admitted."""

    def lax(
        spec: object, decls: object, error: str | None
    ) -> tuple[dict[str, list[str]], dict[str, str], list[str]]:
        assert isinstance(decls, dict)
        return {n: ["neutral"] for n in decls}, {}, []

    monkeypatch.setattr(handler_module, "_resolve_check_modes", lax)
    with pytest.raises(AssertionError):
        test_error_malformed_overlay_entry_refuses_and_admits_nothing(
            {"mode": "advisory"}
        )


def test_outside_service_entry_is_admitted_and_noted() -> None:
    result = _resolve_v2({"default_owner": "o", "Ext": OUTSIDE, "Rev": GOOD})
    assert result.refusals == []
    assert result.check_modes == {"Ext": ["failure"], "Rev": ["neutral"]}
    assert result.mode_notes == {
        "Ext": "red, outside service s, owner o",
        "Rev": "declared advisory",
    }


@pytest.mark.parametrize("missing", ["owner", "service"])
def test_outside_service_entry_without_a_mode_field_refuses(missing: str) -> None:
    entry = {k: v for k, v in OUTSIDE.items() if k != missing}
    result = _resolve_v2({"default_owner": "o", "Ext": entry})
    assert result.check_modes == {}
    assert result.refusals == [
        "check-modes: Ext: needs non-empty text mode, owner, reason, service "
        "and a declared mode"
    ]


@pytest.mark.parametrize("owner", [None, "  "])
def test_outside_service_overlay_without_default_owner_refuses(owner: object) -> None:
    overlay: dict[str, object] = {"Ext": OUTSIDE}
    if owner is not None:
        overlay["default_owner"] = owner
    result = _resolve_v2(overlay)
    assert result.check_modes == {}
    assert result.refusals[0].startswith("check-modes: unreadable or malformed")


def test_golden_shipped_check_modes_resolve_each_declared_check() -> None:
    contract = json.loads(SHIPPED_CONTRACT.read_text(encoding="utf-8"))
    overlay = json.loads(SHIPPED_OVERLAY.read_text(encoding="utf-8"))
    result = _resolve(
        sweep_exclusions={},
        check_modes_contract=contract,
        check_modes_overlay=overlay,
    )
    declared = {
        name: entry
        for name, entry in overlay.items()
        if name not in contract.get("overlay_fields", [])
    }
    assert declared
    assert result.refusals == []
    assert result.check_modes == {
        name: sorted(contract["modes"][entry["mode"]])
        for name, entry in declared.items()
    }


@pytest.mark.parametrize("missing", [None, [], "not-a-list-of-entries"])
def test_error_missing_or_non_object_registries_refuses(missing: object) -> None:
    result = _resolve(
        sweep_exclusions=missing,
        check_modes_contract=missing,
        check_modes_overlay=missing,
    )
    assert result.exclusions == {}
    assert result.check_modes == {}
    assert [r.split(":")[0] for r in result.refusals] == [
        "sweep-exclusions",
        "check-modes",
    ]
