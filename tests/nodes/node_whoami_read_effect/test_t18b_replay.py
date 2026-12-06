# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: replay the recorded pair of GET /v1/whoami against the mounted app.

AC1: the T18b recorded pair (OMN-22158) for this route, carried in tests/fixtures/t18b_tenant_reads or read from
ONEX_T18B_CORPUS_DIR, replays with no unmasked difference. The corpus test fails on zero pairs, and the machinery
tests prove the replay accepts a matching pair and fails on an unmasked change.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.nodes.tenant_read_replay import corpus_pairs, unmasked_differences
from tests.nodes.tenant_read_support import (
    KEY_A,
    TENANT_A,
    client_for,
    mounted_factory,
    seeded_identity,
)

pytestmark = pytest.mark.unit
NODE = "node_whoami_read_effect"
IDENTITIES = {("GET", "/v1/whoami")}


def _pair() -> dict[str, Any]:
    return {
        "method": "GET",
        "path": "/v1/whoami",
        "response": {
            "status": 200,
            "headers": {},
            "body": {
                "tenant_id": "<MASK:identifier>",
                "tenant_slug": "<MASK:identity>",
            },
        },
        "masks": {
            "/response/body/tenant_id": "identifier",
            "/response/body/tenant_slug": "identity",
        },
    }


async def _replay(pair: dict[str, Any], *, key: str = KEY_A) -> list[str]:
    app = mounted_factory(NODE)(identity=seeded_identity())
    async with client_for(app) as client:
        live = await client.get(pair["path"], headers={"x-api-key": key})
    return unmasked_differences(live.status_code, live.json(), pair)


async def test_replay_accepts_a_matching_pair() -> None:
    assert await _replay(_pair()) == []


async def test_replay_fails_on_a_difference_outside_the_named_masks() -> None:
    unmasked = copy.deepcopy(_pair())
    del unmasked["masks"]["/response/body/tenant_slug"]
    assert await _replay(unmasked) != []
    extra = copy.deepcopy(_pair())
    extra["response"]["body"]["extra"] = 1
    assert await _replay(extra) != []


async def test_replay_fails_on_a_different_status() -> None:
    assert await _replay(_pair(), key="not-a-key") != []


async def test_t18b_corpus_replays_with_no_unmasked_difference() -> None:
    pairs = corpus_pairs(IDENTITIES)
    assert pairs, "the T18b corpus holds no recorded pair for this route"
    failures = {
        index: differences
        for index, pair in enumerate(pairs)
        if (differences := await _replay(pair))
    }
    assert not failures, failures
    assert str(TENANT_A)  # the seeded caller is tenant A
