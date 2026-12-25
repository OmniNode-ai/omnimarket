# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Access class, ambiguity, lenient decode and the full listing predicate (OMN-26845)."""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_registry_projection_rows import (
    HandlerMcpRegistryProjectionRows,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpGrant,
    ModelMcpOverlay,
    ModelMcpRegistryRow,
    ModelMcpToolCallRequest,
    ModelMcpToolEntry,
    ModelMcpToolsListRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import (
    EnumMcpServerRefusal,
    McpServerRefusalError,
)

A = EnumMcpRegistrationState.ACTIVE
COGNEE = ("cognee_recall", "cognee_cognify_status", "cognee_remember", "cognee_forget")
CLASSES = {
    "cognee_recall": "read",
    "cognee_cognify_status": "read",
    "cognee_remember": "write",
    "cognee_forget": "destructive",
}
OVERLAY = ModelMcpOverlay(allowed_tools=set(COGNEE))


def _entry(name: str, access_class: str | None = "read") -> dict[str, Any]:
    return {
        "tool_name": name,
        "description": f"{name} tool",
        "timeout_seconds": 30,
        "input_model": f"pkg.models.{name.title()}Input",
        "output_model": f"pkg.models.{name.title()}Output",
        "command_topic": f"onex.cmd.test.{name}.v1",
        "completed_topic": f"onex.evt.test.{name}-completed.v1",
        "failed_topic": f"onex.evt.test.{name}-failed.v1",
        "access_class": access_class,
    }


def _row(
    node: str, names: Sequence[str], classes: dict[str, str | None], **kw: Any
) -> ModelMcpRegistryRow:
    return ModelMcpRegistryRow(
        node_name=node,
        state=kw.pop("state", A),
        expose=kw.pop("expose", True),
        tools=tuple(ModelMcpToolEntry(**_entry(n, classes.get(n))) for n in names),
        **kw,
    )


class _Reader:
    def __init__(self, rows: Sequence[ModelMcpRegistryRow]) -> None:
        self._rows = rows

    def read_registrations(self) -> Sequence[ModelMcpRegistryRow]:
        return self._rows


def _list(
    rows: Sequence[ModelMcpRegistryRow], grant: ModelMcpGrant | None = None
) -> list[str]:
    result = HandlerMcpToolsList(_Reader(rows)).handle(
        ModelMcpToolsListRequest(overlay=OVERLAY, grant=grant)
    )
    return [t.tool_name for t in result.tools]


def _admit(
    rows: Sequence[ModelMcpRegistryRow], tool: str, grant: ModelMcpGrant | None = None
) -> Any:
    return HandlerMcpToolCallAdmission(HandlerMcpToolsList(_Reader(rows))).handle(
        ModelMcpToolCallRequest(tool_name=tool, overlay=OVERLAY, grant=grant)
    )


def _refusal(
    rows: Sequence[ModelMcpRegistryRow], tool: str, grant: ModelMcpGrant | None = None
) -> EnumMcpServerRefusal:
    with pytest.raises(McpServerRefusalError) as exc:
        _admit(rows, tool, grant)
    return exc.value.refusal


COGNEE_ROWS = (_row("cognee", COGNEE, CLASSES),)


@pytest.mark.unit
def test_access_class_unset_grant_lists_read_tools_only() -> None:
    assert _list(COGNEE_ROWS) == ["cognee_recall", "cognee_cognify_status"]


@pytest.mark.unit
def test_access_class_direct_call_to_destructive_tool_refuses_not_listed() -> None:
    assert (
        _refusal(COGNEE_ROWS, "cognee_forget") is EnumMcpServerRefusal.TOOL_NOT_LISTED
    )
    assert (
        _refusal(COGNEE_ROWS, "cognee_remember") is EnumMcpServerRefusal.TOOL_NOT_LISTED
    )


@pytest.mark.unit
def test_access_class_grant_naming_a_write_tool_lists_and_admits_it() -> None:
    grant = ModelMcpGrant(tool_names={"cognee_recall", "cognee_forget"})
    assert _list(COGNEE_ROWS, grant) == ["cognee_recall", "cognee_forget"]
    assert (
        _admit(COGNEE_ROWS, "cognee_forget", grant).route.tool_name == "cognee_forget"
    )
    assert _refusal(COGNEE_ROWS, "cognee_remember", grant) is (
        EnumMcpServerRefusal.TOOL_NOT_LISTED
    )


@pytest.mark.unit
def test_access_class_unclassed_row_is_never_listed_even_when_granted() -> None:
    rows = (_row("legacy", ("old_tool",), {"old_tool": None}),)
    overlay = ModelMcpOverlay(allowed_tools={"old_tool"})
    grant = ModelMcpGrant(tool_names={"old_tool"})
    for g in (None, grant):
        result = HandlerMcpToolsList(_Reader(rows)).handle(
            ModelMcpToolsListRequest(overlay=overlay, grant=g)
        )
        assert result.tools == ()


@pytest.mark.unit
def test_two_eligible_rows_with_one_tool_name_list_neither() -> None:
    rows = (
        _row("n1", ("cognee_recall",), CLASSES),
        _row("n2", ("cognee_recall",), CLASSES),
        _row("n3", ("cognee_cognify_status",), CLASSES),
    )
    assert _list(rows) == ["cognee_cognify_status"]
    assert _refusal(rows, "cognee_recall") is EnumMcpServerRefusal.TOOL_NAME_AMBIGUOUS


@pytest.mark.unit
def test_an_ineligible_twin_does_not_make_a_name_ambiguous() -> None:
    rows = (
        _row("n1", ("cognee_recall",), CLASSES),
        _row(
            "n2", ("cognee_recall",), CLASSES, state=EnumMcpRegistrationState.REJECTED
        ),
    )
    assert _list(rows) == ["cognee_recall"]
    assert _admit(rows, "cognee_recall").route.node_name == "n1"


def _projection(tool: dict[str, Any]) -> Any:
    mcp = SimpleNamespace(expose=True, tools=[SimpleNamespace(**tool)])
    return SimpleNamespace(
        entity_id="n1",
        current_state=SimpleNamespace(value="active"),
        capabilities=SimpleNamespace(mcp=mcp),
    )


@pytest.mark.unit
def test_lenient_decode_keeps_unclassed_legacy_entry_out_of_a_mixed_listing() -> None:
    legacy = {k: v for k, v in _entry("old_tool").items() if k != "access_class"}
    reader = HandlerMcpRegistryProjectionRows(
        lambda: [_projection(_entry("cognee_recall", "read")), _projection(legacy)]
    )
    rows = reader.read_registrations()
    assert rows[1].tools[0].access_class is None
    overlay = ModelMcpOverlay(allowed_tools={"cognee_recall", "old_tool"})
    result = HandlerMcpToolsList(reader).handle(
        ModelMcpToolsListRequest(overlay=overlay)
    )
    assert [t.tool_name for t in result.tools] == ["cognee_recall"]


GEN_CASES = {
    "legacy_unstamped_before_any_commit": ({}, True),
    "stamped_current_in_roster": (
        {
            "generation": 2,
            "committed_generation": 2,
            "sealed_roster": frozenset({"n1"}),
        },
        True,
    ),
    "stamped_outside_roster": (
        {"generation": 2, "committed_generation": 2, "sealed_roster": frozenset({"x"})},
        False,
    ),
    "superseded": (
        {
            "generation": 1,
            "committed_generation": 2,
            "sealed_roster": frozenset({"n1"}),
        },
        False,
    ),
    "pending_commit": (
        {
            "generation": 3,
            "committed_generation": 2,
            "sealed_roster": frozenset({"n1"}),
        },
        False,
    ),
    "stamped_nothing_committed": ({"generation": 1}, False),
    "unstamped_after_first_commit": (
        {"committed_generation": 2, "sealed_roster": frozenset({"n1"})},
        False,
    ),
    "withdrawn": ({"withdrawn": True}, False),
}


@pytest.mark.unit
@pytest.mark.parametrize("case", sorted(GEN_CASES))
def test_full_predicate_applies_to_listing_and_admission_alike(case: str) -> None:
    fields, listable = GEN_CASES[case]
    rows = (_row("n1", ("cognee_recall",), CLASSES, **fields),)
    assert (_list(rows) == ["cognee_recall"]) is listable
    if listable:
        assert _admit(rows, "cognee_recall").route.node_name == "n1"
    else:
        assert _refusal(rows, "cognee_recall") is EnumMcpServerRefusal.TOOL_NOT_LISTED
