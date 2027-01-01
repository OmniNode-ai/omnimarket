# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A moved model call put back as a direct call is refused (OMN-28882)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.nodes.node_direct_model_call_check_effect.runtime_direct_model_call import (
    main,
)
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_embedding_request_effect.handlers.handler_embedding_request_effect import (
    HandlerEmbeddingRequestEffect,
    PluginEmbeddingRequestEffect,
)
from omnimarket.protocols.protocol_embedding_effect import ProtocolEmbeddingEffect

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
NODES = "src/omnimarket/nodes"
MOVED = (
    f"{NODES}/node_antipattern_match_effect/handlers/handler_antipattern_match_effect.py",
    f"{NODES}/node_code_embedding_effect/handlers/handler_code_embedding_effect.py",
    f"{NODES}/node_embedding_request_effect/handlers/handler_embedding_request_effect.py",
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
