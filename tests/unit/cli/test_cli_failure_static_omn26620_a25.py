# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25, AC167 (a) and AC170: no customer onex CLI command shows raw text.

AC167 (a): over the customer command modules, a command that shows the name caught by an
``except`` (bare, in ``str()``, ``repr()``, an f-string or an attribute), or captured output
(``err``, ``stderr``, ``output`` ...), fails this test, unless it goes through
``omnimarket.handlers.cli_failure`` or the caught type is a typed onex error listed in
``PLAIN_TYPES`` with the test that proves its message plain.

AC170: a failure sentence written as a literal in a command module fails this test unless it was
already there when the one-way-to-fail helper landed (``config/cli_failure_literals_omn26620.json``,
which may only shrink; it grew once, on 2026-12-28, when this
test began to read ``_fail`` and the error output, by 16 sentences that were already there). A new or changed sentence goes in ``tui_design.yaml`` and is said with
``cli_failure.say`` / ``fail``. Every name those calls use must exist under ``words:``, and the
words an amendment 25 worker added must not say "the app", carry raw exception markers, or hold
an emoji.

Failure modes:
  F1  a planted leak (an exception's text, repr, f-string, captured output) is not flagged.
  F2  a command module shows raw text.
  F3  a typed error is listed as plain but its proving test is missing or never names it.
  F4  a new literal failure sentence is added in code instead of tui_design.yaml.
  F5  the literal baseline keeps a sentence that is gone (it may only shrink).
  F6  a word a failure says is not in tui_design.yaml, or says "the app", or is not plain.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.shipped_stack_guard import shipped_stack_guard
from tests.unit.nodes.node_onex_setup_effect import tui_parts

# The guard stands before every test of this file.
__all__ = ["shipped_stack_guard"]

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_SRC = _ROOT / "src" / "omnimarket"
_NODES = _SRC / "nodes"
_BASELINE = _ROOT / "config" / "cli_failure_literals_omn26620.json"
_YAML = _NODES / "node_onex_setup_effect" / "tui_design.yaml"

#: The customer onex CLI command modules of omnimarket (the entry points a customer runs).
COMMAND_MODULES: tuple[Path, ...] = (
    _SRC / "cli" / "cli_metering.py",
    _SRC / "cli" / "cli_cloud.py",
    _SRC / "cli" / "cli_local.py",
    _SRC / "cli" / "cli_secret.py",
    _SRC / "cli" / "market.py",
    _SRC / "handlers" / "settings" / "settings_cli.py",
    _NODES / "node_model_setup_effect" / "cli_model_group.py",
    _NODES / "node_onex_setup_effect" / "cli.py",
    _NODES / "node_onex_setup_effect" / "cli_configuration.py",
    _NODES / "node_onex_setup_effect" / "cli_dashboard.py",
    _NODES / "node_onex_setup_effect" / "cli_delegation.py",
    _NODES / "node_onex_setup_effect" / "cli_plugins.py",
    _NODES / "node_onex_setup_effect" / "cli_stack.py",
    _NODES / "node_onex_setup_effect" / "cli_tui.py",
    _NODES / "node_onex_setup_effect" / "cli_workflow.py",
    _NODES / "node_onex_update_effect" / "cli.py",
    _NODES / "node_onex_sign_in_effect" / "cli.py",
)
#: Those, and the other files of the onex TUI, which is one of them (AC203).
_READ: tuple[Path, ...] = (*COMMAND_MODULES, *tui_parts.FILES[1:])

#: A typed onex error whose message is plain onex words, and the test that proves it. The
#: proving test must exist and name the type (F3).
PLAIN_TYPES: dict[str, tuple[str, str]] = {
    "ModelKeyRefusedError": (
        "tests/unit/cli/test_secret_failures_plain_omn26620_a25.py",
        "ModelKeyRefusedError",
    ),
    "ModelSetupRefusedError": (
        "tests/nodes/node_model_setup_effect/test_omn26620_a25_model_setup_failures.py",
        "ModelSetupRefusedError",
    ),
    # The cause a dashboard fault names is one of the plain words in its enum.
    "DashboardStartError": (
        "tests/unit/cli/test_a23_w12_dashboard_cause_omn26620.py",
        "cause",
    ),
    "OnexUpdateRefusedError": (
        "tests/unit/cli/test_a25_w4_metering_local_failures_omn26620.py",
        "def test_an_error_that_is_not_the_updates_own_shows_the_generic_sentence",
    ),
    # Re-shown as it was raised: every raise is a scanned place in these modules.
    "ClickException": (
        "tests/unit/cli/test_cli_failure_static_omn26620_a25.py",
        "test_a_command_module_shows_no_raw_text",
    ),
}

#: Calls that show their arguments to the person.
_SHOWN = {
    "echo",
    "secho",
    "print",
    "ClickException",
    "UsageError",
    "BadParameter",
    "FileError",
    "Abort",
    "SystemExit",
    "exit",
}
#: Variables that hold captured output of another program or a caught error's text.
_CAPTURED = {"err", "stderr", "stdout", "output", "detail", "raw", "exception", "ex"}
#: Calls that turn their argument into onex words; what is inside them is not shown.
_MAPPERS = {
    "_plain",
    "_login_words",
    "engine_problem",
    "say",
    "shown_path",
    "fail_identity",
}
_SENTENCE = re.compile(r"[A-Za-z]{2,}[^A-Za-z]+[A-Za-z]{2,}")


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def _names(node: ast.AST) -> set[str]:
    """Every name a shown value uses, except inside a call that maps it to onex words."""
    if isinstance(node, ast.Call) and _call_name(node) in _MAPPERS:
        return set()
    if isinstance(node, ast.Name):
        return {node.id}
    found: set[str] = set()
    for child in ast.iter_child_nodes(node):
        found |= _names(child)
    return found


def _caught_types(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return set()
    nodes = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {
        n.attr if isinstance(n, ast.Attribute) else n.id
        for n in nodes
        if isinstance(n, ast.Attribute | ast.Name)
    }


class _Leaks(ast.NodeVisitor):
    def __init__(self) -> None:
        self.caught: list[str] = []
        self.hits: list[str] = []

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        plain = bool(_caught_types(node)) and _caught_types(node) <= set(PLAIN_TYPES)
        self.caught.append("" if plain or not node.name else node.name)
        self.generic_visit(node)
        self.caught.pop()

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node)
        if name in _SHOWN:
            used: set[str] = set()
            for arg in [*node.args, *(k.value for k in node.keywords)]:
                used |= _names(arg)
            bad = (used & {c for c in self.caught if c}) | (used & _CAPTURED)
            if bad:
                self.hits.append(
                    f"line {node.lineno}: {name}({', '.join(sorted(bad))})"
                )
        self.generic_visit(node)


def leaks(source: str) -> list[str]:
    """The places ``source`` shows a caught name or captured output."""
    finder = _Leaks()
    finder.visit(ast.parse(source))
    return finder.hits


def _to_the_error_output(node: ast.Call) -> bool:
    return any(
        k.arg == "err" and isinstance(k.value, ast.Constant) and k.value.value is True
        for k in node.keywords
    )


def literal_sentences(source: str) -> set[str]:
    """Failure sentences written as literals in ``source``: ClickException, BadParameter ...,
    a module's own ``_fail``, and what goes to the error output."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if name in {"echo", "secho"}:
            if not _to_the_error_output(node):
                continue
        elif name not in _SHOWN - {"print", "exit", "SystemExit"} | {"_fail"}:
            continue
        for arg in node.args[:1]:
            if isinstance(arg, ast.Call) and _call_name(arg) == "say":
                continue
            text = ast.unparse(arg)
            if any(
                isinstance(part, ast.Constant)
                and isinstance(part.value, str)
                and _SENTENCE.search(part.value)
                for part in ast.walk(arg)
            ):
                found.add(text)
    return found


def _rel(path: Path) -> str:
    return path.relative_to(_ROOT).as_posix()


# --- F1: the instrument can fail --------------------------------------------------------------

_PLANTED = [
    "try:\n    f()\nexcept OSError as e:\n    raise click.ClickException(str(e))\n",
    "try:\n    f()\nexcept OSError as e:\n    click.echo(repr(e))\n",
    "try:\n    f()\nexcept ValueError as exc:\n    raise click.BadParameter(f'bad: {exc}')\n",
    "try:\n    f()\nexcept ValueError as exc:\n    click.echo(exc.args[0])\n",
    "code, err, _ = run()\nif code:\n    raise click.ClickException(err or 'x')\n",
    "try:\n    f()\nexcept Exception as e:\n    click.echo(f'{type(e).__name__}: {e}')\n",
]
_CLEAN = [
    "try:\n    f()\nexcept OSError as e:\n    fail('word', command='c', detail=str(e))\n",
    "try:\n    f()\nexcept ModelKeyRefusedError as e:\n    raise click.ClickException(str(e))\n",
    "try:\n    f()\nexcept OSError as e:\n    log_detail('c', str(e))\n    raise click.ClickException(say('w'))\n",
    "click.echo(_PROBLEM[engine_problem(code, err) or 'x'])\n",
]


@pytest.mark.parametrize("planted", _PLANTED)
def test_a_planted_leak_is_flagged(planted: str) -> None:
    assert leaks(planted), planted


@pytest.mark.parametrize("clean", _CLEAN)
def test_the_helper_and_a_listed_plain_type_pass(clean: str) -> None:
    assert leaks(clean) == [], clean


# --- F2: the command modules --------------------------------------------------------------------


@pytest.mark.parametrize("path", _READ, ids=_rel)
def test_a_command_module_shows_no_raw_text(path: Path) -> None:
    assert path.is_file(), path
    source = path.read_text(encoding="utf-8")
    assert leaks(source) == [], f"{_rel(path)} shows raw text: {leaks(source)}"


def test_there_are_17_command_modules() -> None:
    assert len(set(COMMAND_MODULES)) == 17


# --- F3: a type listed as plain is proved -------------------------------------------------------


@pytest.mark.parametrize(("name", "proof"), sorted(PLAIN_TYPES.items()))
def test_a_plain_type_has_its_proving_test(name: str, proof: tuple[str, str]) -> None:
    path = _ROOT / proof[0]
    assert path.is_file(), f"{name}: proving test {proof[0]} is missing"
    assert proof[1] in path.read_text(encoding="utf-8"), (
        f"{name}: {proof[0]} does not hold {proof[1]!r}"
    )


# --- F4, F5: no new literal failure sentence in code ---------------------------------------------


def _all_literals() -> dict[str, list[str]]:
    return {
        _rel(path): sorted(literal_sentences(path.read_text(encoding="utf-8")))
        for path in _READ
    }


def test_a_planted_literal_sentence_is_found() -> None:
    planted = "raise click.ClickException('onex could not do that. Try again.')\n"
    assert literal_sentences(planted)
    assert literal_sentences("raise _fail('onex could not do that.')\n")
    assert literal_sentences("click.echo('onex could not do that.', err=True)\n")
    assert literal_sentences("raise click.ClickException(say('word'))\n") == set()
    assert literal_sentences("raise _fail(say('a_name_of_words', path=p))\n") == set()


def test_no_new_failure_sentence_is_written_in_code() -> None:
    baseline = json.loads(_BASELINE.read_text(encoding="utf-8"))
    new = {
        module: sorted(set(found) - set(baseline.get(module, [])))
        for module, found in _all_literals().items()
    }
    new = {module: found for module, found in new.items() if found}
    assert new == {}, f"move these to tui_design.yaml words and say() them: {new}"


def test_the_literal_baseline_only_shrinks() -> None:
    baseline = json.loads(_BASELINE.read_text(encoding="utf-8"))
    current = _all_literals()
    stale = {
        module: sorted(set(found) - set(current.get(module, [])))
        for module, found in baseline.items()
    }
    stale = {module: found for module, found in stale.items() if found}
    assert stale == {}, f"delete these from {_rel(_BASELINE)}: {stale}"


# --- F6: the words ---------------------------------------------------------------------------------

_NAME_CALLS = {"say", "fail"}


def _word_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and _call_name(node) in _NAME_CALLS and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                names.add(first.value)
    return names


@pytest.mark.parametrize("path", _READ, ids=_rel)
def test_every_word_a_failure_says_is_in_tui_design(path: Path) -> None:
    words = tui_design().words
    missing = sorted(
        n
        for n in _word_names(path.read_text(encoding="utf-8"))
        if n not in words and not n.startswith("_")
    )
    assert missing == [], (
        f"{_rel(path)} says words that are not in tui_design.yaml: {missing}"
    )


def _a25_words() -> dict[str, str]:
    start = False
    names: list[str] = []
    for line in _YAML.read_text(encoding="utf-8").splitlines():
        if "# a25 words: end" in line:
            break
        if line.strip().startswith("# OMN-26620 amendment 25"):
            start = True
        if start:
            match = re.match(r"^  ([a-z0-9_]+):", line)
            if match:
                names.append(match.group(1))
    words = tui_design().words
    return {n: str(words[n]) for n in names if n in words}


def test_the_a25_words_are_plain() -> None:
    found = _a25_words()
    assert len(found) >= 20, "the amendment 25 word blocks were not found"
    bad: list[str] = []
    for name, text in found.items():
        if re.search(r"\bthe app\b", text, re.IGNORECASE):
            bad.append(f"{name}: says the app")
        if re.search(r"Errno|Traceback|Exception|Error:|\{exc|\{error|\{err\b", text):
            bad.append(f"{name}: raw text marker")
        if any(ord(c) > 0x2FFF and c != "…" for c in text):
            bad.append(f"{name}: emoji")
    assert bad == [], bad


# --- the one place this change fixed: onex stack stop ----------------------------------------------


def test_stack_stop_shows_no_docker_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from omnimarket.nodes.node_onex_setup_effect import cli_stack

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))

    async def refused(_command: list[str]) -> tuple[int, str, str]:
        return (
            1,
            "permission denied while trying to connect to /var/run/docker.sock",
            "",
        )

    monkeypatch.setattr(cli_stack, "run_compose", refused)
    result = CliRunner().invoke(cli_stack.stack_group, ["stop"])
    assert result.exit_code != 0
    assert str(tui_design().words["stack_stop_failed"]) in result.output
    assert "docker.sock" not in result.output
    assert "permission denied" not in result.output
    log = (tmp_path / ".onex" / "logs" / "onex.log").read_text(encoding="utf-8")
    assert "docker.sock" in log
