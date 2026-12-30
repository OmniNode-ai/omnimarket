# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The smaller member stands first at two places; a bad file docstring is refused (OMN-28784)."""

from __future__ import annotations

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_join import (
    join_same_path,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameRefusal,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_join import (
    ModelFrameJoinPart,
)
from tests.nodes.node_node_frame_compute.join_support import (
    join_declared,
    join_request,
)


def test_joined_frames_are_refused_with_the_smaller_member_first_at_two_places() -> (
    None
):
    parts = (
        ModelFrameJoinPart(position=2, path="a.py", name="Zed", digest="1"),
        ModelFrameJoinPart(position=0, path="c.py", name="Zed", digest="1"),
    )

    refusal = join_same_path(parts)

    assert isinstance(refusal, ModelFrameRefusal)
    assert (refusal.method, refusal.parameter, refusal.reason) == (
        "Zed",
        "c.py",
        "one class at two places: a.py and c.py (members 0, 2)",
    )


def test_joined_frames_are_refused_for_a_file_docstring_that_would_end_early() -> None:
    request = join_request()
    path = request["docstrings"][0]["path"]
    request["docstrings"][0]["docstring"] = 'Records """ of the beds.'

    result = join_declared(request)

    assert result.files == ()
    assert [(item.parameter, item.reason) for item in result.refusals] == [
        (path, "docstring must not contain three double quotes")
    ]
