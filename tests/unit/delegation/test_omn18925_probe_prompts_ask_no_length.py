# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No delegation probe prompt asks for a length that nothing grades (OMN-18925).

A probe prompt that asks for a number of words or sentences can end its own run
on that number. The probe prompts are read from where the repository keeps them:
probe, canary and scenario nodes, the clean-install probe script and the release
check workflow. A prompt that keeps a length is listed with what grades it.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_NODES = _ROOT / "src" / "omnimarket" / "nodes"
_PROBE_NODE = re.compile(r"probe|canary|scenario|check_trigger|gateway_submit")

_NUMBER = (
    r"(?:\d+|a\s+single|a|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve)"
)
_LENGTH_ASK = re.compile(
    rf"\b(?:in|about|under|exactly|within|at\s+most|no\s+more\s+than|with)\s+"
    rf"(?:exactly\s+)?(?:the\s+)?{_NUMBER}\s+(?:(?:full|short|single|plain)\s+)?"
    r"(?:words?|sentences?)\b|\bthe\s+single\s+word\b",
    re.IGNORECASE,
)
#: A prompt that names the exact word to send back asks for that literal, not
#: for a length; the quality gate grades the literal.
_NAMED_LITERAL = re.compile(r"\bsingle\s+word:?\s+[A-Za-z]+\b", re.IGNORECASE)

#: Prompts that keep a length, each with what grades it.
_GRADED = {
    # The check fails unless the server's token count moved by at least
    # EXPECTED_ANSWER_TOKENS, so the answer's length is what it reads.
    "Write a plain-English paragraph of about 150 words explaining what a "
    "package index is and why a project installs from one.": "EXPECTED_ANSWER_TOKENS",
    # The stub answers one token, which the gate accepts for this prompt only
    # through the one-word shape the phrase declares.
    "say hello in one word": "single_word",
}


def _strings(node: ast.expr) -> Iterator[str]:
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            yield child.value


def _python_prompts(path: Path) -> Iterator[str]:
    """Strings assigned to a name that says it is a prompt or a question."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if node.value is not None and any(
            re.search(r"prompt|question", name, re.IGNORECASE) for name in names
        ):
            yield from _strings(node.value)


def _yaml_prompts(value: object, key: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _yaml_prompts(item, str(name))
    elif isinstance(value, list):
        for item in value:
            yield from _yaml_prompts(item, key)
    elif isinstance(value, str) and key.endswith("prompt"):
        yield value


def _workflow_prompts(path: Path) -> Iterator[str]:
    text = path.read_text(encoding="utf-8")
    yield from re.findall(r'(?:--prompt|\bdelegate)\s+"([^"\n]+)"', text)


def _probe_prompts() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for node in sorted(_NODES.iterdir()):
        if not (node.is_dir() and _PROBE_NODE.search(node.name)):
            continue
        for path in sorted(node.rglob("*.py")):
            found += [(str(path), text) for text in _python_prompts(path)]
        for path in sorted(node.rglob("*.yaml")):
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            found += [(str(path), text) for text in _yaml_prompts(loaded)]
    for path in sorted((_ROOT / "scripts" / "ci").glob("*probe*.py")):
        found += [(str(path), text) for text in _python_prompts(path)]
    for path in sorted((_ROOT / ".github" / "workflows").glob("*.yml")):
        found += [(str(path), text) for text in _workflow_prompts(path)]
    return [(str(Path(p).relative_to(_ROOT)), text) for p, text in found]


def _asks_a_length(prompt: str) -> bool:
    return _LENGTH_ASK.search(_NAMED_LITERAL.sub("", prompt)) is not None


def test_no_probe_prompt_asks_for_an_ungraded_length() -> None:
    asking = [
        f"{where}: {prompt.strip()}"
        for where, prompt in _probe_prompts()
        if _asks_a_length(prompt) and prompt.strip() not in _GRADED
    ]
    assert asking == []


def test_the_reader_finds_the_prompts_it_is_meant_to_read() -> None:
    """A zero above means something only if every source is being read."""
    sources = {where for where, _ in _probe_prompts()}
    for expected in (
        "node_delegation_scenario_r1_effect/contract.yaml",
        "node_delegation_scenario_r8_effect/inputs/r8_run.yaml",
        "node_onex_install_canary_effect/handlers/canary_stages.py",
        "customer_clean_install_delegate_probe.py",
        "release-check.yml",
    ):
        assert any(where.endswith(expected) for where in sources), expected


def test_every_graded_prompt_is_still_one_the_repository_sends() -> None:
    sent = {prompt.strip() for _, prompt in _probe_prompts()}
    assert set(_GRADED) <= sent


@pytest.mark.parametrize(
    "prompt",
    [
        "Summarize in one sentence why.",
        "Summarize in one full sentence: x",
        "Summarize in at most three sentences why.",
        "Explain the tradeoff in two sentences.",
        "Answer in exactly 40 words.",
        "Reply with a single word.",
        "Name it and answer in one full sentence.",
    ],
)
def test_a_length_ask_is_seen(prompt: str) -> None:
    assert _asks_a_length(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        "Reply with the single word: ready.",
        "Reply with the single word ok. Probe nonce 1",
        "Reply with exactly the word: pong",
        "Summarize why a receipt names the model.",
    ],
)
def test_a_named_literal_or_no_length_is_not_an_ask(prompt: str) -> None:
    assert not _asks_a_length(prompt)
