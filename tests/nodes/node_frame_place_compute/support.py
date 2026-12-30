# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build a request from a case and put it through the node's typed call."""

from __future__ import annotations

import hashlib
import importlib
import json
from typing import Any

NODE = "omnimarket.nodes.node_frame_place_compute"
HANDLER = f"{NODE}.handlers.handler_frame_place_compute"
MODELS = f"{NODE}.models.model_frame_place_compute"


def sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def request_data(case: dict[str, Any]) -> dict[str, Any]:
    files = [
        {
            "file": {"relative_path": path, "content": content},
            "sha256": sha(case.get("file_sha", {}).get(path, content)),
        }
        for path, content in case["files"].items()
    ]
    files += [f for f in files if f["file"]["relative_path"] in case.get("twice", ())]
    answers = [
        {
            "answer_id": answer_id,
            "text": value,
            "sha256": sha(case.get("answer_sha", {}).get(answer_id, value)),
        }
        for answer_id, value in case["answers"].items()
    ]
    placements = []
    for placement in case["placements"]:
        data = dict(placement)
        replaced = data.pop("replaces_sha256_of", None)
        if replaced is not None:
            data["replaces_sha256"] = sha(replaced)
        placements.append(data)
    return {"files": files, "answers": answers, "placements": placements}


def request_of(case: dict[str, Any]) -> Any:
    models = importlib.import_module(MODELS)
    return models.ModelFramePlaceComputeRequest.model_validate(request_data(case))


def call(request: Any) -> Any:
    handler = importlib.import_module(HANDLER)
    return handler.HandlerFramePlaceCompute().handle(request)


def digest_of(request: Any, result: Any) -> str:
    value = [
        request.model_dump(mode="json"),
        result.model_dump(mode="json", exclude={"digest"}),
    ]
    return sha(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    )


def outside(content: str, ranges: list[tuple[int, int]]) -> list[str]:
    """The bytes between the replaced stretches, one string for each gap."""
    lines = content.encode("utf-8").splitlines(keepends=True)
    gaps, start = [], 0
    for first, last in ranges:
        gaps.append(b"".join(lines[start : first - 1]).decode("utf-8"))
        start = last
    gaps.append(b"".join(lines[start:]).decode("utf-8"))
    return gaps
