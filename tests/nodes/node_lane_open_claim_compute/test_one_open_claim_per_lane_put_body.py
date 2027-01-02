# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The program that puts a model's answer under a signature (OMN-28694)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_lane_open_claim_compute.examples.put_body import main

pytestmark = pytest.mark.unit

_OPEN = '''from __future__ import annotations

import sys


def f(a: int) -> int:
    """Rule."""
    raise NotImplementedError
'''

_ANSWER = """```python
import math


def f(a: int) -> int:
    # doubled
    return math.floor(a) * 2
```
"""


def _files(tmp_path: Path, target: str, answer: str) -> tuple[Path, list[str]]:
    module, raw = tmp_path / "m.py", tmp_path / "answer.txt"
    module.write_text(target, "utf-8")
    raw.write_text(answer, "utf-8")
    return module, [str(module), "f", str(raw)]


def test_one_open_claim_per_lane_put_body_fills_and_compares(tmp_path: Path) -> None:
    module, args = _files(tmp_path, _OPEN, _ANSWER)
    assert main([*args, "--check"]) == 1
    assert main([*args, "--apply"]) == 0
    assert main([*args, "--check"]) == 0
    text = module.read_text("utf-8")
    assert '"""Rule."""\n    # doubled\n    return math.floor(a) * 2\n' in text
    assert "import sys\nimport math\n" in text


def test_one_open_claim_per_lane_put_body_replaces_only_on_request(
    tmp_path: Path,
) -> None:
    finished = _OPEN.replace("raise NotImplementedError", "return a")
    module, args = _files(tmp_path, finished, _ANSWER)
    assert main([*args, "--apply"]) == 2
    assert module.read_text("utf-8") == finished
    assert main([*args, "--replace"]) == 0
    assert main([*args, "--check"]) == 0


def test_one_open_claim_per_lane_put_body_refuses_a_second_function(
    tmp_path: Path,
) -> None:
    _, args = _files(tmp_path, _OPEN, _ANSWER + "")
    Path(args[2]).write_text(
        "def g() -> None:\n    return None\n\n\ndef f(a: int) -> int:\n    return a\n",
        "utf-8",
    )
    with pytest.raises(SystemExit):
        main([*args, "--apply"])
