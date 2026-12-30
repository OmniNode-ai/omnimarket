# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A red is the merge base's red only when it can be shown to be the same one (OMN-28559).

Every case is real pytest output: each source is run once by the check's own runner, so its JUnit
report is what the comparison reads in production. The comparison is then entered at
``ChangeRuns.tests`` with that runner replaced by the recorded runs, one per side and per turn.
"""

from __future__ import annotations

import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Sequence
from functools import cache
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest

from omnimarket.nodes.node_dod_verify.services.dispatch_budget import dispatch_budget
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    ModelRsdRepositoryChecks,
)

pytestmark = pytest.mark.unit

GATE = "tests/gates/test_gate.py"
TEST = f"{GATE}::test_it"


class Run(NamedTuple):
    """One recorded run: the test file's text, and how the run is damaged afterwards."""

    source: str
    cut: bool = False
    no_report: bool = False
    empty_text: bool = False
    text: str | None = None


def _parts(root: Path, scratch: Path, budget: Any) -> SimpleNamespace:
    """What the comparison and the runner read of a change."""
    checks = ModelRsdRepositoryChecks.model_validate({"pytest_args": ["--no-cov"]})
    return SimpleNamespace(
        runner=handler_module.SplitCommands(root, budget, 30),
        checks=checks,
        scratch=scratch,
        base_tree=scratch / "base",
        python=sys.executable,
        env={},
        lock=Lock(),
        notes=[],
        shadowed_in=lambda _tree: None,
        control_env=lambda _tree: {},
    )


@pytest.fixture(scope="module")
def work() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="same-red-") as folder:
        yield Path(folder).resolve()


@cache
def _recorded(work: Path, side: str, source: str) -> tuple[int, str, str, str]:
    """The check's own run of one test file, in the tree of one side."""
    case = Path(tempfile.mkdtemp(dir=work))
    root, scratch = case / "job", case / "scratch"
    tree = root if side == "head" else scratch / "base"
    for folder in (root, scratch / "base", tree / "tests/gates"):
        folder.mkdir(parents=True, exist_ok=True)
    (tree / GATE).write_text(source, encoding="utf-8")
    with dispatch_budget(120) as budget:
        code, output, xml, short = handler_module.ChangeRuns._pytest(
            _parts(root, scratch, budget), [GATE], tree, {}
        )
    # The report's paths are rewritten to the trees of the comparison that reads it.
    return code, output, xml.replace(str(tree), "@TREE@"), short


def _damaged(
    run: Run, result: tuple[int, str, str, str], tree: Path
) -> tuple[int, str, str, str]:
    code, output, xml, short = result
    xml = xml.replace("@TREE@", str(tree))
    said = "" if run.empty_text else run.text
    if said is not None:
        document = ET.fromstring(xml)
        for failure in document.iter("failure"):
            failure.set("message", said)
            failure.text = said
        xml = ET.tostring(document, encoding="unicode")
    if run.cut:
        short = "1 of 2 collected tests have a result"
    if run.no_report:
        xml = ""
    return code, output, xml, short


class _Said(NamedTuple):
    word: str
    detail: str


def _compare(
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    head: Sequence[Run],
    base: Sequence[Run],
) -> _Said:
    """``inherited``, ``new`` or ``unknown``, as ``ChangeRuns.tests`` answers for one red."""
    recorded = {
        side: [(run, _recorded(work, side, run.source)) for run in runs]
        for side, runs in (("head", head), ("base", base))
    }
    case = Path(tempfile.mkdtemp(dir=work))
    root, scratch = case / "job", case / "scratch"
    for tree in (root, scratch / "base"):
        (tree / "tests/gates").mkdir(parents=True)
        (tree / GATE).write_text("", encoding="utf-8")
    turns = {"head": 0, "base": 0}

    def replay(
        parts: Any, tests: Any, tree: Path, env: Any
    ) -> tuple[int, str, str, str]:
        side = "head" if tree == root else "base"
        run, result = recorded[side][min(turns[side], len(recorded[side]) - 1)]
        turns[side] += 1
        return _damaged(run, result, tree)

    monkeypatch.setattr(handler_module.ChangeRuns, "_pytest", staticmethod(replay))
    with dispatch_budget(120) as budget:
        parts = _parts(root, scratch, budget)
        try:
            reds = handler_module.ChangeRuns().tests(parts, [GATE])
        except handler_module.PartlyDoneError as exc:
            return _Said("new" if exc.reds else "unknown", str(exc))
    if reds:
        return _Said("new", reds[0].tail)
    assert any("red on the base too" in note for note in parts.notes), parts.notes
    return _Said("inherited", "")


def _raises(statement: str) -> str:
    return f"def test_it():\n    {statement}\n"


def _value(text: str) -> str:
    """One raising line for every text, so that only the value differs."""
    return f'TEXT = "{text}"\n\n\ndef test_it():\n    raise ValueError(TEXT)\n'


def _same(source: str) -> tuple[Run, ...]:
    return (Run(source),)


def _twice(first: str, second: str) -> tuple[Run, ...]:
    return (Run(first), Run(second))


FOUR = _value("4")
ASSERT_A = 'def test_it():\n    a = 3\n    b = 3\n    assert a == 4, "4"\n'
ASSERT_B = 'def test_it():\n    a = 3\n    b = 3\n    assert b == 4, "4"\n'
PASSES = _raises("assert True")
BAD_9, BAD_4, BAD_9_MORE = _value("bad 9"), _value("bad 4"), _value("bad 9 again")


def _flags(value: int) -> str:
    return (
        f"FLAGS = {value}\n\n\ndef test_it():\n"
        '    raise ValueError("flags " + hex(FLAGS))\n'
    )


def _noise(address: str, took: str, pid: str, folder: str) -> str:
    return _value(
        f"<A object at {address}> took {took}s in pid {pid} "
        f"under /tmp/pytest-of-u/pytest-{folder}/test_it0/out"
    )


def _kind(name: str) -> str:
    """One raising line for every class, so that only the class differs."""
    return f'KIND = {name}\n\n\ndef test_it():\n    raise KIND("4")\n'


Case = tuple[Sequence[Run], Sequence[Run], str]

# The table of the requirement: expected answers as it states them.
TABLE: dict[str, Case] = {
    "same text, another type": (
        (Run(_kind("KeyError"), text="4"),),
        (Run(_kind("ValueError"), text="4"),),
        "new",
    ),
    "same text, another assertion line": (
        (Run(ASSERT_B, text="4"),),
        (Run(ASSERT_A, text="4"),),
        "new",
    ),
    "flags 0x12 against 0x13": (_same(_flags(18)), _same(_flags(19)), "new"),
    "the second run adds a word": (_twice(BAD_9, BAD_9_MORE), _same(BAD_4), "new"),
    "the head's second run is cut off": (
        (Run(BAD_9), Run(BAD_9_MORE, cut=True)),
        _same(BAD_4),
        "unknown",
    ),
    "both texts empty": (
        (Run(BAD_9, empty_text=True),),
        (Run(BAD_4, empty_text=True),),
        "unknown",
    ),
    "the same red": (_same(FOUR), _same(FOUR), "inherited"),
    "green at the base": (_same(FOUR), _same(PASSES), "new"),
    "another number": (_same(BAD_9), _same(BAD_4), "new"),
    "same temporary folder": (
        _same(_noise("0x1", "1.5", "7", "0")),
        _same(_noise("0x1", "1.5", "7", "0")),
        "inherited",
    ),
    "first base run cut off": (_same(FOUR), (Run(FOUR, cut=True),), "unknown"),
    "repeated base run cut off": (
        _same(BAD_9),
        (Run(BAD_4), Run(BAD_4, cut=True)),
        "unknown",
    ),
    "missing report": (_same(FOUR), (Run(FOUR, no_report=True),), "unknown"),
    "the head passes at last": (_twice(BAD_9, PASSES), _same(BAD_4), "unknown"),
    "noise only": (
        _same(_noise("0x7f00aa", "0.51", "812", "3")),
        _same(_noise("0x7f11bb", "1.20", "977", "9")),
        "inherited",
    ),
    "another class with another text": (
        _same(_raises('raise KeyError("x")')),
        _same(_raises('raise ValueError("y")')),
        "new",
    ),
    "another line with another text": (
        _same('def test_it():\n    assert 2 == 3, "y"\n'),
        _same('def test_it():\n    assert 1 == 3, "x"\n'),
        "new",
    ),
}


def _chained(cause: str) -> str:
    return (
        "def test_it():\n    try:\n"
        f'        raise ValueError("{cause}")\n'
        "    except ValueError as exc:\n"
        '        raise RuntimeError("outer") from exc\n'
    )


def _elided(changed: int) -> str:
    return (
        "def test_it():\n"
        "    got = list(range(60))\n"
        "    want = list(range(60))\n"
        f"    got[30] = {changed}\n"
        "    want[30] = 1\n"
        "    assert got == want\n"
    )


def _parameters(red: int) -> str:
    return (
        "import pytest\n\n\n"
        '@pytest.mark.parametrize("n", [1, 2])\n'
        "def test_it(n):\n"
        f"    assert n != {red}\n"
    )


def _clock(second: str) -> str:
    return _value(f"at 10:01:{second} no answer")


def _left(members: str) -> str:
    return _value(f"left {members} over")


# Cases of this change's author, with the answers written before the first run of them.
OWN: dict[str, Case] = {
    "the same red ten lines lower": (
        _same("\n" * 10 + ASSERT_A),
        _same(ASSERT_A),
        "inherited",
    ),
    "a chain with another cause": (
        _same(_chained("disk full")),
        _same(_chained("no route")),
        "new",
    ),
    "a chain with the same cause": (
        _same(_chained("disk full")),
        _same(_chained("disk full")),
        "inherited",
    ),
    "red on another parameter than at the base": (
        _same(_parameters(2)),
        _same(_parameters(1)),
        "new",
    ),
    "an address inside a longer text": (
        _same(_value("no x in <Box object at 0xaa1> here")),
        _same(_value("no x in <Box object at 0xbb2> here")),
        "inherited",
    ),
    "a number in a path that is not temporary": (
        _same(_value("no file /data/run-3/out")),
        _same(_value("no file /data/run-4/out")),
        "new",
    ),
    "a time of day that changes by the run": (
        _twice(_clock("02"), _clock("07")),
        _twice(_clock("04"), _clock("09")),
        "inherited",
    ),
    "a time of day that each side keeps": (
        _same(_clock("02")),
        _same(_clock("04")),
        "new",
    ),
    "a set printed in another order by each run": (
        _twice(_left("beta alpha"), _left("alpha beta")),
        _same(_left("alpha beta")),
        "inherited",
    ),
    "another member beside an order that changes": (
        _twice(_left("beta alpha gamma"), _left("alpha beta gamma")),
        _same(_left("alpha beta delta")),
        "new",
    ),
    "a long value that the runner would cut": (
        _same(_elided(2)),
        _same(_elided(3)),
        "new",
    ),
    "a text the runner says it cut": (
        _same(_value("a ...Full output truncated")),
        _same(_value("a ...Full output truncated")),
        "unknown",
    ),
    "a run's own difference beside another number": (
        _twice(_value("id aaa1 count 9"), _value("id aaa2 count 9")),
        _twice(_value("id bbb1 count 4"), _value("id bbb2 count 4")),
        "new",
    ),
    "the second run raises another type": (
        _twice(BAD_9, _raises('raise KeyError("bad 9")')),
        _same(BAD_4),
        "unknown",
    ),
}


@pytest.mark.parametrize("name", list(TABLE))
def test_handover_same_red_of_the_table(
    name: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head, base, expected = TABLE[name]

    said = _compare(work, monkeypatch, head, base)

    assert said.word == expected, f"{name}: {said}"


@pytest.mark.parametrize("name", list(OWN))
def test_handover_same_red_of_further_cases(
    name: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head, base, expected = OWN[name]

    said = _compare(work, monkeypatch, head, base)

    assert said.word == expected, f"{name}: {said}"


@pytest.mark.parametrize(
    ("head", "base", "new"),
    [
        ("found 42 violations\n", "found 19 violations\n", True),
        ("a.py:3: bad\n", "a.py:9: bad\n", False),
        ("a.py:3:7: bad\n", "a.py:4:1: bad\n", False),
        ("a.py: line 3 bad\n", "a.py: line 9 bad\n", False),
        ("2 passed in 0.51s\n", "2 passed in 1.20s\n", False),
        ("pid 812 bad\n", "pid 977 bad\n", False),
        ("<A object at 0x7fa> bad\n", "<A object at 0x7fb> bad\n", False),
        ("flags 0x12\n", "flags 0x13\n", True),
        ("limit is 5 seconds\n", "limit is 10 seconds\n", True),
    ],
)
def test_handover_same_red_of_a_command_output_line(
    head: str, base: str, new: bool
) -> None:
    assert bool(handler_module.new_findings(head, base, ())) is new, head
