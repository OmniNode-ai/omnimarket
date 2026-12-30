# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The expected answers of node_frame_place_compute, written by hand before the node exists.

Every case is one request and either the whole returned files with the replaced line
ranges, or the reason of the refusal. A range is (path, present first, present last,
returned first, returned last).
"""

from __future__ import annotations

from typing import Any

H = "src/pkg/handler.py"
S = "src/pkg/shared.py"


def text(*lines: str) -> str:
    return "".join(f"{line}\n" for line in lines)


def body(
    name: str = "decide", answer: str = "a", path: str = H, **more: Any
) -> dict[str, Any]:
    return {
        "operation": "body",
        "path": path,
        "name": name,
        "imports": (),
        "answer_id": answer,
        **more,
    }


def opened(
    source: str, name: str = "decide", path: str = H, **more: Any
) -> dict[str, Any]:
    return {
        "operation": "open_function",
        "path": path,
        "name": name,
        "source": source,
        "imports": (),
        **more,
    }


def shared(source: str, name: str, path: str = S, **more: Any) -> dict[str, Any]:
    return {
        "operation": "types_to_shared",
        "path": path,
        "name": name,
        "source": source,
        "imports": (),
        **more,
    }


def imp(module: str, name: str, alias: str = "") -> dict[str, str]:
    return {"module": module, "name": name, "alias": alias}


def case(
    label: str,
    files: dict[str, str],
    placements: list[dict[str, Any]],
    answers: dict[str, str] | None = None,
    **more: Any,
) -> dict[str, Any]:
    return {
        "id": label,
        "files": files,
        "placements": placements,
        "answers": answers or {},
        **more,
    }


HEAD = ('"""Handler."""', "", "from __future__ import annotations", "", "")


def module(*lines: str) -> str:
    return text(*HEAD, *lines)


def plain(body_line: str) -> str:
    return module(
        "def keep(x: int) -> int:",
        "    return x",
        "",
        "",
        "# stays: comment above",
        "def decide(value: int) -> int:",
        '    """Double it."""',
        body_line,
        "",
        "",
        "class Writer:",
        "    def decide(self) -> None:",
        "        return None",
    )


OPEN = plain("    raise NotImplementedError")
DONE = plain("    return value * 2")
GOOD = text("def decide(value: int) -> int:", "    return value * 2")
ONE = [(H, 13, 13, 13, 13)]


def one(line: str) -> str:
    return text("def decide(value: int) -> int:", line)


SMALL = one("    raise NotImplementedError")
SMALL_DONE = one("    return value * 2")


def crlf(value: str) -> str:
    return value.replace("\n", "\r\n")


# --- imports, open functions and shared types ---------------------------------

WRITER = ("# the writer", "@final", "class Writer:", "    pass")
BASE = module(
    "from typing import final",
    "",
    "from shared.models import ModelA",
    "",
    "",
    "def keep(x: ModelA) -> ModelA:",
    "    return x",
    "",
    "",
    *WRITER,
)
NEW_OPEN = text(
    "def decide(value: ModelB) -> int:",
    '    """Double it."""',
    "    raise NotImplementedError",
)
NEW_OPENED = module(
    "from typing import final",
    "",
    "from shared.models import (",
    "    ModelA,",
    "    ModelB,",
    ")",
    "",
    "",
    "def keep(x: ModelA) -> ModelA:",
    "    return x",
    "",
    "",
    "# the writer",
    "def decide(value: ModelB) -> int:",
    '    """Double it."""',
    "    raise NotImplementedError",
    "",
    "",
    "@final",
    "class Writer:",
    "    pass",
)
MODEL_B = imp("shared.models", "ModelB")

SHARED_HEAD = (
    '"""Shared records."""',
    "",
    "from __future__ import annotations",
    "",
    "from pydantic import BaseModel",
    "",
    "",
)
SHARED = text(
    *SHARED_HEAD,
    "class ModelA(BaseModel):",
    "    a: int",
    "",
    "",
    "class ModelZ(BaseModel):",
    "    z: int",
)
SRC_B = text("class ModelB(BaseModel):", "    b: str  # kept")
SRC_A = text("class ModelA(BaseModel):", "    a: int", "    c: ModelB | None = None")
SHARED_WITH_B = text(
    *SHARED_HEAD,
    "class ModelA(BaseModel):",
    "    a: int",
    "",
    "",
    "class ModelB(BaseModel):",
    "    b: str  # kept",
    "",
    "",
    "class ModelZ(BaseModel):",
    "    z: int",
)

ORDER_PRESENT = module(
    "from shared.models import (",
    "    Zeta,",
    "    alpha,",
    "    Model10,",
    "    MAX_B,",
    ")",
    "",
    "",
    "def use() -> None:",
    "    alpha(Zeta, Model10, MAX_B)",
)
ORDER_DONE = module(
    "from shared.models import (",
    "    ACME,",
    "    MAX_B,",
    "    Model9,",
    "    Model10,",
    "    Zeta,",
    "    alpha,",
    "    beta,",
    ")",
    "",
    "",
    "def use() -> None:",
    "    alpha(Zeta, Model10, MAX_B)",
    "",
    "",
    "def decide() -> None:",
    "    raise NotImplementedError",
    "",
    "",
    "class End:",
    "    pass",
)
ORDER_BEFORE = ORDER_PRESENT + text("", "", "class End:", "    pass")

MODERN = (
    "@cache",
    'async def decide(a: int, /, b: str = "x", *args: int, c: int = 1, **kw: str)'
    " -> None:",
)
MODERN_HEAD = (
    "from __future__ import annotations",
    "",
    "from functools import cache",
    "",
    "",
)
MODERN_OPEN = text(*MODERN_HEAD, *MODERN, "    raise NotImplementedError")
MODERN_DONE = text(*MODERN_HEAD, *MODERN, "    return None")
MODERN_ANSWER = text(*MODERN, "    return None")

NESTED = (
    "def outer() -> int:",
    "    def decide(value: int) -> int:",
    "        raise NotImplementedError",
    "",
    "    return decide(1)",
    "",
    "",
    "class A:",
    "    def decide(self) -> None:",
    "        raise NotImplementedError",
    "",
    "",
    "class B:",
    "    def decide(self) -> None:",
    "        raise NotImplementedError",
    "",
    "",
    "def decide(value: int) -> int:",
)

TRICKY_HEAD = (
    "def decide(value: int) -> int:",
    '    """Double it.',
    "",
    "    More.",
    '    """',
    "",
    "    # keep this comment",
)
TRICKY_TAIL = ("    # and this one stays", "", "", "X = 1")
TRICKY = text(
    *TRICKY_HEAD,
    "    raise NotImplementedError  # goes with its line",
    *TRICKY_TAIL,
)
TRICKY_ANSWER = text(
    "def decide(value: int) -> int:",
    '    """Other docstring."""',
    "",
    "    # first",
    "    twice = value * 2",
    "",
    "    return twice  # last",
)
TRICKY_DONE = text(
    *TRICKY_HEAD,
    "    # first",
    "    twice = value * 2",
    "",
    "    return twice  # last",
    *TRICKY_TAIL,
)

FILLED = text(
    "def decide(value: int) -> int:",
    '    """Double it."""',
    "    total = value",
    "    return total",
)
FILLED_LINES = text("    total = value", "    return total")
REFILLED = text(
    "def decide(value: int) -> int:", '    """Double it."""', "    return value * 2"
)

TWO = module(
    "from shared.models import ModelA",
    "",
    "",
    "class Writer:",
    "    def use(self, x: ModelA) -> ModelA:",
    "        return x",
)
TWO_DONE = module(
    "from shared.models import (",
    "    ModelA,",
    "    ModelB,",
    ")",
    "",
    "",
    "def decide(value: ModelB) -> str:",
    '    """Name it."""',
    "    return value.b",
    "",
    "",
    "class Writer:",
    "    def use(self, x: ModelA) -> ModelA:",
    "        return x",
)

SUCCESSES: list[dict[str, Any]] = [
    case(
        "body_lf",
        {H: OPEN},
        [body()],
        {"a": GOOD},
        want={H: DONE},
        ranges=ONE,
    ),
    case(
        "body_crlf",
        {H: crlf(OPEN)},
        [body()],
        {"a": GOOD},
        want={H: crlf(DONE)},
        ranges=ONE,
    ),
    case(
        "body_last_line_without_newline",
        {H: SMALL[:-1]},
        [body()],
        {"a": text("def decide(value: int) -> int:", "    y = value", "    return y")},
        want={H: "def decide(value: int) -> int:\n    y = value\n    return y"},
        ranges=[(H, 2, 2, 2, 3)],
    ),
    case(
        "body_comments_and_blank_lines",
        {H: TRICKY},
        [body()],
        {"a": TRICKY_ANSWER},
        want={H: TRICKY_DONE},
        ranges=[(H, 8, 8, 8, 11)],
    ),
    case(
        "body_tabs",
        {H: one("\traise NotImplementedError")},
        [body()],
        {
            "a": text(
                "def decide(value: int) -> int:",
                "    if value:",
                "        return 1",
                "    return 0",
            )
        },
        want={
            H: text(
                "def decide(value: int) -> int:",
                "\tif value:",
                "\t    return 1",
                "\treturn 0",
            )
        },
        ranges=[(H, 2, 2, 2, 4)],
    ),
    case(
        "body_decorated_async_with_every_parameter_kind",
        {H: MODERN_OPEN},
        [body()],
        {"a": MODERN_ANSWER},
        want={H: MODERN_DONE},
        ranges=[(H, 8, 8, 8, 8)],
    ),
    case(
        "body_nested_and_methods_of_the_same_name",
        {H: text(*NESTED, "    raise NotImplementedError")},
        [body()],
        {"a": GOOD},
        want={H: text(*NESTED, "    return value * 2")},
        ranges=[(H, 19, 19, 19, 19)],
    ),
    case(
        "body_non_ascii",
        {
            H: text(
                '"""Überschrift - ω."""',
                "",
                "",
                "def decide(value: str) -> str:",
                '    """Préfixe « ω »."""',
                "    raise NotImplementedError",
                "",
                "# ende: ☃",
            )
        },
        [body()],
        {"a": 'def decide(value: str) -> str:\n    return "é " + value  # ω\n'},
        want={
            H: text(
                '"""Überschrift - ω."""',
                "",
                "",
                "def decide(value: str) -> str:",
                '    """Préfixe « ω »."""',
                '    return "é " + value  # ω',
                "",
                "# ende: ☃",
            )
        },
        ranges=[(H, 6, 6, 6, 6)],
    ),
    case(
        "body_answer_in_fences",
        {H: OPEN},
        [body()],
        {"a": "```python\n" + GOOD + "```\n"},
        want={H: DONE},
        ranges=ONE,
    ),
    case(
        "body_answer_indented",
        {H: OPEN},
        [body()],
        {"a": "    def decide(value: int) -> int:\n        return value * 2\n"},
        want={H: DONE},
        ranges=ONE,
    ),
    case(
        "body_inner_lines_of_texts_not_indented",
        {H: SMALL},
        [body()],
        {
            "a": text(
                "def decide(value: int) -> int:",
                '    text = """a',
                "b",
                '  c"""',
                '    return len(f"""{value}',
                '{text}""")',
            )
        },
        want={
            H: text(
                "def decide(value: int) -> int:",
                '    text = """a',
                "b",
                '  c"""',
                '    return len(f"""{value}',
                '{text}""")',
            )
        },
        ranges=[(H, 2, 2, 2, 6)],
    ),
    case(
        "body_replaces_a_filled_body_named_by_its_digest",
        {H: FILLED},
        [body(replaces_sha256_of=FILLED_LINES)],
        {"a": GOOD},
        want={H: REFILLED},
        ranges=[(H, 3, 4, 3, 3)],
    ),
    case(
        "open_function_inserted_before_a_decorated_class",
        {H: BASE},
        [opened(NEW_OPEN, before_class="Writer", imports=(MODEL_B,))],
        want={H: NEW_OPENED},
        ranges=[(H, 8, 8, 8, 11), (H, 16, 15, 19, 23)],
    ),
    case(
        "open_function_replaces_the_one_of_that_name",
        {H: OPEN},
        [
            opened(
                text("def decide(value: str) -> str:", "    raise NotImplementedError")
            )
        ],
        want={
            H: module(
                "def keep(x: int) -> int:",
                "    return x",
                "",
                "",
                "# stays: comment above",
                "def decide(value: str) -> str:",
                "    raise NotImplementedError",
                "",
                "",
                "class Writer:",
                "    def decide(self) -> None:",
                "        return None",
            )
        },
        ranges=[(H, 11, 13, 11, 12)],
    ),
    case(
        "placement_types_to_shared_inserts_and_replaces",
        {S: SHARED},
        [shared(SRC_B, "ModelB", before_class="ModelZ"), shared(SRC_A, "ModelA")],
        want={
            S: text(
                *SHARED_HEAD,
                "class ModelA(BaseModel):",
                "    a: int",
                "    c: ModelB | None = None",
                "",
                "",
                "class ModelB(BaseModel):",
                "    b: str  # kept",
                "",
                "",
                "class ModelZ(BaseModel):",
                "    z: int",
            )
        },
        ranges=[(S, 8, 9, 8, 10), (S, 12, 11, 13, 16)],
    ),
    case(
        "all_three_in_one_request",
        {H: TWO, S: SHARED},
        [
            shared(SRC_B, "ModelB", before_class="ModelZ"),
            opened(
                text(
                    "def decide(value: ModelB) -> str:",
                    '    """Name it."""',
                    "    raise NotImplementedError",
                ),
                before_class="Writer",
                imports=(MODEL_B,),
            ),
            body(),
        ],
        {"a": "def decide(value: ModelB) -> str:\n    return value.b\n"},
        want={H: TWO_DONE, S: SHARED_WITH_B},
        ranges=[(H, 6, 6, 6, 9), (H, 9, 8, 12, 16), (S, 12, 11, 12, 15)],
    ),
    case(
        "imports_ordered_as_the_frame_orders_them",
        {H: ORDER_BEFORE},
        [
            opened(
                text("def decide() -> None:", "    raise NotImplementedError"),
                before_class="End",
                imports=(
                    imp("shared.models", "beta"),
                    imp("shared.models", "Model9"),
                    imp("shared.models", "ACME"),
                ),
            )
        ],
        want={H: ORDER_DONE},
        ranges=[(H, 6, 11, 6, 14), (H, 18, 17, 21, 24)],
    ),
    case(
        "import_already_there_leaves_the_line_as_it_is",
        {H: BASE},
        [
            opened(
                text("def keep(x: ModelA) -> int:", "    raise NotImplementedError"),
                name="keep",
                imports=(imp("shared.models", "ModelA"),),
            )
        ],
        want={
            H: BASE.replace(
                "def keep(x: ModelA) -> ModelA:\n    return x\n",
                "def keep(x: ModelA) -> int:\n    raise NotImplementedError\n",
            )
        },
        ranges=[(H, 11, 12, 11, 12)],
    ),
    case(
        "import_with_a_new_alias_is_its_own_line",
        {H: BASE},
        [
            opened(
                text("def keep(x: Other) -> None:", "    raise NotImplementedError"),
                name="keep",
                imports=(imp("shared.models", "ModelB", "Other"),),
            )
        ],
        want={
            H: BASE.replace(
                "from shared.models import ModelA\n",
                "from shared.models import ModelA\n"
                "from shared.models import ModelB as Other\n",
            ).replace(
                "def keep(x: ModelA) -> ModelA:\n    return x\n",
                "def keep(x: Other) -> None:\n    raise NotImplementedError\n",
            )
        },
        ranges=[(H, 9, 8, 9, 9), (H, 11, 12, 12, 13)],
    ),
]

# --- refusals -----------------------------------------------------------------


def refused(
    label: str,
    reason: str,
    files: dict[str, str] | None = None,
    placements: list[dict[str, Any]] | None = None,
    answer: str | None = GOOD,
    more_answers: dict[str, str] | None = None,
    **more: Any,
) -> dict[str, Any]:
    return case(
        label,
        {H: OPEN} if files is None else files,
        [body()] if placements is None else placements,
        more_answers or ({} if answer is None else {"a": answer}),
        refused=reason,
        **more,
    )


def modern_mutation(old: str, new: str, label: str) -> dict[str, Any]:
    assert old in MODERN_ANSWER
    return refused(
        f"signature_{label}",
        "answer_signature_differs",
        {H: MODERN_OPEN},
        answer=MODERN_ANSWER.replace(old, new, 1),
    )


USES = text("def decide(value: int) -> int:", "    return other(value)")
ALIAS_OPEN = text("def keep(x: int) -> None:", "    raise NotImplementedError")


def clash(label: str, present: str, wanted: dict[str, str]) -> dict[str, Any]:
    return refused(
        f"import_conflict_{label}",
        "import_conflict",
        {H: present},
        [opened(ALIAS_OPEN, name="keep", imports=(wanted,))],
        answer=None,
        name=wanted["alias"] or wanted["name"],
    )


KEEP = ("", "", "def keep(x: int) -> int:", "    return x")


REFUSALS: list[dict[str, Any]] = [
    refused("stale_file_digest", "file_digest_mismatch", file_sha={H: DONE}),
    refused(
        "stale_answer_digest", "answer_digest_mismatch", answer_sha={"a": GOOD + "\n"}
    ),
    refused(
        "digest_of_the_cleaned_answer",
        "answer_digest_mismatch",
        answer="```python\n" + GOOD + "```\n",
        answer_sha={"a": GOOD},
    ),
    refused(
        "path_leaves_the_tree",
        "path_outside_tree",
        {"src/../outside.py": OPEN},
        [body(path="src/../outside.py")],
    ),
    refused(
        "path_absolute",
        "path_outside_tree",
        {"/src/pkg/handler.py": OPEN},
        [body(path="/src/pkg/handler.py")],
    ),
    refused(
        "path_outside_src_and_tests",
        "path_outside_tree",
        {"docs/handler.py": OPEN},
        [body(path="docs/handler.py")],
    ),
    refused("path_named_twice", "path_named_twice", twice=(H,)),
    refused("file_not_given", "file_not_given", placements=[body(path=S)]),
    refused("answer_not_given", "answer_not_given", placements=[body(answer="b")]),
    clash(
        "other_module",
        module("from other.place import ModelB", *KEEP),
        MODEL_B,
    ),
    clash(
        "other_original_name",
        module("from shared.models import ModelA as ModelB", *KEEP),
        MODEL_B,
    ),
    clash(
        "local_class",
        module(
            "from shared.models import ModelA",
            "",
            "",
            "class ModelB:",
            "    pass",
            *KEEP,
        ),
        MODEL_B,
    ),
    clash(
        "local_assignment",
        module("from shared.models import ModelA", "", "ModelB = int", *KEEP),
        MODEL_B,
    ),
    clash(
        "alias_would_change_meaning",
        module("from shared.models import ModelA as Other", *KEEP),
        imp("shared.models", "ModelB", "Other"),
    ),
    refused(
        "import_line_missing",
        "import_line_missing",
        {H: BASE},
        [
            opened(
                NEW_OPEN, before_class="Writer", imports=(imp("absent.mod", "ModelB"),)
            )
        ],
        answer=None,
        name="absent.mod",
    ),
    refused(
        "import_line_with_a_comment",
        "import_line_commented",
        {
            H: module(
                "from shared.models import (",
                "    ModelA,  # why",
                ")",
                *KEEP,
            )
        },
        [opened(ALIAS_OPEN, name="keep", imports=(MODEL_B,))],
        answer=None,
    ),
    modern_mutation("b: str", "bee: str", "renamed_parameter"),
    modern_mutation('b: str = "x"', 'b: str = "y"', "default_changed"),
    modern_mutation("a: int, /, b", "a: int, b", "positional_only_removed"),
    modern_mutation("c: int = 1", "c: int", "keyword_default_removed"),
    modern_mutation("*args: int", "*args: str", "variadic_annotation"),
    modern_mutation("**kw: str", "**kwargs: str", "variadic_keyword_name"),
    modern_mutation("-> None", "-> int", "return_annotation"),
    modern_mutation("@cache\n", "", "decorator_removed"),
    modern_mutation("async def", "def", "not_async"),
    refused("answer_empty", "answer_not_one_function", answer=""),
    refused(
        "answer_bare_statements",
        "answer_not_one_function",
        answer="return value * 2\n",
    ),
    refused(
        "answer_with_a_second_function",
        "answer_not_one_function",
        answer=GOOD + "\n\ndef extra() -> None:\n    return None\n",
    ),
    refused(
        "answer_under_another_name",
        "answer_not_one_function",
        answer=GOOD.replace("decide", "other"),
    ),
    refused(
        "answer_does_not_parse",
        "answer_not_one_function",
        answer="def decide(value: int) -> int:\n    return (\n",
    ),
    refused(
        "answer_with_prose_around_the_fence",
        "answer_not_one_function",
        answer="Here it is:\n```python\n" + GOOD + "```\n",
    ),
    refused(
        "answer_still_open",
        "answer_still_open",
        answer=text(
            "def decide(value: int) -> int:",
            '    """Double it."""',
            "    raise NotImplementedError",
        ),
    ),
    refused("unresolved_name", "unresolved_name", answer=USES, name="other"),
    refused(
        "unresolved_double_underscore_name",
        "unresolved_name",
        answer=one("    return __missing__"),
        name="__missing__",
    ),
    refused(
        "wildcard_in_the_destination",
        "wildcard_import",
        {H: text("from os import *", "", "") + SMALL},
        answer=one("    return __missing__"),
    ),
    refused(
        "wildcard_in_the_answer",
        "wildcard_import",
        answer="from os import *\n\n\n" + GOOD,
    ),
    refused(
        "break_outside_a_loop_does_not_compile",
        "module_does_not_compile",
        answer=one("    break"),
    ),
    refused(
        "await_in_a_plain_function_does_not_compile",
        "module_does_not_compile",
        answer=one("    return await keep(value)"),
    ),
    refused(
        "target_already_filled",
        "target_not_open",
        {H: DONE},
    ),
    refused(
        "target_raises_with_a_message",
        "target_not_open",
        {H: plain('    raise NotImplementedError("later")')},
    ),
    refused(
        "replaced_digest_is_stale",
        "replaced_digest_mismatch",
        {H: FILLED},
        [body(replaces_sha256_of="    return total\n")],
    ),
    refused(
        "only_a_method_of_that_name",
        "definition_not_found",
        {
            H: module(
                "class Writer:",
                "    def decide(self) -> None:",
                "        raise NotImplementedError",
            )
        },
    ),
    refused(
        "overloaded_name_is_there_twice",
        "definition_twice",
        {
            H: module(
                "from typing import overload",
                "",
                "",
                "@overload",
                "def decide(value: int) -> int: ...",
                "",
                "",
                "def decide(value: int) -> int:",
                "    raise NotImplementedError",
            )
        },
    ),
    refused(
        "before_class_absent",
        "definition_not_found",
        {H: BASE},
        [opened(NEW_OPEN, before_class="Nothing", imports=(MODEL_B,))],
        answer=None,
        name="Nothing",
    ),
    refused(
        "open_function_source_is_filled",
        "source_not_open",
        placements=[opened(SMALL_DONE)],
        answer=None,
    ),
    refused(
        "open_function_source_holds_two",
        "source_not_one_definition",
        placements=[opened(SMALL + "\n\n" + SMALL.replace("decide", "more"))],
        answer=None,
    ),
    refused(
        "types_source_is_not_a_class",
        "source_not_one_definition",
        {S: SHARED},
        [shared(SMALL, "decide", before_class="ModelZ")],
        answer=None,
    ),
    refused(
        "two_good_then_one_refused_gives_no_text",
        "definition_not_found",
        {H: OPEN, S: SHARED},
        [
            shared(SRC_B, "ModelB", before_class="ModelZ"),
            body(),
            body(name="absent", answer="b"),
        ],
        name="absent",
        answer=None,
        more_answers={"a": GOOD, "b": GOOD.replace("decide", "absent")},
    ),
]
