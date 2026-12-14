# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""post, read, remove and upvote on the agent message client: retract and upvote reference a target message id."""

from __future__ import annotations

import asyncio
import json

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_agent_message_client_effect.cli import agent_message_group
from omnimarket.nodes.node_agent_message_client_effect.mcp_server import (
    READ_TOOL,
    RETRACT_TOOL,
    SEND_TOOL,
    UPVOTE_TOOL,
    build_server,
)
from tests.cli.agent_message_fakes import FakeAgentMessageNode, make_runtime

pytestmark = pytest.mark.unit

_POST = [
    "post", "--to", "all", "--thread", "t-1", "--kind", "message",
    "--platform", "claude", "--text", "hello",
]  # fmt: skip
_TARGET = ["--to", "all", "--thread", "t-1", "--platform", "claude"]


def _run(node: FakeAgentMessageNode, args: list[str], lane: str):
    return CliRunner().invoke(
        agent_message_group,
        args,
        obj=make_runtime(node, {"ONEX_LANE": lane}),
        catch_exceptions=False,
    )


def _read(node: FakeAgentMessageNode, *extra: str) -> dict[str, object]:
    result = _run(
        node, ["read", "--to", "all", "--thread", "t-1", "--json", *extra], "reader"
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _post(node: FakeAgentMessageNode, lane: str = "alice") -> str:
    result = _run(node, [*_POST, "--json"], lane)
    assert result.exit_code == 0, result.output
    return str(json.loads(result.output)["sent"]["message_id"])


def test_upvote_counts_one_vote_per_sender_and_a_second_vote_is_a_no_op() -> None:
    node = FakeAgentMessageNode()
    target = _post(node)
    for lane in ("bob", "bob", "carol"):
        out = _run(node, ["upvote", "--id", target, *_TARGET], lane)
        assert out.exit_code == 0, out.output
    assert sum(1 for m in node.topic if m.kind.value == "upvote") == 2
    read = _read(node)
    [message] = read["messages"]  # type: ignore[misc]
    assert message["message_id"] == target
    assert message["votes"] == 2
    text = _run(node, ["read", "--to", "all", "--thread", "t-1"], "reader").output
    assert "votes=2" in text


def test_only_the_original_sender_may_remove_and_readers_hide_it() -> None:
    node = FakeAgentMessageNode()
    target = _post(node)
    refused = _run(node, ["remove", "--id", target, *_TARGET], "mallory")
    assert refused.exit_code == 2
    assert "not_original_sender" in refused.output
    assert [m.kind.value for m in node.topic] == ["message"]
    assert len(_read(node)["messages"]) == 1  # type: ignore[arg-type]

    removed = _run(node, ["remove", "--id", target, *_TARGET], "alice")
    assert removed.exit_code == 0, removed.output
    read = _read(node)
    assert read["messages"] == []
    assert read["retracted"] == 1
    # the topic stays append-only: the original is still there
    assert [m.kind.value for m in node.topic] == ["message", "retract"]


def test_a_forged_retract_on_the_topic_is_ignored_by_readers() -> None:
    node = FakeAgentMessageNode()
    target = _post(node)
    # a retract written by a different sender, bypassing the client's own check
    forged = node.topic[0].model_copy(
        update={
            "message_id": "forged-1",
            "sender": "mallory",
            "kind": "retract",
            "target_message_id": target,
            "text": "retract",
        }
    )
    node.topic.append(forged)
    assert len(_read(node)["messages"]) == 1  # type: ignore[arg-type]


def test_target_must_exist_and_be_named() -> None:
    node = FakeAgentMessageNode()
    _post(node)
    unknown = _run(node, ["upvote", "--id", "nope", *_TARGET], "bob")
    assert unknown.exit_code == 2
    assert "unknown_target" in unknown.output
    missing = _run(node, ["remove", "--id", "", *_TARGET], "alice")
    assert missing.exit_code == 2
    assert "missing_target" in missing.output


def test_read_filters_by_kind_and_hides_control_messages_by_default() -> None:
    node = FakeAgentMessageNode()
    target = _post(node)
    _run(node, ["upvote", "--id", target, *_TARGET], "bob")
    _run(
        node,
        ["post", "--to", "all", "--thread", "t-1", "--kind", "question", "--platform", "claude", "--text", "q?"],
        "alice",
    )  # fmt: skip
    assert len(_read(node)["messages"]) == 2  # type: ignore[arg-type]
    only_q = _read(node, "--kind", "question")["messages"]
    assert [m["kind"] for m in only_q] == ["question"]  # type: ignore[union-attr]
    votes = _read(node, "--kind", "upvote")["messages"]
    assert [m["kind"] for m in votes] == ["upvote"]  # type: ignore[union-attr]
    bad = _run(node, ["read", "--to", "all", "--kind", "gossip"], "reader")
    assert bad.exit_code == 2


def test_mcp_lists_the_four_tools_and_each_reaches_the_node() -> None:
    node = FakeAgentMessageNode()
    server = build_server(make_runtime(node, {"ONEX_LANE": "alice"}))
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == sorted(
        [SEND_TOOL, READ_TOOL, RETRACT_TOOL, UPVOTE_TOOL]
    )
    sent = asyncio.run(
        server.call_tool(
            SEND_TOOL,
            {"to": "all", "thread": "t-1", "kind": "message", "platform": "claude", "text": "hi"},
        )
    )  # fmt: skip
    assert sent.structured_content is not None
    target = sent.structured_content["sent"]["message_id"]
    args = {"to": "all", "thread": "t-1", "platform": "claude", "message_id": target}
    asyncio.run(server.call_tool(UPVOTE_TOOL, args))
    read = asyncio.run(server.call_tool(READ_TOOL, {"to": "all", "thread": "t-1"}))
    assert read.structured_content is not None
    assert read.structured_content["messages"][0]["votes"] == 1
    asyncio.run(server.call_tool(RETRACT_TOOL, args))
    read = asyncio.run(server.call_tool(READ_TOOL, {"to": "all", "thread": "t-1"}))
    assert read.structured_content is not None
    assert read.structured_content["messages"] == []
