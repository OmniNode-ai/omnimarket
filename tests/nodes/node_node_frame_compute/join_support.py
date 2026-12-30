# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An invented four-operation watering node, as layout requests, and a way to join them (OMN-28784).

Each decision's answer is kept here apart from the requests, so a check can read a written handler against the
answer and not against the request it was written from.
"""

from __future__ import annotations

import ast
import importlib
import json
import textwrap
from collections.abc import Sequence
from typing import Any

import yaml

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeResult,
)
from tests.nodes.node_node_frame_compute.layout_support import (
    REPO,
    digest_of,
    kept_request,
)

PACKAGE = "omnimarket.nodes"
NODE = "node_bed_watering_compute"
ROOT = f"src/omnimarket/nodes/{NODE}"
ENUMS = "src/omnimarket/enums/enum_bed_toy.py"
MODELS = "src/omnimarket/models/model_bed_toy.py"
PROTOCOLS = "src/omnimarket/protocols/protocol_bed_toy.py"
ENUMS_MODULE = "omnimarket.enums.enum_bed_toy"
MODELS_MODULE = "omnimarket.models.model_bed_toy"
PROTOCOLS_MODULE = "omnimarket.protocols.protocol_bed_toy"
NOOP_MODULE = "omnimarket.enums.enum_projection_noop_reason"
TICKET = "TICKET-7"
TIMEOUT_MS = 2500
DOCSTRINGS = {
    ENUMS: "The words the watering node answers with.",
    MODELS: "What the watering node is told and what it answers.",
    PROTOCOLS: "The four services of the watering node.",
}

# The stored answer of each decision: the statements only, without signature and docstring.
ANSWERS = {
    "plan_water": (
        "need = max(rule.target - reading.moisture, 0)\n"
        "if need > rule.cap:\n"
        "    return ModelBedPlan(litres=rule.cap, reason=EnumWaterReason.CAPPED)\n"
        "return ModelBedPlan(litres=need, reason=EnumWaterReason.DRY)\n"
    ),
    "admit_bed": (
        "taken = set(itertools.chain(open_beds))\n"
        "name = cast(str, reading.bed)\n"
        "if name in taken:\n"
        "    return ModelBedAdmission(admitted=False, reason=EnumWaterReason.BUSY)\n"
        "return ModelBedAdmission(admitted=True, reason=EnumWaterReason.DRY)\n"
    ),
    "apply_plan": (
        "given = min(plan.litres, tank_litres)\n"
        "return ModelBedPlan(litres=given, reason=plan.reason)\n"
    ),
    "report_bed": (
        'word = "in" if admission.admitted else "out"\n'
        'text = f"{reading.bed} {reading.crop} {word}"\n'
        "return ModelBedNote(text=text, echo=admission.reason)\n"
    ),
}

_CROP = (
    'class EnumCrop(StrEnum):\n    KALE = "kale"\n    BEAN = "bean"\n',
    "EnumCrop",
)
_REASON = (
    "class EnumWaterReason(StrEnum):\n"
    '    DRY = "dry"\n    CAPPED = "capped"\n    BUSY = "busy"\n',
    "EnumWaterReason",
)
_READING = (
    "class ModelBedReading(BaseModel):\n"
    "    bed: str\n    moisture: int\n    crop: EnumCrop\n",
    "ModelBedReading",
)
_RULE = (
    "class ModelBedRule(BaseModel):\n    target: int\n    cap: int\n",
    "ModelBedRule",
)
_PLAN = (
    "class ModelBedPlan(BaseModel):\n    litres: int\n    reason: EnumWaterReason\n",
    "ModelBedPlan",
)
_ADMISSION = (
    "class ModelBedAdmission(BaseModel):\n"
    "    admitted: bool\n    reason: EnumWaterReason\n",
    "ModelBedAdmission",
)
_NOTE = (
    "class ModelBedNote(BaseModel):\n    text: str\n    echo: EnumWaterReason\n",
    "ModelBedNote",
)

# operation, node name, protocol, method, parameters, returns, classes, extra imports
_MEMBERS: tuple[tuple[Any, ...], ...] = (
    (
        "bed_plan",
        "BedPlanCompute",
        "BedPlanner",
        "plan_water",
        "reading: ModelBedReading, rule: ModelBedRule",
        "ModelBedPlan",
        (_CROP, _REASON, _READING, _RULE, _PLAN),
        (),
    ),
    (
        "bed_admit",
        "BedAdmitCompute",
        "BedAdmitter",
        "admit_bed",
        "reading: ModelBedReading, open_beds: tuple[str, ...]",
        "ModelBedAdmission",
        (_CROP, _REASON, _READING, _ADMISSION),
        ("import itertools", "from typing import cast"),
    ),
    (
        "bed_apply",
        "BedApplyCompute",
        "BedApplier",
        "apply_plan",
        "plan: ModelBedPlan, tank_litres: int",
        "ModelBedPlan",
        (_REASON, _PLAN),
        (),
    ),
    (
        "bed_report",
        "BedReportCompute",
        "BedReporter",
        "report_bed",
        "reading: ModelBedReading, admission: ModelBedAdmission",
        "ModelBedNote",
        (_CROP, _REASON, _READING, _ADMISSION, _NOTE),
        (),
    ),
)
OPERATIONS = tuple(item[0] for item in _MEMBERS)
NODE_NAMES = tuple(item[1] for item in _MEMBERS)
METHODS = tuple(item[3] for item in _MEMBERS)
PRIMARY = 1


def stem(node_name: str) -> str:
    return "".join(
        f"_{char.lower()}" if char.isupper() and index else char.lower()
        for index, char in enumerate(node_name)
    )


HANDLER_MODULES = tuple(
    f"{PACKAGE}.{NODE}.handlers.handler_{stem(name)}" for name in NODE_NAMES
)


def body_of(method: str, answer: str) -> str:
    """The answer as one function, for reading with ``statements_of``."""
    return f"def {method}():\n" + textwrap.indent(answer, "    ")


def layout_of(
    node_name: str,
    protocol: str,
    method: str,
    parameters: str,
    returns: str,
    classes: Sequence[tuple[str, str]],
    answer: str,
    *,
    imports: Sequence[str] = (),
    files: dict[str, list[str]] | None = None,
    existing: Sequence[tuple[str, str]] = (),
    protocol_path: str = PROTOCOLS,
) -> dict[str, Any]:
    """One complete layout request, its documents null.

    ``classes`` are (source text, name); ``files`` places every written class when the default places (enums in
    ENUMS, records and the request and result classes in MODELS) are not wanted.
    """
    lines = [
        "from __future__ import annotations",
        "",
        *[line for line in imports if line.startswith("import ")],
        "from enum import StrEnum",
        "from typing import Protocol",
        *[line for line in imports if line.startswith("from ")],
        "",
        "from pydantic import BaseModel",
    ]
    source = "\n".join(lines) + "\n\n\n"
    source += "\n\n".join(text for text, _ in classes)
    source += (
        f"\n\nclass {protocol}(Protocol):\n"
        f"    def {method}(self, {parameters}) -> {returns}:\n"
        f'        """Answer {method}."""\n'
        "        ...\n"
    )
    signature = f"def {method}({parameters}) -> {returns}:"
    if len(signature) > 88:
        signature = f"def {method}(\n    {parameters}\n) -> {returns}:"
    body = f'{signature}\n    """Answer {method}."""\n' + textwrap.indent(
        answer, "    "
    )
    if files is None:
        taken = {name for name, _ in existing}
        names = [name for _, name in classes]
        files = {
            ENUMS: [n for n in names if n.startswith("Enum") and n not in taken],
            MODELS: [n for n in names if n.startswith("Model")]
            + [f"Model{node_name}Request", f"Model{node_name}Result"],
        }
    return {
        "frame": {
            "node_name": node_name,
            "node_kind": "compute",
            "protocol_name": protocol,
            "protocol_source": source,
            "bodies": [{"name": method, "source": body}],
        },
        "types_files": [
            {"path": path, "docstring": "Types of one member.", "names": listed}
            for path, listed in files.items()
            if listed
        ],
        "protocol_files": [
            {
                "path": protocol_path,
                "docstring": "A service of one member.",
                "name": f"Protocol{protocol}",
                "class_docstring": "One method: the handler's ``handle``.",
                "handler_class": f"Handler{node_name}",
                "runtime_checkable": True,
            }
        ],
        "existing": [{"name": name, "module": module} for name, module in existing],
        "aliases": [],
        "handler_exports": [f"Handler{node_name}"],
        "documents": None,
        "body_digests": [{"name": method, "sha256": digest_of(body)}],
        "adapter_reference": "omnimarket.bed:PluginBed",
        "entry_names": ["bed"],
    }


def layout_request(index: int, **changes: Any) -> dict[str, Any]:
    """The layout request of one watering member; ``changes`` replace arguments of ``layout_of``."""
    _, node_name, protocol, method, parameters, returns, classes, imports = _MEMBERS[
        index
    ]
    arguments: dict[str, Any] = {
        "node_name": node_name,
        "protocol": protocol,
        "method": method,
        "parameters": parameters,
        "returns": returns,
        "classes": classes,
        "answer": ANSWERS[method],
        "imports": imports,
        # EnumCrop is taken from the file another member of this node writes.
        "existing": [("EnumCrop", ENUMS_MODULE)]
        if node_name == "BedReportCompute"
        else [],
    }
    return layout_of(**{**arguments, **changes})


def classes_of(index: int) -> list[tuple[str, str]]:
    return list(_MEMBERS[index][6])


def document_facts() -> dict[str, Any]:
    """The node's document facts: the kept request's, at the join level."""
    documents = kept_request()["documents"]
    del documents["contract"]["operation"]
    documents["contract"]["runtime_dispatch"]["on_demand"]["command"] = (
        "uv run python -m {handler_module} --handler {handler_class}"
    )
    documents["contract"].update(
        contract_name=NODE, node_name=NODE, runtime_profiles=None
    )
    return {
        **documents,
        "metadata_header": documents["header"],
        "timeout_ms": TIMEOUT_MS,
        "ticket": TICKET,
        "key_orders": [],
    }


def member(index: int) -> dict[str, Any]:
    return {
        "operation": OPERATIONS[index],
        "primary": index == PRIMARY,
        "layout": layout_request(index),
    }


def join_request() -> dict[str, Any]:
    return {
        "node_name": "BedWateringCompute",
        "package_root": PACKAGE,
        "node_kind": "compute",
        "members": [member(index) for index in range(len(_MEMBERS))],
        "docstrings": [
            {"path": path, "docstring": text} for path, text in DOCSTRINGS.items()
        ],
        "documents": document_facts(),
        "bare_protocol_classes": [],
        "decisions_with_protocol_docstring": [],
        "one_name_per_line_imports": [],
    }


def redigest(layout: dict[str, Any]) -> None:
    """Compute the body digests anew, as a request with a substituted body would."""
    layout["body_digests"] = [
        {"name": body["name"], "sha256": digest_of(body["source"])}
        for body in layout["frame"]["bodies"]
    ]


def join_declared(request: dict[str, Any]) -> ModelNodeFrameComputeResult:
    """Ask the handler that the node's contract binds in process, with the request as JSON."""
    contract = REPO / "src/omnimarket/nodes/node_node_frame_compute/contract.yaml"
    declared = yaml.safe_load(contract.read_text("utf-8"))["in_process_handlers"]
    binding = declared["frame_join"]["handler"]
    handler = getattr(importlib.import_module(binding["module"]), binding["class"])()
    model = importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.models.model_node_frame_join"
    ).ModelNodeFrameJoinRequest
    result: ModelNodeFrameComputeResult = handler.handle(
        model.model_validate_json(json.dumps(request))
    )
    return result


def statements_of(source: str, method: str) -> str:
    """The statements of one function, without its docstring, as the syntax tree sees them."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == method:
            body = node.body
            if isinstance(body[0], ast.Expr) and isinstance(
                body[0].value, ast.Constant
            ):
                body = body[1:]
            return ast.dump(ast.Module(body=body, type_ignores=[]))
    raise KeyError(method)
