# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28665 — the digests carry the whole failure beside their old fields, and one
function chooses between the whole question and the question asked before.

The old fields keep their cuts and their bytes. The whole question is taken only
when a stored byte bound allows it; in every other case the question is the old
one, byte for byte.
"""

from __future__ import annotations

from xml.sax.saxutils import escape, quoteattr

import pytest

from omnimarket.nodes.node_code_gate_digest_compute.handlers.handler_code_gate_digest import (
    digest_code_gates,
)
from omnimarket.nodes.node_code_gate_digest_compute.models.model_code_gate_digest import (
    MAX_GATE_OUTPUT_CHARS,
    EnumCodeGate,
    ModelCodeGateDigest,
    ModelCodeGateDigestRequest,
    ModelGateToolOutput,
)
from omnimarket.nodes.node_delegated_test_prompt_compute.handlers.handler_delegated_test_prompt import (
    DelegatedTestPromptRefusedError,
    build_prompt_bundle,
)
from omnimarket.nodes.node_delegated_test_prompt_compute.models.model_delegated_test_prompt import (
    ModelDelegatedTestPromptBundle,
    ModelDelegatedTestPromptRequest,
    ModelFailureContext,
)
from omnimarket.nodes.node_pytest_failure_digest_compute.handlers.handler_pytest_failure_digest import (
    digest_pytest_run,
)
from omnimarket.nodes.node_pytest_failure_digest_compute.models.model_pytest_failure_digest import (
    ModelPytestFailureDigest,
    ModelPytestRunReport,
)

pytestmark = pytest.mark.unit

PATH = "tests/unit/test_dtl_generated_0f1e2d3c.py"
NEW_PYTEST_KEYS = {
    "whole_message",
    "whole_message_length",
    "whole_frames",
    "whole_frames_length",
    "problem_count",
}
NEW_GATE_KEYS = {
    "whole_findings",
    "whole_digest_text",
    "whole_digest_length",
    "input_at_limit",
}


def _case(name: str, tag: str, message: str, body: str, classname: str = "t") -> str:
    return (
        f'<testcase classname="{classname}" name="{name}">'
        f"<{tag} message={quoteattr(message)}>{escape(body)}</{tag}></testcase>"
    )


def _junit(*cases: str, counters: str = 'tests="1" failures="1"') -> str:
    return (
        f"<testsuites><testsuite {counters}>{''.join(cases)}</testsuite></testsuites>"
    )


def _digest(junit: str, exit_code: int = 1) -> ModelPytestFailureDigest:
    return digest_pytest_run(ModelPytestRunReport(junit_xml=junit, exit_code=exit_code))


LONG_MESSAGE = "assert 'expected-value' == " + "m" * 900 + " END-OF-MESSAGE"
LONG_BODY = "FIRST-LINE\n" + "b" * 4000 + "\ntests/t.py:3: AssertionError"


def _long_digest() -> ModelPytestFailureDigest:
    return _digest(_junit(_case("a", "failure", LONG_MESSAGE, LONG_BODY)))


def _gate(*outputs: tuple[str, int, str]) -> ModelCodeGateDigest:
    given = {gate: (code, text) for gate, code, text in outputs}
    return digest_code_gates(
        ModelCodeGateDigestRequest(
            path=PATH,
            outputs=tuple(
                ModelGateToolOutput(
                    gate=EnumCodeGate(gate),
                    exit_code=given.get(gate, (0, ""))[0],
                    output=given.get(gate, (0, ""))[1],
                )
                for gate in ("ruff_check", "ruff_format", "mypy")
            ),
        )
    )


def _ruff(line: int, message: str) -> str:
    return f"{PATH}:{line}:1: F401 {message}"


def _failure(**values: object) -> ModelFailureContext:
    given: dict[str, object] = {
        "outcome": "failed_call",
        "exception_type": "AssertionError",
        "message": "short",
        "frames": "frames",
        "failing_node_id": "t::a",
        "whole_message": "short and then the rest of it",
        "whole_frames": "frames and then the rest of them",
    }
    given.update(values)
    return ModelFailureContext(**given)


def _ask(
    failure: ModelFailureContext | None = None, **values: object
) -> ModelDelegatedTestPromptBundle:
    given: dict[str, object] = {
        "mode": "repair",
        "criterion": "the thing refuses a bad value",
        "target_path": "src/pkg/mod.py",
        "target_excerpt": "def f():\n    return 1\n",
        "test_path": PATH,
        "previous_test": "def test_x():\n    pass\n",
        "failure": failure if failure is not None else _failure(),
    }
    given.update(values)
    return build_prompt_bundle(ModelDelegatedTestPromptRequest(**given))


def _whole_bytes(**values: object) -> int:
    bundle = _ask(question_max_bytes=10**7, **values)
    assert bundle.question_form == "whole"
    return len(bundle.prompt.encode("utf-8"))


def _today(**values: object) -> str:
    return _ask(**values).prompt


# -- the digests ------------------------------------------------------------


def test_whole_failure_beside_the_old_fields_message_and_test_text_with_lengths() -> (
    None
):
    digest = _long_digest()
    assert digest.whole_message == LONG_MESSAGE
    assert digest.whole_message_length == len(LONG_MESSAGE)
    assert digest.whole_frames == LONG_BODY
    assert digest.whole_frames_length == len(LONG_BODY)


def test_whole_failure_beside_the_old_fields_and_keeps_the_old_cuts() -> None:
    digest = _long_digest()
    assert digest.message == LONG_MESSAGE[:500]
    assert digest.frames == LONG_BODY[-1500:].strip()
    assert not NEW_PYTEST_KEYS & set(digest.model_dump(mode="json"))


def test_whole_failure_beside_the_old_fields_outside_the_fingerprint() -> None:
    first = _long_digest()
    other = _digest(
        _junit(
            _case("a", "failure", LONG_MESSAGE + "DIFFERENT", "x" + LONG_BODY),
        )
    )
    assert other.whole_message != first.whole_message
    assert other.fingerprint == first.fingerprint


def test_whole_failure_beside_the_old_fields_problem_count_over_mixed_phases() -> None:
    junit = _junit(
        _case("c", "error", "collection failure", "E   boom", classname=""),
        _case("s", "error", "failed on setup", "E   boom"),
        _case("f", "failure", "assert 0", "E   assert 0"),
        counters='tests="99" failures="99" errors="99"',
    )
    assert _digest(junit).problem_count == 3


def test_whole_failure_beside_the_old_fields_problem_count_without_counters() -> None:
    junit = _junit(
        _case("a", "failure", "assert 0", "E   assert 0"),
        _case("b", "failure", "assert 1", "E   assert 1"),
        counters="",
    )
    assert _digest(junit).problem_count == 2


@pytest.mark.parametrize(
    "junit",
    [
        "",
        "not xml",
        '<testsuites><testsuite><testcase classname="t" name="a"/></testsuite></testsuites>',
        "<testsuites/>",
    ],
)
def test_whole_failure_beside_the_old_fields_and_a_synthetic_digest_has_no_number(
    junit: str,
) -> None:
    digest = _digest(junit, exit_code=0)
    assert digest.problem_count is None
    assert digest.whole_message is None
    assert digest.whole_frames is None


def test_whole_failure_beside_the_old_fields_two_findings_alike_in_their_start() -> (
    None
):
    shared = "s" * 200
    digest = _gate(
        ("ruff_check", 1, f"{_ruff(1, shared + 'ONE')}\n{_ruff(1, shared + 'TWO')}")
    )
    short = _gate(("ruff_check", 1, f"{_ruff(1, shared)}\n{_ruff(1, shared)}"))
    assert digest.whole_findings is not None
    assert [f.message[200:] for f in digest.whole_findings] == ["ONE", "TWO"]
    assert [f.message_length for f in digest.whole_findings] == [203, 203]
    assert digest.fingerprint == short.fingerprint
    assert [f.message for f in digest.findings] == [shared, shared]


def test_whole_failure_beside_the_old_fields_of_one_long_finding() -> None:
    message = "a" * 3000 + "TAIL"
    digest = _gate(("ruff_check", 1, _ruff(1, message)))
    assert digest.whole_digest_text is not None
    assert message in digest.whole_digest_text
    assert digest.whole_digest_length == len(digest.whole_digest_text)
    assert message not in digest.digest_text
    assert len(digest.digest_text) <= 2000


def test_whole_failure_beside_the_old_fields_of_an_unparsed_finding() -> None:
    output = "THE-NAME-AT-THE-START\n" + "z" * 900
    digest = _gate(("mypy", 1, output))
    assert digest.whole_findings is not None
    assert "THE-NAME-AT-THE-START" in digest.whole_findings[0].message
    assert "THE-NAME-AT-THE-START" not in digest.findings[0].message


def test_whole_failure_beside_the_old_fields_findings_past_the_old_count() -> None:
    output = "\n".join(_ruff(n, f"finding-{n:02d}") for n in range(1, 27))
    digest = _gate(("ruff_check", 1, output))
    assert digest.whole_findings is not None
    assert len(digest.whole_findings) == 26
    assert digest.whole_digest_text is not None
    assert "finding-26" in digest.whole_digest_text
    assert len(digest.findings) == 25
    assert not NEW_GATE_KEYS & set(digest.model_dump(mode="json"))


def test_whole_failure_beside_the_old_fields_only_below_the_gate_output_limit() -> None:
    line = _ruff(1, "boom") + "\n"
    full = _gate(
        ("ruff_check", 1, line + "p" * (MAX_GATE_OUTPUT_CHARS - len(line))),
    )
    assert full.input_at_limit is True
    assert full.whole_findings is None
    assert full.whole_digest_text is None
    below = _gate(
        ("ruff_check", 1, line + "p" * (MAX_GATE_OUTPUT_CHARS - len(line) - 1)),
    )
    assert below.input_at_limit is False
    assert below.whole_digest_text is not None


# -- the choice -------------------------------------------------------------


def test_whole_failure_beside_the_old_fields_into_a_question_exactly_at_the_bound() -> (
    None
):
    size = _whole_bytes()
    bundle = _ask(question_max_bytes=size)
    assert (bundle.question_form, bundle.question_form_reason) == ("whole", "fits")
    assert "short and then the rest of it" in bundle.prompt
    assert "frames and then the rest of them" in bundle.prompt
    assert bundle.today_prompt == _today()


def test_whole_failure_beside_the_old_fields_not_one_byte_over_the_bound() -> None:
    size = _whole_bytes()
    bundle = _ask(question_max_bytes=size - 1)
    assert bundle.question_form_reason == "over_bound"
    assert bundle.prompt == _today()


def test_whole_failure_beside_the_old_fields_bound_is_counted_in_bytes() -> None:
    failure = _failure(whole_message="é" * 100)
    bundle = _ask(failure, question_max_bytes=10**7)
    characters = len(bundle.prompt)
    assert len(bundle.prompt.encode("utf-8")) == characters + 100
    assert _ask(failure, question_max_bytes=characters).question_form == "today"


def test_whole_failure_beside_the_old_fields_never_without_a_bound() -> None:
    bundle = _ask()
    assert (bundle.question_form, bundle.question_form_reason) == ("today", "no_bound")
    assert bundle.today_prompt is None
    assert "and then the rest" not in bundle.prompt


@pytest.mark.parametrize("field", ["whole_message", "whole_frames"])
def test_whole_failure_beside_the_old_fields_never_with_a_nul_character(
    field: str,
) -> None:
    bundle = _ask(_failure(**{field: "a\x00b"}), question_max_bytes=10**7)
    assert bundle.question_form_reason == "nul_character"
    assert "\x00" not in bundle.prompt


def test_whole_failure_beside_the_old_fields_without_a_forbidden_fragment() -> None:
    bundle = _ask(
        _failure(whole_message="see test_hidden_name here"),
        question_max_bytes=10**7,
        forbidden_fragments=("test_hidden_name",),
    )
    assert bundle.question_form_reason == "forbidden_fragment"
    assert "test_hidden_name" not in bundle.prompt
    assert "test_hidden_name" not in bundle.model_dump_json()


def test_whole_failure_beside_the_old_fields_fragment_across_two_fields() -> None:
    bundle = _ask(
        _failure(whole_message="ends with Hidden"),
        question_max_bytes=10**7,
        forbidden_fragments=("Hidden\n- traceback",),
    )
    assert bundle.question_form_reason == "forbidden_fragment"


def test_whole_failure_beside_the_old_fields_and_still_refuses_the_old_question() -> (
    None
):
    with pytest.raises(DelegatedTestPromptRefusedError):
        _ask(
            _failure(message="only-old-text", whole_message="other"),
            question_max_bytes=10**7,
            forbidden_fragments=("only-old-text",),
        )


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ({"input_cut": True}, "input_cut"),
        ({"whole_message": None}, "no_whole_input"),
        ({"whole_frames": None}, "no_whole_input"),
    ],
)
def test_whole_failure_beside_the_old_fields_only_when_the_input_was_whole(
    failure: dict[str, object], reason: str
) -> None:
    bundle = _ask(_failure(**failure), question_max_bytes=10**7)
    assert bundle.question_form_reason == reason
    assert bundle.prompt == _today()


def test_whole_failure_beside_the_old_fields_and_says_first_of_how_many() -> None:
    bundle = _ask(_failure(problem_count=3), question_max_bytes=10**7)
    assert "first of 3 problems" in bundle.prompt
    assert "first of" not in _today()
    one = _ask(_failure(problem_count=1), question_max_bytes=10**7)
    assert "first of" not in one.prompt


def test_whole_failure_beside_the_old_fields_same_inputs_same_bytes() -> None:
    for bound in (None, 10**7, 10):
        first = _ask(question_max_bytes=bound)
        again = _ask(question_max_bytes=bound)
        assert first.prompt.encode() == again.prompt.encode()
        assert first.question_form_reason == again.question_form_reason


def test_whole_failure_beside_the_old_fields_of_a_gate_repair_past_the_old_size() -> (
    None
):
    whole = "finding " * 900
    values: dict[str, object] = {
        "mode": "repair",
        "criterion": "c",
        "target_path": "src/pkg/mod.py",
        "target_excerpt": "def f(): ...",
        "test_path": PATH,
        "previous_test": "def test_x(): pass",
        "gate_findings": "short findings",
        "whole_gate_findings": whole,
    }

    def build(**more: object) -> ModelDelegatedTestPromptBundle:
        return build_prompt_bundle(
            ModelDelegatedTestPromptRequest(**{**values, **more})
        )

    assert build(question_max_bytes=10**7).question_form == "whole"
    assert whole.rstrip() in build(question_max_bytes=10**7).prompt
    assert build().question_form_reason == "no_bound"
    assert (
        build(question_max_bytes=10**7, gate_input_cut=True).question_form_reason
        == "input_cut"
    )
    assert (
        build(question_max_bytes=10**7, whole_gate_findings=None).question_form_reason
        == "no_whole_input"
    )
