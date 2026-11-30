# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26783: every criterion_hash reader accepts bare hex or ``sha256:<hex>``.

Core's secret scan flags a bare 64-hex digest, so contracts will carry the
``sha256:`` form. Each reader compares on the bare digest; a bare-hex contract
keeps working. Nothing here writes a prefixed contract: the renderers accept
either form and still emit the bare digest.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    is_accepted_binding,
    self_accepted_bindings,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)
from omnimarket.nodes.node_pr_lifecycle_fix_effect.handlers.occ_evidence_stamp import (
    render_accepted_ac_binding,
    render_draft_ac_binding,
)
from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

_TEXT = "AC1: first -- falsifier: uv run pytest a.py"
_HEX = criterion_hash(_TEXT)
_PREFIXED = f"sha256:{_HEX}"
_DESCRIPTION = f"## Acceptance criteria\n\n- [ ] {_TEXT}\n"


def _item(hash_value: str) -> dict[str, object]:
    return {
        "id": "dod-1",
        "ac_bindings": [
            {
                "label": "AC1",
                "criterion_hash": hash_value,
                "proposed_by": "lane-a",
                "accepted_by": "lane-b",
                "accepted_at": "2026-11-29T00:00:00Z",
            }
        ],
    }


@pytest.mark.parametrize("pinned", [_HEX, _PREFIXED])
def test_criteria_drift_compares_on_bare_digest(pinned: str) -> None:
    pins = extract_criteria_pins({}, [_item(pinned)])
    assert pins is not None
    assert pins.bindings[0].criterion_hash == _HEX
    drift, _ = compare_criteria(pins, "OMN-1", _DESCRIPTION)
    assert drift == ()


def test_criteria_drift_prefixed_edit_still_detected() -> None:
    pins = extract_criteria_pins({}, [_item(_PREFIXED)])
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-1", _DESCRIPTION.replace("first", "other"))
    assert [d.label for d in drift] == ["AC1"]


def test_independent_acceptance_matches_across_forms() -> None:
    binding = {
        "label": "AC1",
        "criterion_hash": _HEX,
        "proposed_by": "lane-a",
    }
    independent = {
        "label": "AC1",
        "criterion_hash": _PREFIXED,
        "proposed_by": "lane-a",
        "accepted_by": "lane-b",
        "accepted_at": "2026-11-29T00:00:00Z",
    }
    items = [
        {"id": "dod-1", "ac_bindings": [binding]},
        {"id": "dod-2", "ac_bindings": [independent]},
    ]
    assert is_accepted_binding(independent)
    assert self_accepted_bindings(items) == ()


@pytest.mark.parametrize("given", [_HEX, _PREFIXED, f" SHA256:{_HEX.upper()} "])
def test_renderers_accept_both_forms_and_write_bare(given: str) -> None:
    draft = render_draft_ac_binding(
        label="AC1", criterion_hash=given, proposed_by="lane-a"
    )
    accepted = render_accepted_ac_binding(
        label="AC1",
        criterion_hash=given,
        proposed_by="lane-a",
        accepted_by="lane-b",
        accepted_at=datetime(2026, 11, 29, tzinfo=UTC),
    )
    for rendered in (draft, accepted):
        assert f'criterion_hash: "{_HEX}"' in rendered
        assert "sha256:" not in rendered


def test_renderer_still_refuses_short_digest() -> None:
    with pytest.raises(ValueError, match="sha256"):
        render_draft_ac_binding(
            label="AC1", criterion_hash="sha256:abc", proposed_by="lane-a"
        )
