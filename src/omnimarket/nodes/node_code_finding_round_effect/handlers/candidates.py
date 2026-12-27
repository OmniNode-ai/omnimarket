# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Turn what the existing sweeps print into claims with places (OMN-28236).

No check is written here: each parser reads one existing sweep's own output.
Every path is relative to the code root and starts with the repository name.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_code_finding_round_effect.models.model_code_finding_round import (
    ModelCandidate,
    ModelPlace,
    SweepParser,
)

_LINE_NUMBER = re.compile(r"\bline \d+\b|:\d+\b")


def normalize(text: str) -> str:
    return " ".join(text.split())


def candidate_key(candidate: ModelCandidate) -> str:
    """Stable across line shifts, so a finding is never listed twice."""
    parts = (
        candidate.repo,
        candidate.check_id,
        candidate.places[0].path if candidate.places else "",
        candidate.symbol,
        normalize(_LINE_NUMBER.sub("", candidate.detail)),
    )
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def line_of(code_root: Path, path: str, needle: str) -> int:
    """First line of ``path`` holding ``needle``, or 1."""
    try:
        text = (code_root / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 1
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    return 1


def _class_place(code_root: Path, dotted: str) -> ModelPlace | None:
    module, _, name = dotted.rpartition(".")
    package = module.split(".", 1)[0]
    relative = Path("src", *module.split(".")).with_suffix(".py")
    path = f"{package}/{relative.as_posix()}"
    if not (code_root / path).is_file():
        return None
    return ModelPlace(path=path, line=line_of(code_root, path, f"class {name}"))


def defined_line(code_root: Path, path: str, symbol: str) -> int | None:
    """The line of ``path`` that defines ``symbol``, or None once nothing does."""
    name = re.escape(symbol)
    definition = re.compile(
        rf"^\s*(?:(?:async\s+)?def|class)\s+{name}\b|^{name}\s*[:=]"
    )
    try:
        text = (code_root / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for number, line in enumerate(text.splitlines(), start=1):
        if definition.search(line):
            return number
    return None


def _json_document(output: str) -> dict[str, Any]:
    loaded = json.loads(output[output.index("{") :])
    if not isinstance(loaded, dict):
        raise ValueError("sweep output is not a JSON object")
    return loaded


def _compliance(output: str, repo: str, code_root: Path) -> list[ModelCandidate]:
    found = []
    for item in _json_document(output)["violations"]:
        handler = f"{repo}/{item['handler_path']}"
        places = [ModelPlace(path=handler, line=max(1, int(item.get("line") or 1)))]
        contract = f"{repo}/src/{repo}/nodes/{item['node_name']}/contract.yaml"
        if (code_root / contract).is_file():
            places.append(ModelPlace(path=contract, line=1))
        found.append(
            ModelCandidate(
                repo=repo,
                check_id=str(item["violation_type"]),
                symbol=str(item["node_name"]),
                detail=str(item["message"]),
                places=tuple(places),
            )
        )
    return found


def _bus_model_seam(output: str, repo: str, code_root: Path) -> list[ModelCandidate]:
    loaded = yaml.safe_load(output) or []
    if not isinstance(loaded, list):
        raise ValueError("sweep output is not a YAML list")
    found = []
    for item in loaded:
        places = [
            place
            for place in (
                _class_place(code_root, str(item["producer_model"])),
                _class_place(code_root, str(item["consumer_model"])),
            )
            if place is not None
        ]
        if not places:
            continue
        detail = (
            f"topic {item['topic']}: producer {item['producer_model']}, consumer "
            f"{item['consumer_model']}; consumer refuses {item.get('refused') or []}; "
            f"consumer requires but producer lacks {item.get('missing') or []}"
        )
        found.append(
            ModelCandidate(
                repo=repo,
                check_id="BUS_MODEL_SEAM",
                symbol=str(item["topic"]),
                detail=detail,
                places=tuple(places),
            )
        )
    return found


def _dependency_health(output: str, repo: str, code_root: Path) -> list[ModelCandidate]:
    found = []
    document = _json_document(output)
    read_at = str(document.get("sha") or "")
    for item in document["findings"]:
        path = f"{repo}/{item['file_path']}"
        if not (code_root / path).is_file():
            continue
        symbol = str(item["symbol"])
        found.append(
            ModelCandidate(
                repo=repo,
                check_id=str(item["finding_type"]),
                symbol=symbol,
                detail=str(item["detail"]),
                places=(ModelPlace(path=path, line=line_of(code_root, path, symbol)),),
                read_at=read_at,
            )
        )
    return found


def _duplication(output: str, repo: str, code_root: Path) -> list[ModelCandidate]:
    found = []
    for check in _json_document(output)["check_results"]:
        for item in check["findings"]:
            paths = [str(p) for p in item.get("locations", [])]
            paths = [p for p in paths if (code_root / p).is_file()]
            if not any(p.split("/", 1)[0] == repo for p in paths):
                continue
            paths.sort(key=lambda p: p.split("/", 1)[0] != repo)
            found.append(
                ModelCandidate(
                    repo=repo,
                    check_id=f"DUPLICATE_{check['check_id']}",
                    symbol=str(item["name"]),
                    detail=str(item.get("detail") or item["name"]),
                    places=tuple(ModelPlace(path=p, line=1) for p in paths[:4]),
                )
            )
    return found


_PARSERS = {
    "compliance": _compliance,
    "bus_model_seam": _bus_model_seam,
    "dependency_health": _dependency_health,
    "duplication": _duplication,
}


def parse_sweep(
    parser: SweepParser,
    output: str,
    repo: str,
    code_root: Path,
    include_types: Sequence[str] = (),
) -> list[ModelCandidate]:
    """Claims from one sweep's output. Raises when the output is not the sweep's shape."""
    found = _PARSERS[parser](output, repo, code_root)
    if include_types:
        found = [c for c in found if c.check_id in include_types]
    return found


def interleave(candidates: Sequence[ModelCandidate]) -> list[ModelCandidate]:
    """One claim of each check in turn, so one noisy check never takes the round."""
    queues: dict[str, list[ModelCandidate]] = {}
    for candidate in candidates:
        queues.setdefault(candidate.check_id, []).append(candidate)
    ordered: list[ModelCandidate] = []
    while queues:
        for check_id in list(queues):
            ordered.append(queues[check_id].pop(0))
            if not queues[check_id]:
                del queues[check_id]
    return ordered
