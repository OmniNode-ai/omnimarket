# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-24302: the standing length parity check names every way content is cut."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_content_length_parity_compute.handlers import (
    HandlerContentLengthParity,
)
from omnimarket.nodes.node_content_length_parity_compute.models import (
    ModelContentLengthParityRequest,
)


def _judge(**kw: object):
    base: dict[str, object] = {"published_chars": 300_000, "stored_chars": 300_000}
    return HandlerContentLengthParity().handle(
        ModelContentLengthParityRequest.model_validate({**base, **kw})
    )


@pytest.mark.unit
def test_equal_length_and_digest_is_whole() -> None:
    r = _judge(published_sha256="a", stored_sha256="a")
    assert r.verdict == "whole"
    assert r.reasons == ()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"stored_chars": 65_536}, "length-differs"),
        ({"published_sha256": "a", "stored_sha256": "b"}, "digest-differs"),
        ({"stored_truncated": True}, "stored-truncated"),
        ({"stored_redaction_state": "secret_detected"}, "redaction-state-present"),
    ],
)
def test_each_cut_is_named(change: dict[str, object], reason: str) -> None:
    r = _judge(**change)
    assert r.verdict == "cut"
    assert reason in r.reasons
