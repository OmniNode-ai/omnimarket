# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One station per task of each plan line, read through the real plan loader and the compute handler.

The fixtures are generated, synthetic plans: each keeps the shape of a recorded line (bold-led task paragraphs,
``###`` task headings, a ``.tasks.yaml`` without waves, a wave manifest) and its task count, not its text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_factory_floor_input import (
    ModelFactoryFloorConfig,
    ModelFactoryFloorRequest,
    ModelFloorMerge,
    ModelFloorSelection,
    ModelFloorWatcher,
)
from omnimarket.nodes.node_factory_floor_compute.handlers import (
    handler_factory_floor,
)
from omnimarket.nodes.node_factory_floor_compute.models.model_factory_floor_output import (
    ModelFloorLine,
)
from omnimarket.nodes.node_factory_floor_effect.source_loader import (
    load_contract,
    load_plans,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 2, 15, 0, tzinfo=UTC)

# line name -> (shape, task count), the counts recorded for the six lines.
LINES: dict[str, tuple[str, int]] = {
    "context-line": ("paragraphs", 59),
    "compaction-line": ("headings", 19),
    "validators-line": ("paragraphs", 28),
    "runtime-line": ("paragraphs", 28),
    "interfaces-line": ("tasks_yaml", 6),
    "orchestration-line": ("waves", 20),
}


def _ids(shape: str, count: int) -> list[str]:
    prefix = {"headings": "CM.", "tasks_yaml": "VC.", "waves": "W1."}.get(shape, "T")
    return [f"{prefix}{n}" for n in range(1, count + 1)]


def _ticket(n: int) -> str:
    return f"OMN-{40000 + n}"


def _write(kb: Path, name: str, shape: str, count: int) -> None:
    plans = kb / "plans"
    plans.mkdir(parents=True, exist_ok=True)
    ids = _ids(shape, count)
    text = f"# {name}\n\n## Tasks\n\n"
    if shape == "paragraphs":
        text += "".join(
            f"**{task}. Step {n} ({_ticket(n)}).** Prose.\n\n"
            for n, task in enumerate(ids, 1)
        )
    elif shape == "headings":
        text += "".join(
            f"### {task} Step {n} ({_ticket(n)})\n\nProse.\n\n"
            for n, task in enumerate(ids, 1)
        )
    else:
        tasks: list[dict[str, Any]] = [
            {"id": task, "title": f"Step {n}", "tickets": [_ticket(n)]}
            for n, task in enumerate(ids, 1)
        ]
        tasks[1]["state"] = "active"
        if shape == "waves":
            for n, row in enumerate(tasks):
                row["wave"] = str(n // 5)
        (plans / f"{name}.tasks.yaml").write_text(
            yaml.safe_dump({"tasks": tasks}), encoding="utf-8"
        )
    (plans / f"{name}.md").write_text(text, encoding="utf-8")


def _config() -> ModelFactoryFloorConfig:
    path = NODES / "node_factory_floor_compute/contract.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelFactoryFloorConfig.model_validate(raw["config"])


def _draw(
    kb: Path,
    *,
    merges: tuple[ModelFloorMerge, ...] = (),
    config: ModelFactoryFloorConfig | None = None,
    **overrides: Any,
) -> dict[str, ModelFloorLine]:
    runtime = load_contract(NODES / "node_factory_floor_effect/contract.yaml").runtime
    rules: dict[str, Any] = {
        "heading_task_patterns": runtime.heading_task_patterns,
        "heading_section_rule": runtime.heading_sections,
    } | overrides
    plans = load_plans(
        kb=kb,
        plans_relpath="plans",
        manifest_suffix=runtime.manifest_suffix,
        header_keys=runtime.plan_header_keys,
        contains=(),
        plans_today=None,
        **rules,
    )
    result = handler_factory_floor.HandlerFactoryFloor().handle(
        ModelFactoryFloorRequest(
            generated_at=NOW,
            plans=plans,
            ledger=(),
            watcher=ModelFloorWatcher(last_tick=NOW, prs=(), merges=merges),
            config=config or _config(),
            selection=ModelFloorSelection(
                plan_path_contains=tuple(p.plan_path for p in plans),
                line_classes=("declared",),
            ),
        )
    )
    return {Path(line.plan_path).stem: line for line in result.lines}


def _stations(line: ModelFloorLine) -> list[tuple[str, str, tuple[str, ...]]]:
    return [(s.id, s.state, s.tickets) for s in line.stations]


def test_tasks_yaml_stations(tmp_path: Path) -> None:
    _write(tmp_path, "interfaces-line", "tasks_yaml", 6)
    line = _draw(tmp_path)["interfaces-line"]
    assert _stations(line) == [
        (f"VC.{n}", "active" if n == 2 else "prep", (_ticket(n),)) for n in range(1, 7)
    ]


@pytest.mark.parametrize(
    ("shape", "count"), [("paragraphs", 28), ("headings", 19)], ids=str
)
def test_heading_stations(tmp_path: Path, shape: str, count: int) -> None:
    _write(tmp_path, "line", shape, count)
    line = _draw(tmp_path)["line"]
    assert _stations(line) == [
        (task, "prep", (_ticket(n),)) for n, task in enumerate(_ids(shape, count), 1)
    ]


@pytest.mark.parametrize(
    "rule",
    [
        {"task_section_pattern": "no-such-section"},
        {"excluded_section_pattern": "tasks"},
        {"task_heading_pattern": r"^### (?P<id>ZZ\.\d+) (?P<title>.+)$"},
    ],
    ids=["section", "excluded", "heading"],
)
def test_heading_stations_rule_is_read_from_the_contract(
    tmp_path: Path, rule: dict[str, str]
) -> None:
    """With the paragraph patterns unable to match, changing any one section rule value draws no task station."""
    _write(tmp_path, "line", "headings", 3)
    declared = load_contract(
        NODES / "node_factory_floor_effect/contract.yaml"
    ).runtime.heading_sections
    only_sections = (r"^no paragraph task (?P<id>x)$",)
    control = _draw(tmp_path, heading_task_patterns=only_sections)["line"]
    changed = _draw(
        tmp_path,
        heading_task_patterns=only_sections,
        heading_section_rule=declared.model_copy(update=rule),
    )["line"]
    assert len(control.stations) == 3
    assert changed.stations == ()


@pytest.mark.parametrize("name", list(LINES))
def test_plan_shape_fixture(tmp_path: Path, name: str) -> None:
    shape, count = LINES[name]
    _write(tmp_path, name, shape, count)
    line = _draw(tmp_path)[name]
    assert [s.id for s in line.stations] == _ids(shape, count)
    assert [len(s.items) for s in line.stations] == [1] * count
    # The control: grouping by wave, the earlier behaviour, draws fewer stations than the plan has tasks.
    grouped = _config().model_copy(update={"station_grouping": "wave"})
    assert len(_draw(tmp_path, config=grouped)[name].stations) < count


@pytest.mark.parametrize("shape", ["paragraphs", "headings", "tasks_yaml", "waves"])
def test_pr_state_on_station(
    tmp_path: Path, shape: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "line", shape, 6)
    third = _ids(shape, 6)[2]
    merges = (
        ModelFloorMerge(
            key="omnimarket#9001",
            title=f"feat({_ticket(3)}): step three",
            merged_at=NOW,
        ),
    )
    before = {s.id: s.state for s in _draw(tmp_path)["line"].stations}
    after = {s.id: s for s in _draw(tmp_path, merges=merges)["line"].stations}
    assert [i for i, s in after.items() if s.state != before[i]] == [third]
    assert after[third].state == "integrating"
    assert after[third].prs == ("omnimarket#9001",)
    # The state comes from the merged-PR mapping: with it answering "not built", no second rule marks the station.
    monkeypatch.setattr(handler_factory_floor, "is_built", lambda *_: False)
    unmapped = {s.id: s.state for s in _draw(tmp_path, merges=merges)["line"].stations}
    assert unmapped[third] != "integrating"
