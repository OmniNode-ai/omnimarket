# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge the shape breaks of one checkout against the committed lists, which only shrink (OMN-27106).

``HandlerShapeRatchet.handle(request) -> verdict``. A break that is not listed fails, a listed break that is gone
fails until its entry is removed, and a list that holds an entry the merge base's copy does not is refused. The
comparison is omnibase_core's ``HandlerFindingBaseline``; an entry is (file, rule id, reported name), counted.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import cast

from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.finding_baseline.model_finding_baseline import (
    ModelFindingBaseline,
)
from omnibase_core.models.finding_baseline.model_finding_baseline_scope import (
    ModelFindingBaselineScope,
)
from omnibase_core.models.finding_baseline.model_source_finding import (
    ModelSourceFinding,
)
from omnibase_core.utils.util_safe_yaml_loader import load_yaml_content_as_model

from omnimarket.nodes.node_shape_ratchet_effect.handlers.shape_breaks import (
    ShapeBreaks,
)
from omnimarket.nodes.node_shape_ratchet_effect.models import (
    EnumShapeRule,
    ModelShapeRatchetList,
    ModelShapeRatchetPolicy,
    ModelShapeRatchetRequest,
    ModelShapeRatchetVerdict,
)
from omnimarket.protocols.protocol_finding_baseline_compare import (
    ProtocolFindingBaselineCompare,
)

_HEADER = (
    "# Shrink-only list of the breaks of one node shape rule that existed when the check was installed (OMN-27106).\n"
    "# One entry per break: the file, the rule id and the name the check reports. Entries are counted.\n"
    "# A break not listed here fails. A listed break that is gone fails until its entry is removed. The list may\n"
    "# not hold an entry the merge base's copy does not. write-lists only ever removes entries from this file.\n"
)


def _hook(rule: EnumShapeRule) -> str:
    return f"node-shape-{rule.value.replace('_', '-')}"


def _read_list(path: Path, rule: EnumShapeRule) -> ModelFindingBaseline | None:
    """The list document, or None when the file is absent; raises on an unreadable one."""
    if not path.is_file():
        return None
    document = load_yaml_content_as_model(
        path.read_text(encoding="utf-8"), ModelFindingBaseline
    )
    if document.hook != _hook(rule):
        raise ValueError(
            f"{path} is the list of {document.hook!r}, not {_hook(rule)!r}"
        )
    return document


class HandlerShapeRatchet:
    """Read the node packages and the lists, judge them, and shrink a list when asked."""

    def __init__(self, container: ModelONEXContainer) -> None:
        # The composition root registers the policy read from the contract and the list comparison.
        self._policy = container.get_service(ModelShapeRatchetPolicy)
        self._baseline = container.get_service(
            cast("type[ProtocolFindingBaselineCompare]", ProtocolFindingBaselineCompare)
        )

    def handle(self, request: ModelShapeRatchetRequest) -> ModelShapeRatchetVerdict:
        policy = self._policy
        root = Path(request.root).resolve()
        breaks = ShapeBreaks(root, policy).scan()
        errors = list(breaks.errors)
        lists: list[ModelShapeRatchetList] = []
        written: list[str] = []
        for rule in EnumShapeRule:
            name = policy.lists[rule]
            path = root / policy.list_dir / name
            findings = breaks.found[rule]
            try:
                current = _read_list(path, rule)
                base = (
                    _read_list(Path(request.base_list_dir) / name, rule)
                    if request.base_list_dir
                    else None
                )
                if request.write_lists and not breaks.errors:
                    current = self._write(path, rule, findings, current)
                    written.append(f"{policy.list_dir}/{name}")
            except (OSError, ValueError, ModelOnexError) as exc:
                errors.append(f"{policy.list_dir}/{name}: {exc}")
                continue
            if current is None:
                errors.append(f"{policy.list_dir}/{name}: the list is missing")
                continue
            lists.append(self._judge(rule, findings, current, base))
        return ModelShapeRatchetVerdict(
            ok=not errors and not any(x.new or x.stale or x.raised for x in lists),
            files_read=breaks.files_read,
            lists=tuple(lists),
            errors=tuple(errors),
            written=tuple(written),
        )

    def _write(
        self,
        path: Path,
        rule: EnumShapeRule,
        findings: list[ModelSourceFinding],
        current: ModelFindingBaseline | None,
    ) -> ModelFindingBaseline:
        """Create a missing list; afterwards only remove the entries whose break is gone."""
        compare = self._baseline
        if current is None:
            document = compare.create(_hook(rule), findings)
        else:
            shrink = compare.shrink(
                findings, current.entries, ModelFindingBaselineScope(dirs=("",))
            )
            document = current.model_copy(update={"entries": shrink.kept})
        _, separator, body = compare.render(document).partition("---\n")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_HEADER + separator + body, encoding="utf-8")
        return document

    def _judge(
        self,
        rule: EnumShapeRule,
        findings: list[ModelSourceFinding],
        current: ModelFindingBaseline,
        base: ModelFindingBaseline | None,
    ) -> ModelShapeRatchetList:
        comparison = self._baseline.compare(
            findings, current.entries, ModelFindingBaselineScope(dirs=("",))
        )
        raised: list[tuple[str, str, str]] = []
        if base is not None:
            raised = sorted(
                (
                    Counter(e.key() for e in current.entries)
                    - Counter(e.key() for e in base.entries)
                ).elements()
            )
        return ModelShapeRatchetList(
            rule=rule,
            found=len(findings),
            listed=len(current.entries),
            new=tuple(f"{f.path}:{f.line}: {f.rule}: {f.text}" for f in comparison.new),
            stale=tuple(f"{e.path}: {e.rule}: {e.text}" for e in comparison.stale),
            raised=tuple(f"{path}: {code}: {text}" for path, code, text in raised),
        )


__all__ = ["HandlerShapeRatchet"]
