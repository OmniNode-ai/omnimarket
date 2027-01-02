# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model writes the decision function and nothing else (OMN-28368 AC2, AC3).

The model is a stub that records its prompts and returns the answers a test hands it.
"""

from __future__ import annotations

import pytest

from omnimarket.codegen.models import (
    EnumCodegenStatus,
    ModelCodegenCompleted,
    ModelCodegenPipelineState,
    ModelLlmGenerateCommand,
    ModelLlmGenerateResult,
    ModelMypyRequestSeam,
    ModelValidatorRequestSeam,
)
from omnimarket.models.model_codegen_spec import ModelCodegenSpec
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.handler_hybrid_codegen_orchestrator import (
    HandlerHybridCodegenOrchestrator,
)
from omnimarket.nodes.node_llm_codegen_effect.handlers.handler_llm_codegen import (
    HandlerLlmCodegen,
)
from omnimarket.nodes.node_mypy_check_effect.handlers.handler_mypy_check import (
    HandlerMypyCheck,
)
from omnimarket.nodes.node_mypy_check_effect.models.model_mypy_check_request import (
    ModelMypyCheckRequest,
)

_RULE = "Add one to the count when the flag is set; otherwise return the count."
_SIGNATURE = "def decide(request: ModelCounterRequest) -> ModelCounterResult:"
_GOOD = f"""\
import math

def _step(flag: bool) -> int:
    return 1 if flag else 0

{_SIGNATURE}
    return ModelCounterResult(total=math.floor(request.count + _step(request.flag)))
"""
# The name ``c`` is used before anything defines it: the measured failure.
_UNDEFINED = f"""\
{_SIGNATURE}
    total = [m for m in range(c) for c in (request.count,)]
    return ModelCounterResult(total=len(total))
"""


class _Model:
    def __init__(self, *answers: str) -> None:
        self._answers = list(answers)
        self.prompts: list[str] = []
        self.systems: list[str] = []

    async def infer(
        self,
        model_key: str,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float,
        temperature: float | None = None,
        response_format: object | None = None,
        protocol_selection: object | None = None,
    ) -> str:
        self.systems.append(system_prompt)
        self.prompts.append(user_prompt)
        return self._answers.pop(0)


def _command() -> ModelLlmGenerateCommand:
    spec = ModelCodegenSpec(
        node_name="Counter",
        namespace="omninode.services.counter",
        archetype="compute",
        command_topic="onex.cmd.omnimarket.sample-requested.v1",
        terminal_topic="onex.evt.omnimarket.sample-completed.v1",
        owner="OmniNode Platform Team",
        caller_ticket="OMN-28400",
        caller_criterion="AC5",
        inputs={"count": {"type": "int"}, "flag": {"type": "bool"}},
        outputs={"total": {"type": "int"}},
        rule=_RULE,
    )
    command = HandlerHybridCodegenOrchestrator().handle(spec)
    assert isinstance(command, ModelLlmGenerateCommand)
    return command


async def _run(model: _Model) -> ModelLlmGenerateResult:
    return await HandlerLlmCodegen(model).handle(_command())


@pytest.mark.unit
@pytest.mark.asyncio
async def test_model_writes_logic_only_and_the_program_joins_it() -> None:
    model = _Model(f"```python\n{_GOOD}```\n")
    result = await _run(model)

    assert result.refusals == ()
    assert len(model.prompts) == 1
    prompt = model.prompts[0]
    frame = _command().frame
    for needed in (_SIGNATURE, frame.models_source.strip(), _RULE):
        assert needed in prompt
    assert "write only" in (model.systems[0] + prompt).lower()
    assert "class HandlerCounter" not in prompt

    source = result.state.source_text
    assert "class HandlerCounter:" in source
    assert "import math" in source
    assert "def _step" in source
    assert result.state.models_source == frame.models_source

    seam = HandlerHybridCodegenOrchestrator().handle(result)
    assert isinstance(seam, ModelValidatorRequestSeam)
    assert seam.source_text.index("class ModelCounterResult") < seam.source_text.index(
        "class HandlerCounter"
    )
    checked = HandlerMypyCheck().handle(
        ModelMypyCheckRequest(
            source_text=seam.source_text, ignore_missing_imports=False
        )
    )
    assert checked.success, checked.diagnostics


@pytest.mark.unit
def test_model_writes_logic_only_mypy_gets_the_single_module() -> None:
    from omnimarket.codegen.models import ModelCodegenValidationOutcome

    state = ModelCodegenPipelineState(
        spec=_command().state.spec,
        models_source="M = 1\n",
        source_text="from __future__ import annotations\nfrom ..models.model_counter import M\nx = M\n",
    )
    seam = HandlerHybridCodegenOrchestrator().handle(
        ModelCodegenValidationOutcome(state=state, is_valid=True)
    )
    assert isinstance(seam, ModelMypyRequestSeam)
    assert seam.source_text == "M = 1\n\n\nx = M\n"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "named"),
    [
        (f"class Extra:\n    pass\n\n{_SIGNATURE}\n    return None\n", "Extra"),
        (
            f"def helper() -> int:\n    return 1\n\n{_SIGNATURE}\n    return None\n",
            "helper",
        ),
        (f"LIMIT = 3\n\n{_SIGNATURE}\n    return None\n", "LIMIT"),
        (
            f"class ModelCounterResult:\n    pass\n\n{_SIGNATURE}\n    return None\n",
            "ModelCounterResult",
        ),
        ("def _only() -> int:\n    return 1\n", "decide"),
        ("def decide(request):\n    return None\n", "decide"),
        (
            "def decide(request: ModelCounterRequest, extra: int = 0) -> ModelCounterResult:\n    return None\n",
            "decide",
        ),
        (f"@staticmethod\n{_SIGNATURE}\n    return None\n", "decide"),
        (f"async {_SIGNATURE}\n    return None\n", "decide"),
        (f"{_SIGNATURE}\n    return None\n\n{_SIGNATURE}\n    return None\n", "decide"),
        (f"import requests\n\n{_SIGNATURE}\n    return None\n", "requests"),
        (f"{_SIGNATURE}\n    import yaml\n    return None\n", "yaml"),
        (f"from .models import X\n\n{_SIGNATURE}\n    return None\n", "models"),
        (f"from math import *\n\n{_SIGNATURE}\n    return None\n", "math"),
        (
            f"import math as ModelCounterResult\n\n{_SIGNATURE}\n    return None\n",
            "ModelCounterResult",
        ),
        (
            f"{_SIGNATURE}\n    global HandlerCounter\n    return None\n",
            "HandlerCounter",
        ),
        (
            f"def __getattr__(name: str) -> int:\n    return 1\n\n{_SIGNATURE}\n    return None\n",
            "__getattr__",
        ),
        (f"print('x')\n\n{_SIGNATURE}\n    return None\n", "line 1"),
        ("def decide(:\n", "parse"),
    ],
)
async def test_model_writes_logic_only_refuses_and_names_any_other_change(
    answer: str, named: str
) -> None:
    model = _Model(answer)
    result = await _run(model)

    assert result.refusals
    assert any(named in refusal for refusal in result.refusals), result.refusals
    assert result.state.source_text == ""
    assert len(model.prompts) == 1
    ended = HandlerHybridCodegenOrchestrator().handle(result)
    assert isinstance(ended, ModelCodegenCompleted)
    assert ended.status is EnumCodegenStatus.REJECTED_GENERATION
    assert ended.issues == result.refusals


@pytest.mark.unit
@pytest.mark.asyncio
async def test_undefined_name_asks_again_for_the_decision_only() -> None:
    model = _Model(_UNDEFINED, _GOOD)
    result = await _run(model)

    assert result.refusals == ()
    assert len(model.prompts) == 2
    second = model.prompts[1]
    assert "`c`" in second
    assert "line " in second
    assert _UNDEFINED.strip() in second
    assert _SIGNATURE in second
    assert "class HandlerCounter" not in second
    assert "range(c)" not in result.state.source_text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_undefined_name_twice_ends_the_run_with_both_findings() -> None:
    again = f"{_SIGNATURE}\n    return ModelCounterResult(total=missing)\n"
    model = _Model(_UNDEFINED, again, _GOOD)
    result = await _run(model)

    assert len(model.prompts) == 2
    assert len(result.refusals) == 2
    assert "`c`" in result.refusals[0]
    assert "`missing`" in result.refusals[1]
    assert all("line " in refusal for refusal in result.refusals)
    assert result.state.source_text == ""
