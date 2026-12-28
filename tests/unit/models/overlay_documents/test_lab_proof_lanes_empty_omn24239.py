# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab proof lane list may name no lane, because every reader of it refuses an empty list (OMN-24239 AC44, AC45).

The declared write route refused an empty selected list, so the last lane could never be taken out through it.
An entry with ``allow_empty_list: true`` renders the empty list as ``[]``; every other entry, and every other
shape of "no value", is still refused before any GitHub call. The readers are read from an omnibase_infra
checkout: each place that reads the variable hands it to the lane resolver, and the resolver is run on the value
the declared write sends. The write scenarios share the recorded fake transport of test_handler_repo_variable.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_lab_proof_lanes_overlay import (
    ModelLabProofLanesOverlay,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_github_repo_write import (
    HandlerGithubRepoWriteEffect,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteMode,
    EnumRepoWriteRefusal,
    ModelRepoWriteCompleted,
    ModelRepoWriteConfig,
    ModelRepoWriteFailed,
)
from omnimarket.nodes.node_github_repo_write_effect.overlay import (
    ModelRepoVariablesEntry,
    ModelRepoWriteOverlay,
)
from omnimarket.nodes.node_github_repo_write_effect.services.repo_variable import (
    get_variable_request,
    update_variable_request,
    variable_digest,
)
from tests.unit.models.overlay_documents.lane_list_reader_files import (
    RESOLVER,
    reader_checkout,
)
from tests.unit.nodes.node_github_repo_write_effect.test_handler_repo_variable import (
    _NOW,
    _REPO,
    _SET,
    _handler,
    _NoClaims,
    _overlay,
    _Recorded,
    _repo_variable,
    _variable_value,
)

pytestmark = pytest.mark.unit

_VAR = "LAB_ITEMS_VAR"
_SOURCE = f"lab/docs/{_VAR}.yaml"
_BEFORE = '[{"name":"a-one"}]'
_GET_VAR = get_variable_request(_REPO, _VAR)
_EMPTY_UPDATE = update_variable_request(_REPO, _VAR, "[]")


def _entry(**extra: object) -> ModelRepoVariablesEntry:
    return ModelRepoVariablesEntry.model_validate(
        {
            "repository": _REPO,
            "name": _VAR,
            "source": _SOURCE,
            "format": "json_compact",
            "select": "items",
            **extra,
        }
    )


def _allowing() -> ModelRepoWriteOverlay:
    return _overlay(entries=(_entry(allow_empty_list=True),))


def _document(root: Path, items_line: str) -> None:
    path = root / _SOURCE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"variable: {_VAR}\nrepository: {_REPO}\n{items_line}", encoding="utf-8"
    )


async def test_the_last_element_is_taken_out_when_the_entry_allows_an_empty_list(
    tmp_path: Path,
) -> None:
    _document(tmp_path, "items: []\n")
    transport = _Recorded(
        [
            (_GET_VAR, _variable_value(_VAR, _BEFORE)),
            (_EMPTY_UPDATE, _variable_value(_VAR, "[]")),
        ]
    )
    result = await _handler(transport, tmp_path, _allowing()).handle(
        _repo_variable(_SET, _VAR)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    assert result.variable_digest == variable_digest("[]")
    assert transport.sent == [_GET_VAR, _EMPTY_UPDATE]


async def test_an_empty_list_is_still_refused_when_the_entry_does_not_allow_it(
    tmp_path: Path,
) -> None:
    _document(tmp_path, "items: []\n")
    transport = _Recorded([])
    result = await _handler(transport, tmp_path, _overlay(entries=(_entry(),))).handle(
        _repo_variable(_SET, _VAR)
    )
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.VARIABLE_SOURCE_UNREADABLE
    assert transport.sent == []


@pytest.mark.parametrize(
    "items_line",
    ["", "items:\n", "items: {}\n", 'items: ""\n'],
    ids=["no-key", "null", "empty-mapping", "empty-string"],
)
async def test_only_an_empty_list_counts_as_shortened_to_nothing(
    tmp_path: Path, items_line: str
) -> None:
    _document(tmp_path, items_line)
    transport = _Recorded([])
    result = await _handler(transport, tmp_path, _allowing()).handle(
        _repo_variable(_SET, _VAR)
    )
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.VARIABLE_SOURCE_UNREADABLE
    assert transport.sent == []


@pytest.mark.parametrize("fmt", ["text", "scalar"])
def test_allow_empty_list_is_only_for_a_json_compact_entry(fmt: str) -> None:
    select = {"select": "items"} if fmt == "scalar" else {}
    with pytest.raises(ValidationError, match="allow_empty_list"):
        ModelRepoVariablesEntry.model_validate(
            {
                "repository": _REPO,
                "name": _VAR,
                "source": _SOURCE,
                "format": fmt,
                "allow_empty_list": True,
                **select,
            }
        )


def test_an_inline_empty_list_needs_the_same_leave() -> None:
    inline = {
        "repository": _REPO,
        "name": _VAR,
        "format": "json_compact",
        "value": [],
    }
    with pytest.raises(ValidationError, match="empty"):
        ModelRepoVariablesEntry.model_validate(inline)
    entry = ModelRepoVariablesEntry.model_validate({**inline, "allow_empty_list": True})
    assert entry.value == []


def test_the_proof_lanes_document_may_declare_no_lane_but_must_name_the_key() -> None:
    document = {
        "schema_version": 1,
        "variable": "LAB_PROOF_LANES_JSON",
        "repository": "OmniNode-ai/omnibase_infra",
        "lanes": [],
    }
    overlay = ModelLabProofLanesOverlay.model_validate(document)
    assert json.loads(overlay.render_variable_value()) == []
    del document["lanes"]
    with pytest.raises(ValidationError):
        ModelLabProofLanesOverlay.model_validate(document)


# --- the lane list itself ------------------------------------------------------

_LANES_VAR = "LAB_PROOF_LANES_JSON"
_LANES_REPO = "OmniNode-ai/omnibase_infra"
_LANES_SOURCE = "lab_proof_lanes/overlay.yaml"
_LANES_GET = get_variable_request(_LANES_REPO, _LANES_VAR)
_LANES_EMPTY_UPDATE = update_variable_request(_LANES_REPO, _LANES_VAR, "[]")
_LANES_EXPRESSION = re.compile(
    rf"\$\{{\{{(?:(?!\}}\}}).)*vars\.{_LANES_VAR}", re.DOTALL
)


async def _declared_write_of_no_lane(root: Path) -> str:
    """Declare no lane, run the declared write and return the value it sent to GitHub."""
    document = {
        "schema_version": 1,
        "variable": _LANES_VAR,
        "repository": _LANES_REPO,
        "lanes": [],
    }
    ModelLabProofLanesOverlay.model_validate(document)
    path = root / _LANES_SOURCE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    transport = _Recorded(
        [
            (_LANES_GET, _variable_value(_LANES_VAR, '[{"name":"lane-a"}]')),
            (_LANES_EMPTY_UPDATE, _variable_value(_LANES_VAR, "[]")),
        ]
    )
    entry = ModelRepoVariablesEntry.model_validate(
        {
            "repository": _LANES_REPO,
            "name": _LANES_VAR,
            "source": _LANES_SOURCE,
            "format": "json_compact",
            "select": "lanes",
            "allow_empty_list": True,
        }
    )
    handler = HandlerGithubRepoWriteEffect(
        transport,
        claim_lookup=_NoClaims(),
        runtime_claims_dir="",
        config=ModelRepoWriteConfig(
            github_mode=EnumRepoWriteMode.DRY_RUN,
            github_mode_by_repository={_LANES_REPO: EnumRepoWriteMode.ENFORCE},
        ),
        clock=lambda: _NOW,
        overlay=_overlay(entries=(entry,)),
        variable_source_root=root,
    )
    result = await handler.handle(_repo_variable(_SET, _LANES_VAR, repo=_LANES_REPO))
    assert isinstance(result, ModelRepoWriteCompleted)
    assert transport.sent == [_LANES_GET, _LANES_EMPTY_UPDATE]
    body = transport.sent[-1].body
    assert body is not None
    return str(body["value"])


# --- every reader of the lane list ---------------------------------------------


def _resolver(checkout: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "resolve_lab_lane_omn24239", checkout / RESOLVER
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _reads(node: object, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """The paths under ``node`` where the workflow reads the lane list variable.

    A read is an expression or a condition that names it; a description that only names it is not one.
    """
    if isinstance(node, dict):
        return [
            found
            for key, value in node.items()
            for found in _reads(value, (*path, key))
        ]
    if isinstance(node, list):
        return [
            found
            for index, value in enumerate(node)
            for found in _reads(value, (*path, index))
        ]
    if not isinstance(node, str) or f"vars.{_LANES_VAR}" not in node:
        return []
    if _LANES_EXPRESSION.search(node) or path[-1] == "if":
        return [path]
    return []


def _reader_steps(checkout: Path) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Every read of the variable in the workflows and actions, as (file, job, resolver step).

    A read that is not the ``lanes-json`` input of a resolver step fails here: nothing shows that it refuses.
    """
    steps: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    files = sorted((checkout / ".github").rglob("*.yml")) + sorted(
        (checkout / ".github").rglob("*.yaml")
    )
    for file in files:
        document = yaml.safe_load(file.read_text(encoding="utf-8"))
        for path in _reads(document):
            where = f"{file.name}: {'.'.join(str(part) for part in path)}"
            assert len(path) == 6, f"{where} reads the list outside a resolver step"
            assert (path[0], path[2], path[4], path[5]) == (
                "jobs",
                "steps",
                "with",
                "lanes-json",
            ), f"{where} reads the list outside a resolver step"
            job = document["jobs"][path[1]]
            step = job["steps"][path[3]]
            assert str(step["uses"]).endswith("/.github/actions/resolve-lab-lane"), (
                f"{where} hands the list to another reader"
            )
            steps.append((file.name, job, step))
    return steps


@pytest.mark.lane_list_reader
def test_every_read_of_the_lane_list_is_a_resolver_step_that_cannot_pass_on_a_refusal() -> (
    None
):
    steps = _reader_steps(reader_checkout())
    assert steps, "the checkout holds no reader of the lane list"
    for name, job, step in steps:
        assert "continue-on-error" not in step, f"{name} swallows the refusal"
        assert "continue-on-error" not in job, f"{name} swallows the refusal"


@pytest.mark.lane_list_reader
async def test_no_reader_passes_on_the_value_the_declared_write_sends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    value = await _declared_write_of_no_lane(tmp_path)
    checkout = reader_checkout()
    resolver = _resolver(checkout)
    steps = _reader_steps(checkout)
    assert steps, "the checkout holds no reader of the lane list"
    capsys.readouterr()
    for index, (name, _job, step) in enumerate(steps):
        given = step["with"]
        env_file = tmp_path / f"env-{index}"
        out_file = tmp_path / f"out-{index}"
        code = resolver.main(
            {
                "LAB_LANES_JSON": value,
                "LAB_LANES_VAR": str(given["lanes-var"]),
                "LANE_REQUIRE": str(given["require"]),
                "LANE_MATCH": str(given.get("match", "")),
                "GITHUB_ENV": str(env_file),
                "GITHUB_OUTPUT": str(out_file),
            }
        )
        assert code == 1, f"{name} passes on a list with no lane"
        assert f"{_LANES_VAR} must be a non-empty JSON list" in capsys.readouterr().out
        assert not env_file.exists()
        assert not out_file.exists()


@pytest.mark.lane_list_reader
def test_the_reader_refuses_for_the_empty_list_and_not_for_every_list() -> None:
    resolver = _resolver(reader_checkout())
    assert resolver.parse_lanes('[{"name":"lane-a"}]', _LANES_VAR) == [
        {"name": "lane-a"}
    ]
    with pytest.raises(resolver.OverlayError, match="non-empty JSON list"):
        resolver.parse_lanes("[]", _LANES_VAR)


async def test_the_declared_write_sends_an_empty_lane_list(tmp_path: Path) -> None:
    assert await _declared_write_of_no_lane(tmp_path) == "[]"


async def test_an_inline_empty_list_is_written_when_the_entry_allows_it(
    tmp_path: Path,
) -> None:
    entry = ModelRepoVariablesEntry.model_validate(
        {
            "repository": _REPO,
            "name": _VAR,
            "format": "json_compact",
            "value": [],
            "allow_empty_list": True,
        }
    )
    transport = _Recorded(
        [
            (_GET_VAR, _variable_value(_VAR, _BEFORE)),
            (_EMPTY_UPDATE, _variable_value(_VAR, "[]")),
        ]
    )
    result = await _handler(transport, tmp_path, _overlay(entries=(entry,))).handle(
        _repo_variable(_SET, _VAR)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    assert result.variable_digest == variable_digest("[]")
    assert transport.sent == [_GET_VAR, _EMPTY_UPDATE]
