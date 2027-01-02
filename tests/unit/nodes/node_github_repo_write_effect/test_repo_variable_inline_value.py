# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repository variable entry that carries its value inline (OMN-19998).

The write node's repo_variables allowlist is a settings store record, so an entry may hold its value in the
record itself and no file under the overlay root is read. The scenarios share the recorded fake transport of
test_handler_repo_variable.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteRefusal,
    ModelRepoWriteCompleted,
    ModelRepoWriteFailed,
)
from omnimarket.nodes.node_github_repo_write_effect.overlay import (
    ModelRepoVariablesEntry,
)
from omnimarket.nodes.node_github_repo_write_effect.services.repo_variable import (
    create_variable_request,
    get_variable_request,
    variable_digest,
)
from tests.unit.nodes.node_github_repo_write_effect.test_handler_repo_variable import (
    _GET,
    _MARKED_VALUE,
    _REPO,
    _SET,
    _created,
    _handler,
    _not_found,
    _overlay,
    _Recorded,
    _repo_variable,
    _variable_value,
)

pytestmark = pytest.mark.unit


_VAR_INLINE = "LAB_VAR_INLINE"
_INLINE_LABELS = ["lab-pool-a"]
_INLINE_RENDERED = '["lab-pool-a"]'
_GET_INLINE = get_variable_request(_REPO, _VAR_INLINE)
_CREATE_INLINE = create_variable_request(_REPO, _VAR_INLINE, _INLINE_RENDERED)


def _inline_entry(
    value: object, fmt: str = "json_compact", name: str = _VAR_INLINE
) -> ModelRepoVariablesEntry:
    return ModelRepoVariablesEntry.model_validate(
        {"repository": _REPO, "name": name, "format": fmt, "value": value}
    )


def test_an_inline_entry_carries_a_value_and_no_source() -> None:
    entry = _inline_entry(_INLINE_LABELS)
    assert entry.source is None
    assert entry.value == _INLINE_LABELS


@pytest.mark.parametrize(
    "extra",
    [
        {"source": "lab/vars/x.txt"},
        {"select": "items"},
    ],
    ids=["a source beside the value", "select beside the value"],
)
def test_an_entry_with_a_value_refuses_a_source_or_select(
    extra: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        ModelRepoVariablesEntry.model_validate(
            {
                "repository": _REPO,
                "name": _VAR_INLINE,
                "format": "json_compact",
                "value": _INLINE_LABELS,
                **extra,
            }
        )


def test_an_entry_with_neither_a_source_nor_a_value_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelRepoVariablesEntry.model_validate(
            {"repository": _REPO, "name": _VAR_INLINE}
        )


def test_a_text_entry_value_must_be_a_string_and_a_scalar_entry_is_not_inline() -> None:
    with pytest.raises(ValidationError):
        _inline_entry(_INLINE_LABELS, fmt="text")
    with pytest.raises(ValidationError):
        _inline_entry("lab-value", fmt="scalar")
    assert _inline_entry("lab-value", fmt="text").value == "lab-value"


async def test_an_inline_value_is_created_as_compact_json_with_no_source_file(
    tmp_path: Path,
) -> None:
    overlay = _overlay((_inline_entry(_INLINE_LABELS),))
    transport = _Recorded(
        [(_GET_INLINE, _not_found()), (_CREATE_INLINE, _created({"name": _VAR_INLINE}))]
    )
    result = await _handler(transport, tmp_path, overlay).handle(
        _repo_variable(_SET, _VAR_INLINE)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    assert result.variable_digest == variable_digest(_INLINE_RENDERED)
    assert transport.sent == [_GET_INLINE, _CREATE_INLINE]
    assert _CREATE_INLINE.body == {"name": _VAR_INLINE, "value": _INLINE_RENDERED}
    assert not transport.exchanges


async def test_an_inline_value_get_reports_in_sync_against_the_record(
    tmp_path: Path,
) -> None:
    overlay = _overlay((_inline_entry(_INLINE_LABELS),))
    transport = _Recorded(
        [(_GET_INLINE, _variable_value(_VAR_INLINE, _INLINE_RENDERED))]
    )
    result = await _handler(transport, tmp_path, overlay).handle(
        _repo_variable(_GET, _VAR_INLINE)
    )
    assert isinstance(result, ModelRepoWriteCompleted)
    assert result.variable_in_sync is True
    assert result.variable_value == _INLINE_RENDERED


async def test_an_inline_value_carrying_a_refuse_marker_is_secret_refused(
    tmp_path: Path,
) -> None:
    overlay = _overlay((_inline_entry([_MARKED_VALUE]),))
    transport = _Recorded([])
    result = await _handler(transport, tmp_path, overlay).handle(
        _repo_variable(_SET, _VAR_INLINE)
    )
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.SECRET_REFUSED
    assert _MARKED_VALUE not in result.detail
    assert transport.sent == []


def test_the_setting_set_contract_declares_the_write_nodes_repo_variables() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[4]
            / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    declared = [
        s
        for s in contract["settable_settings"]
        if s["overlay_id"] == "node_github_repo_write_effect"
    ]
    assert [(s["key"], s["path"]) for s in declared] == [
        ("repo_variables", "repo_variables"),
        ("pr_label.allowed_labels", "pr_label/allowed_labels"),
        ("repo_secret_sets", "repo_secret_sets"),
        ("comment_author_logins", "comment_author_logins"),
        ("lab_parity", "lab_parity"),
        ("document", "document"),
    ]
    assert declared[0]["document_model"] == (
        "omnimarket.nodes.node_github_repo_write_effect.overlay:ModelRepoWriteSettableOverlay"
    )
    assert not declared[0].get("whole_document")
    assert declared[-1]["whole_document"] is True
    assert declared[-1]["document_model"] == declared[0]["document_model"]
