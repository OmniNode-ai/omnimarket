# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a merge runs, and every hold of a ticket's merges (OMN-26906, AC5).

A merge runs when every expected workload serves an image that contains it. ``decide_running_build`` was written by a
lab model from the written rule; the cases that judge it were written first.

``HandlerRunningBuildHolds`` asks it for each repository the dev runtime runs, with the commit of every image as the
closer's own reader derives it from that image's labels. A hold from it stands whatever receipt the repository has: an
older passing lab receipt says nothing about what serves now. Any other repository is decided by ``repository_holds``
as before, as are all of them when no workload was observed.
"""

from __future__ import annotations

import re
from functools import partial

from omnimarket.handlers.runtime_proof_close_rules import GitRevisionContainment
from omnimarket.models.closeout_scope_overlay import (
    EnumRunningReceiptSource,
    ModelPrRepository,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_proof import (
    RunningBuildReader,
    repository_holds,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
    ModelImageCommit,
    ModelImageRead,
    ModelRunningBuildDecisionRequest,
    ModelRunningBuildVerdict,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build_holds import (
    ModelRunningBuildHolds,
    ModelRunningBuildHoldsRequest,
)

# The repository whose build the lab receipts are of: the one lab-pass entry the running images speak for.
_PRODUCT = "omnimarket"
_FROM_THE_IMAGE = (
    EnumRunningReceiptSource.RUNTIME_BASE_LABEL,
    EnumRunningReceiptSource.LOCK_PIN,
)


def decide_running_build(
    request: ModelRunningBuildDecisionRequest,
) -> ModelRunningBuildVerdict:
    reasons: list[str] = []

    def add(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    observation = request.observation
    if observation.unread:
        return ModelRunningBuildVerdict(
            running=False, reasons=(f"not read: {observation.unread}",)
        )
    if not observation.workloads:
        return ModelRunningBuildVerdict(
            running=False, reasons=("no expected workload was read",)
        )
    if observation.first_read != observation.second_read:
        add("the set of serving pods changed between two reads")
    for w in observation.workloads:
        d = w.deployment
        if not w.found:
            add(f"{d}: not found")
            continue
        if (
            w.generation_wanted is None
            or w.generation_observed is None
            or w.generation_wanted != w.generation_observed
        ):
            add(f"{d}: the observed generation is not the wanted one")
        no_copy_wanted = w.copies_wanted is None or w.copies_wanted < 1
        if no_copy_wanted:
            add(f"{d}: no copy is wanted")
        else:
            if w.copies_updated != w.copies_wanted or w.copies_ready != w.copies_wanted:
                add(f"{d}: not every wanted copy is updated and ready")
        if any(not pod.current for pod in w.pods):
            add(f"{d}: an old pod still serves")
        if not no_copy_wanted and len(w.pods) != w.copies_wanted:
            add(f"{d}: the serving pods are not the wanted number")
        for c in w.containers:
            if any(c not in pod.images for pod in w.pods):
                add(f"{d}: a pod runs no container {c}")
            images_for_c = {pod.images[c] for pod in w.pods if c in pod.images}
            if len(images_for_c) > 1:
                add(f"{d}: container {c} has more than one image")
        seen_images: list[str] = []
        for c in w.containers:
            for pod in w.pods:
                if c in pod.images and pod.images[c] not in seen_images:
                    seen_images.append(pod.images[c])
        for image in seen_images:
            entry = request.commits.get(image)
            if entry is None:
                add(f"{d}: an image has no full source commit (not read)")
            elif not re.fullmatch(r"[0-9a-f]{40}", entry.commit):
                detail = entry.reason or entry.commit or "not read"
                add(f"{d}: an image has no full source commit ({detail})")
            else:
                answer = request.contains.get(entry.commit)
                if answer is None:
                    add(
                        f"{d}: whether {entry.commit[:12]} contains the merge was not read"
                    )
                elif answer is False:
                    add(f"{d}: {entry.commit[:12]} lacks the merge")
    return ModelRunningBuildVerdict(running=not reasons, reasons=tuple(reasons))


class HandlerRunningBuildDecision:
    """From the typed observation and the containment answers to running or held."""

    def handle(
        self, request: ModelRunningBuildDecisionRequest
    ) -> ModelRunningBuildVerdict:
        return decide_running_build(request)


def _runs_on_dev(entry: ModelPrRepository | None) -> bool:
    if entry is None:
        return False
    if entry.running_receipt is EnumRunningReceiptSource.LAB_PASS:
        return entry.name == _PRODUCT
    return entry.running_receipt in _FROM_THE_IMAGE


def _commit_of(
    request: ModelRunningBuildHoldsRequest, name: str, image: ModelImageRead
) -> ModelImageCommit:
    """The image's source commit for the repository; every platform of it must name the same one."""
    if not image.labels:
        return ModelImageCommit(reason=image.reason or "no labels were read")
    commits: set[str] = set()
    for labels in image.labels:
        reading = RunningBuildReader(
            request.home,
            request.overlay,
            lab_pass=None,
            image_labels=partial(dict, labels),
        ).read()
        named = [r.revision for r in reading.receipts if r.repository == name]
        if not named:
            reason = reading.reasons.get(name, "")
            if name == _PRODUCT:
                reason = "the image names no source commit"
            return ModelImageCommit(reason=reason)
        commits.update(named)
    if len(commits) != 1:
        return ModelImageCommit(reason="the image index carries two commits")
    return ModelImageCommit(commit=commits.pop())


class HandlerRunningBuildHolds:
    """The holds of a ticket: the running workloads' verdict, then the receipts for the rest."""

    def handle(self, request: ModelRunningBuildHoldsRequest) -> ModelRunningBuildHolds:
        by_receipt = repository_holds(request.merges, request.overlay, request.reading)
        observed = request.reading.observation
        if observed is None:
            return ModelRunningBuildHolds(holds=by_receipt)
        entries = {entry.name: entry for entry in request.overlay.pr_repositories}
        running: list[str] = []
        held: set[str] = set()
        for name, (clone, sha) in request.merges.items():
            entry = entries.get(name)
            if not _runs_on_dev(entry):
                continue
            commits = {
                image.image: _commit_of(request, name, image)
                for image in observed.images
            }
            git = GitRevisionContainment(clone)
            verdict = decide_running_build(
                ModelRunningBuildDecisionRequest(
                    observation=observed,
                    commits=commits,
                    contains={
                        found.commit: git.contains(
                            change_sha=sha, revision=found.commit
                        )
                        for found in commits.values()
                        if found.commit
                    },
                )
            )
            if not verdict.running:
                held.add(name)
                running.extend(
                    f"{name}: merge {sha[:12]} is not running: {reason}"
                    for reason in verdict.reasons
                )
        rest = tuple(line for line in by_receipt if line.split(":", 1)[0] not in held)
        return ModelRunningBuildHolds(holds=(*running, *rest))


__all__ = [
    "HandlerRunningBuildDecision",
    "HandlerRunningBuildHolds",
    "decide_running_build",
]
