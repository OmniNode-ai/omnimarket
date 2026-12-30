# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-brief pack carries the contracts of the parts the named files work with (OMN-25556 AC5).

The reading is made by ``node_enola_graph_effect`` over the small repository of its own tests,
on the facts the pinned release wrote for it; only the tool's process is replaced. One file
added here imports a name the graph has a symbol for and names it has not.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from omnimarket.enums.enum_lane_brief_tier import EnumLaneBriefRung, EnumLaneBriefTier
from omnimarket.models.context_pack_orchestrator.model_lane_brief_context import (
    ModelLaneBriefContextPack,
    ModelLaneBriefContextRequest,
    ModelLaneBriefExemplarCandidate,
    ModelLaneBriefExemplarChoice,
)
from omnimarket.models.enola_graph import ModelEnolaPart, ModelEnolaPartReading
from omnimarket.nodes.node_context_pack_orchestrator.handlers.handler_lane_brief_context_pack import (
    HandlerLaneBriefContextPack,
    LaneBriefContextRefusedError,
)
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaSettings,
)
from tests.test_node_enola_graph_effect import _commit, _read
from tests.test_node_enola_graph_effect import settings as enola_settings

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("promoted_context_profile_routing"),
]

__all__ = ["enola_settings"]

NAMED = "src/shop/needs.py"
# Line 1 to 3 of src/shop/prices.py is ``class Price``; RATE_TABLE is nowhere in the graph.
NEEDS = """\
from __future__ import annotations

import json

from shop.nodes.node_writer_effect import NodeWriterEffect
from shop.nodes.node_writer_effect.handlers.handler_writer import RowWriter
from shop.prices import RATE_TABLE
from till.a import x


def need() -> None:
    from .prices import Price as Cost
"""


class _Local:
    name = EnumLaneBriefRung.LOCAL

    def select(
        self,
        request: ModelLaneBriefContextRequest,
        candidates: Sequence[ModelLaneBriefExemplarCandidate],
    ) -> ModelLaneBriefExemplarChoice:
        return ModelLaneBriefExemplarChoice(path=NAMED, excerpt="def need()")


class _Unused:
    def __init__(self, name: EnumLaneBriefRung) -> None:
        self.name = name

    def select(
        self,
        request: ModelLaneBriefContextRequest,
        candidates: Sequence[ModelLaneBriefExemplarCandidate],
    ) -> ModelLaneBriefExemplarChoice:
        raise AssertionError("the local rung selects")


class _Reader:
    def read(self, request: ModelLaneBriefContextRequest) -> str:
        return "importers: none"


def _pack(
    reading: ModelEnolaPartReading | None,
    *,
    files: tuple[str, ...] = (NAMED,),
    repository: str = "shop",
) -> ModelLaneBriefContextPack:
    handler = HandlerLaneBriefContextPack(
        rungs=[
            _Local(),
            _Unused(EnumLaneBriefRung.GLM),
            _Unused(EnumLaneBriefRung.SONNET),
        ],
        readers={
            EnumLaneBriefTier.GRAPH_ANSWERS: _Reader(),
            EnumLaneBriefTier.TESTS_AND_CI: _Reader(),
        },
    )
    return handler.handle(
        ModelLaneBriefContextRequest(
            ticket="OMN-1",
            lane="lane-a",
            task="add a check",
            repository=repository,
            files_to_touch=files,
            exemplar_candidates=(
                ModelLaneBriefExemplarCandidate(path=NAMED, text=NEEDS),
            ),
            contract_reading=reading,
        )
    )


def _graph_tier(pack: ModelLaneBriefContextPack) -> str:
    return pack.body.split("## graph_answers\n")[1].split("\n\n## ")[0]


@pytest.fixture
def reading(enola_settings: ModelEnolaSettings) -> ModelEnolaPartReading:
    from pathlib import Path

    clone = Path(next(r.clone for r in enola_settings.repos if r.name == "shop"))
    _commit(clone, {NAMED: NEEDS}, "needs")
    result = _read(
        enola_settings,
        ref="needs",
        part_files=(NAMED, "src/shop/absent.py", "pyproject.toml"),
    )
    assert result.status == "completed", result.reason
    assert result.part_reading is not None
    return result.part_reading


def test_the_node_links_the_imported_parts_to_their_ranges(
    reading: ModelEnolaPartReading,
) -> None:
    found = {p.name: (p.path, p.line, p.end_line) for p in reading.parts}
    assert found == {
        "shop.nodes.node_writer_effect.NodeWriterEffect": (
            "src/shop/nodes/node_writer_effect/__init__.py",
            1,
            2,
        ),
        # A re-export the graph has no edge for, a constant, and another repository.
        "shop.nodes.node_writer_effect.handlers.handler_writer.RowWriter": (
            None,
            None,
            None,
        ),
        "shop.prices.RATE_TABLE": (None, None, None),
        "till.a.x": (None, None, None),
        "shop.prices.Price": ("src/shop/prices.py", 1, 3),
    }
    assert {p.imported_by for p in reading.parts} == {NAMED}
    assert reading.files_read == (NAMED,)
    assert reading.files_unread == ("src/shop/absent.py", "pyproject.toml")


def test_the_pack_carries_the_ranges_and_marks_the_unlinked_names(
    reading: ModelEnolaPartReading,
) -> None:
    tier = _graph_tier(_pack(reading, files=(NAMED, "src/shop/absent.py")))
    assert tier.startswith("importers: none\n")
    assert f"at {reading.sha}" in tier
    assert "- src/shop/prices.py:1-3 Price\n" in tier
    assert (
        "- src/shop/nodes/node_writer_effect/__init__.py:1-2 NodeWriterEffect" in tier
    )
    assert "- NOT LINKED shop.prices.RATE_TABLE, imported by " + NAMED in tier
    assert "- NOT LINKED till.a.x, imported by " + NAMED in tier
    assert "- NOT READ src/shop/absent.py" in tier
    # The range is a pointer: the definition's text is not copied into the pack.
    assert "def total" not in tier


def test_the_ranges_are_inside_the_hashed_pack(
    reading: ModelEnolaPartReading,
) -> None:
    moved = reading.model_copy(
        update={
            "parts": (
                ModelEnolaPart(
                    name="shop.prices.Price",
                    imported_by=NAMED,
                    path="src/shop/prices.py",
                    line=2,
                    end_line=3,
                ),
            )
        }
    )
    assert _pack(reading).final_pack_hash != _pack(moved).final_pack_hash


def test_a_named_file_outside_the_reading_is_marked(
    reading: ModelEnolaPartReading,
) -> None:
    tier = _graph_tier(_pack(reading, files=(NAMED, "src/shop/tools.py")))
    assert "- NOT READ src/shop/tools.py" in tier


def test_only_the_parts_of_the_named_files_are_carried(
    reading: ModelEnolaPartReading,
) -> None:
    tier = _graph_tier(_pack(reading, files=("src/shop/tools.py",)))
    assert "src/shop/prices.py" not in tier
    assert "- NOT READ src/shop/tools.py" in tier


def test_no_reading_is_said_and_never_reads_as_no_parts() -> None:
    assert "no Enola reading was supplied" in _graph_tier(_pack(None))


def test_a_reading_of_another_repository_is_refused(
    reading: ModelEnolaPartReading,
) -> None:
    with pytest.raises(LaneBriefContextRefusedError, match="reading of shop"):
        _pack(reading, repository="omnimarket")


def test_half_a_range_is_refused() -> None:
    with pytest.raises(ValidationError, match="come together"):
        ModelEnolaPart(name="a.B", imported_by="src/a/c.py", path="src/a/b.py")
