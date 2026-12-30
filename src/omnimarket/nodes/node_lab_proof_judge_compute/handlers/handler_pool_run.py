# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPoolRun: read the pool driver's clone and probe text, then judge changed-path-live.

Definition-B compute: ``handle(request: ModelPoolRunRequest) -> ModelChangedPathLiveResult``. The pull request under proof
and the paths it changes are the clone phase's ``pr-subject`` and ``pr-changed`` lines; a run that names no single pull
request has no changed-path check. The rule itself is HandlerChangedPathLive's.

A request that carries the run's focused tests also records the substitute receipt a declared node lacks, when the node's
contract says its focused tests are the proof (``focused_tests``) and the run ran a test of that node and passed. Anything
else records nothing and the judge's refusal stands, with the reason in the notes.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_changed_path_live import (
    HandlerChangedPathLive,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_judge_verdict import (
    EnumJudgeVerdict,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_changed_path_live import (
    ModelChangedPathLiveRequest,
    ModelChangedPathLiveResult,
    ModelMatchedEntry,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_pool_run import (
    ModelPoolFocusedRun,
    ModelPoolRunRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_substitute_receipt import (
    ModelSubstituteReceipt,
)
from omnimarket.nodes.node_lab_proof_judge_compute.protocols import (
    ProtocolReceiptStore,
)

_SUBJECT = re.compile(r"^pr-subject (\S+)#(\d+) head=([0-9a-f]{40}) ", re.M)
_CHANGED = re.compile(r"^pr-changed (\S+)#(\d+) (\S.*)$", re.M)
_TESTS_HEADER = re.compile(r"^== (\S+) at (\S+).*$", re.M)
_FOCUSED_EXIT = re.compile(
    r"^(?P<repo>\S+) focused rc=(?P<rc>\d+) (?P<at>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)$",
    re.M,
)
_PASSED = re.compile(r"\b[1-9]\d* passed\b")
_NOT_PASSED = re.compile(r"\b[1-9]\d* (?:skipped|xfailed|deselected)\b")


def _test_files(run: ModelPoolFocusedRun, bare: str) -> tuple[str, ...]:
    """The paths of ``bare`` the tests phase was handed."""
    return tuple(
        path
        for repo, _, path in (spec.partition(":") for spec in run.test_files)
        if repo == bare and path
    )


def _tests_the_node(path: str, node: str) -> bool:
    """A whole test file under a ``tests/`` directory named after the node; a single test id is not the file."""
    *directories, name = path.split("/")
    return (
        directories[:1] == ["tests"]
        and node in directories
        and name.startswith("test_")
        and name.endswith(".py")
    )


def _passed_at(
    run: ModelPoolFocusedRun, bare: str, head: str, *, only_node_tests: bool
) -> str:
    """Return the focused exit time only for a pass attributable to this node at the PR head."""
    exits = [m for m in _FOCUSED_EXIT.finditer(run.tests) if m.group("repo") == bare]
    if len(exits) != 1:
        raise ValueError("the run has no single focused-tests exit line")
    if exits[0].group("rc") != "0":
        raise ValueError("the focused tests did not exit 0")
    before = run.tests[: exits[0].start()]
    headers = list(_TESTS_HEADER.finditer(before))
    if not headers or headers[-1].groups() != (bare, head):
        raise ValueError(
            "the focused tests header does not match the repository and pull request head"
        )
    output = before[headers[-1].end() :]
    if not _PASSED.search(output):
        raise ValueError("the focused tests report no passed test")
    # The pool prints one summary per repository. All passes could belong to the other files.
    if not only_node_tests and _NOT_PASSED.search(output):
        raise ValueError(
            "the mixed run skipped, xfailed or deselected tests and cannot attribute a pass to the node"
        )
    return exits[0].group("at")


def _receipt(
    run: ModelPoolFocusedRun,
    entry: ModelMatchedEntry,
    repo: str,
    bare: str,
    head: str,
) -> ModelSubstituteReceipt:
    """The node's receipt from this run; ValueError with the reason when the run does not prove the node."""
    if not entry.focused_tests:
        raise ValueError("its declaration does not say its focused tests are the proof")
    if run.host_class not in entry.host_classes:
        raise ValueError(
            f"the run's host class {run.host_class} is not one the declaration accepts"
        )
    paths = _test_files(run, bare)
    node_files = tuple(path for path in paths if _tests_the_node(path, entry.node))
    if not node_files:
        raise ValueError("the run ran no test of the node")
    finished_at = _passed_at(run, bare, head, only_node_tests=node_files == paths)
    return ModelSubstituteReceipt.model_validate(
        {
            "receipt_id": f"{entry.node}-{head[:12]}-{run.host}-focused",
            "repo": repo,
            "node": entry.node,
            "head": head,
            "host": run.host,
            "host_class": run.host_class,
            "command": f"uv run --frozen pytest {' '.join(paths)} -q -rf -p no:cacheprovider",
            "exit_code": 0,
            "finished_at": finished_at,
            "log_path": run.log_path,
        }
    )


class HandlerPoolRun:
    """Judge changed-path-live from the pool driver's phase text: no clock, and no I/O but the injected receipt store."""

    def __init__(
        self, judge: HandlerChangedPathLive, store: ProtocolReceiptStore
    ) -> None:
        self._judge = judge
        self._store = store

    def handle(self, request: ModelPoolRunRequest) -> ModelChangedPathLiveResult:
        """Answer for the one pull request the clone phase names; NO_CHECK for any other run."""
        subjects = _SUBJECT.findall(request.clone)
        if len(subjects) != 1:
            return ModelChangedPathLiveResult(
                verdict=EnumJudgeVerdict.NO_CHECK,
                ok=False,
                evidence=f"the clone phase names {len(subjects)} pull requests, not one",
            )
        bare, number, head = subjects[0]
        repo = self._judge.qualify(bare)
        paths = tuple(
            path.strip()
            for r, n, path in _CHANGED.findall(request.clone)
            if (r, n) == (bare, number)
        )
        if not paths:
            return ModelChangedPathLiveResult(
                verdict=EnumJudgeVerdict.NO_CHECK,
                ok=False,
                evidence="the clone phase printed no changed path for the pull request",
            )
        judged = ModelChangedPathLiveRequest(
            repo=repo,
            pr_number=int(number),
            head=head,
            changed_paths=paths,
            probe=request.probe,
            substitute_receipts=self._store.read_for_head(repo, head),
        )
        result = self._judge.handle(judged)
        if request.focused_run is None or not result.missing_proof_nodes:
            return result
        return self._judge_with_focused_tests(request.focused_run, bare, judged, result)

    def _judge_with_focused_tests(
        self,
        run: ModelPoolFocusedRun,
        bare: str,
        judged: ModelChangedPathLiveRequest,
        refused: ModelChangedPathLiveResult,
    ) -> ModelChangedPathLiveResult:
        """Record a receipt for each node still unproven that this run's focused tests prove, then judge again."""
        built: list[ModelSubstituteReceipt] = []
        notes: list[str] = []
        for entry in refused.matched_entries:
            if entry.node not in refused.missing_proof_nodes:
                continue
            try:
                built.append(_receipt(run, entry, judged.repo, bare, judged.head))
            except ValueError as exc:
                notes.append(
                    f"focused tests give no substitute proof for {entry.node}: {exc}"
                )
        for receipt in built:
            self._store.write(receipt)
        result = refused
        if built:
            receipts = (*judged.substitute_receipts, *built)
            result = self._judge.handle(
                judged.model_copy(update={"substitute_receipts": receipts})
            )
        return result.model_copy(update={"notes": (*result.notes, *notes)})
