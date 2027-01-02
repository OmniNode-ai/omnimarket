# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Small JSON witnesses from the declared model. No deployment files or store reads."""

from __future__ import annotations

from re import _parser, search
from typing import Any

from omnimarket.nodes.node_factory_floor_publish_effect.runtime_cost_setting import (
    _deadline_ms,
    load_runtime,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    CLIENT_HEADER_SET,
    KAFKA_MAX_TOPIC_CHARS,
)
from tests.nodes.node_floor_simple_effect.mvp_support import overlay_dict

Schema = dict[str, Any]
_STAMP = "2000-01-01T00:00:00Z"
_TEXT = (
    "example",
    "EXAMPLE",
    "https://example.invalid/",
    "/example",
    "example/example",
    "* * * * *",
    "llm.anthropic.example",
    "env:EXAMPLE",
    "a" * 64,
    "a" * 40,
    "1.0.0",
    "1",
    "OMN-28621",
    "example@example.invalid",
    _STAMP,
)


def _resolve(root: Schema, field: Schema) -> Schema:
    if "$ref" in field:
        return _resolve(root, root["$defs"][field["$ref"].split("/")[-1]])
    for union in ("anyOf", "oneOf"):
        if union in field:
            return _resolve(
                root, next(x for x in field[union] if x.get("type") != "null")
            )
    return field


_CATEGORY = {"CATEGORY_DIGIT": "1", "CATEGORY_WORD": "a", "CATEGORY_SPACE": " "}


def _shortest(tree: Any) -> str:
    """A short match of a parsed pattern; an unhandled construct raises."""
    text = ""
    for op, arg in tree:
        match str(op):
            case "LITERAL":
                text += chr(arg)
            case "RANGE":
                text += chr(arg[0])
            case "CATEGORY":
                text += _CATEGORY[str(arg)]
            case "IN":
                text += _shortest(arg[:1])
            case "MAX_REPEAT" | "MIN_REPEAT":
                text += _shortest(arg[2]) * arg[0]
            case "SUBPATTERN":
                text += _shortest(arg[3])
            case "BRANCH":
                text += _shortest(arg[1][0])
            case "AT":
                pass
            case _:
                raise AssertionError(f"No synthetic text for pattern part {op}")
    return text


def _fits(schema: Schema, value: str) -> bool:
    longest = schema.get("maxLength", len(value))
    return schema.get("minLength", 1) <= len(value) <= longest and bool(
        search(schema.get("pattern", ""), value)
    )


def _publisher_limits() -> Schema:
    runtime = load_runtime()
    steps = {step.name: 1 for step in (*runtime.steps, *runtime.after_publish_steps)}
    cost = next(step for step in runtime.steps if step.name == "cost_throughput")
    steps[cost.name] = _deadline_ms(cost.module) // 1000 + 1
    return {
        "step_timeout_seconds": steps,
        "cycle_bound_seconds": sum(steps.values())
        + sum(runtime.declared_longest_path().values()),
    }


def _relationships(root: Schema, schema: Schema, doc: Schema) -> Schema:
    """Rules checked by model validators that JSON Schema cannot express."""
    match schema.get("title"):
        case "ModelMvpLaunchOverlay":
            return overlay_dict()
        case "ModelRsdDigitRule":
            doc.update(control=[0, 1, 2], v11=[3, 4, 5], v2=[6, 7, 8, 9])
        case "ModelFactoryFloorCostSetting":
            doc["limits"] = _publisher_limits()
        case "ModelDevRollWindowGatePolicy":
            doc["issuer_repository_pattern"] = "(?P<repository>example)"
            doc["store"] = _value(root, root["$defs"]["ModelDevRollGateFileStore"])
        case "ModelLandingWorkerLimitsOverlay":
            doc["lease_cap_s"] = sum(
                doc[k] for k in ("wait_max_s", "engine_min_s", "push_reserve_s")
            )
        case "ModelSprintCloserLimits":
            doc["activity_heartbeat_timeout_seconds"] = (
                doc["activity_heartbeat_interval_seconds"] + 1
            )
        case "ModelWatermarkVolume":
            doc["page_percent"] = doc["warn_percent"] + 1
        case "ModelNutLowBatteryHost":
            doc["runtime_low_seconds"] = 2 * doc["stop_seconds"]
        case "ModelLimitsOverlay":
            doc.update(
                max_wire_topic_chars=KAFKA_MAX_TOPIC_CHARS,
                max_topic_chars=len("example"),
                max_inflight_bytes=doc["max_body_bytes"] + doc["chunk_headroom_bytes"],
                max_header_count=len(CLIENT_HEADER_SET),
            )
        case "ModelFloorFillConfig":
            doc.update(
                reserved_timeout_seconds=doc["command_timeout_seconds"] + 1,
                stopped_runner_command=["{brief}"],
                remote_argv=["{argv}"],
            )
        case "ModelFloorFillLiveSettings":
            doc["plan_file_pattern"] = "{line_id}"
        case "ModelHostRetention":
            doc["age_classes"] = [_value(root, root["$defs"]["ModelAgeClass"])]
        case "ModelHostReadSettings":
            doc["command"] = ["{host}"]
        case "ModelLabFallbackDnsHost":
            doc["servers"] = ["192.0.2.1"]
        case "ModelLocalEndpoint":
            doc.update(endpoint_url="https://example.invalid/", model_name="example")
        case "ModelDelegationBackendPlacement":
            doc["fallback_for"] = ["example"]
        case "ModelConsumeConcurrencyEntry":
            doc["max_in_flight_records"] = _value(
                root, schema["properties"]["max_in_flight_records"]
            )
        case "ModelDeclaredSettingsOverlay":
            doc["declared_repo_variables"] = []
        case "CodeJobEventSettings":
            doc["bus_lane"] = "example"
        case "ModelCodeBudgetOverlay":
            doc.update(
                class_budgets_s={"example": 1},
                input_ceilings={"example": {"example": 1}},
            )
        case "ModelRuntimeResourcesSettings":
            return {"example": {}}
        case "ModelJ16Join":
            doc["to_piece"] = doc["from_piece"] + 1
        case "ModelRefusedJoin":
            doc["to_piece"] = doc["from_piece"] + 1
            doc["upstream"]["piece"] = doc["from_piece"]
    return doc


def _value(root: Schema, field: Schema, name: str = "") -> Any:
    schema = _resolve(root, field)
    if not schema:
        return 1  # A field typed as any JSON value.
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    match schema.get("type"):
        case "object":
            if schema.get("minProperties"):
                entry = schema.get("additionalProperties") or next(
                    iter(schema["patternProperties"].values())
                )
                return {"example": _value(root, entry)}
            fields = schema.get("properties", {})
            keys = schema.get("required", [])
            if schema is root and not keys:
                # Even a model with all defaults needs a nonempty store record.
                keys = list(fields)[:1]
            doc = {k: _value(root, fields[k], k) for k in keys}
            return _relationships(root, schema, doc)
        case "array":
            if name == "responders":
                return [{"tier": "openrouter"}]
            if name == "umbrella_tickets":
                return ["OMN-28621"]
            count = schema.get("minItems", 0) or int(name in {"never_send", "runners"})
            return [_value(root, schema["items"]) for _ in range(count)]
        case "boolean":
            return True
        case "integer" | "number":
            return schema.get("minimum", schema.get("exclusiveMinimum", 0) + 1)
        case "null":
            return None
        case "string":
            if name == "captured_at" or schema.get("format") == "date-time":
                return _STAMP
            if name in {"directory", "remote_dir", "history_root"}:
                return "/example"
            if name in {"gateway_url", "jwks_url"}:
                return "https://example.invalid/"
            if name == "token_ref":
                return "env:EXAMPLE"
            pattern = schema.get("pattern", "")
            for value in _TEXT:
                if _fits(schema, value):
                    return value
            value = _shortest(_parser.parse(pattern))
            if _fits(schema, value):
                return value
    raise AssertionError(f"No synthetic value for {name}: {schema}")


def example(root: Schema, path: str | None = None) -> Any:
    """A whole document or the value at a declared path, including map and list items."""
    if path is None:
        return _value(root, root)
    if path == "archive_roots/{host}":
        return "/example"
    if path == "work_sources/integration_rows":
        return None
    if path in {"declared_repo_variables", "declared_build_args"}:
        return []
    field = root
    for segment in path.split("/"):
        schema = _resolve(root, field)
        if segment.startswith("["):
            field = schema["items"]
        elif segment.startswith("{") or "properties" not in schema:
            field = schema.get("additionalProperties") or next(
                iter(schema["patternProperties"].values())
            )
        elif segment in schema["properties"]:
            field = schema["properties"][segment]
        elif schema.get("additionalProperties") is True:
            # An open-keyed vocabulary: its named lists are lists of strings.
            field = {"type": "array", "minItems": 1, "items": {"type": "string"}}
        else:
            field = schema["properties"][segment]
    return _value(root, field, segment)
