# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Split a code job by node kind, then by named function, up to a part limit (OMN-28244). Pure.

One part holds names of one node kind and one module. Within them, names are packed in declared order while the part's
expected answer stays within the limit; a name larger than the limit is a part of its own. A part carries the
requirements of its own names, and the signature and requirement of each direct neighbour.
"""

from __future__ import annotations

from omnimarket.models.model_code_job import (
    EnumCodeNodeKind,
    ModelCodeInterface,
    ModelCodeName,
)
from omnimarket.models.model_delegation_split_recombine import (
    EnumDelegationSizeBand,
    ModelDelegationSplitRequest,
    ModelDelegationSplitResult,
    ModelDelegationSplitSuccess,
    ModelDelegationSplitUnit,
    ModelNotDecomposable,
)


def _groups(
    interface: ModelCodeInterface, sizes: dict[str, int], limit: int
) -> list[list[ModelCodeName]]:
    """Declared names grouped by node kind and module, then packed up to ``limit``."""
    parts: list[list[ModelCodeName]] = []
    for kind in EnumCodeNodeKind:
        of_kind = [item for item in interface.names if item.node_kind is kind]
        for path in dict.fromkeys(item.path for item in of_kind):
            held = 0
            part: list[ModelCodeName] = []
            for item in (item for item in of_kind if item.path == path):
                if part and held + sizes[item.name] > limit:
                    parts.append(part)
                    held, part = 0, []
                part.append(item)
                held += sizes[item.name]
            parts.append(part)
    return parts


def _neighbours(
    interface: ModelCodeInterface, part: list[ModelCodeName]
) -> tuple[ModelCodeName, ...]:
    """The names a part calls or is called by, outside the part."""
    own = {item.name for item in part}
    called = {name for item in part for name in item.calls}
    return tuple(
        item
        for item in interface.names
        if item.name not in own and (item.name in called or own & set(item.calls))
    )


def _source(
    interface: ModelCodeInterface,
    part: list[ModelCodeName],
    neighbours: tuple[ModelCodeName, ...],
) -> str:
    """The task text of one part."""
    text = f"{interface.summary}\n\n" if interface.summary else ""
    text += (
        f"Write only these names in {part[0].path} ({part[0].node_kind.value} node):\n"
    )
    text += "".join(
        f"- {item.name}\n  signature: {item.signature}\n  requirement: {item.requirement}\n"
        + (
            f"  new module constants: {', '.join(item.new_constants)}\n"
            if item.new_constants
            else ""
        )
        for item in part
    )
    if neighbours:
        text += (
            "\nTheir direct neighbours, written by another part or already there, "
            "each with the requirement it meets. Call them by these names and rely "
            "on that behaviour; do not write or stub them:\n"
            + "".join(
                f"- {item.signature}\n  requirement: {item.requirement}\n"
                for item in neighbours
            )
        )
    return text


def split_code(request: ModelDelegationSplitRequest) -> ModelDelegationSplitResult:
    """The parts of a declared code interface, or the typed refusal when under two."""
    interface = request.code_interface
    limit = request.part_size_limit
    parts: list[list[ModelCodeName]] = []
    if interface is not None and limit is not None:
        sizes = {size.name: size.expected_answer_tokens for size in request.name_sizes}
        parts = _groups(interface, sizes, limit)
    if interface is None or len(parts) < 2:
        return ModelNotDecomposable(
            task_id=request.task_id,
            task_class=request.task_class,
            reason="no_split_boundary",
        )
    bands = tuple(EnumDelegationSizeBand)
    band = bands[max(bands.index(request.size_band) - 1, 0)]
    units: list[ModelDelegationSplitUnit] = []
    for position, part in enumerate(parts):
        neighbours = _neighbours(interface, part)
        units.append(
            ModelDelegationSplitUnit(
                unit_id=f"{request.task_id}:{position}",
                position=position,
                task_class=request.task_class,
                size_band=band,
                source=_source(interface, part, neighbours),
                owned_names=tuple(
                    name for item in part for name in (item.name, *item.new_constants)
                ),
                node_kind=part[0].node_kind,
                path=part[0].path,
                neighbour_contracts=tuple(item.signature for item in neighbours),
            )
        )
    return ModelDelegationSplitSuccess(task_id=request.task_id, units=tuple(units))
