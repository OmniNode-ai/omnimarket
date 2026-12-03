# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the packaged onex update contract and run its handler through it (OMN-25070), golden and error leg."""

from __future__ import annotations

import importlib
import json
import threading
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.config.service_endpoints import service_endpoint_url

pytestmark = pytest.mark.unit

NAME = "node_onex_update_effect"


def _routed() -> tuple[Any, Any, Any]:
    contract = yaml.safe_load(
        files(f"omnimarket.nodes.{NAME}").joinpath("contract.yaml").read_text()
    )
    assert contract["name"] == NAME
    assert contract["node_type"] == "effect"
    (entry,) = contract["handler_routing"]["handlers"]
    handler_type = getattr(
        importlib.import_module(entry["handler"]["module"]), entry["handler"]["name"]
    )
    request_module, _, request_name = entry["input_model"].rpartition(".")
    result_module, _, result_name = entry["output_model"].rpartition(".")
    return (
        handler_type,
        getattr(importlib.import_module(request_module), request_name),
        getattr(importlib.import_module(result_module), result_name),
    )


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return None


@pytest.fixture
def index(tmp_path: Path) -> Iterator[str]:
    package = tmp_path / "index" / "omninode-onex"
    package.mkdir(parents=True)
    (package / "json").write_text(json.dumps({"info": {"version": "0.0.1"}}))
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_Quiet, directory=str(package.parent))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _tool_env(root: Path) -> Path:
    env = root / "tool"
    info = env / "lib/python3.12/site-packages/omninode_onex-0.0.1.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: omninode-onex\nVersion: 0.0.1\n")
    (env / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "omninode-onex" }]\n'
    )
    return env


def test_golden_chain_onex_update_effect(tmp_path: Path, index: str) -> None:
    handler_type, request_type, result_type = _routed()
    handler = handler_type(tool_env=_tool_env(tmp_path), home=tmp_path)
    result = handler.handle(request_type(index_url=index, apply=True))
    assert isinstance(result, result_type)
    assert result.plan.status == "current"
    assert result.applied is False


def test_error_chain_onex_update_effect_refuses_a_foreign_install(
    tmp_path: Path, index: str
) -> None:
    handler_type, request_type, _ = _routed()
    handler = handler_type(tool_env=tmp_path / "not-a-tool", home=tmp_path)
    with pytest.raises(ModelOnexError, match="was not installed by the onex installer"):
        handler.handle(request_type(index_url=index, apply=True))


def test_a_request_without_an_index_reads_the_one_the_catalog_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared = f"{service_endpoint_url('pypi.base_url')}/pypi"
    handler_type, request_type, _ = _routed()
    asked: list[str] = []

    def answer(url: str, **_: object) -> httpx.Response:
        asked.append(url)
        return httpx.Response(
            200, json={"info": {"version": "0.0.1"}}, request=httpx.Request("GET", url)
        )

    monkeypatch.setattr(httpx, "get", answer)
    handler = handler_type(tool_env=_tool_env(tmp_path), home=tmp_path)
    handler.handle(request_type())
    assert asked == [f"{declared}/omninode-onex/json"]


def test_error_chain_onex_update_effect_refuses_pins_that_are_not_a_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler_type, request_type, _ = _routed()

    def answer(url: str, **_: object) -> httpx.Response:
        info = {"version": "0.0.2", "requires_dist": 5}
        return httpx.Response(
            200, json={"info": info}, request=httpx.Request("GET", url)
        )

    monkeypatch.setattr(httpx, "get", answer)
    handler = handler_type(tool_env=_tool_env(tmp_path), home=tmp_path)
    with pytest.raises(ModelOnexError, match=r"Could not read onex 0\.0\.2"):
        handler.handle(request_type(index_url="http://index.invalid"))
