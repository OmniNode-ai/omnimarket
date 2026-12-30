# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Frozen coding exercises. Only base material crosses the inference boundary.

The task statements are reconstructions of requirements. They are not copies of
the historical Linear bodies. Selection uses the base node and its operations,
never the set of files the answer touched. Checks and answers stay scorer-side.
"""

from __future__ import annotations

import ast
import difflib
import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from omnimarket.handlers.scm.handler_scm_local_git import _git
from omnimarket.models.eval_suite_census.committed_suite import load_committed_suite
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_case_score import (
    TrialVerdict,
    judge,
    reviewed_edit,
)


@dataclass(frozen=True)
class _Exercise:
    node: str
    merge: str
    acceptance: str
    task: str
    tests: int
    operations: tuple[str, ...] = ()


_EXERCISES = {
    "OMN-22703": _Exercise(
        "node_floor_emission_compute",
        "4204fb332cb89dffd86b3dcbba9017a7e44e02f1",
        "AC2",
        "In the floor emission report, a piece's latest successful event is "
        "within its freshness bound up to and including that piece's configured "
        "reading interval. In one report a two-hour-old success can be fresh "
        "for a daily piece and stale for a piece read every fifteen minutes. "
        "Preserve the independent error bound and report age.",
        21,
    ),
    "OMN-22749": _Exercise(
        "node_silent_failure_alarm_compute",
        "7243f015dbf21fc6310c3ce45f65f0a5c92c4be0",
        "AC1",
        "The quiet-host alarm's remediation must distinguish a stopped drainer "
        "from one that is active but cannot publish because the broker refused "
        "the login. Mention the topic reported as not authorized because of a "
        "missing WRITE grant. Keep the installer advice for the stopped case "
        "and carry the same remedy in the alert and friction row.",
        43,
        ("decide_quiet_host", "decide_drainer_dead"),
    ),
    "OMN-23489": _Exercise(
        "node_floor_fill_candidates_compute",
        "4b6f89b58b8f691ec1db9ce94fc7bf08e4994e8a",
        "AC1",
        "A floor record can contain an item in the integrating state. Mark it "
        "not ready with the cause integrating, just as a done item is not ready "
        "with the cause done. Preserve other candidates and stopped lanes. "
        "Unknown states must still reject the record.",
        4,
    ),
}


def _unique_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("duplicate field")
    return result


def _read(repo: Path, *args: str) -> str:
    data = _git(repo, "--no-replace-objects", "--no-lazy-fetch", *args)
    if data is None:
        raise ValueError("missing historical source")
    return data.decode()


def _sources(repo: Path, base: str, case: _Exercise) -> tuple[tuple[str, str], ...]:
    root = f"src/omnimarket/nodes/{case.node}"
    contract = yaml.safe_load(_read(repo, "show", f"{base}:{root}/contract.yaml"))
    if contract["node_type"] != "compute":
        raise ValueError("incompatible task")
    paths = _read(
        repo, "ls-tree", "--name-only", f"{base}:{root}/handlers"
    ).splitlines()
    if case.operations:
        by_op = {
            entry["operation"]: entry["handler"]["module"].split(".")[-1] + ".py"
            for entry in contract["handler_routing"]["handlers"]
        }
        paths = [by_op[op] for op in case.operations if by_op[op] in paths]
        if len(paths) != len(case.operations):
            raise ValueError("missing task operation")
    return tuple(
        (path, _read(repo, "show", f"{base}:{path}"))
        for name in paths
        if name.endswith(".py")
        for path in [f"{root}/handlers/{name}"]
    )


def _input_types(repo: Path, base: str) -> str:
    """The parent declares the piece schedule on an external input model."""
    src = _read(
        repo, "show", f"{base}:src/omnimarket/models/floor_17a/model_floor_17a.py"
    )
    return "\n".join(
        ast.get_source_segment(src, cls) or ""
        for cls in ast.parse(src).body
        if isinstance(cls, ast.ClassDef)
        and cls.name in {"ModelPieceDef", "ModelFloorReceiptInput"}
    )


@dataclass(frozen=True)
class TrialCase:
    ticket: str
    criterion: str
    base_commit: str
    target_node: str
    task: str
    writable_globs: tuple[str, ...]
    source_files: tuple[tuple[str, str], ...] = field(repr=False)
    forbidden: tuple[str, ...] = field(repr=False)
    _repo: Path = field(repr=False)
    _sources: tuple[tuple[str, str], ...] = field(repr=False)
    item_id: str = field(repr=False)
    check_file: str = field(repr=False)

    def fixture_reply(self, passed: bool, label: str) -> str:
        """Make a synthetic single edit or a no-op, distinguishable by its note."""
        merge = _EXERCISES[self.ticket].merge
        for path, source in self._sources:
            accepted = _read(self._repo, "show", f"{merge}:{path}")
            if source == accepted:
                continue
            before, after = source.splitlines(True), accepted.splitlines(True)
            [(_, i, j, m, n)] = [
                op
                for op in difflib.SequenceMatcher(None, before, after).get_opcodes()
                if op[0] != "equal"
            ]
            old = "".join(before[i:j])
            return json.dumps(
                {
                    "old": old,
                    "new": "".join(after[m:n]) if passed else old,
                    "note": label,
                }
            )
        raise ValueError("no historical control")

    def _edit(self, reply: str) -> tuple[str, str, str]:
        if len(reply) > 16_384:
            raise ValueError("oversize reply")
        body = json.loads(reply, object_pairs_hook=_unique_fields)
        if (
            not isinstance(body, dict)
            or body.keys() != {"old", "new", "note"}
            or not all(isinstance(v, str) for v in body.values())
        ):
            raise ValueError("invalid edit")
        old, new = body["old"], body["new"]
        if not old:
            raise ValueError("empty anchor")
        [(path, source)] = [(p, s) for p, s in self._sources if old in s]
        if source.find(old) != source.rfind(old):
            raise ValueError("ambiguous edit")
        change = source.replace(old, new, 1)
        if not reviewed_edit(source, change):
            raise PermissionError("unsupported edit")
        return path, source, change

    def diff(self, reply: str) -> str:
        """The native artifact. Never return an unreviewed diff for execution."""
        try:
            path, source, change = self._edit(reply)
        except (ValueError, SyntaxError, RecursionError, PermissionError):
            return ""
        return "".join(
            difflib.unified_diff(
                source.splitlines(True),
                change.splitlines(True),
                f"a/{path}",
                f"b/{path}",
            )
        )

    def score(self, reply: str) -> TrialVerdict:
        try:
            path, _, change = self._edit(reply)
        except (ValueError, SyntaxError, RecursionError):
            return TrialVerdict(False, "invalid_reply", 0, 0)
        except PermissionError:
            return TrialVerdict(False, "unsupported_edit", 0, 0)
        exercise = _EXERCISES[self.ticket]
        # AC1 of the alarm names its own test file. Its sibling deployment checks
        # require a live host. Only the freshness criterion binds the whole directory.
        target = (
            str(Path(self.check_file).parent)
            if self.ticket == "OMN-22703"
            else self.check_file
        )
        return judge(
            self._repo,
            self.base_commit,
            exercise.merge,
            path,
            change,
            check=self.check_file,
            target=target,
            expected=exercise.tests,
        )


def historical_case(repo: Path, ticket: str = "OMN-22703") -> TrialCase:
    """Bind the versioned criterion to the committed census and verified parent."""
    exercise = _EXERCISES[ticket]
    [record] = [
        task
        for task in load_committed_suite().tasks
        if task.repository == "omnimarket"
        and task.contract_id == ticket
        and task.merge_commit == exercise.merge
    ]
    base = record.base_commit
    if _read(repo, "rev-parse", f"{exercise.merge}^1").strip() != base:
        raise ValueError("historical parent mismatch")
    sources = _sources(repo, base, exercise)
    visible = tuple((f"source-{i}", text) for i, (_, text) in enumerate(sources, 1))
    if ticket == "OMN-22703":
        visible += (("input types (read only)", _input_types(repo, base)),)
    check = record.check_files[0]
    return TrialCase(
        ticket=ticket,
        criterion=f"{ticket}/{exercise.acceptance}@{exercise.merge}",
        base_commit=base,
        target_node=exercise.node,
        task=exercise.task,
        writable_globs=(f"src/omnimarket/nodes/{exercise.node}/handlers/*.py",),
        source_files=visible,
        forbidden=(
            exercise.merge,
            *record.held_paths,
            *record.check_files,
            *(c.item_id for c in record.checks),
        ),
        _repo=repo,
        _sources=sources,
        item_id=record.checks[0].item_id,
        check_file=check,
    )
