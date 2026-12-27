# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The strict, limited projection of one recorded contract (OMN-28584).

Malformed types are refused, never coerced; explicit null is not omission. The enums are Core's and
no constructor beyond the safe loader's plain ones runs.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

import yaml
from omnibase_core.enums.enum_proof_class import EnumProofClass
from omnibase_core.enums.ticket.enum_dod_check_type import EnumDodCheckType
from omnibase_core.enums.ticket.enum_dod_evidence_execution_scope import (
    EnumDodEvidenceExecutionScope,
)
from omnibase_core.utils.util_safe_yaml_loader import load_yaml_mapping_no_duplicates
from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_local_check import (
    ModelLocalItem,
)

_VERSION = re.compile(r"1\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
# Keys that would take content from elsewhere, singular or plural.
_OVERLAY_KEYS = frozenset({"extend", "inherit", "overlay"})


class UnreadableError(Exception):
    """The file is unavailable, ambiguous or outside the supported profile."""


class ModelLocalCriterion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    integrated_stated: bool
    integrated: bool


class ModelLocalHeader(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    version: tuple[int, int, int]
    delivers: tuple[str, ...] | None


class ModelLocalEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code_only: bool
    criteria: tuple[ModelLocalCriterion, ...]
    items: tuple[ModelLocalItem, ...]


def _require(condition: bool, why: str) -> None:
    if not condition:
        raise UnreadableError(why)


def _strings(value: object) -> tuple[str, ...]:
    _require(isinstance(value, list), "not a list")
    assert isinstance(value, list)
    _require(all(isinstance(v, str) for v in value), "not a list of strings")
    return tuple(value)


def _mappings(owner: dict[Any, Any], key: str) -> list[dict[Any, Any]]:
    """An absent list is the schema default, empty; null or another type is refused."""
    value = owner.get(key, [])
    _require(isinstance(value, list), f"{key} is not a list")
    _require(all(isinstance(v, dict) for v in value), f"{key} holds a non-mapping")
    return list(value)


def _text(owner: dict[Any, Any], key: str) -> str:
    value = owner.get(key)
    _require(isinstance(value, str) and bool(value.strip()), f"{key} is not a text")
    return str(value)


def load_document(record: ModelRsdRecordedContract) -> dict[Any, Any]:
    """One strict YAML mapping of the recorded bytes."""
    _require(record.text is not None, record.unavailable or "no text")
    text = record.text or ""
    _require(
        record.path == f"contracts/{record.expected_ticket}.yaml", "unexpected path"
    )
    _require(
        record.sha256 == hashlib.sha256(text.encode()).hexdigest(), "digest differs"
    )
    try:
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            _require(not isinstance(event, yaml.AliasEvent), "alias")
            _require(getattr(event, "anchor", None) is None, "anchor")
            _require(getattr(event, "tag", None) is None, "explicit tag")
            _require(getattr(event, "value", None) != "<<", "merge key")
        document = load_yaml_mapping_no_duplicates(text, source=record.path)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError) as exc:
        raise UnreadableError(f"yaml: {type(exc).__name__}") from exc
    keys = {str(k).removesuffix("s") for k in document}
    _require(not _OVERLAY_KEYS & keys, "unresolved overlay")
    return dict(document)


def read_header(document: dict[Any, Any]) -> ModelLocalHeader:
    """What local check 1 reads: the version profile, the ticket id and ``delivers``."""
    version = _text(document, "schema_version")
    _require(_VERSION.fullmatch(version) is not None, "unsupported version")
    major, minor, patch = (int(part) for part in version.split("."))
    return ModelLocalHeader(
        ticket_id=_text(document, "ticket_id"),
        version=(major, minor, patch),
        delivers=(_strings(document["delivers"]) if "delivers" in document else None),
    )


def _enum_value(kind: type[Any], value: object) -> str:
    _require(isinstance(value, str) and value in {m.value for m in kind}, "enum")
    return str(value)


def _criteria(document: dict[Any, Any]) -> tuple[ModelLocalCriterion, ...]:
    found: list[ModelLocalCriterion] = []
    for requirement in _mappings(document, "requirements"):
        acceptance = requirement.get("acceptance", [])
        _require(isinstance(acceptance, list), "acceptance is not a list")
        for index, entry in enumerate(acceptance, 1):
            if isinstance(entry, str):  # Core's legacy list[str] form
                entry = {"id": f"ac_{index}"}
            _require(isinstance(entry, dict), "criterion is not a mapping")
            flag = entry.get("integrated", False)
            _require(isinstance(flag, bool), "integrated is not a boolean")
            found.append(
                ModelLocalCriterion(
                    id=_text(entry, "id"),
                    integrated_stated="integrated" in entry,
                    integrated=flag,
                )
            )
    return tuple(found)


def _item(item: dict[Any, Any]) -> ModelLocalItem:
    if "execution_scope" in item:
        _enum_value(EnumDodEvidenceExecutionScope, item["execution_scope"])
    carried: list[str] = []
    for entry in _mappings(item, "delivered_by"):
        _text(entry, "change")
        carried.append(_text(entry, "label"))
    return ModelLocalItem(
        id=_text(item, "id"),
        binds_ac=_strings(item["binds_ac"]) if "binds_ac" in item else None,
        delivered_by=tuple(carried),
        check_types=tuple(
            _enum_value(EnumDodCheckType, check.get("check_type"))
            for check in _mappings(item, "checks")
        ),
    )


def read_evidence(document: dict[Any, Any]) -> ModelLocalEvidence:
    """What local check 2 reads beside the header."""
    proof = document.get("proof_class")
    if "proof_class" in document and proof is not None:
        _enum_value(EnumProofClass, proof)
    return ModelLocalEvidence(
        code_only=proof == EnumProofClass.CODE_ONLY.value,
        criteria=_criteria(document),
        items=tuple(_item(item) for item in _mappings(document, "dod_evidence")),
    )
