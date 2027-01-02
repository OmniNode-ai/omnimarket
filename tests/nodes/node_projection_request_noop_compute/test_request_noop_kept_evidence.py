# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28783: the files and bodies of the request-noop repair can be made again.

Everything expected here is read from the files under ``examples``: the program
requests, the stored model answers, the inventory of the repair's lines and the
lines the repair added. No line number, digest or text is typed into a test.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig

from omnimarket.nodes.node_frame_place_compute.handlers.handler_frame_place_compute import (
    HandlerFramePlaceCompute,
)
from omnimarket.nodes.node_frame_place_compute.models.model_frame_place_compute import (
    ModelFramePlaceComputeRequest,
)
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
)
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_layout import (
    HandlerNodeFrameLayout,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)
from omnimarket.nodes.node_projection_request_noop_compute.handlers import (
    handler_projection_request_noop_compute as handler_module,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_KEPT = Path(__file__).parent / "examples"


def _kept(name: str) -> Any:
    return json.loads((_KEPT / name).read_text(encoding="utf-8"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(path: str) -> str:
    return (_ROOT / path).read_bytes().decode("utf-8")


def _laid_out() -> dict[str, str]:
    result = HandlerNodeFrameLayout().handle(
        ModelNodeFrameLayoutRequest.model_validate_json(
            (_KEPT / "layout_request.json").read_text(encoding="utf-8")
        )
    )
    assert result.refusals == ()
    return {item.relative_path: item.content for item in result.files}


def _rows(path: str) -> list[dict[str, Any]]:
    return [row for row in _kept("inventory.json")["lines"] if row["file"] == path]


def _span(row: dict[str, Any]) -> tuple[int, int]:
    first, last = row["lines"].split("-")
    return int(first), int(last)


def _place(path: str, text: str, placement: dict[str, Any]) -> str:
    """One kept placement run over ``text``; the program's file, or ``text`` unchanged."""
    answers = _kept("model_answers.json")
    wanted = placement.get("answer_id")
    request = {
        "files": [
            {"file": {"relative_path": path, "content": text}, "sha256": _sha(text)}
        ],
        "answers": [
            {
                "answer_id": wanted,
                "text": answers[wanted]["answer"],
                "sha256": answers[wanted]["answer_sha256"],
            }
        ]
        if wanted
        else [],
        "placements": [placement],
    }
    result = HandlerFramePlaceCompute().handle(
        ModelFramePlaceComputeRequest.model_validate_json(json.dumps(request))
    )
    assert result.refusal is None
    return result.files[0].content if result.files else text


def test_files_come_from_kept_requests() -> None:
    written = _laid_out()
    package = Path(handler_module.__file__).parents[1].relative_to(_ROOT / "src")
    present = {
        path.relative_to(_ROOT).as_posix()
        for path in (_ROOT / "src" / package).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    assert present == {p for p in written if p.startswith(f"src/{package}/")}

    mixed = []
    for path, content in written.items():
        hand = [r for r in _rows(path) if r["written_by"] == "hand"]
        if not hand:
            assert (_ROOT / path).read_bytes() == content.encode("utf-8"), path
            continue
        mixed.append(path)
        lines = _text(path).splitlines(keepends=True)
        for row in hand:
            first, last = _span(row)
            assert _sha("".join(lines[first - 1 : last])) == row["sha256"], row["lines"]
        by_hand = {n for row in hand for n in range(_span(row)[0], _span(row)[1] + 1)}
        rest = "".join(x for n, x in enumerate(lines, 1) if n not in by_hand)
        assert rest.rstrip("\n") == content.rstrip("\n"), path
    assert mixed == [Path(handler_module.__file__).relative_to(_ROOT).as_posix()]


def test_files_come_from_kept_requests_for_the_writers_fallback() -> None:
    frame = HandlerNodeFrameCompute().handle(
        ModelNodeFrameComputeRequest.model_validate_json(
            (_KEPT / "fallback_frame_request.json").read_text(encoding="utf-8")
        )
    )
    assert frame.refusals == ()
    opening, body = _kept("fallback_place_request.json")["placements"]
    (framed,) = [
        item.content
        for item in frame.files
        if f"def {opening['name']}(" in item.content
        and "raise NotImplementedError" in item.content
    ]
    assert opening["source"] in framed

    path = opening["path"]
    committed = _text(path)
    opened = _place(path, committed, opening)
    assert opening["source"] in opened
    assert opened != committed
    assert _place(path, opened, body) == committed


def _function(path: str, name: str) -> str:
    text = _text(path)
    (node,) = [
        n
        for n in ast.parse(text).body
        if isinstance(n, ast.FunctionDef) and n.name == name
    ]
    lines = text.splitlines(keepends=True)
    return "".join(lines[node.lineno - 1 : node.end_lineno])


def _unfenced(answer: str) -> str:
    lines = answer.strip().split("\n")
    if lines[0].startswith("```") and lines[-1] == "```":
        lines = lines[1:-1]
    return "\n".join(lines) + "\n"


def test_bodies_are_the_stored_answers() -> None:
    answers = _kept("model_answers.json")
    handler = Path(handler_module.__file__).relative_to(_ROOT).as_posix()
    opening = _kept("fallback_place_request.json")["placements"][0]
    homes = {handler_module.request_noop.__name__: handler}
    homes[opening["name"]] = opening["path"]
    assert set(answers) == set(homes)
    for name, record in answers.items():
        assert _sha(record["question"]) == record["question_sha256"], name
        assert _sha(record["answer"]) == record["answer_sha256"], name
        assert record["model"], name
        assert _function(homes[name], name) == _unfenced(record["answer"]), name
        assert any(
            record["run_id"] in row["written_by"] for row in _rows(homes[name])
        ), name
    layout = _kept("layout_request.json")
    for body in layout["frame"]["bodies"]:
        assert body["source"] == _unfenced(answers[body["name"]]["answer"])
    for digest in layout["body_digests"]:
        assert digest["sha256"] == _sha(_unfenced(answers[digest["name"]]["answer"]))


def _covered(path: str, lines: list[str]) -> set[int]:
    """Present line numbers the inventory covers in ``path``.

    A file unchanged since the inventory was written must hold each row at its
    recorded numbers. After an unrelated edit of a shared file a row is found by
    its text.
    """
    rows = _rows(path)
    moved = any(r.get("file_sha256", "") != _sha("".join(lines)) for r in rows)
    covered: set[int] = set()
    for row in rows:
        first, last = _span(row)
        size = last - first + 1
        starts = (
            range(1, len(lines) - size + 2)
            if moved and "file_sha256" in row
            else [first]
        )
        found = [
            s
            for s in starts
            if _sha("".join(lines[s - 1 : s - 1 + size])) == row["sha256"]
        ]
        assert found, f"{path}:{row['lines']}"
        for start in found:
            covered.update(range(start, start + size))
    return covered


def test_bodies_are_the_stored_answers_and_the_inventory_covers_the_repair() -> None:
    added = _kept("repair_added_lines.json")["files"]
    assert {row["file"] for row in _kept("inventory.json")["lines"]} == set(added)
    for path, hunks in added.items():
        lines = _text(path).splitlines(keepends=True)
        covered = _covered(path, lines)
        if all("file_sha256" not in row for row in _rows(path)):
            # A file the repair created: the rows tile it whole.
            assert covered == set(range(1, len(lines) + 1)), path
            continue
        bare = [line.rstrip("\n") for line in lines]
        for hunk in hunks:
            assert any(
                bare[i : i + len(hunk)] == hunk
                and set(range(i + 1, i + 1 + len(hunk))) <= covered
                for i in range(len(bare))
            ), f"{path}: {hunk[0]!r}"


def _config(container: ModelONEXContainer) -> ModelDomainPluginConfig:
    return ModelDomainPluginConfig(
        container=container,
        event_bus=None,
        correlation_id=uuid4(),
        input_topic="",
        output_topic="",
        consumer_group="",
    )


def test_a_decision_that_cannot_be_built_raises_as_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _CannotBeBuiltError(Exception):
        pass

    def refuse(_self: object) -> None:
        raise _CannotBeBuiltError

    monkeypatch.setattr(
        handler_module.HandlerProjectionRequestNoopCompute, "__init__", refuse
    )
    container = ModelONEXContainer(enable_service_registry=True)
    with pytest.raises(_CannotBeBuiltError):
        asyncio.run(
            handler_module.PluginProjectionRequestNoop().wire_handlers(
                _config(container)
            )
        )


# Run in a fresh interpreter with the built wheel first on the path: what the
# wheel's own entry point loads is asked for the decision under the writer's key.
_LOADED = """
import asyncio, importlib.metadata, inspect, json, sys, uuid

site = sys.argv[1]
sys.path.insert(0, site)
(entry,) = [
    point
    for dist in importlib.metadata.distributions(path=[site])
    for point in dist.entry_points
    if point.group == "onex.domain_plugins" and point.name == "projection_request_noop"
]
plugin_class = entry.load()

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig

from omnimarket.models import model_projection_request_noop as records
from omnimarket.nodes.node_projection_delegation.handlers import (
    handler_runtime_writer as writer,
)


async def main():
    container = ModelONEXContainer(enable_service_registry=True)
    config = ModelDomainPluginConfig(
        container=container, event_bus=None, correlation_id=uuid.uuid4(),
        input_topic="", output_topic="", consumer_group="",
    )
    plugin = plugin_class()
    before = await container.service_registry.resolve_all_services(writer._DECISION)
    wired = await plugin.wire_handlers(config)
    after = await container.service_registry.resolve_all_services(writer._DECISION)
    handle = container.get_service_async
    decision = await handle(writer._DECISION)
    answers = {}
    for held in (True, False):
        facts = records.ModelRequestNoopFacts(
            is_request=True, projected=False, has_tenant=True,
            has_run_id=True, has_prompt=True, held=held,
        )
        reason = decision.handle(
            records.ModelProjectionRequestNoopComputeRequest(facts=facts)
        ).request_noop.reason
        answers[str(held)] = None if reason is None else reason.value
    print(json.dumps({
        "module_file": inspect.getfile(plugin_class),
        "writer_file": inspect.getfile(writer),
        "before": len(before),
        "wired": wired.success,
        "handlers": [type(found).__name__ for found in after],
        "answers": answers,
    }))


asyncio.run(main())
"""


def test_the_registered_entry_point_loads_from_an_isolated_build(
    tmp_path: Path,
) -> None:
    group = tomllib.loads(_text("pyproject.toml"))["project"]["entry-points"][
        "onex.domain_plugins"
    ]
    named = handler_module.PluginProjectionRequestNoop.__name__
    assert [k for k, v in group.items() if v.endswith(f":{named}")] == [
        handler_module.PLUGIN_ID
    ]

    uv = shutil.which("uv")
    assert uv is not None
    built = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(tmp_path / "wheel"), str(_ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    (wheel,) = (tmp_path / "wheel").glob("*.whl")
    site = tmp_path / "site"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)

    ran = subprocess.run(
        [sys.executable, "-I", "-c", _LOADED, str(site)],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert ran.returncode == 0, ran.stderr
    seen = json.loads(ran.stdout.strip().splitlines()[-1])
    module_file = Path(seen["module_file"])
    assert module_file.is_relative_to(site)
    assert Path(seen["writer_file"]).is_relative_to(site)
    assert module_file.read_bytes() == Path(handler_module.__file__).read_bytes()
    assert (seen["before"], seen["wired"]) == (0, True)
    assert seen["handlers"] == [
        handler_module.HandlerProjectionRequestNoopCompute.__name__
    ]
    assert seen["answers"] == {"True": "skipped", "False": None}
