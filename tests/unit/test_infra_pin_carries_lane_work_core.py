"""The omnibase-infra pin must lock an omnibase-core that carries the lane work models.

The composed runtime image takes its omnibase-core from the omnibase_infra
release this repository pins, not from this repository's own core pin. The
infra dev tag ``dev-20261127114051-8a0554e6d4d4`` locks core
``dev-20261126053711-ce48c176d269``, which has no
``omnibase_core.models.lane_work``; the lane work projection writer then fails
to import in the image and the runtime kernel restarts. The first infra dev tag
that locks a core with the lane work models and the overlay_pr_needed event
kind is ``dev-20261129071602-bbf32068f990`` (core
``dev-20261129034636-6b3bad5d9476``). Dev tags sort by their timestamp.
"""

import re
import tomllib
from pathlib import Path

import pytest

_PYPROJECT = Path(__file__).parent.parent.parent / "pyproject.toml"
_FIRST_INFRA_TAG_WITH_LANE_WORK_CORE = "dev-20261129071602-bbf32068f990"
_FIRST_MEMORY_TAG_WITH_LANE_WORK_CORE = "dev-20261129072456-a85c8e31bd28"
_DEV_TAG = re.compile(r"^dev-(\d{14})-[0-9a-f]{12}$")


def _infra_tag(pyproject_text: str) -> str:
    sources = tomllib.loads(pyproject_text)["tool"]["uv"]["sources"]
    tag = sources["omnibase-infra"]["tag"]
    assert isinstance(tag, str)
    return tag


def _memory_tag(pyproject_text: str) -> str:
    sources = tomllib.loads(pyproject_text)["tool"]["uv"]["sources"]
    tag = sources["omninode-memory"]["tag"]
    assert isinstance(tag, str)
    return tag


def _carries_lane_work_core(
    tag: str, first: str = _FIRST_INFRA_TAG_WITH_LANE_WORK_CORE
) -> bool:
    match = _DEV_TAG.match(tag)
    floor = _DEV_TAG.match(first)
    assert match is not None
    assert floor is not None
    return match.group(1) >= floor.group(1)


@pytest.mark.unit
def test_omnibase_infra_pin_locks_a_core_with_the_lane_work_models() -> None:
    tag = _infra_tag(_PYPROJECT.read_text(encoding="utf-8"))
    assert _carries_lane_work_core(tag), (
        f"omnibase-infra pin {tag} locks a core without omnibase_core.models.lane_work"
    )


@pytest.mark.unit
def test_the_infra_tag_before_the_lane_work_core_is_refused() -> None:
    assert not _carries_lane_work_core("dev-20261127114051-8a0554e6d4d4")
    assert _carries_lane_work_core(_FIRST_INFRA_TAG_WITH_LANE_WORK_CORE)


@pytest.mark.unit
def test_omninode_memory_pin_does_not_regress_below_the_lane_work_core_tag() -> None:
    tag = _memory_tag(_PYPROJECT.read_text(encoding="utf-8"))
    assert _carries_lane_work_core(tag, _FIRST_MEMORY_TAG_WITH_LANE_WORK_CORE), (
        f"omninode-memory pin {tag} locks a core without omnibase_core.models.lane_work"
    )


@pytest.mark.unit
def test_the_memory_tag_before_the_lane_work_core_is_refused() -> None:
    assert not _carries_lane_work_core(
        "dev-20261120144838-db14a337f1ab", _FIRST_MEMORY_TAG_WITH_LANE_WORK_CORE
    )
    assert _carries_lane_work_core(
        _FIRST_MEMORY_TAG_WITH_LANE_WORK_CORE, _FIRST_MEMORY_TAG_WITH_LANE_WORK_CORE
    )
