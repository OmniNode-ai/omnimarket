"""Kept program: writes the frame of the second pass of node_lane_open_claim_compute into a tree.

1. node_node_frame_compute on admit/plan/history/completion frame requests (records, enums, handlers,
   decisions without a body);
2. node_generate_node_effect on contract_request.yaml (contract.yaml);
3. records and enums go to the shared modules (a class declared in two sources must be identical);
   the existing admit handler is kept and only the docstring of admit is replaced by the frame's.

    python build_frame.py <request dir> <worktree> <keep dir>
"""

from __future__ import annotations

import ast
import json
import sys
import tempfile
import uuid
from pathlib import Path

from omnimarket.models.model_generate_node import EnumNodeType, ModelGenerateNodeCommand
from omnimarket.nodes.node_generate_node_effect.handlers.handler_generate_node import (
    HandlerGenerateNode,
)
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
)

NODE = "node_lane_open_claim_compute"
STEM = "lane_open_claim"
SPDX = (
    "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n# SPDX-License-Identifier: MIT\n"
)
SHARED = f"omnimarket.models.model_{STEM}"
STEPS = (
    ("admit", "LaneOpenClaim", ""),
    ("plan", "LaneOpenClaimPlanCompute", "_plan"),
    ("history", "LaneOpenClaimHistoryCompute", "_history"),
    ("completion", "LaneOpenClaimCompletionCompute", "_completion"),
)
PROTOCOL_DOC = (
    "The decisions around one open CLAIM per lane name, as the ledger append step asks for them "
    "from the container (OMN-28694)."
)


def split_imports(text: str, enum_names: set[str]) -> str:
    """Import the enums of a written handler from the enum module, not through the records' module."""
    tree = ast.parse(text)
    node = next(
        n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == SHARED
    )
    names = [a.name for a in node.names]
    block = ""
    for module, wanted in (
        (f"omnimarket.enums.enum_{STEM}", [n for n in names if n in enum_names]),
        (SHARED, [n for n in names if n not in enum_names]),
    ):
        if wanted:
            block += (
                f"from {module} import (\n"
                + "".join(f"    {n},\n" for n in wanted)
                + ")\n"
            )
    lines = text.splitlines(keepends=True)
    assert node.end_lineno
    return "".join(lines[: node.lineno - 1]) + block + "".join(lines[node.end_lineno :])


request_dir, tree, keep = (Path(a) for a in sys.argv[1:4])
keep.mkdir(parents=True, exist_ok=True)
src = tree / "src/omnimarket"
node_dir = src / "nodes" / NODE

enums: dict[str, str] = {}
records: dict[str, str] = {}
handlers: dict[str, str] = {}
for step, _name, suffix in STEPS:
    request = ModelNodeFrameComputeRequest.model_validate_json(
        (request_dir / f"{step}.frame_request.json").read_text()
    )
    frame = HandlerNodeFrameCompute().handle(request)
    assert not frame.refusals, (step, frame.refusals)
    (keep / f"{step}.frame_output.json").write_text(
        frame.model_dump_json(indent=2) + "\n"
    )
    written = {f.relative_path: f.content for f in frame.files}
    node_name = f"node_{STEM}{suffix}_compute"
    module = f"omnimarket.nodes.{node_name}.models.model_{STEM}{suffix}_compute"
    models = written[f"{node_name}/models/model_{STEM}{suffix}_compute.py"]
    lines = models.splitlines(keepends=True)
    for node in ast.parse(models).body:
        if isinstance(node, ast.ClassDef):
            is_enum = any(getattr(b, "id", "") == "StrEnum" for b in node.bases)
            target = enums if is_enum else records
            text = "".join(lines[node.lineno - 1 : node.end_lineno])
            assert target.setdefault(node.name, text) == text, ("differs", node.name)
    handlers[step] = split_imports(
        written[f"{node_name}/handlers/handler_{STEM}{suffix}_compute.py"].replace(
            module, SHARED
        ),
        set(enums),
    )

enum_names = sorted(enums)
(src / f"enums/enum_{STEM}.py").write_text(
    f'{SPDX}"""Closed sets of the one-open-claim decisions (OMN-28694); written by node_node_frame_compute."""\n\n'
    "from __future__ import annotations\n\nfrom enum import StrEnum\n\n\n"
    + "\n\n".join(enums.values())
)
body = "\n\n".join(records.values())
used = [n for n in enum_names if n in body]
(src / f"models/model_{STEM}.py").write_text(
    f'{SPDX}"""Records of the one-open-claim decisions (OMN-28694); written by node_node_frame_compute."""\n\n'
    "from __future__ import annotations\n\nfrom datetime import datetime\n\n"
    "from pydantic import BaseModel, ConfigDict\n\n"
    f"from omnimarket.enums.enum_{STEM} import (\n"
    + "".join(f"    {n},\n" for n in used)
    + ")\n\n\n"
    + body
)

protocols = []
imports = []
for step, name, _ in STEPS:
    base = f"Model{name}Compute" if step == "admit" else f"Model{name}"
    imports += [f"{base}Request", f"{base}Result"]
    proto = (
        "ProtocolLaneOpenClaim"
        if step == "admit"
        else f"Protocol{name.removesuffix('Compute')}"
    )
    protocols.append(
        f"class {proto}(Protocol):\n"
        f"    def handle(self, request: {base}Request) -> {base}Result: ...\n"
    )
(src / f"protocols/protocol_{STEM}.py").write_text(
    f'{SPDX}"""{PROTOCOL_DOC}"""\n\n'
    "from __future__ import annotations\n\nfrom typing import Protocol\n\n"
    f"from {SHARED} import (\n"
    + "".join(f"    {n},\n" for n in sorted(imports))
    + ")\n\n\n"
    + "\n\n".join(protocols)
)


def docstring_span(text: str, function: str) -> tuple[int, int]:
    node = next(
        n
        for n in ast.parse(text).body
        if isinstance(n, ast.FunctionDef) and n.name == function
    )
    first = node.body[0]
    assert isinstance(first, ast.Expr)
    assert first.end_lineno
    return first.lineno - 1, first.end_lineno


admit_path = node_dir / f"handlers/handler_{STEM}_compute.py"
old = admit_path.read_text().splitlines(keepends=True)
a, b = docstring_span("".join(old), "admit")
new = handlers["admit"].splitlines(keepends=True)
c, d = docstring_span(handlers["admit"], "admit")
admit_path.write_text("".join(old[:a] + new[c:d] + old[b:]))

classes = {"": "HandlerLaneOpenClaimCompute"}
for step, name, suffix in STEPS[1:]:
    (node_dir / f"handlers/handler_{STEM}{suffix}_compute.py").write_text(
        handlers[step]
    )
    classes[suffix] = f"Handler{name}"
rows = sorted(
    (f"handler_{STEM}{suffix}_compute", cls) for suffix, cls in classes.items()
)
(node_dir / "handlers/__init__.py").write_text(
    f'{SPDX}"""Handlers of {NODE}."""\n\n'
    + "".join(
        f"from omnimarket.nodes.{NODE}.handlers.{mod} import (\n    {cls},\n)\n"
        for mod, cls in rows
    )
    + "\n__all__ = [\n"
    + "".join(f'    "{cls}",\n' for cls in sorted(classes.values()))
    + "]\n"
)

with tempfile.TemporaryDirectory() as scratch:
    result = HandlerGenerateNode().handle(
        ModelGenerateNodeCommand(
            correlation_id=uuid.UUID(int=28694),
            node_name=NODE,
            node_type=EnumNodeType.COMPUTE,
            output_dir=scratch + "/out",
            contract_yaml=(request_dir / "contract_request.yaml").read_text(),
        )
    )
    contract = (Path(result.output_dir) / "contract.yaml").read_text()
    (node_dir / "contract.yaml").write_text(contract)
    (keep / "generator_contract.yaml").write_text(contract)
print(json.dumps({"records": sorted(records), "enums": enum_names}))
