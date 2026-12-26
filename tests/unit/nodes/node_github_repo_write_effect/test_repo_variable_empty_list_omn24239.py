# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repository variable list can be shortened to nothing, only when its entry says so (OMN-24239 AC43).

The declared write route refused an empty selected list, so the last element of a list variable could never be
taken out through it. An entry with ``allow_empty_list: true`` renders the empty list as ``[]``; every other
entry, and every other shape of "no value", is still refused before any GitHub call. The scenarios share the
recorded fake transport of test_handler_repo_variable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_lab_proof_lanes_overlay import (
    ModelLabProofLanesOverlay,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteRefusal,
    ModelRepoWriteCompleted,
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
from tests.unit.nodes.node_github_repo_write_effect.test_handler_repo_variable import (
    _REPO,
    _SET,
    _handler,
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
