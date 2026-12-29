# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-brief pack names the rung per judgement tier and refuses a Claude rung (OMN-25556 AC1)."""

from __future__ import annotations

import pytest

from omnimarket.enums.enum_lane_brief_tier import (
    MODEL_SELECTED_TIERS,
    EnumLaneBriefRung,
    EnumLaneBriefTier,
)
from omnimarket.nodes.node_context_pack_orchestrator.handlers import (
    handler_lane_brief_context_pack as module,
)

from .test_lane_brief_context_profile import _handler, _request, _Rung, _rungs

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("promoted_context_profile_routing"),
]


@pytest.mark.parametrize(
    ("failing", "assembled_by"),
    [
        ((), EnumLaneBriefRung.LOCAL),
        ((EnumLaneBriefRung.LOCAL,), EnumLaneBriefRung.GLM),
    ],
)
def test_lane_brief_rung_binding_pack_names_the_rung_per_judgement_tier(
    failing: tuple[EnumLaneBriefRung, ...], assembled_by: EnumLaneBriefRung
) -> None:
    rungs = _rungs(**{r.value: _Rung(r, fail="down") for r in failing})
    built = _handler(rungs).handle(_request())
    named = {
        t.tier: t.rungs[-1].rung for t in built.tiers if t.tier in MODEL_SELECTED_TIERS
    }
    assert named == {EnumLaneBriefTier.EXEMPLAR: assembled_by}


def test_lane_brief_rung_binding_claude_rung_is_refused_before_the_pack_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hashed: list[bytes] = []
    real_sha256 = module.hashlib.sha256

    def _sha256(data: bytes) -> object:
        hashed.append(data)
        return real_sha256(data)

    monkeypatch.setattr(module.hashlib, "sha256", _sha256)
    _handler().handle(_request())
    assert [d for d in hashed if d.startswith(b"## ")], "the recorder sees a pack hash"
    hashed.clear()
    rungs = _rungs(
        local=_Rung(EnumLaneBriefRung.LOCAL, fail="lab host timed out"),
        glm=_Rung(EnumLaneBriefRung.GLM, fail="quota"),
    )

    with pytest.raises(module.LaneBriefContextRefusedError) as raised:
        _handler(rungs).handle(_request())

    refused = raised.value
    assert isinstance(refused, module.LaneBriefClaudeRungRefusedError)
    assert refused.tier is EnumLaneBriefTier.EXEMPLAR
    assert refused.rung is EnumLaneBriefRung.SONNET
    assert "local: lab host timed out; glm: quota" in str(refused)
    # the profile is hashed while resolving; no pack body ever is
    assert [d for d in hashed if d.startswith(b"## ")] == []
    # refused without asking Claude to do the work
    assert [r.calls for r in rungs] == [1, 1, 0]
