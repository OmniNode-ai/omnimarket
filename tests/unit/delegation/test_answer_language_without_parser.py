# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28877: code in a language without a parser counts, text without code does not."""

from __future__ import annotations

from uuid import UUID

import pytest

from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.models.delegation.wire.model_named_test_run import ModelNamedTestRun
from omnimarket.nodes.node_delegation_quality_gate_reducer.container.container_code_artifact_presence import (
    CODE_ARTIFACT_PRESENCE,
    CODE_LANGUAGES,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models import (
    ModelQualityGateInput,
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_code_artifact_presence import (
    ModelCodeArtifactPresenceRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
)

NO_CODE: tuple[tuple[str, str], ...] = (
    ("rust", 'r#"Example "\nfn demo() {}\n"#'),
    ("rust", 'br##"Example "#\nfn demo() {}\n"##'),
    ("javascript", "`Example \\`\nfunction demo() {}\n`"),
    ("typescript", "`Example \\`\nfunction demo() {}\n`"),
    ("swift", "let go = if you feel ready\n/* example\nabc */\n(see note)"),
    ("swift", "let go = if you feel ready\n\n(see note)"),
    ("swift", "let go = release, relax, or stop holding on."),
    ("swift", "class sizes vary; this is ordinary prose."),
    ("swift", "func means function; this is ordinary prose."),
    ("swift", "This is compatible with existing tests."),
    ("swift", "/* a\nfunc f() {}\n*/"),
    ("swift", "/* a\nfunc f() {}"),
    ("swift", "// func f() {}"),
    ("swift", '"func f() {}"'),
    ("swift", 'print("func f() {}")'),
    ("swift", '"""\nfunc f() {}\n"""'),
    ("swift", "def parse(:"),
    ("swift", "let me explain = no"),
    ("swift", "func f() {"),
    ("swift", "class sizes vary {a lot} here"),
    ("swift", "let us see how it goes"),
    ("swift", "func f means (x) and then {y}"),
    ("swift", "// only\n// comments"),
    ("swift", ""),
    ("go", "type of thing is a struct"),
    ("go", "`\nfunc f() {}\n`"),
    ("go", "func means {x}"),
    ("typescript", "interface with users = good"),
    ("typescript", "class of 1999 {x}"),
    ("javascript", "'function f() {}'"),
    ("javascript", "function f explains {it}"),
    ("rust", "let me know"),
    ("rust", "fn is short for function {x}"),
    ("kotlin", "fun times ahead {x}"),
    ("kotlin", "class act (really)"),
    ("swift", "/* outer /* inner */\nfunc f() {}\n*/"),
    ("rust", "/* outer /* inner */\nfn f() {}\n*/"),
    ("kotlin", "/* outer /* inner */\nfun f() {}\n*/"),
    ("swift", "/* outer /* inner */\nfunc f() {}"),
    ("swift", "let go = to release one's grip."),
    ("swift", "let go = to release a grip"),
    ("swift", "let go = try to release a grip"),
    ("swift", "let go = one's grip"),
    ("typescript", "let go = to release a grip"),
    ("typescript", "type = kind of thing"),
    ("typescript", "type A = kind of thing"),
    ("javascript", "let go = to release a grip"),
    ("go", "var x = the value of x"),
    ("rust", "let go = to release a grip"),
    ("kotlin", "val x = the value of x"),
    ("kotlin", "fun f() = the value of x"),
    ("swift", "func f() { [ } ]"),
    ("swift", "func f() {} ) ("),
    ("go", "func f() { ( } )"),
)

CODE: tuple[tuple[str, str], ...] = (
    ("typescript", "/* outer /* inner */\nfunction f() {}"),
    ("javascript", "/* outer /* inner */\nfunction f() {}"),
    ("go", "/* outer /* inner */\nfunc f() {}"),
    ("swift", "let count = if true\n{ 1 } else { 0 }"),
    ("swift", "let first = one, second = two"),
    ("javascript", "const close = /[)]/; const open = /[(]/;"),
    ("javascript", "const close=/[)]/g"),
    ("typescript", "const slash = /\\/[}]/g;\nfunction f(): number { return 4 / 2; }"),
    ("javascript", "const half = total / 2; const other = (a) / b;"),
    ("javascript", "const t = `a \\` }`;\nfunction f() { return t; }"),
    ("rust", 'fn f() -> &\'static str { r#"a " } b"# }'),
    ("swift", "func add(_ a: Int, _ b: Int) -> Int {\n  return a + b\n}"),
    ("swift", "func f() {}"),
    ("swift", "let x = 1"),
    ("swift", "public struct A: Codable, Sendable {\n let a: Int\n}"),
    ("swift", "extension String {\n var n: Int { count }\n}"),
    ("swift", "func f<T: Comparable>(_ a: [T]) async throws -> T? { nil }"),
    ("swift", '/// adds\nfunc g(x: String = "}") {}'),
    (
        "swift",
        "import Foundation\n\n@MainActor final class Box<T> {\n  private var v: T\n  init(_ v: T) { self.v = v }\n}",
    ),
    ("swift", "func m(_ d: [String: Int]) -> [String: [Int]] {\n [:]\n}"),
    (
        "typescript",
        "export function add(a: number, b: number): number {\n  return a + b;\n}",
    ),
    ("typescript", "export const add = (a: number) => a + 1;"),
    ("typescript", "type A = { b: string }"),
    (
        "typescript",
        "export async function f<T>(\n  x: Array<T>,\n): Promise<T | null> {\n  return x[0] ?? null;\n}",
    ),
    ("typescript", "interface A extends B { c: string }"),
    ("go", "package main\n\nfunc Add(a, b int) int {\n\treturn a + b\n}"),
    ("go", "func (s *S) F() (int, error) {\n return 1, nil\n}"),
    ("go", "func Map[T any](x []T) []T {\n return x\n}"),
    ("go", "type A struct {\n B int\n}"),
    ("rust", "pub fn add(a: i32) -> i32 { a }"),
    ("rust", "fn f<'a>(x: &'a str) -> &'a str { x }"),
    ("rust", "impl Display for A {\n}"),
    ("rust", "pub struct A {\n b: i32,\n}"),
    ("kotlin", "fun add(a: Int): Int { return a }"),
    ("kotlin", "fun add(a: Int) = a + 1"),
    ("kotlin", "data class P(val x: Int)"),
    ("javascript", "class A extends B {}"),
    ("javascript", "const f = (x) => x + 1;"),
    ("swift", "/* a\nfunc g() {}\n*/\nfunc f() {}"),
    ("swift", "/* outer /* inner */ still outer */\nfunc f() {}"),
    ("rust", "/* outer /* inner */ still outer */\nfn f() {}"),
    ("typescript", "/* outer /* inner */\nfunction f() {}"),
    ("go", "/* outer /* inner */\nfunc f() {}"),
    ("swift", "let x = try await load(1)"),
    ("swift", "let x = value as Int"),
    ("swift", "let x = if a { 1 } else { 2 }"),
    ("swift", "let done = finished"),
    ("typescript", "const x = await load(1);"),
    ("typescript", "const x = value as string;"),
    ("typescript", "const f = async function (a: number) { return a; };"),
    ("typescript", "const m = new Map<string, number>();"),
    ("typescript", "type K = keyof typeof table;"),
    ("typescript", "type A = B extends string ? 1 : 2;"),
    ("javascript", "const has = key in table;"),
    ("go", "var f = func(a int) int { return a }"),
    ("rust", "let x = value as u32;"),
    ("rust", "let x = match a { _ => 1 };"),
    ("rust", "let f = move |a| a + 1;"),
    ("rust", "let f = async move { 1 };"),
    ("kotlin", "val p = a to b"),
    ("kotlin", "val x = if (a) 1 else 2"),
    ("kotlin", "val x = object : Runner { }"),
)


def _answer(language: str, body: str) -> str:
    return f"```{language}\n{body}\n```\n"


@pytest.mark.parametrize(("language", "body"), NO_CODE)
def test_answer_language_without_parser_text_is_absent(
    language: str, body: str
) -> None:
    reading = CODE_ARTIFACT_PRESENCE.handle(
        ModelCodeArtifactPresenceRequest(
            languages=CODE_LANGUAGES,
            content=_answer(language, body),
            task_prompt="Write the function.",
        )
    )
    assert reading.presence == "absent"
    assert reading.language is None


@pytest.mark.parametrize(("language", "body"), CODE)
def test_answer_language_without_parser_code_is_present(
    language: str, body: str
) -> None:
    reading = CODE_ARTIFACT_PRESENCE.handle(
        ModelCodeArtifactPresenceRequest(
            languages=CODE_LANGUAGES,
            content=_answer(language, body),
            task_prompt="Write the function.",
        )
    )
    assert reading.presence == "present"
    assert reading.language == language


@pytest.mark.parametrize(
    "prompt",
    ["Write a Swift function.", "Write it in Swift.", "Write a small pure Swift type."],
)
def test_answer_language_without_parser_untagged_block_is_not_read_as_python(
    prompt: str,
) -> None:
    """Prose tagged as Swift stays prose when an untagged assignment stands beside it."""
    reading = CODE_ARTIFACT_PRESENCE.handle(
        ModelCodeArtifactPresenceRequest(
            languages=CODE_LANGUAGES,
            content=_answer("swift", "This is prose.") + _answer("", "x = 1"),
            task_prompt=prompt,
        )
    )
    assert reading.presence == "absent"
    assert reading.language is None


_PYTHON = "def parse(value: str) -> int:\n    return int(value)"
_ONLY_CALLS: tuple[tuple[str, str], ...] = (
    ("javascript", "parse('1');"),
    ("typescript", "parse('1');"),
    ("go", "parse(1)"),
    ("swift", "This is prose."),
)


@pytest.mark.parametrize(
    "prompt",
    [
        "Write the function.",
        "Write a Python function.",
        "Write the cargo list.",
        "Please go on and write it.",
        "Let it go and give a swift reply.",
        "Write it in good order, in swiftness and in javascripted steps.",
        "Write a helper in Python and call it from JavaScript, Go and Swift.",
        "Please go on and write def parse(value: str) -> int:",
    ],
)
@pytest.mark.parametrize("tag", ["", "merp", "python", "python311"])
@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize(("language", "body"), _ONLY_CALLS)
def test_answer_language_without_parser_block_beside_a_call_still_counts(
    prompt: str, tag: str, first: bool, language: str, body: str
) -> None:
    """A Python answer stays one when a block that only calls it stands beside it."""
    blocks = [_answer(tag, _PYTHON), _answer(language, body)]
    reading = CODE_ARTIFACT_PRESENCE.handle(
        ModelCodeArtifactPresenceRequest(
            languages=CODE_LANGUAGES,
            content="".join(blocks if first else reversed(blocks)),
            task_prompt=prompt,
        )
    )
    assert reading.presence == "present"
    assert reading.language is None


@pytest.mark.parametrize("fence", [True, False])
@pytest.mark.parametrize("beside", [True, False])
@pytest.mark.parametrize(
    "prompt",
    [
        "Write the YAML that describes def build(target):",
        "Write the YAML for the stub a.pyi",
        "Write the YAML that python2 reads",
    ],
)
def test_answer_language_without_parser_yaml_stays_yaml_for_such_prompts(
    prompt: str, beside: bool, fence: bool
) -> None:
    """A signature, a stub name or an old version in the prompt does not turn YAML into Python."""
    body = "count: 1\nsteps:\n  - 1\n  - 2"
    answer = _answer("", body) if fence or beside else body
    result = _gate(prompt, answer + (_answer("go", "build(1)") if beside else ""))
    assert result.passed, result.failure_reasons


@pytest.mark.parametrize(
    "prompt",
    [
        "Implement def parse(value: str) -> int:",
        "Write the stub parse.pyi",
        "Write it for python2",
        "Write it for python3.12",
    ],
)
def test_answer_language_without_parser_python_prompt_takes_no_other_language(
    prompt: str,
) -> None:
    reading = CODE_ARTIFACT_PRESENCE.handle(
        ModelCodeArtifactPresenceRequest(
            languages=CODE_LANGUAGES,
            content=_answer("javascript", "function parse(value) { return 1; }"),
            task_prompt=prompt,
        )
    )
    assert reading.presence == "absent"


_CORRELATION_ID = UUID("28877000-0000-4000-8000-000000000001")
_PASSED_RUN = ModelNamedTestRun(
    test_ids=("tests/test_artifact.py::test_artifact",), exit_code=0
)


def _gate(prompt: str, answer: str) -> ModelQualityGateResult:
    deterministic, heuristic = resolve_task_class_dod_checks(
        "code_generation", prompt=prompt
    )
    return delta(
        ModelQualityGateInput(
            correlation_id=_CORRELATION_ID,
            task_type="code_generation",
            llm_response_content=answer,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=prompt,
        finish_reason=EnumProviderFinishReason.STOP,
        named_test_run=_PASSED_RUN,
    )


def _assert_no_artifact(result: ModelQualityGateResult) -> None:
    assert not result.passed
    assert any(
        reason.startswith(
            "TASK_MISMATCH: code_generation response contains no code artifact"
        )
        for reason in result.failure_reasons
    ), result.failure_reasons


@pytest.mark.parametrize(
    ("prompt", "answer"),
    [
        pytest.param(
            "Write a Swift function.",
            _answer("merp", "This is compatible with existing tests."),
            id="swift-prompt-merp-prose",
        ),
        pytest.param(
            "Write a Swift function.",
            _answer("swift", "This is compatible with existing tests."),
            id="swift-prompt-swift-prose",
        ),
        pytest.param(
            "Write a Swift function.",
            _answer("swift", "class sizes vary; this is ordinary prose."),
            id="swift-prompt-swift-class-sizes-prose",
        ),
        pytest.param(
            "Write a Swift function.",
            _answer("swift", "class sizes vary; this is ordinary prose.")
            + _answer("text", "x = 1"),
            id="swift-prompt-swift-prose-plus-text-assignment",
        ),
    ],
)
def test_answer_language_without_parser_refuses_prose_in_swift_blocks(
    prompt: str, answer: str
) -> None:
    _assert_no_artifact(_gate(prompt, answer))


@pytest.mark.parametrize(
    ("prompt", "answer"),
    [
        pytest.param(
            "Implement def parse(value: str) -> int: in parser.pyi.",
            _answer("python311", "def parse(:"),
            id="parser-python311-truncated",
        ),
        pytest.param(
            "Implement def parse(value: str) -> int: in parser.pyi.",
            _answer("swift", "def parse(:"),
            id="parser-swift-truncated",
        ),
        pytest.param(
            "Implement def parse(value: str) -> int: in parser.pyi.",
            _answer("python", "def parse(:"),
            id="parser-python-truncated",
        ),
        pytest.param(
            "Implement def parse(value: str) -> int: in parser.pyi.",
            _answer("python311", "def parse(:")
            + _answer("text", "This is just an explanation."),
            id="parser-python311-truncated-plus-text",
        ),
    ],
)
def test_answer_language_without_parser_refuses_truncated_parse_stub(
    prompt: str, answer: str
) -> None:
    _assert_no_artifact(_gate(prompt, answer))


def test_answer_language_without_parser_refuses_uncompilable_block_beside_good_swift() -> (
    None
):
    answer = _answer("python311", "def parse(:") + _answer(
        "swift",
        "func parse(_ value: String) -> Int {\n    return Int(value) ?? 0\n}",
    )
    result = _gate("Write the function.", answer)
    assert not result.passed
    assert any(
        "does not compile" in reason or reason.startswith("MALFORMED")
        for reason in result.failure_reasons
    ), result.failure_reasons


@pytest.mark.parametrize(
    ("prompt", "answer"),
    [
        pytest.param(
            "Write a Swift function that parses an integer.",
            _answer(
                "swift",
                "func parse(_ value: String) -> Int {\n    return Int(value) ?? 0\n}",
            ),
            id="swift-parse",
        ),
        pytest.param(
            "Write a TypeScript function that parses an integer.",
            _answer(
                "typescript",
                "function parse(value: string): number {\n"
                "    const parsed = Number.parseInt(value, 10);\n"
                "    return Number.isNaN(parsed) ? 0 : parsed;\n"
                "}",
            ),
            id="typescript-parse",
        ),
        pytest.param(
            "Write a Go function that parses an integer.",
            _answer(
                "go",
                "func Parse(value string) int {\n"
                "    parsed, err := strconv.Atoi(value)\n"
                "    if err != nil {\n"
                "        return 0\n"
                "    }\n"
                "    return parsed\n"
                "}",
            ),
            id="go-parse",
        ),
        pytest.param(
            "Write a Swift function that parses an integer.",
            _answer(
                "swift",
                "func parse(_ value: String) -> Int {\n    return Int(value) ?? 0\n}",
            )
            + _answer("text", "This function returns zero for invalid input."),
            id="swift-parse-with-text-explanation",
        ),
    ],
)
def test_answer_language_without_parser_accepts_real_unparsed_language_functions(
    prompt: str, answer: str
) -> None:
    result = _gate(prompt, answer)
    assert result.passed, result.failure_reasons
    assert "code_artifact_present" not in result.skipped_checks
    assert "compiles_without_errors" in result.skipped_checks


def test_answer_language_without_parser_skips_the_python_markers_when_asked() -> None:
    """The prompt asks for the marker check, which looks for Python words only."""
    swift = "func parse(_ value: String) -> Int {\n    return Int(value) ?? 0\n}"
    result = _gate(
        "Write a Swift function. Keep it typed and ruff clean.",
        _answer("swift", swift),
    )
    assert result.passed, result.failure_reasons
    assert "follows_codebase_conventions" in result.skipped_checks


def test_answer_language_without_parser_accepts_good_python_with_nothing_skipped() -> (
    None
):
    result = _gate(
        "Write a Python function that parses an integer.",
        _answer(
            "python",
            "def parse(value: str) -> int:\n"
            "    try:\n"
            "        return int(value)\n"
            "    except ValueError:\n"
            "        return 0",
        ),
    )
    assert result.passed, result.failure_reasons
    assert "code_artifact_present" not in result.skipped_checks
    assert "compiles_without_errors" not in result.skipped_checks
    assert "follows_codebase_conventions" not in result.skipped_checks


def test_answer_language_without_parser_judges_the_python_markers_for_python() -> None:
    """The same prompt wording as for Swift: a Python answer is still judged."""
    result = _gate(
        "Write a Python function. Keep it typed and ruff clean.",
        _answer("python", "def parse(value: str) -> int:\n    return int(value)"),
    )
    assert "follows_codebase_conventions" not in result.skipped_checks


@pytest.mark.timeout(20)
@pytest.mark.parametrize(
    ("language", "head"),
    [
        ("swift", "func f() -> "),
        ("typescript", "function f(): "),
        ("rust", "fn f() -> "),
        ("kotlin", "fun f(): "),
    ],
)
def test_answer_language_without_parser_reads_a_runaway_blank_run(
    language: str, head: str
) -> None:
    """A model that repeats blanks must not stall the gate."""
    reading = CODE_ARTIFACT_PRESENCE.handle(
        ModelCodeArtifactPresenceRequest(
            languages=CODE_LANGUAGES,
            content=_answer(language, head + " \n" * 4000 + " " * 20000 + "!"),
            task_prompt="Write the function.",
        )
    )
    assert reading.presence == "absent"


def test_answer_language_without_parser_refuses_prose_without_block() -> None:
    _assert_no_artifact(
        _gate("Write a Python function.", "This function parses an integer.")
    )


def test_answer_language_without_parser_refuses_swift_for_python_prompt() -> None:
    _assert_no_artifact(
        _gate(
            "Write a Python function",
            _answer(
                "swift",
                "func parse(_ value: String) -> Int {\n    return Int(value) ?? 0\n}",
            ),
        )
    )
