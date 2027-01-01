# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A moved model call put back as a direct call is refused (OMN-28882)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.nodes.node_direct_model_call_check_effect.runtime_direct_model_call import (
    main,
)
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_ab_inference_effect.handlers.handler_ab_inference_effect import (
    HandlerAbInferenceEffect,
)
from omnimarket.nodes.node_ab_inference_effect.models.model_inference_request import (
    ModelInferenceRequest,
)
from omnimarket.nodes.node_embedding_request_effect.handlers.handler_embedding_request_effect import (
    HandlerEmbeddingRequestEffect,
    PluginEmbeddingRequestEffect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.transport import (
    ModelTransportResponse,
)
from omnimarket.protocols.protocol_embedding_effect import ProtocolEmbeddingEffect

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
NODES = "src/omnimarket/nodes"
MOVED = (
    f"{NODES}/node_antipattern_match_effect/handlers/handler_antipattern_match_effect.py",
    f"{NODES}/node_code_embedding_effect/handlers/handler_code_embedding_effect.py",
    f"{NODES}/node_embedding_request_effect/handlers/handler_embedding_request_effect.py",
    f"{NODES}/node_overnight/handlers/handler_overnight.py",
    f"{NODES}/node_ab_inference_effect/handlers/handler_ab_inference_effect.py",
)
DIRECT_CALL = """

def _put_back(base: str) -> None:
    import httpx

    httpx.post(f"{base}/v1/embeddings", json={"input": "x", "model": "m"})
"""


def _gate(tree: Path, relative: str, source: str) -> int:
    planted = tree / relative
    planted.parent.mkdir(parents=True)
    planted.write_text(source, "utf-8")
    for args in (("init", "-q"), ("add", "src")):
        subprocess.run(
            ["git", *args], cwd=tree, check=True, env=scrub_git_location_env()
        )
    return main(["--repo", "omnimarket", "--repo-root", str(tree)])


@pytest.mark.parametrize("relative", MOVED)
def test_moved_place_passes_as_it_stands(tmp_path: Path, relative: str) -> None:
    assert _gate(tmp_path, relative, (ROOT / relative).read_text("utf-8")) == 0


@pytest.mark.parametrize("relative", MOVED)
def test_direct_call_put_back_is_refused(tmp_path: Path, relative: str) -> None:
    source = (ROOT / relative).read_text("utf-8") + DIRECT_CALL
    assert _gate(tmp_path, relative, source) == 1


async def test_ab_inference_posts_through_the_delegation_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict[str, Any]] = []

    def _post(**kwargs: Any) -> ModelTransportResponse:
        sent.append(kwargs)
        return ModelTransportResponse(
            status_code=200,
            json_body={"choices": [{"message": {"content": "ok"}}]},
            latency_ms=1,
        )

    monkeypatch.setattr(transport, "post_chat_completion", _post)
    handler = HandlerAbInferenceEffect(
        allowed_endpoint_urls={"http://inference.invalid:8000"}
    )

    result = await handler.handle(
        ModelInferenceRequest(
            model_key="k",
            model_id="m",
            protocol="openai_compatible",
            endpoint_url="http://inference.invalid:8000",
            prompt="p",
            correlation_id=str(uuid4()),
        )
    )

    assert result.raw_output == "ok"
    assert sent[0]["endpoint_url"] == (
        "http://inference.invalid:8000/v1/chat/completions"
    )


def _baseline(tree: Path, expires: str) -> Path:
    path = tree / "baseline.yaml"
    path.write_text(
        "schema_version: 1\nentries:\n"
        f"- path: {MOVED[0]}\n  kind: http\n  symbol: _put_back\n  target: http\n"
        f"  ticket: OMN-20295\n  expires: '{expires}'\n",
        "utf-8",
    )
    return path


def _baselined_tree(tree: Path, expires: str) -> list[str]:
    planted = tree / MOVED[0]
    planted.parent.mkdir(parents=True)
    planted.write_text((ROOT / MOVED[0]).read_text("utf-8") + DIRECT_CALL, "utf-8")
    baseline = _baseline(tree, expires)
    for args in (("init", "-q"), ("add", "src", "baseline.yaml")):
        subprocess.run(
            ["git", *args], cwd=tree, check=True, env=scrub_git_location_env()
        )
    return [
        "--repo",
        "omnimarket",
        "--repo-root",
        str(tree),
        "--baseline",
        baseline.name,
    ]


def test_an_entry_in_date_covers_its_site(tmp_path: Path) -> None:
    assert main(_baselined_tree(tmp_path, "2999-01-01")) == 0


def test_an_expired_entry_is_refused(tmp_path: Path) -> None:
    assert main(_baselined_tree(tmp_path, "2000-01-01")) == 1


def test_an_extended_entry_is_refused(tmp_path: Path) -> None:
    args = _baselined_tree(tmp_path, "2999-01-01")
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    subprocess.run(
        ["git", *identity, "commit", "-qm", "base"],
        cwd=tmp_path,
        check=True,
        env=scrub_git_location_env(),
    )
    _baseline(tmp_path, "2999-06-01")

    assert main([*args, "--base", "HEAD"]) == 1


def test_the_committed_baseline_holds_no_entry() -> None:
    text = (ROOT / ".onex_ratchets/direct_model_call_baseline.yaml").read_text("utf-8")
    assert yaml.safe_load(text)["entries"] == []


async def test_plugin_registers_the_provider_the_moved_places_resolve() -> None:
    container = ModelONEXContainer()
    config = MagicMock(container=container)

    result = await PluginEmbeddingRequestEffect().wire_handlers(config)

    assert result.success
    provider = container.get_service(ProtocolEmbeddingEffect)
    assert isinstance(provider, HandlerEmbeddingRequestEffect)


def test_provider_plugin_is_declared_as_an_entry_point() -> None:
    declared = (ROOT / "pyproject.toml").read_text("utf-8")
    assert "handler_embedding_request_effect:PluginEmbeddingRequestEffect" in declared
