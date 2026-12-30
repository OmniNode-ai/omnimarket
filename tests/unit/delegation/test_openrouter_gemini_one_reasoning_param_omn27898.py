# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27898: an OpenRouter Gemini id resolves to exactly one reasoning parameter.

Recorded case (cloud dev, the standing customer key, 2026-12-18): a delegation
of task type ``code_generation``, ``refactor`` or ``test`` routed to the
OpenRouter slug of Google's lite flash model (``google/<model>``) was refused with
HTTP 400 ``reasoning_effort and reasoning.effort conflicting``. The other six
task types answered.

Cause: ``cloud-gemini-flash-no-think-code`` matched the wildcard ``*<model>*``, so it
also caught the OpenRouter slug and sent ``reasoning_effort: none`` (the Google
AI Studio spelling), while ``openrouter-reasoning-minimal-excluded`` matches the
same slug and the same task types and sends ``reasoning.effort: minimal`` (the
OpenRouter spelling). One request carried both.

The Gemini profile is for ids served by Google directly, which carry no vendor
prefix. An id of the ``vendor/model`` form belongs to OpenRouter alone.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.inference.protocol_config import (
    ModelInferenceProtocolConfig,
    ModelInferenceProtocolProfile,
    apply_inference_protocol,
    load_inference_protocol_config,
)

pytestmark = pytest.mark.unit

_GEMINI_PROFILE = "cloud-gemini-flash-no-think-code"
_CODE_TASK_TYPES = ("code_generation", "refactor", "test")
_ALL_TASK_TYPES = (
    "code_generation",
    "refactor",
    "test",
    "document",
    "summarization",
    "complex_reasoning",
    "reasoning",
    "research",
    "review",
    "planning",
)


def _gemini_ids() -> tuple[str, str]:
    """The ids the Gemini profile is declared for, read from the contract itself.

    The contract names the model family once; the test derives its fixture ids
    from that declaration instead of repeating them.
    """
    profile = next(
        p
        for p in load_inference_protocol_config().profiles
        if p.profile_id == _GEMINI_PROFILE
    )
    base = profile.model_name_patterns[0].strip("*")
    return base, f"{base}-lite"


def _openrouter_id() -> str:
    """The recorded case: the OpenRouter slug of the Google-served lite id."""
    return f"google/{_gemini_ids()[1]}"


def _options(model: str, task_type: str, backend_id: str | None) -> dict[str, Any]:
    _system, _prompt, options = apply_inference_protocol(
        system_prompt="You are a helpful assistant.",
        prompt="Do the task.",
        model=model,
        task_type=task_type,
        backend_id=backend_id,
    )
    return options


def _reasoning_parameters(options: dict[str, Any]) -> list[str]:
    return [key for key in ("reasoning_effort", "reasoning") if key in options]


@pytest.mark.parametrize("task_type", _ALL_TASK_TYPES)
def test_the_openrouter_gemini_id_resolves_to_one_reasoning_parameter(
    task_type: str,
) -> None:
    options = _options(_openrouter_id(), task_type, "openrouter-gemini-flash-lite")
    assert len(_reasoning_parameters(options)) <= 1, (
        f"{_openrouter_id()} / {task_type} resolved to {options!r}; OpenRouter "
        "refuses a request that carries reasoning_effort and reasoning together"
    )


@pytest.mark.parametrize("task_type", _CODE_TASK_TYPES)
def test_the_openrouter_gemini_id_gets_the_openrouter_spelling_on_code(
    task_type: str,
) -> None:
    options = _options(_openrouter_id(), task_type, None)
    assert "reasoning_effort" not in options
    assert options["reasoning"]["effort"] == "minimal"


@pytest.mark.parametrize("model", _gemini_ids())
@pytest.mark.parametrize("task_type", _CODE_TASK_TYPES)
def test_a_google_served_id_keeps_thinking_off_on_code(
    model: str, task_type: str
) -> None:
    """Control: the OMN-13335 fix still reaches the ids it was written for."""
    options = _options(model, task_type, None)
    assert options.get("reasoning_effort") == "none"
    assert "reasoning" not in options


def test_every_profile_that_sets_reasoning_effort_excludes_vendor_slugs() -> None:
    """A profile writing ``reasoning_effort`` must keep ``vendor/model`` ids out.

    The OpenRouter profiles own the ``reasoning`` key for such ids, and the two
    spellings of one option may not travel in one request.
    """
    config = load_inference_protocol_config()
    carriers = [
        p
        for p in config.profiles
        if p.enabled and "reasoning_effort" in p.request_options
    ]
    assert carriers, "the control found no profile that sets reasoning_effort"
    for profile in carriers:
        assert "*/*" in profile.exclude_model_name_patterns, (
            f"{profile.profile_id} sets reasoning_effort and does not exclude "
            "vendor/model ids"
        )


def test_an_excluded_pattern_removes_a_model_a_pattern_selects() -> None:
    config = ModelInferenceProtocolConfig(
        schema_version="inference_protocols.v1",
        profiles=(
            ModelInferenceProtocolProfile(
                profile_id="probe",
                model_name_patterns=("*alpha*",),
                exclude_model_name_patterns=("*/*",),
                request_options={"probe": True},
            ),
        ),
    )

    def resolved(model: str) -> dict[str, Any]:
        return apply_inference_protocol(
            system_prompt="s", prompt="p", model=model, config=config
        )[2]

    assert resolved("alpha-1") == {"probe": True}
    assert resolved("vendor/alpha-1") == {}
