# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Unit tests for the Track B POC handler (ADK eval spike, P7)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from omnibase_infra.adapters.llm.adapter_model_router import AdapterModelRouter
from omnibase_infra.adapters.llm.model_llm_adapter_request import (
    ModelLlmAdapterRequest,
)
from omnibase_infra.adapters.llm.model_llm_adapter_response import (
    ModelLlmAdapterResponse,
)

from experiments.adk_eval._local_models import (
    EnumTypeDebtPriority,
    ModelTypeDebtReport,
)
from experiments.adk_eval.tools.mypy_parser import (
    EnumLintSeverity,
    ModelMypyFinding,
)
from experiments.adk_eval.type_debt_scout_poc.handler_type_debt_scout import (
    ModelTrackBConfig,
    _extract_json_object,
    _parse_priorities,
    run_type_debt_scout,
)


class _RecordingModelRouter(AdapterModelRouter):  # type: ignore[misc]
    """Typed contract-level fake for AdapterModelRouter.generate_typed.

    Returns a caller-supplied real ``ModelLlmAdapterResponse`` and records each
    request, replacing a bare ``AsyncMock`` on the model-router boundary
    (OMN-13501 no-faked-boundary). The POC's subject under test is report
    assembly and prompt construction, so a recorded typed response drives it
    deterministically while the router type is satisfied through real
    inheritance.
    """

    def __init__(self, response: ModelLlmAdapterResponse) -> None:
        super().__init__()
        self._response = response
        self.requests: list[ModelLlmAdapterRequest] = []

    async def generate_typed(
        self, request: ModelLlmAdapterRequest
    ) -> ModelLlmAdapterResponse:
        self.requests.append(request)
        return self._response


def _sample_findings() -> list[ModelMypyFinding]:
    return [
        ModelMypyFinding(
            file="src/module_a.py",
            line=10,
            column=4,
            severity=EnumLintSeverity.ERROR,
            error_code="no-any-return",
            message="Returning Any from function declared to return 'T'",
        ),
        ModelMypyFinding(
            file="src/module_a.py",
            line=42,
            column=None,
            severity=EnumLintSeverity.ERROR,
            error_code="unused-ignore",
            message="Unused 'type: ignore' comment",
        ),
    ]


def _fake_response_payload() -> dict[str, Any]:
    return {
        "findings_prioritized": [
            {
                "finding_ref": "src/module_a.py:10",
                "priority": "critical",
                "rationale": "Any leak on hot path; erodes type safety.",
                "fix_sketch": "Tighten generic bound on T.",
            },
            {
                "finding_ref": "src/module_a.py:42",
                "priority": "noise",
                "rationale": "Unused ignore is pure cleanup.",
                "fix_sketch": None,
            },
        ]
    }


@pytest.mark.unit
class TestExtractJsonObject:
    def test_bare_json_passthrough(self) -> None:
        payload = '{"findings_prioritized": []}'
        assert _extract_json_object(payload) == payload

    def test_strips_markdown_fence(self) -> None:
        text = '```json\n{"findings_prioritized": []}\n```'
        extracted = _extract_json_object(text)
        assert json.loads(extracted) == {"findings_prioritized": []}

    def test_extracts_from_prose(self) -> None:
        text = 'Here is the result:\n{"findings_prioritized": [{"x": 1}]}\nThanks!'
        extracted = _extract_json_object(text)
        assert json.loads(extracted) == {"findings_prioritized": [{"x": 1}]}

    def test_raises_when_no_object(self) -> None:
        with pytest.raises(ValueError, match="no balanced JSON object"):
            _extract_json_object("sorry, no json here")


@pytest.mark.unit
class TestParsePriorities:
    def test_parses_priorities(self) -> None:
        raw = json.dumps(_fake_response_payload())
        priorities = _parse_priorities(raw)
        assert len(priorities) == 2
        refs = {p.finding_ref: p for p in priorities}
        assert refs["src/module_a.py:10"].priority is EnumTypeDebtPriority.CRITICAL
        assert refs["src/module_a.py:42"].fix_sketch is None

    def test_rejects_missing_list(self) -> None:
        with pytest.raises(ValueError, match="findings_prioritized"):
            _parse_priorities('{"other": []}')

    def test_rejects_non_object_root(self) -> None:
        with pytest.raises(ValueError, match="JSON object"):
            _parse_priorities('["not", "an", "object"]')

    def test_collapses_duplicate_refs_keeps_most_severe(self) -> None:
        payload = {
            "findings_prioritized": [
                {
                    "finding_ref": "src/mod.py:5",
                    "priority": "noise",
                    "rationale": "trivial",
                    "fix_sketch": None,
                },
                {
                    "finding_ref": "src/mod.py:5",
                    "priority": "critical",
                    "rationale": "blast radius",
                    "fix_sketch": None,
                },
                {
                    "finding_ref": "src/mod.py:6",
                    "priority": "minor",
                    "rationale": "small",
                    "fix_sketch": None,
                },
            ]
        }
        result = _parse_priorities(json.dumps(payload))
        assert len(result) == 2
        by_ref = {p.finding_ref: p.priority for p in result}
        assert by_ref["src/mod.py:5"] is EnumTypeDebtPriority.CRITICAL
        assert by_ref["src/mod.py:6"] is EnumTypeDebtPriority.MINOR


@pytest.mark.unit
class TestRunTypeDebtScout:
    async def test_builds_report_from_router(self) -> None:
        config = ModelTrackBConfig(
            repo_name="unit-repo",
            base_url="http://llm.example.test:8000",
            model_id="fixture-model",
            timeout_seconds=30.0,
        )
        findings = _sample_findings()
        fake_response = ModelLlmAdapterResponse(
            generated_text=json.dumps(_fake_response_payload()),
            model_used=config.model_id,
            usage_statistics={"prompt_tokens": 120, "completion_tokens": 80},
            finish_reason="stop",
            response_metadata={},
        )
        fake_router = _RecordingModelRouter(fake_response)

        report = await run_type_debt_scout(
            findings,
            config=config,
            router=fake_router,
        )

        assert isinstance(report, ModelTypeDebtReport)
        assert report.tool == "omnimarket_node"
        assert report.repo == "unit-repo"
        assert report.findings_total == len(findings)
        assert report.llm_calls == 1
        assert report.estimated_cost_usd == 0.0
        assert len(report.findings_prioritized) == 2
        assert len(fake_router.requests) == 1
        request = fake_router.requests[0]
        assert request.model_name == config.model_id
        assert "src/module_a.py:10" in request.prompt

    async def test_propagates_parse_failure(self) -> None:
        config = ModelTrackBConfig(
            repo_name="unit-repo",
            base_url="http://llm.example.test:8000",
            model_id="fixture-model",
            timeout_seconds=30.0,
        )
        fake_response = ModelLlmAdapterResponse(
            generated_text="no json at all",
            model_used=config.model_id,
            usage_statistics={},
            finish_reason="stop",
            response_metadata={},
        )
        fake_router = _RecordingModelRouter(fake_response)
        with pytest.raises(ValueError, match="JSON object"):
            await run_type_debt_scout(
                _sample_findings(),
                config=config,
                router=fake_router,
            )


class TestEndpointIsADeploymentFact:
    """OMN-20935: the experiment carries no endpoint of its own."""

    def test_the_config_requires_an_endpoint(self) -> None:
        with pytest.raises(ValueError, match="base_url"):
            ModelTrackBConfig.model_validate(
                {"repo_name": "unit-repo", "model_id": "fixture-model"}
            )

    def test_the_config_carries_the_endpoint_it_is_given(self) -> None:
        config = ModelTrackBConfig(
            repo_name="unit-repo",
            base_url="http://llm.example.test:8000",
            model_id="fixture-model",
            timeout_seconds=30.0,
        )
        assert config.base_url == "http://llm.example.test:8000"


class TestModelIsADeploymentFact:
    """OMN-26651: the experiment names no model of its own; the deployment supplies it."""

    def test_the_config_requires_a_model_id(self) -> None:
        with pytest.raises(ValueError, match="model_id"):
            ModelTrackBConfig.model_validate(
                {"repo_name": "unit-repo", "base_url": "http://llm.example.test:8000"}
            )

    def test_the_config_carries_the_model_id_it_is_given(self) -> None:
        config = ModelTrackBConfig(
            repo_name="unit-repo",
            base_url="http://llm.example.test:8000",
            model_id="fixture-model",
            timeout_seconds=30.0,
        )
        assert config.model_id == "fixture-model"

    def test_the_cli_requires_a_model_id(self) -> None:
        import importlib

        package = ModelTrackBConfig.__module__.rsplit(".", 1)[0]
        _parse_args = importlib.import_module(f"{package}.__main__")._parse_args

        base = [
            "--input", "in.jsonl", "--output", "out.json", "--metrics", "m.json",
            "--base-url", "http://llm.example.test:8000",
            "--timeout-seconds", "30",
        ]  # fmt: skip
        with pytest.raises(SystemExit):
            _parse_args(base)
        args = _parse_args([*base, "--model-id", "fixture-model"])
        assert args.model_id == "fixture-model"
        # The call bound is a deployment fact too: no argument, no run.
        with pytest.raises(SystemExit):
            _parse_args([*base[:-2], "--model-id", "fixture-model"])

    def test_the_registered_provider_name_names_no_model(self) -> None:
        import sys

        module = sys.modules[ModelTrackBConfig.__module__]
        assert "qwen" not in module._PROVIDER_NAME.lower()
