# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The join writes exactly the facts it is given, and keeps each written rule (OMN-28784)."""

from __future__ import annotations

import ast
from typing import Any

import pytest
import yaml

from tests.nodes.node_node_frame_compute.join_support import (
    ANSWERS,
    ENUMS,
    ENUMS_MODULE,
    HANDLER_MODULES,
    METHODS,
    MODELS,
    MODELS_MODULE,
    NODE,
    NODE_NAMES,
    PRIMARY,
    PROTOCOLS,
    ROOT,
    body_of,
    join_declared,
    join_request,
    layout_request,
    redigest,
    statements_of,
    stem,
)
from tests.nodes.node_node_frame_compute.layout_support import files_of

CONTRACT = f"{ROOT}/contract.yaml"
METADATA = f"{ROOT}/metadata.yaml"
HANDLERS = tuple(f"{ROOT}/handlers/handler_{stem(name)}.py" for name in NODE_NAMES)


class _Strict(yaml.SafeLoader):
    """A loader that refuses a mapping with one key twice."""


def _mapping(loader: _Strict, node: yaml.MappingNode) -> dict[str, Any]:
    keys = [loader.construct_object(key, deep=True) for key, _ in node.value]
    if len(keys) != len(set(keys)):
        raise ValueError(f"a key twice: {keys}")
    return dict(loader.construct_pairs(node, deep=True))


_Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def read_document(text: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.load(text, Loader=_Strict)
    return loaded


def _files(request: dict[str, Any]) -> dict[str, str]:
    result = join_declared(request)
    assert result.refusals == ()
    return files_of(result)


def _documents(request: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    files = _files(request)
    return read_document(files[CONTRACT]), read_document(files[METADATA])


# (document, request path below documents, written path in the document)
_OPTIONAL = (
    (0, ("contract", "contract_name"), ("contract_name",)),
    (0, ("contract", "node_name"), ("node_name",)),
    (0, ("contract", "runtime_profiles"), ("runtime_profiles",)),
    (0, ("contract", "replay"), ("replay",)),
    (
        0,
        ("contract", "descriptor", "runtime_profiles"),
        ("descriptor", "runtime_profiles"),
    ),
    *(
        (0, ("contract", block, key), (block, key))
        for block, keys in (
            (
                "runtime_dispatch",
                (
                    "addressable",
                    "invocation_mode",
                    "reason",
                    "external_trigger",
                    "on_demand",
                ),
            ),
            (
                "metadata",
                (
                    "description",
                    "author",
                    "license",
                    "created",
                    "transport_type",
                    "tags",
                ),
            ),
        )
        for key in keys
    ),
    (0, ("timeout_ms",), ("descriptor", "timeout_ms")),
    (0, ("ticket",), ("metadata", "ticket")),
    (1, ("metadata", "omnibase_core_compat"), ("omnibase_core_compat",)),
)


def _holder(data: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    for key in path[:-1]:
        data = data[key]
    return data


def _request_with_root_profiles() -> dict[str, Any]:
    request = join_request()
    request["documents"]["contract"]["runtime_profiles"] = ["main"]
    return request


@pytest.mark.parametrize(
    ("document", "given", "written"), _OPTIONAL, ids=[".".join(o[1]) for o in _OPTIONAL]
)
def test_joined_frames_give_one_node_without_a_key_that_is_null(
    document: int, given: tuple[str, ...], written: tuple[str, ...]
) -> None:
    request = _request_with_root_profiles()
    full = _documents(request)
    _holder(request["documents"], given)[given[-1]] = None

    without = _documents(request)

    del _holder(full[document], written)[written[-1]]
    assert without == full


@pytest.mark.parametrize("value", [[], ["main"], ["effects", "main"]])
def test_joined_frames_give_one_node_with_the_root_key_as_given(
    value: list[str],
) -> None:
    request = join_request()
    request["documents"]["contract"]["runtime_profiles"] = value

    contract, _ = _documents(request)

    assert contract["runtime_profiles"] == value


def test_joined_frames_give_one_node_with_two_values_of_one_key_at_two_places() -> None:
    request = join_request()
    request["documents"]["contract"]["runtime_profiles"] = ["main"]
    request["documents"]["contract"]["descriptor"]["runtime_profiles"] = ["effects"]

    contract, _ = _documents(request)

    assert contract["runtime_profiles"] == ["main"]
    assert contract["descriptor"]["runtime_profiles"] == ["effects"]


def test_joined_frames_give_one_node_with_empty_lists_and_maps_written_empty() -> None:
    request = join_request()
    documents = request["documents"]
    documents["contract"]["runtime_profiles"] = []
    documents["contract"]["descriptor"]["runtime_profiles"] = []
    documents["contract"]["metadata"].update(
        description=None,
        author=None,
        license=None,
        created=None,
        transport_type=None,
        tags=None,
    )
    documents["ticket"] = None
    documents["metadata"]["tags"] = []
    documents["metadata"]["authors"] = []

    contract, metadata = _documents(request)

    assert contract["runtime_profiles"] == []
    assert contract["descriptor"]["runtime_profiles"] == []
    assert contract["metadata"] == {}
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    assert (metadata["tags"], metadata["authors"]) == ([], [])


def test_joined_frames_give_one_node_whose_documents_read_back_as_given() -> None:
    request = join_request()
    documents = request["documents"]
    facts = documents["contract"]
    facts["description"] = "A very long description. " * 400
    facts["replay"] = None

    contract, metadata = _documents(request)

    handler = HANDLER_MODULES[PRIMARY]
    assert contract["description"] == facts["description"]
    assert contract["contract_version"] == facts["contract_version"]
    assert contract["node_type"] == facts["node_type"]
    assert contract["event_bus"] == facts["event_bus"]
    assert contract["runtime_dispatch"] == {
        **facts["runtime_dispatch"],
        "on_demand": {
            "command": f"uv run python -m {handler} --handler HandlerBedAdmitCompute",
            "owner": facts["runtime_dispatch"]["on_demand"]["owner"],
        },
    }
    assert contract["descriptor"] == {
        **{k: v for k, v in facts["descriptor"].items() if v is not None},
        "timeout_ms": documents["timeout_ms"],
    }
    assert contract["metadata"] == {
        **facts["metadata"],
        "ticket": documents["ticket"],
    }
    assert "replay" not in contract
    assert metadata == {
        "name": NODE,
        "entry_points": {"onex.nodes": {NODE: f"omnimarket.nodes.{NODE}"}},
        **documents["metadata"],
    }


def test_joined_frames_give_one_node_read_by_a_loader_that_refuses_a_key_twice() -> (
    None
):
    with pytest.raises(ValueError, match="a key twice"):
        read_document("name: a\nname: b\n")


def test_joined_frames_give_one_node_with_a_header_for_each_document() -> None:
    request = join_request()
    request["documents"]["header"] = ["The contract.", ""]
    request["documents"]["metadata_header"] = []

    files = _files(request)

    assert files[CONTRACT].startswith("# The contract.\n#\nname: ")
    assert files[METADATA].startswith("name: ")


def test_joined_frames_give_one_node_with_keys_in_the_order_given() -> None:
    request = join_request()
    request["documents"]["contract"]["runtime_profiles"] = []
    plain_contract, plain_metadata = _documents(request)
    orders = [
        ("contract.yaml", "", list(reversed(plain_contract))),
        ("contract.yaml", "descriptor", list(reversed(plain_contract["descriptor"]))),
        ("metadata.yaml", "", list(reversed(plain_metadata))),
    ]
    request["documents"]["key_orders"] = [
        {"document": document, "path": path, "keys": keys}
        for document, path, keys in orders
    ]

    contract, metadata = _documents(request)

    assert (contract, metadata) == (plain_contract, plain_metadata)
    assert list(contract) == orders[0][2]
    assert list(contract["descriptor"]) == orders[1][2]
    assert list(metadata) == orders[2][2]
    assert list(contract["metadata"]) == list(plain_contract["metadata"])


def _bare_body(request: dict[str, Any], index: int) -> None:
    """Give one member the stored answer alone, without the decision's docstring."""
    layout = request["members"][index]["layout"]
    body = layout["frame"]["bodies"][0]
    head = body["source"].split('    """', 1)[0]
    body["source"] = head + "".join(
        f"    {line}\n" for line in ANSWERS[METHODS[index]].splitlines()
    )
    redigest(layout)


def _rule(request: dict[str, Any], index: int, rule: str) -> None:
    """Give the protocol method of one member another written rule."""
    frame = request["members"][index]["layout"]["frame"]
    method = METHODS[index]
    frame["protocol_source"] = frame["protocol_source"].replace(
        f'"""Answer {method}."""', f'"""{rule}\n        """'
    )


def _docstring(source: str, method: str) -> str | None:
    return next(
        ast.get_docstring(node)
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == method
    )


@pytest.mark.parametrize("index", range(4), ids=NODE_NAMES)
def test_joined_frames_give_one_node_keeping_the_docstring_of_each_body(
    index: int,
) -> None:
    files = _files(join_request())

    method = METHODS[index]
    assert _docstring(files[HANDLERS[index]], method) == f"Answer {method}."


def test_joined_frames_give_one_node_with_the_rule_written_into_a_bare_body() -> None:
    request = join_request()
    _bare_body(request, 0)
    rule = "Say how much water.\n\n        need: what is missing."
    _rule(request, 0, rule)
    bare = _files(request)[HANDLERS[0]]
    assert _docstring(bare, METHODS[0]) is None
    request["decisions_with_protocol_docstring"] = ["bed_plan"]

    written = _files(request)[HANDLERS[0]]

    assert _docstring(written, METHODS[0]) == (
        "Say how much water.\n\nneed: what is missing."
    )
    assert '    """Say how much water.\n\n    need: what is missing.\n    """\n' in (
        written
    )
    assert statements_of(written, METHODS[0]) == statements_of(
        body_of(METHODS[0], ANSWERS[METHODS[0]]), METHODS[0]
    )


def test_joined_frames_give_one_node_with_a_protocol_class_left_bare() -> None:
    request = join_request()
    request["bare_protocol_classes"] = ["ProtocolBedAdmitter"]

    tree = ast.parse(_files(request)[PROTOCOLS])

    docstrings = {
        node.name: ast.get_docstring(node)
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    bare = docstrings.pop("ProtocolBedAdmitter")
    assert bare is None
    assert set(docstrings.values()) == {"One method: the handler's ``handle``."}
    text = _files(request)[PROTOCOLS]
    assert "class ProtocolBedAdmitter(Protocol):\n    def handle(" in text


def test_joined_frames_give_one_node_with_one_name_per_line_where_asked() -> None:
    plain = _files(join_request())
    path = HANDLERS[0]
    line = next(
        item
        for item in plain[path].splitlines()
        if item.startswith(f"from {MODELS_MODULE} import ")
        or item.startswith(f"from {ENUMS_MODULE} import ")
    )
    module, names = line.removeprefix("from ").split(" import ")
    request = join_request()
    request["one_name_per_line_imports"] = [{"path": path, "module": module}]

    written = _files(request)

    block = "".join(f"    {name},\n" for name in names.split(", "))
    assert written[path] == plain[path].replace(
        line, f"from {module} import (\n{block})"
    )
    assert {k: v for k, v in written.items() if k != path} == {
        k: v for k, v in plain.items() if k != path
    }


def test_joined_frames_give_one_node_twice_from_one_request_with_every_fact() -> None:
    request = join_request()
    _bare_body(request, 0)
    request["decisions_with_protocol_docstring"] = ["bed_plan"]
    request["bare_protocol_classes"] = ["ProtocolBedPlanner"]

    assert _files(request) == _files(request)


def test_joined_frames_give_one_node_with_the_rule_of_a_later_members_protocol() -> (
    None
):
    request = join_request()
    _bare_body(request, 2)
    _rule(request, 2, "Say how much fits.\n\n        litres: the smaller.")
    bare = _files(request)[HANDLERS[2]]
    assert _docstring(bare, METHODS[2]) is None
    request["decisions_with_protocol_docstring"] = ["bed_apply"]

    written = _files(request)[HANDLERS[2]]

    signature = (
        f"def {METHODS[2]}(plan: ModelBedPlan, tank_litres: int) -> ModelBedPlan:\n"
    )
    rule = '    """Say how much fits.\n\n    litres: the smaller.\n    """\n'
    assert written == bare.replace(signature, f"{signature}{rule}")


def test_joined_frames_give_one_node_with_an_alias_kept_one_name_per_line() -> None:
    aliased = layout_request(
        1,
        imports=["from typing import cast", "from itertools import chain as joined"],
        answer=ANSWERS["admit_bed"].replace("itertools.chain", "joined"),
    )
    request = join_request()
    request["members"][1]["layout"] = aliased
    plain = _files(request)
    line = "from itertools import chain as joined"
    request["one_name_per_line_imports"] = [
        {"path": HANDLERS[1], "module": "itertools"}
    ]

    written = _files(request)

    assert written[HANDLERS[1]] == plain[HANDLERS[1]].replace(
        line, "from itertools import (\n    chain as joined,\n)"
    )
    assert {key: text for key, text in written.items() if key != HANDLERS[1]} == {
        key: text for key, text in plain.items() if key != HANDLERS[1]
    }


def test_joined_frames_give_one_node_without_an_import_of_the_file_itself() -> None:
    reason = (
        "class EnumWaterReason(StrEnum):\n"
        '    DRY = "dry"\n    CAPPED = "capped"\n    BUSY = "busy"\n'
    )
    dose = (
        "class ModelBedDose(BaseModel):\n    litres: int\n    reason: EnumWaterReason\n"
    )
    own_enum = layout_request(
        2,
        parameters="dose: ModelBedDose",
        returns="ModelBedDose",
        answer="return ModelBedDose(litres=dose.litres, reason=dose.reason)\n",
        classes=((reason, "EnumWaterReason"), (dose, "ModelBedDose")),
        files={
            ENUMS: ["ModelBedDose"],
            MODELS: [
                "ModelBedApplyComputeRequest",
                "ModelBedApplyComputeResult",
            ],
        },
        existing=[("EnumWaterReason", ENUMS_MODULE)],
    )
    request = join_request()
    request["members"][2]["layout"] = own_enum

    written = _files(request)[ENUMS]

    assert written == (
        "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n"
        "# SPDX-License-Identifier: MIT\n"
        '"""The words the watering node answers with."""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        "from enum import StrEnum\n"
        "\n"
        "from pydantic import BaseModel, ConfigDict\n"
        "\n"
        "\n"
        "class EnumCrop(StrEnum):\n"
        '    """One closed set of the protocol."""\n'
        "\n"
        '    KALE = "kale"\n'
        '    BEAN = "bean"\n'
        "\n"
        "\n"
        "class EnumWaterReason(StrEnum):\n"
        '    """One closed set of the protocol."""\n'
        "\n"
        '    DRY = "dry"\n'
        '    CAPPED = "capped"\n'
        '    BUSY = "busy"\n'
        "\n"
        "\n"
        "class ModelBedDose(BaseModel):\n"
        '    """A record of the protocol."""\n'
        "\n"
        '    model_config = ConfigDict(frozen=True, extra="forbid")\n'
        "\n"
        "    litres: int\n"
        "    reason: EnumWaterReason\n"
    )


def test_joined_frames_give_one_node_with_two_imports_nobody_uses() -> None:
    request = join_request()
    request["members"][0]["layout"] = layout_request(
        0, imports=["from decimal import ROUND_DOWN as load"]
    )
    request["members"][2]["layout"] = layout_request(
        2, imports=["from json import loads as load"]
    )

    assert _files(request) == _files(join_request())
