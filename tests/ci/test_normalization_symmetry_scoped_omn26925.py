# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The normalization-symmetry hook reads only the files that can move its verdict (OMN-26925).

The hook scanned every ``src`` file (14,817 parsed, 65 to 75 s on a loaded lab host)
to judge three files that name ``TopicBase``. The verdict is a cross-file one, a
producer in one file against a consumer in another, so a scan of the staged files
alone would pass an asymmetry whose other half is not staged. These cases hold the
scoped scan to the whole-tree scan's verdict on recorded inputs.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from omnibase_core.validation.checker_normalization_symmetry import (
    SymmetryFinding,
    scan_source_tree,
)

from omnimarket.handlers.scoped_normalization_symmetry import main, scoped_scan

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[2]

PRODUCER_STRIPPED = "bus.publish(TopicBase.ORDERS.strip(), event)\n"
CONSUMER_RAW = "bus.subscribe(TopicBase.ORDERS)\n"
CONSUMER_STRIPPED = "bus.subscribe(TopicBase.ORDERS.strip())\n"

PRODUCER_MODEL = (
    "from pkg.events import OrderOut\nbus.publish(TopicBase.ORDERS, OrderOut)\n"
)
CONSUMER_MODEL = (
    "from pkg.events import OrderIn\nbus.subscribe(TopicBase.ORDERS, OrderIn)\n"
)
MODELS = (
    "from pydantic import BaseModel\n\n"
    "class OrderOut(BaseModel):\n    id: str\n    total: int\n\n"
    "class OrderIn(BaseModel):\n    id: str\n"
)

# Files no topic use or schema name reaches: they must not change the verdict.
NOISE = {
    "unrelated.py": "def f() -> int:\n    return 1\n",
    "other_models.py": "from pydantic import BaseModel\n\nclass Unused(BaseModel):\n    x: int\n",
    "broken.py": "def (:\n",
}


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "src"
    for name, text in {**NOISE, **files}.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def _messages(findings: list[SymmetryFinding]) -> list[str]:
    return [finding.message for finding in findings]


CASES = {
    "refused-asymmetric-two-files": {
        "producer.py": PRODUCER_STRIPPED,
        "consumer.py": CONSUMER_RAW,
    },
    "passed-symmetric-two-files": {
        "producer.py": PRODUCER_STRIPPED,
        "consumer.py": CONSUMER_STRIPPED,
    },
    "refused-schema-asymmetry": {
        "producer.py": PRODUCER_MODEL,
        "consumer.py": CONSUMER_MODEL,
        "pkg/events.py": MODELS,
    },
    "passed-producer-only": {"producer.py": PRODUCER_STRIPPED},
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_scoped_scan_gives_the_whole_tree_verdict(
    tmp_path: Path, case: str
) -> None:
    root = _tree(tmp_path, CASES[case])
    whole = _messages(scan_source_tree(root))
    assert _messages(scoped_scan(root)) == whole
    assert bool(whole) == case.startswith("refused")


@pytest.mark.parametrize(
    ("case", "code"),
    [("refused-asymmetric-two-files", 1), ("passed-symmetric-two-files", 0)],
)
def test_the_hook_command_exits_as_the_whole_tree_run_does(
    tmp_path: Path, case: str, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, CASES[case])
    assert main([str(root)]) == code
    err = capsys.readouterr().err
    assert ("asymmetry" in err) == bool(code)


def test_the_hook_runs_the_scoped_scan() -> None:
    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text())
    hooks = {h["id"]: h for repo in config["repos"] for h in repo["hooks"]}
    entry = hooks["normalization-symmetry"]["entry"]
    assert re.search(r"omnimarket\.handlers\.scoped_normalization_symmetry", entry)
    assert "runtime_normalization_symmetry_check" not in entry
