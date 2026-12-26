# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuses a node added in a pull request whose overlay is not on overlays main (OMN-26490).

A node merged while the overlays repository held no document for it, and the dev runtime refused the node at its first tick.
Nothing ordered the overlays change before the code, so this check asks at merge time what the runtime asks at run time:
is ``<overlays root>/<overlay id>/overlay.yaml`` there?

Detection (the rule and its blind spots are stated in the pull request that adds it):

- a contract with a top-level ``overlay:`` block requires an overlay, named by ``overlay.node`` (else the directory name);
- a node directory holding ``overlay.example.yaml`` (the shape every node that reads an overlay ships) requires one named by
  the directory;
- ``overlay.required: false`` in the contract declares the overlay optional and the node is not judged;
- (OMN-23963) a node with an example file whose every top-level setting is a contract default (``overlay.defaults``, a mapping
  keyed by setting) or a settings store reference (``overlay.store_refs``, a list of setting names) needs no overlay file: settings
  go in overlay files only to bootstrap or as default contract parameters, the rest lives in the store. One setting with neither keeps
  the requirement, and an example that cannot be read as a mapping of settings keeps it too.

What it reads (OMN-26490): overlays main (the bootstrap source) and, when a host names one, the host's snapshot of the settings
store: ``<root>/<overlay id>/overlay.yaml`` with its stamp, the layout ``node_overlay_store_read_effect`` writes and the runtime
reads, verified against the stamp. An overlay present in either satisfies the requirement. What it does not read: the store itself
(a broker or a database). A hosted CI runner holds no store snapshot, so there the check judges overlays main and the pull request
body only, and every refusal says the store was not read.

The same ``missing_overlays`` computes the backlog list (every node now in the tree) and the verdict on the added nodes, so
there is one implementation and two callers. The escape hatch is a merged overlays pull request named in the pull request
body that added the document, verified against the history of the overlays checkout.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import yaml

from omnimarket.handlers.node_overlay_reader import (
    OVERLAY_FILE_NAME,
)
from omnimarket.handlers.overlay_store.snapshot_root import (
    FileOverlaySnapshot,
    OverlaySnapshotError,
)
from omnimarket.models.overlay_store.model_overlay_store import overlay_id_covered
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_git_overlay_history import (
    NODES_DIR,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.models.model_overlay_required_check import (
    ModelGainedOverlayRead,
    ModelOverlayRequiredCommand,
    ModelOverlayRequiredFinding,
    ModelOverlayRequiredResult,
    ModelOverlayRequirement,
)

EXAMPLE_FILE_NAME = "overlay.example.yaml"
SETTER_NODE = "node_overlay_setting_set_effect"
UNOWNED = "unowned"
_OVERLAYS_PR = re.compile(
    r"(?:\bOmniNode-ai/overlays#|(?<![\w/-])overlays#|github\.com/OmniNode-ai/overlays/pull/)(\d+)"
)
_TICKET = re.compile(r"\bOMN-\d+\b")


class OverlayContractUnreadableError(ValueError):
    """A node's contract cannot be read, so what it requires cannot be judged."""


def overlay_requirement(node_dir: Path) -> ModelOverlayRequirement | None:
    """What overlay the node requires, or ``None`` when nothing in the directory shows it reads one."""
    block: dict[object, object] | None = None
    contract = node_dir / "contract.yaml"
    if contract.is_file():
        try:
            raw = yaml.safe_load(contract.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise OverlayContractUnreadableError(
                f"{contract} is unreadable ({type(exc).__name__})"
            ) from None
        if isinstance(raw, dict) and isinstance(raw.get("overlay"), dict):
            block = raw["overlay"]
    example = node_dir / EXAMPLE_FILE_NAME
    has_example = example.is_file()
    if block is None and not has_example:
        return None
    named = (block or {}).get("node")
    uncovered = _uncovered_settings(example, block) if has_example else ()
    covered = has_example and block is not None and _covers_example(example, block)
    return ModelOverlayRequirement(
        node=node_dir.name,
        overlay_id=named if isinstance(named, str) and named else node_dir.name,
        required=(block or {}).get("required") is not False and not covered,
        source="contract_block" if block is not None else "example_file",
        uncovered_settings=uncovered,
    )


def _example_settings(example: Path) -> tuple[str, ...] | None:
    """The top-level setting names of the example file, or ``None`` when it is not a non-empty mapping."""
    try:
        raw = yaml.safe_load(example.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(raw, dict) or not raw:
        return None
    return tuple(str(key) for key in raw)


def _declared_settings(block: dict[object, object] | None) -> frozenset[str]:
    """Settings the contract answers for: the keys of ``overlay.defaults`` and the names in ``overlay.store_refs``."""
    declared: set[str] = set()
    defaults = (block or {}).get("defaults")
    if isinstance(defaults, dict):
        declared.update(str(key) for key in defaults)
    refs = (block or {}).get("store_refs")
    if isinstance(refs, list):
        declared.update(ref for ref in refs if isinstance(ref, str) and ref)
    return frozenset(declared)


def _uncovered_settings(
    example: Path, block: dict[object, object] | None
) -> tuple[str, ...]:
    settings = _example_settings(example)
    if settings is None:
        return ()
    declared = _declared_settings(block)
    return tuple(name for name in settings if name not in declared)


def _covers_example(example: Path, block: dict[object, object]) -> bool:
    """True only when the example is a readable mapping of settings and the contract answers for every one."""
    return _example_settings(example) is not None and not _uncovered_settings(
        example, block
    )


def overlay_path(overlays_root: Path, overlay_id: str) -> Path:
    return overlays_root / overlay_id / OVERLAY_FILE_NAME


def _overlay_present(overlays_root: Path, overlay_id: str) -> bool:
    return overlay_path(overlays_root, overlay_id).is_file()


def _store_holds(store_snapshot_root: Path | None, overlay_id: str) -> bool:
    """True when the store snapshot holds the overlay and the file matches its stamp; an unnamed snapshot holds nothing."""
    if store_snapshot_root is None:
        return False
    try:
        FileOverlaySnapshot(store_snapshot_root).read_stamp(overlay_id)
    except OverlaySnapshotError:
        return False
    return True


def store_reading(store_snapshot_root: str | None) -> str:
    """What the verdict says of the settings store: which snapshot was read, or that none was."""
    if store_snapshot_root is None:
        return (
            "the settings store was not read (no snapshot root was named, as on a hosted runner), so only overlays main "
            "and the pull request body were judged"
        )
    return f"the settings store snapshot at {store_snapshot_root} was read and does not hold it"


def nodes_requiring_overlay(repo_root: Path, nodes: tuple[str, ...]) -> tuple[str, ...]:
    """The ``nodes`` whose own directory shows a required overlay; a node that reads none needs no overlay repo to be judged."""
    nodes_dir = repo_root / NODES_DIR
    return tuple(
        name
        for name in nodes
        if (requirement := overlay_requirement(nodes_dir / name)) is not None
        and requirement.required
    )


def missing_overlays(
    repo_root: Path,
    overlays_root: Path,
    nodes: tuple[str, ...] | None = None,
    store_snapshot_root: Path | None = None,
) -> tuple[ModelOverlayRequirement, ...]:
    """The nodes (all of them, or ``nodes``) that require an overlay neither overlays main nor the store snapshot holds."""
    nodes_dir = repo_root / NODES_DIR
    names = (
        nodes
        if nodes is not None
        else tuple(
            sorted(
                p.name
                for p in nodes_dir.iterdir()
                if p.is_dir() and p.name.startswith("node_")
            )
        )
    )
    missing: list[ModelOverlayRequirement] = []
    for name in names:
        requirement = overlay_requirement(nodes_dir / name)
        if (
            requirement is not None
            and requirement.required
            and not _overlay_present(overlays_root, requirement.overlay_id)
            and not _store_holds(store_snapshot_root, requirement.overlay_id)
        ):
            missing.append(requirement)
    return tuple(missing)


def consumes_topics(node_dir: Path) -> bool:
    """True when the node's contract subscribes to a topic: a runtime hosts it, in a pod that reads the settings store."""
    contract = node_dir / "contract.yaml"
    if not contract.is_file():
        return False
    try:
        raw = yaml.safe_load(contract.read_text(encoding="utf-8"))
    except (UnicodeError, yaml.YAMLError) as exc:
        raise OverlayContractUnreadableError(
            f"{contract} is unreadable ({type(exc).__name__})"
        ) from None
    bus = raw.get("event_bus") if isinstance(raw, dict) else None
    return isinstance(bus, dict) and bool(bus.get("subscribe_topics"))


def settable_declarations(repo_root: Path) -> tuple[tuple[str, bool], ...]:
    """Each (overlay id, is a family prefix) the settings setter of this tree declares; only these can be written to the store."""
    contract = repo_root / NODES_DIR / SETTER_NODE / "contract.yaml"
    raw = yaml.safe_load(contract.read_text(encoding="utf-8"))
    rows = raw.get("settable_settings") if isinstance(raw, dict) else None
    return tuple(
        (str(row["overlay_id"]), bool(row.get("family")))
        for row in rows or ()
        if isinstance(row, dict)
    )


def unsettable_reads(
    repo_root: Path, gained: tuple[ModelGainedOverlayRead, ...]
) -> tuple[ModelOverlayRequiredFinding, ...]:
    """One finding per gained read of a required overlay that no declared setting can write (OMN-28242).

    A file on the overlay repository's main branch does not satisfy this one: a pod that starts reading another node's overlay holds no such file, so the
    store is its source, and an overlay the setter does not declare can never be there.
    """
    if not gained:
        return ()
    settable = settable_declarations(repo_root)
    findings: list[ModelOverlayRequiredFinding] = []
    for read in gained:
        requirement = overlay_requirement(repo_root / NODES_DIR / read.reads)
        if (
            requirement is None
            or not requirement.required
            or any(
                overlay_id_covered(declared, family, requirement.overlay_id)
                for declared, family in settable
            )
        ):
            continue
        findings.append(
            ModelOverlayRequiredFinding(
                node=read.node,
                overlay_id=requirement.overlay_id,
                looked_for=f"{SETTER_NODE} settable_settings",
                detail=(
                    f"{requirement.overlay_id}: {read.node} starts reading this overlay and consumes a topic, so it runs in a "
                    f"pod that reads the settings store; {SETTER_NODE} declares no settable_settings row for it, so no record "
                    "can be written. Declare the row, and set the record on the lab before the roll "
                    f"(onex settings set {requirement.overlay_id} <key> <json>); this check does not read the store"
                ),
            )
        )
    return tuple(findings)


def named_overlay_prs(body: str) -> tuple[int, ...]:
    """The overlays pull request numbers a body names: ``overlays#n``, ``OmniNode-ai/overlays#n`` or the pull request URL."""
    return tuple(int(n) for n in _OVERLAYS_PR.findall(body))


def owner_of(node_dir: Path, first_commit_subject: Callable[[str], str]) -> str:
    """The contract's ``owner``, else ``unowned`` with the ticket in the subject of the commit that added the node."""
    contract = node_dir / "contract.yaml"
    try:
        raw = yaml.safe_load(contract.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        raw = None
    owner = raw.get("owner") if isinstance(raw, dict) else None
    if isinstance(owner, str) and owner.strip():
        return owner.strip()
    match = _TICKET.search(first_commit_subject(node_dir.name))
    return f"{UNOWNED} ({match.group(0)})" if match else UNOWNED


def _uncovered_phrase(requirement: ModelOverlayRequirement) -> str:
    if not requirement.uncovered_settings:
        return ""
    return (
        "settings with neither a contract default (overlay.defaults) nor a store reference (overlay.store_refs): "
        + ", ".join(requirement.uncovered_settings)
        + "; "
    )


class HandlerOverlayRequiredCheck:
    """Judges the nodes a pull request adds, and the other nodes' documents its consumer nodes start reading."""

    def __init__(
        self,
        *,
        merged_pr_adds: Callable[[Path, int, str], bool],
        open_pair_refusal: Callable[[Path, str, int, str, str], str | None]
        | None = None,
    ) -> None:
        """``merged_pr_adds(checkout, pr, overlay_id)`` says whether a merged overlay-repo pull request added the document.

        ``open_pair_refusal(checkout, documents_dir, pr, overlay_id, head_sha)`` (OMN-24052) says why an open overlay-repo pull request does not
        satisfy the requirement, or ``None`` when it does; unset, the paired route is off.
        """
        self._merged_pr_adds = merged_pr_adds
        self._open_pair_refusal = open_pair_refusal

    def _pair_verdict(
        self, command: ModelOverlayRequiredCommand, overlay_id: str
    ) -> tuple[str | None, list[str]]:
        """``(paired line, refusal reasons)``: the line when a named open pull request satisfies the requirement."""
        if (
            self._open_pair_refusal is None
            or command.overlays_checkout is None
            or command.pair_head_sha is None
        ):
            return None, []
        checkout = Path(command.overlays_checkout)
        try:
            documents_dir = (
                Path(command.overlays_root).resolve().relative_to(checkout.resolve())
            ).as_posix()
        except ValueError:
            return None, ["the documents root is not inside the checkout"]
        reasons: list[str] = []
        for pr in named_overlay_prs(command.pr_body):
            reason = self._open_pair_refusal(
                checkout, documents_dir, pr, overlay_id, command.pair_head_sha
            )
            if reason is None:
                return f"overlay-repo PR {pr}", []
            reasons.append(reason)
        return None, reasons

    def _named_pr_adds(
        self, command: ModelOverlayRequiredCommand, overlay_id: str
    ) -> bool:
        if command.overlays_checkout is None:
            return False
        checkout = Path(command.overlays_checkout)
        return any(
            self._merged_pr_adds(checkout, pr, overlay_id)
            for pr in named_overlay_prs(command.pr_body)
        )

    def handle(
        self, command: ModelOverlayRequiredCommand
    ) -> ModelOverlayRequiredResult:
        overlays_root = Path(command.overlays_root)
        findings: list[ModelOverlayRequiredFinding] = []
        try:
            missing = missing_overlays(
                Path(command.repo_root),
                overlays_root,
                command.nodes,
                Path(command.store_snapshot_root)
                if command.store_snapshot_root
                else None,
            )
        except OverlayContractUnreadableError as exc:
            findings.append(
                ModelOverlayRequiredFinding(
                    node="contract",
                    overlay_id="",
                    looked_for="",
                    detail=f"{exc}: what the node requires cannot be judged",
                )
            )
            missing = ()
        findings.extend(unsettable_reads(Path(command.repo_root), command.gained_reads))
        paired: list[str] = []
        for requirement in missing:
            if self._named_pr_adds(command, requirement.overlay_id):
                continue
            pair, pair_reasons = self._pair_verdict(command, requirement.overlay_id)
            if pair is not None:
                paired.append(f"paired {requirement.node} with {pair}")
                continue
            looked_for = overlay_path(overlays_root, requirement.overlay_id)
            findings.append(
                ModelOverlayRequiredFinding(
                    node=requirement.node,
                    overlay_id=requirement.overlay_id,
                    looked_for=str(looked_for),
                    detail=(
                        f"{requirement.node} requires the overlay {requirement.overlay_id} (detected from its "
                        f"{requirement.source}) and overlays main has no {looked_for}; "
                        f"{_uncovered_phrase(requirement)}"
                        f"{store_reading(command.store_snapshot_root)}. Either merge the overlay "
                        f"first, or name the merged overlays pull request that adds it in the pull request body "
                        f"(a merged overlays pull request, as overlays#<number>)."
                        f" Or pair it with an open overlay-repo pull request that pins it at this head."
                        + "".join(f" Pair refused: {r}." for r in pair_reasons)
                    ),
                )
            )
        return ModelOverlayRequiredResult(
            ok=not findings,
            judged=command.nodes,
            findings=tuple(findings),
            paired=tuple(paired),
        )
