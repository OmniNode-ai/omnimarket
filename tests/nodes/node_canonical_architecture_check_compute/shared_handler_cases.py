# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Inputs and independent answers for the shared-handler placement rule."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelCanonicalArchitectureCheckRequest as Request,
)
from tests.nodes.node_canonical_architecture_facts_effect.test_canonical_architecture_facts import (
    AFTER_GO_LIVE,
    _facts,
    _git,
    _write,
)

PATH = "src/pkg/handlers/handler_sample.py"
MODULE = "pkg.handlers.handler_sample"
CONTRACT = "src/pkg/nodes/node_sample_compute/contract.yaml"
SECOND = "src/pkg/nodes/node_z_effect/contract.yaml"
DECLARATION = f"handler: {{module: {MODULE}, class: HandlerSample}}"
OTHER = DECLARATION.replace("HandlerSample", "HandlerOther")
ROUTED = (
    "handler_routing:\n  handlers:\n"
    f"    - handler: {{module: {MODULE}, name: HandlerSample}}\n"
)
METHOD = "    def handle(self, request):\n        return request\n"
SOURCE = "class HandlerSample:\n" + METHOD
LARGER = SOURCE.replace("return request", "return request + 1")
WORK = SOURCE.replace("def handle", "def work")
BAD_BYTES = DECLARATION.encode() + b"\n# \xff"
ALIAS = DECLARATION + "\nvalues: [&item ok, *item]"
RECURSIVE = DECLARATION + "\nrecursive: &row [*row]"
MERGE = DECLARATION + "\nextra: {<<: {key: value}}"
MALFORMED = DECLARATION + "\nextra: ["
MISPLACED = "logic-outside-nodes"


@dataclass(frozen=True)
class Example:
    """The same new file can go straight to the check or through a real commit."""

    label: str
    contract: str | bytes | None = DECLARATION
    source: str = SOURCE
    path: str = PATH
    location: str = CONTRACT
    second: str | None = None
    name: str = "HandlerSample.handle"
    size: int = 6
    reason: str = ""

    def direct(self, policy: dict[str, list[str]]) -> Request:
        contracts = {}
        if self.contract is not None:
            contracts[self.location] = (
                None if isinstance(self.contract, bytes) else self.contract
            )
        if self.second is not None:
            contracts[SECOND] = self.second
        return Request.model_validate(
            {
                "changes": [{"path": self.path, "head_text": self.source}],
                "modules": {},
                "commits": [],
                "policy": policy,
                "shared_handlers": {
                    "base": {"contracts": {}, "regular": []},
                    "head": {"contracts": contracts, "regular": [self.path]},
                },
            }
        )

    def committed(self, root: Path) -> Request:
        if self.contract is not None:
            write_blob(root, self.location, self.contract)
        if self.second is not None:
            _write(root, SECOND, self.second)
        base_commit(root)
        _write(root, self.path, self.source)
        return read_change(root)


def write_blob(root: Path, path: str, content: str | bytes) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content if isinstance(content, bytes) else content.encode())


def base_commit(root: Path) -> None:
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", "base")
    _git(root, "checkout", "-q", "-b", "work")


def read_change(root: Path, *, staged: bool = False) -> Request:
    _git(root, "add", "-A")
    if not staged:
        _git(root, "commit", "-q", "-m", "change")
    facts = _facts(root, head="" if staged else "HEAD", opened_at=AFTER_GO_LIVE)
    assert facts.status == "completed", facts.error_message
    assert facts.merge_base == _git(root, "rev-parse", "dev").strip()
    return Request.model_validate_json((root / facts.output).read_bytes())


def extra_binding(target: str, statement: str) -> str:
    """Put the binding in the method's class or at module level, after its definition."""
    suffix = statement.replace("TARGET", target) + "\n"
    if target == "handle":
        suffix = textwrap.indent(suffix, "    ")
    return SOURCE + suffix


ACCEPTED = [
    Example("top-level"),
    Example("routing-name", ROUTED),
    Example("routing-class", ROUTED.replace("name:", "class:")),
    Example("both-agree", DECLARATION.replace("}", ", name: HandlerSample}")),
    Example(
        "escaped-dot", DECLARATION.replace(MODULE, r'"pkg\x2ehandlers.handler_sample"')
    ),
    Example("valid-first", second=OTHER),
    Example("async-method", source=SOURCE.replace("def handle", "async def handle")),
    Example(
        "nested-local", source=SOURCE + "    def inner(self):\n        handle = None\n"
    ),
    Example("method-restored", source=SOURCE + "    handle = None\n" + METHOD),
    Example(
        "class-restored",
        source="class HandlerSample: pass\nHandlerSample = None\n" + SOURCE,
    ),
    *[
        Example(f"valid-after-{label}", bad, second=DECLARATION)
        for label, bad in (
            ("other", OTHER),
            ("malformed", MALFORMED),
            ("undecodable", BAD_BYTES),
            ("aliased", ALIAS),
            ("recursive", RECURSIVE),
            ("inline-merge", MERGE),
        )
    ],
    *[
        Example(f"{target}-{label}", source=extra_binding(target, stmt))
        for target in ("handle", "HandlerSample")
        for label, stmt in (
            ("annotation", "TARGET: object"),
            ("comprehension", "items = [TARGET for TARGET in rows]"),
        )
    ],
]


def duplicate(key: str, correct: str, other: str, *, first: bool) -> str:
    pair = (correct, other) if first else (other, correct)
    if key == "handler":
        return "\n".join(pair)
    return DECLARATION.replace(
        f"{key}: {correct}", f"{key}: {pair[0]}, {key}: {pair[1]}"
    )


REFUSED = [
    Example("no-contract", None),
    Example("other-class", OTHER),
    Example("other-module", DECLARATION.replace("handler_sample", "handler_other")),
    Example("other-package", location=CONTRACT.replace("/pkg/", "/other/")),
    Example("outside-nodes", location=CONTRACT.replace("/nodes/", "/plugins/")),
    Example("nested-contract", location=CONTRACT.replace("/nodes/", "/nodes/group/")),
    Example("conflicting-name", DECLARATION.replace("}", ", name: Other}")),
    Example("conflicting-class", OTHER.replace("}", ", name: HandlerSample}")),
    Example("dotted-string", f"description: {MODULE}.HandlerSample"),
    Example("wrong-mapping", DECLARATION.replace("handler:", "metadata:")),
    Example(
        "different-mappings",
        f"handler_routing:\n  handlers:\n    - handler: {{module: {MODULE}}}\n    - handler: {{name: HandlerSample}}",
    ),
    Example("malformed", MALFORMED),
    Example("undecodable", BAD_BYTES),
    Example("anchor", DECLARATION + "\nextra: &unused value", reason="anchor"),
    Example("alias", ALIAS, reason="alias"),
    Example(
        "deep-alias",
        DECLARATION + "\nx: &x ok\na: " + "[" * 80 + "*x" + "]" * 80,
        reason="alias",
    ),
    Example("recursive-alias", RECURSIVE, reason="alias"),
    Example("inline-merge", MERGE),
    Example("unrelated-duplicate", DECLARATION + "\nx: {a: 1, a: 2}"),
    Example(
        "inherited",
        source=SOURCE.replace("HandlerSample", "Parent")
        + "class HandlerSample(Parent): pass\n",
        name="Parent.handle",
    ),
    *[
        Example(
            label,
            source=WORK + textwrap.indent(stub + "\n", "    "),
            name="HandlerSample.work",
        )
        for label, stub in (
            ("empty", "def handle(self, request): pass"),
            ("ellipsis", "def handle(self, request): ..."),
            ("unimplemented", "def handle(self, request): raise NotImplementedError()"),
            ("imported", "from somewhere import handle"),
        )
    ],
    *[
        Example(label, DECLARATION.replace(MODULE, module))
        for label, module in (
            ("short", "handler_sample"),
            ("suffix", "handlers.handler_sample"),
            ("package", "pkg.handlers"),
            ("empty-module", "''"),
        )
    ],
    *[
        Example(
            f"duplicate-{key}-fits-{'first' if first else 'last'}",
            duplicate(key, value, wrong, first=first),
        )
        for key, value, wrong in (
            ("module", MODULE, "pkg.handlers.handler_wrong"),
            ("class", "HandlerSample", "Wrong"),
            ("handler", DECLARATION, OTHER),
        )
        for first in (True, False)
    ],
    *[
        Example(f"{target}-{label}", source=extra_binding(target, stmt), size=size)
        for target in ("handle", "HandlerSample")
        for label, stmt, size in (
            ("none", "TARGET = None", 6),
            ("assignment", "TARGET = other", 6),
            ("tuple", "TARGET, spare = pair", 6),
            ("annotated", "TARGET: object = None", 6),
            ("import", "import other as TARGET", 6),
            ("deleted", "del TARGET", 6),
            ("conditional", "if flag: TARGET = None", 11),
            ("for", "for TARGET in items: pass", 10),
            ("with", "with item as TARGET: pass", 11),
            ("except", "try: pass\nexcept Error as TARGET: pass", 11),
            ("pattern", "match item:\n    case TARGET: pass", 11),
        )
    ],
]

# Name the exact dotted candidate even for paths for which joining on dots is ambiguous.
WRONG_PLACES = [
    Example(
        label,
        DECLARATION.replace(MODULE, module),
        path=f"src/{stem}.py",
        location=CONTRACT.replace("/pkg/", f"/{stem.split('/')[0]}/"),
    )
    for label, stem, module in (
        ("helper", "pkg/handlers/helper", "pkg.handlers.helper"),
        (
            "nested",
            "pkg/handlers/sub/handler_sample",
            "pkg.handlers.sub.handler_sample",
        ),
        ("dotted-file", "pkg/handlers/handler_a.b", "pkg.handlers.handler_a.b"),
        ("dotted-directory", "pkg/handlers/handler_a/b", "pkg.handlers.handler_a.b"),
        ("empty-suffix", "pkg/handlers/handler_", "pkg.handlers.handler_"),
        ("bad-stem", "pkg/handlers/handler_a-b", "pkg.handlers.handler_a-b"),
        (
            "bad-package",
            "bad-pkg/handlers/handler_sample",
            "bad-pkg.handlers.handler_sample",
        ),
        (
            "dotted-package",
            "one.pkg/handlers/handler_sample",
            "one.pkg.handlers.handler_sample",
        ),
        ("other-folder", "pkg/services/handler_sample", "pkg.services.handler_sample"),
    )
]
