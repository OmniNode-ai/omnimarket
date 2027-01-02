# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The numbers the factory's nodes write under a limit's name are one committed list that only shrinks (OMN-28340).

Operating limits belong in the settings store. The factory's nodes (closer, lander, placer, fill, reading and rollout)
still write many as numbers. Each is one line of ``code_written_limit_list.txt``, ``<file> <name>=<number>``, once per
place it is written. A number missing from the list is refused, a line with no number in the tree is refused, and the
list may hold no line the merge base's list lacks, so listing a new number does not admit it.

A number under a limit's name is one assigned to, defaulted for, passed as or keyed by a name with a limit word in it,
in the node's Python or YAML. Click defaults take their name from the option, including in the landing workflow's
rerun command outside the node tree. Two things are not counted, because neither is an operating limit: the length of a
string or a list (``min_length``, ``max_length``), and an ``*.example.yaml`` file, which no process reads.

Rewrite the list after removing numbers: ``uv run python -m tests.ci.test_code_written_limit_list``.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
NODES = "src/omnimarket/nodes"
RERUN_COMMAND = "src/omnimarket/handlers/scm/scm_rerun_request.py"
LIST = "tests/ci/code_written_limit_list.txt"

_FACTORY = re.compile(
    r"_(closer|landing|lander|placement|placer|fill|reading|readings|rollout)(_|$)"
)
_LIMIT_WORDS = frozenset(
    [
        "age",
        "attempts",
        "bound",
        "bounds",
        "budget",
        "cap",
        "ceiling",
        "days",
        "deadline",
        "hours",
        "interval",
        "limit",
        "limits",
        "max",
        "min",
        "minutes",
        "ms",
        "reserve",
        "retries",
        "retry",
        "seconds",
        "secs",
        "slots",
        "threshold",
        "timeout",
        "timeouts",
        "tries",
        "ttl",
        "wait",
        "width",
        "window",
        "batch",
    ]
)
_NUMERIC_TEXT = re.compile(r"-?\d+(\.\d+)?")


_SHAPE_NAMES = frozenset({"min_length", "max_length"})


def _is_limit_name(name: str) -> bool:
    if name in _SHAPE_NAMES:
        return False
    words = [
        w
        for w in re.split(r"[^a-z]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower())
        if w
    ]
    return bool(words) and (bool(_LIMIT_WORDS.intersection(words)) or words[-1] == "s")


def _number(node: ast.expr | None) -> str | None:
    """The literal number an expression writes, also as ``Field(5)`` or ``Field(default=5)``."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _number(node.operand)
        return None if inner is None else f"-{inner}"
    if isinstance(node, ast.Constant):
        value = node.value
        return repr(value) if type(value) in (int, float) else None
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Field":
        given = [k.value for k in node.keywords if k.arg == "default"] or node.args[:1]
        return _number(given[0]) if given else None
    return None


def _name_of(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _option_limits(tree: ast.AST) -> Iterator[tuple[str, str]]:
    """A Click default belongs to its flag or destination, once per option."""
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or _name_of(call.func) != "option":
            continue
        default = next((kw.value for kw in call.keywords if kw.arg == "default"), None)
        number = _number(default)
        if number is None:
            continue
        for arg in call.args:
            if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                continue
            flag = arg.value
            if flag.startswith("--") or flag.isidentifier():
                name = flag.removeprefix("--").replace("-", "_")
                if _is_limit_name(name):
                    yield name, number
                    break


def _written(tree: ast.AST) -> Iterator[tuple[str | None, ast.expr | None]]:
    """Every (name, value) pair the module writes."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                yield _name_of(target), node.value
        elif isinstance(node, ast.AnnAssign):
            yield _name_of(node.target), node.value
        elif isinstance(node, ast.keyword):
            yield node.arg, node.value
        elif isinstance(node, ast.arguments):
            positional = [*node.posonlyargs, *node.args]
            defaulted = positional[len(positional) - len(node.defaults) :]
            for arg, value in zip(defaulted, node.defaults, strict=True):
                yield arg.arg, value
            for arg, keyword_value in zip(
                node.kwonlyargs, node.kw_defaults, strict=True
            ):
                yield arg.arg, keyword_value
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if key is not None:
                    yield _name_of(key), value


def _yaml_numbers(document: object, under: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(document, dict):
        for key, value in document.items():
            # ``default`` and ``value`` take the name of the key they sit under.
            name = under if str(key) in {"default", "value"} else str(key)
            if type(value) in (int, float):
                yield name, repr(value)
            elif isinstance(value, str) and _NUMERIC_TEXT.fullmatch(value):
                yield name, value
            else:
                yield from _yaml_numbers(value, name)
    elif isinstance(document, list):
        for item in document:
            yield from _yaml_numbers(item, under)


def code_written_limits(root: Path) -> Counter[str]:
    """Every number a factory node writes under a limit's name, one entry per place."""
    found: Counter[str] = Counter()
    nodes = root / NODES
    for node_dir in sorted(nodes.iterdir()):
        if not (node_dir.is_dir() and _FACTORY.search(node_dir.name)):
            continue
        for path in sorted(node_dir.rglob("*")):
            relative = path.relative_to(nodes)
            if (
                "tests" in relative.parts
                or not path.is_file()
                or ".example." in path.name
            ):
                continue
            pairs: list[tuple[str, str]] = []
            if path.suffix == ".py":
                tree = ast.parse(path.read_text(encoding="utf-8"))
                pairs.extend(_option_limits(tree))
                for name, value in _written(tree):
                    number = _number(value)
                    if name is not None and number is not None:
                        pairs.append((name, number))
            elif path.suffix in {".yaml", ".yml"}:
                for document in yaml.safe_load_all(path.read_text(encoding="utf-8")):
                    pairs.extend(_yaml_numbers(document))
            found.update(
                f"{relative.as_posix()} {name}={number}"
                for name, number in pairs
                if _is_limit_name(name)
            )
    # The landing workflow's request options are declared by its SCM caller.
    command = root / RERUN_COMMAND
    if command.is_file():
        tree = ast.parse(command.read_text(encoding="utf-8"))
        found.update(
            f"{RERUN_COMMAND} {name}={number}" for name, number in _option_limits(tree)
        )
    return found


def _lines(text: str) -> Counter[str]:
    return Counter(
        line for line in text.splitlines() if line and not line.startswith("#")
    )


def _committed() -> Counter[str]:
    return _lines((ROOT / LIST).read_text(encoding="utf-8"))


def scrub_git_location_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment without git's location variables, which a hook exports and which override ``-C``."""
    return {k: v for k, v in env.items() if not k.startswith("GIT_")}


def _git(*args: str) -> str | None:
    done = subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout if done.returncode == 0 else None


def _merge_base_list() -> tuple[bool, str | None]:
    """(whether the merge base was read, its list or None when it has none)."""
    named = os.environ.get("CODE_WRITTEN_LIMIT_BASE", "").strip() or "origin/dev"
    base = _git("merge-base", named, "HEAD")
    if base is None:
        return False, None
    held = _git("ls-tree", "--name-only", base.strip(), "--", LIST)
    if not held:
        return held is not None, None
    return True, _git("show", f"{base.strip()}:{LIST}")


def test_code_written_limit_list_names_every_number() -> None:
    new = sorted((code_written_limits(ROOT) - _committed()).elements())
    assert not new, (
        "a factory node writes a new number under a limit's name; an operating limit is a settings store record:\n"
        + "\n".join(new)
    )


def test_code_written_limit_list_drops_what_left_the_tree() -> None:
    gone = sorted((_committed() - code_written_limits(ROOT)).elements())
    assert not gone, (
        f"remove these lines from {LIST}; the tree no longer writes them:\n"
        + "\n".join(gone)
    )


def test_code_written_limit_list_does_not_grow_past_the_merge_base() -> None:
    read, text = _merge_base_list()
    # A shallow test shard holds no merge base; the CI step that enforces this sets the variable and must read it.
    if os.environ.get("CODE_WRITTEN_LIMIT_REQUIRE_BASE"):
        assert read, "the merge base was not read, so the list's growth was not judged"
    if text is None:
        return
    grown = sorted((_committed() - _lines(text)).elements())
    assert not grown, "the list holds lines the merge base's list lacks:\n" + "\n".join(
        grown
    )


def test_code_written_limit_list_sees_a_planted_number(tmp_path: Path) -> None:
    node = tmp_path / NODES / "node_planted_fill_effect"
    node.mkdir(parents=True)
    (node / "handler.py").write_text(
        "READ_TIMEOUT_S = 30\ndef f(max_tries: int = 3) -> None:\n    g(window_s=2.5)\nCOUNT = 7\n",
        encoding="utf-8",
    )
    (node / "contract.yaml").write_text(
        "env:\n  BATCH_WIDTH:\n    default: '4'\nversion: 1\n", encoding="utf-8"
    )
    planted = code_written_limits(tmp_path)
    assert sorted(planted) == [
        "node_planted_fill_effect/contract.yaml BATCH_WIDTH=4",
        "node_planted_fill_effect/handler.py READ_TIMEOUT_S=30",
        "node_planted_fill_effect/handler.py max_tries=3",
        "node_planted_fill_effect/handler.py window_s=2.5",
    ]


def test_code_written_limit_list_sees_a_planted_option_default(tmp_path: Path) -> None:
    node = tmp_path / NODES / "node_planted_landing_effect"
    node.mkdir(parents=True)
    (node / "cli.py").write_text(
        '@click.option("-w", "--wait-seconds", "wait_s", default=75)\n'
        "def issue(): pass\n",
        encoding="utf-8",
    )
    command = tmp_path / "src/omnimarket/handlers/scm/scm_rerun_request.py"
    command.parent.mkdir(parents=True)
    command.write_text(
        'options = (click.option("--timeout-s", default=60.0, type=click.FloatRange(min=0.1)),\n'
        '           click.option("--job", default=1), click.option("--wait", default=None))\n',
        encoding="utf-8",
    )
    assert code_written_limits(tmp_path) == Counter(
        {
            "node_planted_landing_effect/cli.py wait_seconds=75": 1,
            "src/omnimarket/handlers/scm/scm_rerun_request.py timeout_s=60.0": 1,
        }
    )


def test_code_written_limit_list_hook_runs_for_exactly_the_factory_nodes() -> None:
    config = yaml.safe_load(
        (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    (files,) = [
        hook["files"]
        for repo in config["repos"]
        for hook in repo["hooks"]
        if hook["id"] == "code-written-limit-list"
    ]
    assert re.search(files, RERUN_COMMAND)
    differs = [
        node.name
        for node in (ROOT / NODES).iterdir()
        if node.is_dir()
        and bool(re.search(files, f"{NODES}/{node.name}/contract.yaml"))
        != bool(_FACTORY.search(node.name))
    ]
    assert not differs, f"the hook's `files` and the scanned nodes differ: {differs}"


def write_list() -> None:
    header = (
        "# Numbers the factory's nodes write under a limit's name (OMN-28340). This list only shrinks.\n"
        "# Rewrite: uv run python -m tests.ci.test_code_written_limit_list\n"
    )
    body = "".join(f"{line}\n" for line in sorted(code_written_limits(ROOT).elements()))
    (ROOT / LIST).write_text(header + body, encoding="utf-8")


if __name__ == "__main__":
    write_list()
