# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The person's rule for which models may get a task: where it is kept, read and changed
(OMN-21267, OMN-26620 AC220).

What the rule means for one model is in ``delegation_model_scope``, which needs the
routing. Here is only the record, so that whoever just asks whether there is a rule, such
as the onex TUI or a command for OmniNode Cloud, does not wait for it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final, Literal, cast, get_args

from omnimarket.inference.local_byok_credential_adapter import local_model_tests_path

__all__ = [
    "MODEL_SCOPE_RULES",
    "SCOPE_RECORD",
    "ModelScopeRule",
    "clear_model_scope",
    "keep_to_own_models",
    "model_scope_path",
    "only_own_models",
    "read_model_scope",
    "write_model_scope",
]

ModelScopeRule = Literal["local", "free"]
MODEL_SCOPE_RULES: Final[tuple[str, ...]] = get_args(ModelScopeRule)
SCOPE_RECORD: Final = "delegation_model_scope.json"


def model_scope_path(db_path: Path | None = None) -> Path:
    """Where the rule is recorded: beside the model tests."""
    return local_model_tests_path(db_path).with_name(SCOPE_RECORD)


def _record(name: str, db_path: Path | None = None) -> ModelScopeRule | None:
    try:
        recorded = json.loads(model_scope_path(db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rule = recorded.get(name) if isinstance(recorded, dict) else None
    return cast(ModelScopeRule, rule) if rule in MODEL_SCOPE_RULES else None


def read_model_scope(*, db_path: Path | None = None) -> ModelScopeRule | None:
    """The rule in force, or ``None`` when none is set or the record is unreadable."""
    return _record("only", db_path)


def only_own_models() -> bool:
    """Whether every task has to stay on models that the person runs: then OmniNode Cloud
    gets none either."""
    return read_model_scope() == "local"


def write_model_scope(
    rule: ModelScopeRule, *, before: ModelScopeRule | None = None
) -> None:
    """Record ``rule``; it replaces any rule already set. ``before`` is kept beside it."""
    if rule not in MODEL_SCOPE_RULES:
        raise ValueError(f"unknown model rule {rule!r}; one of {MODEL_SCOPE_RULES}")
    path = model_scope_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    record = {"only": rule} if before is None else {"only": rule, "before": before}
    tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    tmp.replace(path)


def clear_model_scope() -> None:
    """Remove the rule; delegation routes as it did without one."""
    model_scope_path().unlink(missing_ok=True)


def keep_to_own_models(on: bool) -> None:
    """The one switch of /privacy. Off brings back a rule for free models only that was in
    force before: without it, models that cost money would get tasks again."""
    if on:
        if (rule := read_model_scope()) != "local":
            write_model_scope("local", before=rule)
    elif before := _record("before"):
        write_model_scope(before)
    else:
        clear_model_scope()
