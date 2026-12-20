# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26906: every GitHub call the runtime makes appends one usage row.

The runtime's token is the operator's own, so the gateway and the landing effects spend
the same hourly bucket as every lane's ``gh`` call. These tests drive the real transports
against a fake ``urlopen`` and read the day file the rows land in.
"""

from __future__ import annotations

import asyncio
import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from omnimarket import github_api
from omnimarket.github_landing import github_landing_transport as landing
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
)
from omnimarket.handlers.github_usage_log import (
    call_attribution,
    endpoint_class,
    graphql_label,
    record_github_call,
    recorded,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelNotFoundResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.handlers import (
    handler_github_repo_gateway as gateway,
)

pytestmark = pytest.mark.unit

SECRET = "".join(["gh", "p_", "x" * 36])
RATE = {
    "x-ratelimit-limit": "5000",
    "x-ratelimit-remaining": "4321",
    "x-ratelimit-reset": "1797638042",
    "x-ratelimit-resource": "core",
}


@pytest.fixture
def usage_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_LANE", raising=False)
    return tmp_path / "omni" / "gh-usage"


def _rows(directory: Path) -> list[dict[str, Any]]:
    lines = [
        line
        for file in sorted(directory.glob("*.jsonl"))
        for line in file.read_text().splitlines()
    ]
    return [json.loads(line) for line in lines]


def _message(headers: dict[str, str]) -> Message:
    message = Message()
    for key, value in headers.items():
        message[key] = value
    return message


class _Response(io.BytesIO):
    def __init__(self, body: bytes, status: int = 200) -> None:
        super().__init__(body)
        self.status = status
        self.headers = _message(
            {**RATE, "content-type": "application/json", "authorization": SECRET}
        )


def _urlopen(response: _Response):
    def opener(*_args: object, **_kwargs: object) -> _Response:
        return response

    return opener


def test_endpoint_class_drops_query_and_names_the_shape() -> None:
    assert endpoint_class(
        "/repos/OmniNode-ai/omnimarket/actions/runs/123/jobs?per_page=100"
    ) == ("OmniNode-ai/omnimarket", "/repos/{repo}/actions/runs/{n}/jobs")
    sha = "a" * 40
    assert endpoint_class(f"/repos/o/r/commits/{sha}/check-runs?per_page=100") == (
        "o/r",
        "/repos/{repo}/commits/{sha}/check-runs",
    )
    assert endpoint_class("/repos/o/r/branches/my-secret-branch/protection") == (
        "o/r",
        "/repos/{repo}/branches/{name}/protection",
    )
    assert endpoint_class("/repos/o/r/contents/src/a/b.py?ref=main") == (
        "o/r",
        "/repos/{repo}/contents/{name}",
    )
    assert endpoint_class("/orgs/o/actions/variables") == (
        "",
        "/orgs/o/actions/variables",
    )


def test_graphql_label_is_a_name_or_a_hash_never_the_query() -> None:
    assert graphql_label("query OpenPrs($o: String!) { x }") == "OpenPrs"
    unnamed = graphql_label("query($o: String!) { repository { id } }")
    assert len(unnamed) == 8
    assert "repository" not in unnamed


def test_rest_call_writes_one_row_with_the_rate_limit_headers(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        github_api.urllib.request, "urlopen", _urlopen(_Response(b'{"ok": true}'))
    )
    github_api.rest_json("GET", "/repos/o/r/pulls/7?x=1", token=SECRET)
    (row,) = _rows(usage_dir)
    assert row["method"] == "GET"
    assert row["repo"] == "o/r"
    assert row["endpoint"] == "/repos/{repo}/pulls/{n}"
    assert row["status"] == 200
    assert row["exit"] == 0
    assert row["remaining"] == 4321
    assert row["limit"] == 5000
    assert row["reset"] == 1797638042
    assert row["resource"] == "core"
    assert row["transport"] == "rest"
    assert row["cls"] == "api"
    text = "".join(f.read_text() for f in usage_dir.glob("*.jsonl"))
    assert SECRET not in text
    assert "authorization" not in text.lower()
    assert "x=1" not in text


def test_http_error_still_writes_the_row(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise urllib.error.HTTPError(
            "u",
            403,
            "rate limited",
            _message({**RATE, "x-ratelimit-remaining": "0"}),
            io.BytesIO(b"{}"),
        )

    monkeypatch.setattr(github_api.urllib.request, "urlopen", refuse)
    with pytest.raises(github_api.GitHubApiError):
        github_api.rest_json("GET", "/repos/o/r", token=SECRET)
    (row,) = _rows(usage_dir)
    assert row["status"] == 403
    assert row["exit"] == 1
    assert row["remaining"] == 0


def test_no_response_is_counted_as_a_call_with_no_headers(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: object, **_k: object) -> None:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(github_api.urllib.request, "urlopen", down)
    with pytest.raises(github_api.GitHubApiError):
        github_api.rest_no_content(
            "DELETE", "/repos/o/r/git/refs/heads/x", token=SECRET
        )
    (row,) = _rows(usage_dir)
    assert row["status"] == 0
    assert row["remaining"] is None
    assert row["endpoint"] == "/repos/{repo}/git/refs/heads/{name}"


def test_graphql_call_is_labelled(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = json.dumps({"data": {"repository": {}}}).encode()
    monkeypatch.setattr(github_api.urllib.request, "urlopen", _urlopen(_Response(body)))
    github_api.graphql(
        "query PrDetail($n: Int!) { repository { id } }", {}, token=SECRET
    )
    (row,) = _rows(usage_dir)
    assert row["endpoint"] == "graphql:PrDetail"
    assert row["transport"] == "graphql"
    assert row["method"] == "POST"


def test_landing_transport_writes_a_row_for_json_bytes_and_errors(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    sender = landing.UrllibGithubLandingTransport(SecretStr(SECRET))
    monkeypatch.setattr(
        landing.urllib.request, "urlopen", _urlopen(_Response(b'{"a": 1}'))
    )
    sender.send_sync(ModelGithubHttpRequest(method="GET", path="/repos/o/r/rulesets"))

    def not_found(*_a: object, **_k: object) -> None:
        raise urllib.error.HTTPError("u", 404, "nf", _message(RATE), io.BytesIO(b"{}"))

    monkeypatch.setattr(landing.urllib.request, "urlopen", not_found)
    sender.send_sync(ModelGithubHttpRequest(method="GET", path="/repos/o/r/rulesets"))
    rows = _rows(usage_dir)
    assert [r["status"] for r in rows] == [200, 404]
    assert {r["endpoint"] for r in rows} == {"/repos/{repo}/rulesets"}
    assert all(r["transport"] == "landing" for r in rows)
    assert SECRET not in "".join(f.read_text() for f in usage_dir.glob("*.jsonl"))


def test_caller_is_attribution_then_env_lane_then_node_then_runtime(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def call() -> None:
        record_github_call(
            method="GET", path="/repos/o/r", status=200, headers=RATE, transport="rest"
        )

    call()
    namespace: dict[str, Any] = {"__name__": "omnimarket.nodes.node_fake_effect.h"}
    exec("def run(fn):\n    return fn()", namespace)
    namespace["run"](call)
    monkeypatch.setenv("ONEX_LANE", "lane-7")
    call()
    with call_attribution("explicit", operation="pr_status", correlation_id="cid-1"):
        call()
    rows = _rows(usage_dir)
    assert [(r["lane"], r["lane_source"]) for r in rows] == [
        ("runtime", "runtime"),
        ("node:node_fake_effect", "node"),
        ("lane-7", "env"),
        ("explicit", "attribution"),
    ]
    assert rows[1]["via"] == "runtime"
    assert rows[1]["node"] == "node_fake_effect"
    assert rows[3]["operation"] == "pr_status"
    assert rows[3]["correlation_id"] == "cid-1"


def test_a_bad_directory_never_fails_a_call(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocker))
    record_github_call(
        method="GET", path="/x", status=200, headers=RATE, transport="rest"
    )
    assert not usage_dir.exists()


def test_gateway_read_rows_carry_the_operation_and_correlation_id(
    usage_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    overlay = tmp_path / "ov" / "github_job_logs"
    overlay.mkdir(parents=True)
    (overlay / "overlay.yaml").write_text(f"root: {tmp_path / 'bytes'}\n")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "ov"))

    class Credential:
        token = SecretStr(SECRET)

    async def credential(_operation: str, _repo: str) -> Credential:
        return Credential()

    def read(
        request: ModelGithubGatewayRequest, _transport: object
    ) -> ModelNotFoundResult:
        record_github_call(
            method="GET",
            path=f"/repos/{request.repo}/pulls/1",
            status=200,
            headers=RATE,
            transport="rest",
        )
        return ModelNotFoundResult(
            http_status=404,
            requested_operation=request.operation.value,
            repo=request.repo,
            name="x",
        )

    monkeypatch.setattr(gateway, "resolve_read_credential_async", credential)
    monkeypatch.setattr(gateway, "RealGitHubReadTransport", lambda _t: object())
    monkeypatch.setattr(gateway, "dispatch_typed", read)
    request = ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.PR_STATUS, repo="o/r", pr_number=1
    )
    asyncio.run(gateway.HandlerGithubRepoGatewayEffect().handle(request))
    (row,) = _rows(usage_dir)
    assert row["operation"] == "pr_status"
    assert row["correlation_id"] == str(request.correlation_id)
    assert row["lane"] == "node:node_github_repo_gateway_effect"
    assert row["via"] == "gateway"


def test_recorded_wraps_the_callers_opener_and_reads_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    rest = urllib.request.Request("https://gh.example/repos/o/r/pulls?page=2")
    body = json.dumps({"query": "query OpenPrs($o: String!) { x }"}).encode()
    gql = urllib.request.Request("https://gh.example/graphql", data=body)
    opener = recorded(_urlopen(_Response(b"{}")), "landing")
    assert opener(rest, timeout=5).status == 200
    assert opener(gql, timeout=5).status == 200
    first, second = _rows(tmp_path / "omni" / "gh-usage")
    assert (first["transport"], first["endpoint"]) == (
        "landing",
        "/repos/{repo}/pulls",
    )
    assert (second["transport"], second["endpoint"]) == (
        "graphql",
        "graphql:OpenPrs",
    )
    assert "page=2" not in json.dumps([first, second])


def test_recorded_failing_control_writes_status_zero_and_reraises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError("down")

    req = urllib.request.Request("https://gh.example/repos/o/r")
    with pytest.raises(urllib.error.URLError):
        recorded(refuse, "rest")(req, timeout=5)
    (row,) = _rows(tmp_path / "omni" / "gh-usage")
    assert (row["status"], row["exit"]) == (0, 1)
