# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-21146 -- the gateway read client's bus route.

The request is published on node_github_repo_gateway_effect's command topic and
the typed result is taken from the terminal event that names it; an answer that
never comes is a typed refusal, never a ``gh`` read.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr

from omnimarket.delegated_test_loop import lane_bus
from omnimarket.handlers.github_app_installation_token import (
    TOKEN_CACHE,
    MintedToken,
    ModelGithubIdentityChoice,
)
from omnimarket.handlers.github_usage_log import record_github_call
from omnimarket.handlers.scm import handler_gateway_read_client
from omnimarket.handlers.scm.handler_gateway_read_client import (
    GatewayReadError,
    HandlerGatewayReadClient,
    read_in_process,
    read_over_bus,
)
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_gateway_io import (
    EnumGithubGatewayOperation,
    ModelCommitCheckRunsResult,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from tests.unit.handlers.scm.test_onex_scm_command import GATEWAY, HEAD, MOVED, FakeBus

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
_CONTRACT = (
    Path(lane_bus.__file__).resolve().parents[1]
    / "nodes/node_github_repo_gateway_effect/contract.yaml"
)


def _install(monkeypatch: pytest.MonkeyPatch, bus: FakeBus) -> list[str | None]:
    lanes: list[str | None] = []

    @contextlib.asynccontextmanager
    async def opener(
        *, bus: str, lane: str | None, kafka_bootstrap: str | None, root: Path | None
    ) -> AsyncIterator[FakeBus]:
        lanes.append(lane)
        yield fake

    fake = bus
    monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
    return lanes


def test_merged_pr_is_published_to_the_gateway_and_its_result_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    lanes = _install(monkeypatch, bus)
    monkeypatch.delenv("ONEX_GITHUB_GATEWAY_BUS_LANE", raising=False)

    result = read_over_bus(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.MERGED_PR, repo=REPO, pr_number=77
        )
    )

    assert isinstance(result, ModelMergedPrResult)
    assert (result.head_sha, result.merge_commit_sha) == (HEAD, MOVED)
    assert [topic for topic, _ in bus.published] == [GATEWAY.command]
    assert bus.published[0][1]["payload"]["operation"] == "merged_pr"
    assert lanes == ["dev"]


def test_commit_check_runs_over_the_bus_on_a_named_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    lanes = _install(monkeypatch, bus)
    monkeypatch.setenv("ONEX_GITHUB_GATEWAY_BUS_LANE", "lab-b")

    result = read_over_bus(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.COMMIT_CHECK_RUNS,
            repo=REPO,
            head_sha=HEAD,
            check_name="repo-evidence / dod-verify",
        )
    )

    assert isinstance(result, ModelCommitCheckRunsResult)
    assert [run.name for run in result.check_runs] == ["repo-evidence / dod-verify"]
    assert lanes == ["lab-b"]


def test_no_answer_is_a_typed_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeBus(answer=False))

    with pytest.raises(GatewayReadError, match="no answer on lane"):
        read_over_bus(
            ModelGithubGatewayRequest(
                operation=EnumGithubGatewayOperation.MERGED_PR,
                repo=REPO,
                pr_number=77,
            ),
            timeout_s=0.2,
        )


def test_a_gateway_that_refuses_the_request_is_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deployed gateway that predates an operation answers status=failed."""
    bus = FakeBus()

    def refuse(topic: str, payload: dict[str, object]) -> tuple[str, dict[str, object]]:
        return GATEWAY.success, {
            "correlation_id": payload["correlation_id"],
            "status": "failed",
            "failure_reason": "Input should be 'pr_status', ... [input_value='merged_pr']",
        }

    monkeypatch.setattr(bus, "_respond", refuse)
    _install(monkeypatch, bus)

    with pytest.raises(GatewayReadError, match="merged_pr failed: Input should be"):
        read_over_bus(
            ModelGithubGatewayRequest(
                operation=EnumGithubGatewayOperation.MERGED_PR,
                repo=REPO,
                pr_number=77,
            )
        )


async def test_a_read_from_inside_a_running_event_loop_still_returns_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """dod_verify runs under the runtime's event loop; a bare ``asyncio.run``
    there raised and the closer saw VERIFY_COULD_NOT_RUN."""
    bus = FakeBus()
    _install(monkeypatch, bus)
    monkeypatch.delenv("ONEX_GITHUB_GATEWAY_BUS_LANE", raising=False)

    result = read_over_bus(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.MERGED_PR, repo=REPO, pr_number=77
        )
    )

    assert isinstance(result, ModelMergedPrResult)
    assert result.head_sha == HEAD


async def test_a_token_that_resolves_is_seen_from_inside_a_running_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under dod_verify's event loop the sync resolver raised, so a host whose
    token resolves was read as tokenless and every read went to the bus."""
    monkeypatch.setenv("GITHUB_TOKEN", "test-token-not-a-secret")

    assert handler_gateway_read_client._token_resolves()


_APP_TOKEN = "app-token-not-a-secret"
_PERSONAL_TOKEN = "personal-token-not-a-secret"


@pytest.fixture
def sent_tokens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[str]]:
    """The tokens in-process reads are sent with, through the gateway's real resolver.

    The reader App's token is seeded into the resolver's own cache, so nothing is
    minted; each stubbed dispatch writes one usage row under ``tmp_path``.
    """
    sent: list[str] = []

    def dispatch(request: ModelGithubGatewayRequest, transport: str) -> object:
        sent.append(transport)
        record_github_call(
            method="POST",
            path="/graphql",
            status=200,
            headers=None,
            transport="graphql",
        )
        return ModelMergedPrResult(
            repo=request.repo,
            pr_number=77,
            merged=True,
            state="MERGED",
            head_ref="topic",
            base_ref="dev",
            head_sha=HEAD,
            merge_commit_sha=MOVED,
        )

    monkeypatch.setenv("GITHUB_TOKEN", _PERSONAL_TOKEN)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(
        handler_gateway_read_client, "RealGitHubReadTransport", lambda token: token
    )
    monkeypatch.setattr(handler_gateway_read_client, "dispatch_typed", dispatch)
    app = ModelGithubIdentityChoice.from_contract(_CONTRACT).app
    TOKEN_CACHE.clear()
    TOKEN_CACHE.get(
        (app.app_id_secret, app.installation_id_secret, "omninode-ai", "*"),
        lambda: MintedToken(SecretStr(_APP_TOKEN), time.time() + 3600),
        600,
    )
    yield sent
    TOKEN_CACHE.clear()


def _merged_pr() -> ModelGithubGatewayRequest:
    return ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.MERGED_PR, repo=REPO, pr_number=77
    )


def test_reader_app_token_is_sent_by_the_read_client(sent_tokens: list[str]) -> None:
    HandlerGatewayReadClient().read(_merged_pr())

    assert sent_tokens == [_APP_TOKEN]


async def test_reader_app_token_is_sent_from_inside_a_running_event_loop(
    sent_tokens: list[str],
) -> None:
    read_in_process(_merged_pr())

    assert sent_tokens == [_APP_TOKEN]


def test_reader_app_leaves_a_personal_operation_on_the_personal_token(
    sent_tokens: list[str],
) -> None:
    read_in_process(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.BRANCH_PROTECTION,
            repo=REPO,
            branch="dev",
        )
    )

    assert sent_tokens == [_PERSONAL_TOKEN]


def test_reader_app_call_is_attributed_to_the_calling_node_and_operation(
    sent_tokens: list[str], tmp_path: Path
) -> None:
    # A caller whose frame reads as a node module, as dod_verify's does.
    caller: dict[str, object] = {"__name__": "omnimarket.nodes.node_dod_verify.x"}
    exec("def call(read, request):\n    return read(request)", caller)

    caller["call"](read_in_process, _merged_pr())  # type: ignore[operator]

    [log] = (tmp_path / "omni" / "gh-usage").glob("*.jsonl")
    row = json.loads(log.read_text().splitlines()[-1])
    assert (row["node"], row["operation"]) == ("node_dod_verify", "merged_pr")
