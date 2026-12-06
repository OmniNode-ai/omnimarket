# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: replay the recorded pair of POST /v1/auth/provision against the mounted app.

AC1: the T18b recorded pair (OMN-22158) for this route, carried in tests/fixtures/t18b_tenant_reads or read from
ONEX_T18B_CORPUS_DIR, replays with no unmasked difference. The recorded request carries a bearer credential only, so
the replay seeds a Keycloak user with no tenant yet and sends the first sign-in. The corpus test fails on zero pairs,
and the machinery tests prove the replay accepts a matching pair and fails on an unmasked change.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.nodes.node_auth_provision_effect.fakes import (
    FakeClaims,
    FakePatcher,
    FakeStore,
)
from tests.nodes.tenant_read_replay import corpus_pairs, unmasked_differences
from tests.nodes.tenant_read_support import client_for, mounted_factory

pytestmark = pytest.mark.unit
NODE = "node_auth_provision_effect"
IDENTITIES = {("POST", "/v1/auth/provision")}
CLAIMS = {"alice": {"sub": "kc-alice", "email": "alice.smith@example.invalid"}}


def _pair() -> dict[str, Any]:
    return {
        "method": "POST",
        "path": "/v1/auth/provision",
        "response": {
            "status": 200,
            "headers": {},
            "body": {
                "bootstrap_token": "<MASK:credential>",
                "bootstrap_token_expires_at": "<MASK:credential>",
                "tenant_id": "<MASK:identifier>",
                "tenant_slug": "<MASK:identity>",
            },
        },
        "masks": {
            "/response/body/bootstrap_token": "credential",
            "/response/body/bootstrap_token_expires_at": "credential",
            "/response/body/tenant_id": "identifier",
            "/response/body/tenant_slug": "identity",
        },
    }


async def _replay(pair: dict[str, Any], *, token: str = "alice") -> list[str]:
    app = mounted_factory(NODE)(
        verifier=FakeClaims(CLAIMS), store=FakeStore(), patcher=FakePatcher()
    )
    async with client_for(app) as client:
        live = await client.post(
            pair["path"], headers={"authorization": f"Bearer {token}"}
        )
    return unmasked_differences(live.status_code, live.json(), pair)


async def test_replay_accepts_a_matching_pair() -> None:
    assert await _replay(_pair()) == []


async def test_replay_fails_on_a_difference_outside_the_named_masks() -> None:
    unmasked = copy.deepcopy(_pair())
    del unmasked["masks"]["/response/body/bootstrap_token"]
    assert await _replay(unmasked) != []
    extra = copy.deepcopy(_pair())
    del extra["response"]["body"]["tenant_slug"]
    assert await _replay(extra) != []


async def test_replay_fails_on_a_different_status() -> None:
    assert await _replay(_pair(), token="unknown") != []


async def test_t18b_corpus_replays_with_no_unmasked_difference() -> None:
    pairs = corpus_pairs(IDENTITIES)
    assert pairs, "the T18b corpus holds no recorded pair for this route"
    failures = {
        index: differences
        for index, pair in enumerate(pairs)
        if (differences := await _replay(pair))
    }
    assert not failures, failures
