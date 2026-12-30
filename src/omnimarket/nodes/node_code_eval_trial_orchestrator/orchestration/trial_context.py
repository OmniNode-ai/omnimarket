# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Prepare a frozen compute-node trial without consulting the held change.

The manifest is private. Only the task and verbatim text reach the prompt.
The negative control is matched in characters and heuristic_chars (the lane
brief estimate), not billed tokens. Actual usage comes from each response.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.scm.handler_scm_local_git import _git
from omnimarket.models.context_pack_orchestrator.model_lane_brief_context import (
    ModelLaneBriefExemplarChoice,
)
from omnimarket.models.model_factor_arm import EnumArmLabel
from omnimarket.models.provider_payload_digest import provider_payload_sha256


@dataclass(frozen=True)
class ContextItem:
    kind: str
    path: str
    revision: str
    sha256: str
    char_count: int
    token_estimate: int


@dataclass(frozen=True)
class PreparedContext:
    task_text: str = field(repr=False)
    writable_globs: tuple[str, ...]
    manifest: tuple[ContextItem, ...]

    @property
    def context_pack_hash(self) -> str:
        """Native trial requests use an empty pack hash for the task-only arm."""
        if len(self.manifest) == 1:
            return ""
        return provider_payload_sha256(asdict(self))


_NODES = "src/omnimarket/nodes"
_PLAN_PATH = Path(__file__).with_name("trial_context.yaml")
_COMPUTE = r"^node_[a-z0-9_]+_compute$"
_GIT_OPTIONS = ("--no-replace-objects", "--no-lazy-fetch")
_PATHS = {
    "contract": r"contract\.yaml",
    "handler": r"handlers/[a-z0-9_]+\.py",
    "fixture": r"tests/test_[a-z0-9_]+\.py",
    "distractor": r"handlers/[a-z0-9_]+\.py",
}


class _Excerpt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    first_line: int = Field(gt=0)
    last_line: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class _Source(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    node: str = Field(pattern=_COMPUTE)
    excerpts: dict[str, _Excerpt]


class _Plan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    length_chars: int = Field(gt=0)
    exemplar_only: _Source | None = None
    distractor: _Source | None = None


def _sources(arm: str, target_node: str) -> tuple[_Plan, _Source]:
    try:
        plan = _Plan.model_validate(
            yaml.safe_load(_PLAN_PATH.read_text(encoding="utf-8"))
        )
    except (OSError, yaml.YAMLError, ValueError):
        raise ValueError("unreadable trial context configuration") from None
    if arm == EnumArmLabel.EXEMPLAR_ONLY:
        source = plan.exemplar_only
        required: tuple[str, ...] = ("contract", "handler", "fixture")
    elif arm == EnumArmLabel.DISTRACTOR:
        source = plan.distractor
        required = ("distractor",)
    else:
        raise ValueError("unsupported trial context")
    if source is None or tuple(source.excerpts) != required:
        raise ValueError("missing or unordered trial excerpts")
    if target_node.startswith(source.node.removesuffix("compute")):
        raise ValueError("target overlaps the context component")
    return plan, source


def _reject_hints(text: str, forbidden: tuple[str, ...]) -> None:
    hints = tuple(
        hint.rsplit("/", 1)[-1]
        if hint.startswith(("src/", "tests/", "contracts/"))
        else hint
        for hint in forbidden
    )
    if any(hint and hint in text for hint in hints):
        raise ValueError("trial input contains forbidden held material")


def verify_trial_payload(
    expected: Mapping[str, object],
    actual: Mapping[str, object],
    *,
    forbidden: tuple[str, ...] = (),
) -> str:
    """Check the complete serialized request, including tool and schema fields."""
    digest = provider_payload_sha256(actual)
    if (
        not expected.get("messages")
        or not expected.get("response_format")
        or digest != provider_payload_sha256(expected)
    ):
        raise ValueError("provider payload differs from the declared request")
    _reject_hints(
        json.dumps(actual, ensure_ascii=False),
        tuple(json.dumps(hint, ensure_ascii=False)[1:-1] for hint in forbidden),
    )
    return digest


def _blob(repo: Path, revision: str, path: str) -> str:
    data = _git(repo, *_GIT_OPTIONS, "cat-file", "blob", f"{revision}:{path}")
    if not data:
        raise ValueError(f"missing trial source at {revision}:{path}")
    return data.decode()


def _validate_contract(text: str, node: str) -> None:
    try:
        contract = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ValueError("unreadable trial contract") from None
    if (
        not isinstance(contract, dict)
        or contract.get("node_type") != "compute"
        or contract.get("name") not in (node, node.removeprefix("node_"))
    ):
        raise ValueError("expected a matching compute-node contract")


def _item(kind: str, path: str, revision: str, text: str) -> ContextItem:
    return ContextItem(
        kind,
        path,
        revision,
        hashlib.sha256(text.encode()).hexdigest(),
        len(text),
        (len(text) + 3) // 4,
    )


def prepare_trial_context(
    repo: Path,
    *,
    base_commit: str,
    task: str,
    target_node: str,
    arm: str,
    forbidden: tuple[str, ...] = (),
) -> PreparedContext:
    """Resolve only predeclared inputs. Missing or suspect content invalidates the arm."""
    if not re.fullmatch("[0-9a-f]{40}", base_commit) or not task.strip():
        raise ValueError("expected an immutable task base and a nonempty specification")
    if not re.fullmatch(_COMPUTE, target_node):
        raise ValueError("expected a compute node name, not a path")
    root = f"{_NODES}/{target_node}"
    _validate_contract(_blob(repo, base_commit, f"{root}/contract.yaml"), target_node)
    scope = (f"{root}/handlers/*.py",)
    _reject_hints("\n".join((task, *scope)), forbidden)
    manifest = [_item("task", "reconstructed-task", base_commit, task)]
    if arm == EnumArmLabel.OFF:
        return PreparedContext(task, scope, tuple(manifest))
    plan, source = _sources(arm, target_node)
    if (
        base_commit == plan.revision
        or _git(
            repo,
            *_GIT_OPTIONS,
            "merge-base",
            "--is-ancestor",
            plan.revision,
            base_commit,
        )
        is None
    ):
        raise ValueError("context source must precede the task base")
    parts = []
    for kind, spec in source.excerpts.items():
        if not re.fullmatch(_PATHS[kind], spec.path):
            raise ValueError("invalid trial source path")
        path = f"{_NODES}/{source.node}/{spec.path}"
        candidate = _blob(repo, plan.revision, path)
        # Slice the candidate directly. No generated excerpt can enter this path.
        choice = ModelLaneBriefExemplarChoice(
            path=path,
            excerpt="".join(
                candidate.splitlines(keepends=True)[
                    spec.first_line - 1 : spec.last_line
                ]
            ),
        )
        entry = _item(kind, choice.path, plan.revision, choice.excerpt)
        if entry.sha256 != spec.sha256:
            raise ValueError(f"{kind} differs from the frozen excerpt")
        if kind == "contract":
            _validate_contract(choice.excerpt, source.node)
        parts.append(choice.excerpt)
        manifest.append(entry)
    supplement = "\n".join(parts)
    if len(supplement) != plan.length_chars:
        raise ValueError("trial supplement has the wrong length")
    _reject_hints(supplement, (*forbidden, target_node))
    return PreparedContext(f"{task}\n\n{supplement}", scope, tuple(manifest))
