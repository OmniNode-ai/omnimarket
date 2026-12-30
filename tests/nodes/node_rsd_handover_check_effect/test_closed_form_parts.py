# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the evidence part runs, names and remembers for the closed form (OMN-28768)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    ChangeParts,
)
from tests.nodes.node_rsd_handover_check_effect.closed_form_support import VARIABLE
from tests.nodes.node_rsd_handover_check_effect.test_closed_form_check import (
    _ITEM,
    _nothing_inherited,
    _with_command,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _NEEDS_CHANGE,
    _SOURCE_AT_BASE,
    _SOURCE_AT_HEAD,
    _check,
    _checks,
    _policy,
    _repo,
)

pytestmark = pytest.mark.unit

__all__ = ["_nothing_inherited"]

_PREFIX = f"env {VARIABLE}=1 "
_SHAPES = [
    "uv run pytest tests/test_value.py -q",
    "uv run --frozen pytest tests/test_value.py -q",
    "uv run python -m pytest tests/test_value.py -q",
    "uv run --frozen python -m pytest tests/test_value.py -q",
]


def _root(tmp_path: Path, command: str) -> Path:
    """A change whose value test is red on the base and green at the head."""
    return _repo(
        tmp_path,
        contract=_with_command(command),
        base_files=_SOURCE_AT_BASE,
        change_files={**_SOURCE_AT_HEAD, "tests/test_value.py": _NEEDS_CHANGE},
    )


@pytest.mark.parametrize("ordinary_form", _SHAPES)
def test_env_start_is_the_same_run_in_what_runs_and_what_is_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ordinary_form: str
) -> None:
    command = _PREFIX + ordinary_form
    ran: list[tuple[list[str], str | None]] = []
    real = BoundedCommands.run

    def spy(
        self: BoundedCommands,
        argv: Sequence[str],
        label: str,
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[int, str]:
        if label == f"evidence {_ITEM}":
            ran.append((list(argv), (env or {}).get(VARIABLE)))
        return real(self, argv, label, cwd=cwd, env=env)

    monkeypatch.setattr(BoundedCommands, "run", spy)
    root = _root(tmp_path, command)

    result = _check(root)

    assert ran == [(["bash", "-c", ordinary_form], "1")], ran
    assert result.line == "RSD-HANDOVER READY owed=0", result
    # The part keeps the contract's own command as its name and as its identity.
    name = f"evidence {_ITEM} {command}"
    assert any(note.startswith(f"{name}: 0 red") for note in result.notes), result
    record = json.loads(
        (root / ".git" / "rsd-handover-passed.json").read_text(encoding="utf-8")
    )
    assert (
        handler_module._PassedParts._entry(name, (_ITEM, command)) in record["passed"]
    )


@pytest.mark.parametrize("ordinary_form", _SHAPES)
def test_env_start_is_the_same_run_refusal_names_the_command_that_ran(
    tmp_path: Path, ordinary_form: str
) -> None:
    root = _repo(
        tmp_path,
        contract=_with_command(_PREFIX + ordinary_form),
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )

    result = _check(root)

    assert result.line == f"RSD-HANDOVER NOT-READY item={_ITEM} owed=0", result
    assert result.tail == (
        f"{ordinary_form}\npasses on the merge base with this change's test files, "
        "so it does not show the change"
    )


@pytest.mark.parametrize("ordinary_form", _SHAPES)
def test_env_start_is_the_same_run_with_another_pytest_first_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ordinary_form: str
) -> None:
    """``uv run`` is kept, so no other ``pytest`` or ``python`` of the PATH runs the head."""
    used = tmp_path / "decoy-used"
    decoys = tmp_path / "decoy-bin"
    decoys.mkdir()
    for program in ("pytest", "python"):
        decoy = decoys / program
        decoy.write_text(f"#!/bin/sh\necho {program} >> {used}\nexit 1\n", "utf-8")
        decoy.chmod(0o755)
    root = _root(tmp_path, _PREFIX + ordinary_form)
    monkeypatch.setenv("PATH", f"{decoys}{os.pathsep}{os.environ['PATH']}")

    result = _check(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert not used.exists(), used.read_text(encoding="utf-8")


def _staged_at_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hooks: tuple[str, ...]
) -> tuple[list[bool], Any]:
    """Whether the staged tree stands when the parts start, and the result."""
    made: list[ChangeParts] = []
    seen: list[bool] = []
    init = ChangeParts.__init__
    run_parts = handler_module.HandlerRsdHandoverCheck._run_parts

    def keep(self: ChangeParts, *args: Any) -> None:
        init(self, *args)
        made.append(self)

    def look(*args: Any) -> None:
        seen.append((made[-1].scratch / "staged").is_dir())
        run_parts(*args)

    monkeypatch.setattr(ChangeParts, "__init__", keep)
    monkeypatch.setattr(
        handler_module.HandlerRsdHandoverCheck, "_run_parts", staticmethod(look)
    )
    root = _root(tmp_path, _PREFIX + _SHAPES[0])
    result = _check(root, policy=_policy(_checks(hooks=hooks)))
    return seen, result


def test_todays_readings_unchanged_and_hooks_find_the_staged_tree_at_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, _ = _staged_at_the_start(tmp_path, monkeypatch, ("no-such-hook",))

    assert seen == [True], seen


def test_todays_readings_unchanged_and_no_hooks_make_no_staged_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, _ = _staged_at_the_start(tmp_path, monkeypatch, ())

    assert seen == [False], seen
