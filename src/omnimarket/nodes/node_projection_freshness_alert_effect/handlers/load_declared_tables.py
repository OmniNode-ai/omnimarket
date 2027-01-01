# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The table catalogue, derived from the node contracts' write declarations (OMN-19513).

A writer contract may add ``table_silence.<table>.owed_by`` (the subscribed topics
that owe a row) and ``table_silence.<table>.written_at_column``.
A writer that subscribes to nothing and declares ``runtime_dispatch.on_demand``
writes on request only and owes no topic.
"""

from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelDeclaredTable,
    ModelTableWriter,
)

_LOADER: type[yaml.SafeLoader] | type[yaml.CSafeLoader] = getattr(
    yaml, "CSafeLoader", yaml.SafeLoader
)


def load_declared_tables(
    nodes_dir: Path, *, writer_group_name: str
) -> tuple[ModelDeclaredTable, ...]:
    """Every relation some contract under ``nodes_dir`` declares other than read-only.

    An unreadable contract raises: a catalogue with a hole in it is never complete.
    """
    writers: dict[tuple[str, str, str], list[ModelTableWriter]] = {}
    columns: dict[tuple[str, str, str], str] = {}
    errors: dict[tuple[str, str, str], str] = {}
    for path in sorted(nodes_dir.glob("*/contract.yaml")):
        document: dict[str, Any] = {}
        for part in yaml.load_all(path.read_text(encoding="utf-8"), Loader=_LOADER):
            document.update(part or {})
        declared = (document.get("db_io") or {}).get("db_tables") or []
        written = [t for t in declared if t.get("access", "write") != "read"]
        event_bus = document.get("event_bus") or {}
        topics = tuple(event_bus.get("subscribe_topics") or ())
        node = str(document.get("name") or path.parent.name)
        names = [node, path.parent.name, path.parent.name.removeprefix("node_")]
        for group in (document.get("consumer_group"), event_bus.get("consumer_group")):
            if isinstance(group, str):
                names.append(group)
        names.append(
            writer_group_name.format(
                writer=node.removeprefix("node_")
                .removeprefix("projection_")
                .replace("_", "-")
            )
        )
        handover = document.get("consumer_group_handover")
        if (
            isinstance(handover, dict)
            and handover.get("from_service")
            and handover.get("from_node")
        ):
            names.append(f"{handover['from_service']}.{handover['from_node']}")
        refinements = document.get("table_silence") or {}
        for table in written:
            key = (table["database_ref"], table["schema"], table["name"])
            refinement = refinements.get(table["name"]) or {}
            owing = tuple(refinement.get("owed_by") or topics)
            if set(owing) - set(topics):
                errors[key] = f"{node}: owed_by names a topic it does not subscribe"
            column = refinement.get("written_at_column")
            if column and columns.setdefault(key, column) != column:
                errors[key] = "writers name different written_at_column values"
            writers.setdefault(key, []).append(
                ModelTableWriter(
                    node=node,
                    consumer_names=tuple(dict.fromkeys(names)),
                    owing_topics=owing,
                    on_request=document.get("runtime_dispatch"),
                )
            )
    return tuple(
        ModelDeclaredTable(
            database_ref=key[0],
            schema_name=key[1],
            table_name=key[2],
            writers=tuple(found),
            written_at_column=columns.get(key),
            declaration_error=errors.get(key),
        )
        for key, found in sorted(writers.items())
    )


__all__ = ["load_declared_tables"]
