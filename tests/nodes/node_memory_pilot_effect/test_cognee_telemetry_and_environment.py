# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cognee settings come only from the overlay, and telemetry is off with a control that turns it on.

The telemetry control needs the installed package and lives in
pilot_host_cognee_telemetry_check.py, which CI does not collect.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from omnimarket.nodes.node_memory_pilot_effect.handlers.backend_cognee import (
    BackendCognee,
    cognee_environment,
)
from omnimarket.nodes.node_memory_pilot_effect.handlers.backend_graphiti import (
    graphiti_environment,
)
from omnimarket.nodes.node_memory_pilot_effect.models.model_memory_pilot import (
    ModelMemoryPilotDocument,
    ModelMemoryPilotOverlay,
)

from .conftest import PILOT_DIR, frozen_hash, make_graphiti_overlay

pytestmark = pytest.mark.unit


def _overlay(tmp_path: Path) -> ModelMemoryPilotOverlay:
    return ModelMemoryPilotOverlay.model_validate(
        {
            "backend": "cognee",
            "frozen_hash": frozen_hash(),
            "pilot_dir": PILOT_DIR,
            "telemetry_disabled": True,
            "allowed_hosts": ("lab-chat.example.test", "lab-embed.example.test"),
            "chat": {
                "base_url": "http://lab-chat.example.test:8000/v1",
                "model": "chat-m",
                "timeout_seconds": 5,
            },
            "embeddings": {
                "base_url": "http://lab-embed.example.test:8002/v1",
                "model": "embed-m",
                "timeout_seconds": 5,
            },
            "embedding_dimensions": 16,
            "ingest_data_per_batch": 2,
            "lab_max_in_flight": 2,
            "storage_root": tmp_path,
        }
    )


def test_environment_is_built_from_the_overlay_alone(tmp_path: Path) -> None:
    env = cognee_environment(_overlay(tmp_path))
    assert env["TELEMETRY_DISABLED"] == "1"
    assert env["DO_NOT_TRACK"] == "1"
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert env["LLM_ENDPOINT"] == "http://lab-chat.example.test:8000/v1"
    assert env["EMBEDDING_ENDPOINT"] == "http://lab-embed.example.test:8002/v1"
    assert env["LLM_MODEL"] == "openai/chat-m"
    assert env["EMBEDDING_DIMENSIONS"] == "16"
    for key in (
        "DATA_ROOT_DIRECTORY",
        "SYSTEM_ROOT_DIRECTORY",
        "CACHE_ROOT_DIRECTORY",
        "TIKTOKEN_CACHE_DIR",
    ):
        assert env[key].startswith(str(tmp_path)), (
            f"{key} must stay under the overlay's storage root"
        )
    assert not any("KEY" in k and v not in ("keyless",) for k, v in env.items())


def test_extraction_and_summarization_route_to_their_own_endpoint_when_set(
    tmp_path: Path,
) -> None:
    base = _overlay(tmp_path)
    routed = ModelMemoryPilotOverlay.model_validate(
        {
            **base.model_dump(),
            "chat_extraction": {
                "base_url": "http://lab-chat.example.test:8100/v1",
                "model": "chat-m",
                "timeout_seconds": 5,
            },
        }
    )
    env = cognee_environment(routed)
    for stage in ("EXTRACTION", "SUMMARIZATION"):
        assert env[f"LLM_{stage}_ENDPOINT"] == "http://lab-chat.example.test:8100/v1"
    assert env["LLM_ENDPOINT"] == "http://lab-chat.example.test:8000/v1"
    assert "LLM_EXTRACTION_ENDPOINT" not in cognee_environment(base)


def test_a_secret_shaped_placeholder_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="never a key"):
        ModelMemoryPilotOverlay.model_validate(
            {
                **_overlay(tmp_path).model_dump(),
                "api_key_placeholder": "sk-live-1234567890",
            }
        )


def test_graphiti_environment_is_built_from_the_overlay_alone(tmp_path: Path) -> None:
    env = graphiti_environment(make_graphiti_overlay(tmp_path, cap=4))
    assert env["GRAPHITI_TELEMETRY_ENABLED"] == "false"
    assert env["DO_NOT_TRACK"] == "1"
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["SEMAPHORE_LIMIT"] == "4", "the in-flight cap comes from the overlay"
    assert (
        graphiti_environment(make_graphiti_overlay(tmp_path, cap=2))["SEMAPHORE_LIMIT"]
        == "2"
    )
    assert not any("KEY" in k for k in env)


class _FakeCognee:
    """Cognee's own batching: ``data_per_batch`` documents at once, one call per chunk of a batch, all gathered."""

    def __init__(self, *, chunks: int) -> None:
        self.chunks = chunks
        self.open = self.most_open = self.calls = 0

    async def add(self, *_args: object, **_kwargs: object) -> None:
        return None

    async def _call(self) -> None:
        self.open += 1
        self.calls += 1
        self.most_open = max(self.most_open, self.open)
        await asyncio.sleep(0)
        self.open -= 1

    async def cognify(
        self,
        *,
        datasets: list[str],
        data_per_batch: int = 20,
        chunks_per_batch: int = 100,
    ) -> dict[str, object]:
        gate = asyncio.Semaphore(data_per_batch)

        async def document() -> None:
            async with gate:
                for start in range(0, self.chunks, chunks_per_batch):
                    batch = range(start, min(start + chunks_per_batch, self.chunks))
                    await asyncio.gather(*(self._call() for _ in batch))

        await asyncio.gather(*(document() for _ in range(6)))
        return {datasets[0]: type("PipelineRunCompleted", (), {})()}


@pytest.mark.parametrize("documents", [1, 2, 4])
@pytest.mark.parametrize("cap", [1, 2, 3, 8])
async def test_cognee_holds_no_more_calls_open_than_the_overlay_allows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: int, documents: int
) -> None:
    """OMN-23660: four documents held eleven calls open on a two-slot server the lab shares."""
    overlay = _overlay(tmp_path).model_copy(
        update={"lab_max_in_flight": cap, "ingest_data_per_batch": documents}
    )
    backend = BackendCognee(overlay, system_prompt="p")
    fake = _FakeCognee(chunks=9)
    monkeypatch.setattr(backend, "_probe_models", lambda: None)
    monkeypatch.setattr(backend, "_load", lambda: fake)
    await backend.ingest(
        "set",
        tuple(ModelMemoryPilotDocument(doc_id=f"d{i}", text="t") for i in range(6)),
    )
    assert fake.calls == 6 * 9
    assert fake.most_open <= cap
    # Positive control: the same documents with Cognee's own chunk batch go past every cap here.
    control = _FakeCognee(chunks=9)
    await control.cognify(datasets=["set"], data_per_batch=documents)
    assert control.most_open > cap


async def test_a_cognee_ingest_without_the_cap_is_refused_before_any_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored overlay from before the cap still loads; its next ingest is refused by the setting's name."""
    values = {**_overlay(tmp_path).model_dump(), "lab_max_in_flight": None}
    backend = BackendCognee(
        ModelMemoryPilotOverlay.model_validate(values), system_prompt="p"
    )
    touched: list[str] = []
    monkeypatch.setattr(backend, "_probe_models", lambda: touched.append("probe"))
    monkeypatch.setattr(backend, "_load", lambda: touched.append("load"))
    with pytest.raises(ValueError, match="cognee needs lab_max_in_flight"):
        await backend.ingest("set", (ModelMemoryPilotDocument(doc_id="d", text="t"),))
    assert touched == []
