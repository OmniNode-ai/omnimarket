# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings records product code reads and no settable_settings row declares (OMN-28283).

Exemplar followed: test_p0_checks_setting_omn28115.py (the contract rows are read through the same support).
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

import pytest
import yaml

import omnimarket
from tests.unit.nodes.node_overlay_setting_set.support import contract

pytestmark = pytest.mark.unit

PACKAGE = Path(omnimarket.__file__).parent
YAML_PATH = Path(__file__).parent / "unsettable_records.yaml"

FROZEN_RECORDS = frozenset(
    {
        "claude_code_hook_adapter",
        "delegation_step_order",
        "node_branch_deploy_request_entry",
        "node_ci_red_decision_shadow_effect",
        "node_ci_red_shadow_report_effect",
        "node_delegation_backend_results_effect",
        "node_delegation_completion_rate_compute",
        "node_delegation_completion_rate_effect",
        "node_delegation_receipt_verdict_compute",
        "node_dev_proof_tenant_token_effect",
        "node_gateway_batch_pull_effect",
        "node_host_drift_check_effect",
        "node_install_canary_effect",
        "node_llm_delegation_call_effect",
        "node_runtime_bus_forward_effect",
        "node_stability_gateway_key_provision_effect",
        "node_tenant_api_key_effect",
        "node_tenant_outbox_flush_effect",
        "node_tenant_provision_effect",
        "pr_polish_dispatch",
    }
)

FROZEN_UNRESOLVED = frozenset(
    {
        (
            "nodes/node_delegation_check_probe_effect/handlers/adapter_gateway.py",
            "GATEWAY_OVERLAY_BY_TARGET[target]",
        ),
        (
            "nodes/node_floor_delegation_history_effect/handlers/handler_floor_delegation_history.py",
            "contract.overlay_id",
        ),
        (
            "nodes/node_lab_fill_temporal_effect/runtime_lane_queue_fill.py",
            "overlay_id",
        ),
        (
            "nodes/node_rsd_handover_check_effect/runtime_rsd_handover_check.py",
            "policy.overlay_id",
        ),
        ("nodes/node_secret_store_effect/runtime_secret_store_cli.py", "setting"),
    }
)


def strings(tree):
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if (
                isinstance(target, ast.Name)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                out[target.id] = node.value.value
    return out


def read_records(package):
    found, unresolved = defaultdict(list), []
    for file in sorted(package.rglob("*.py")):
        text = file.read_text(encoding="utf-8")
        if "load_store_setting(" not in text:
            continue
        tree = ast.parse(text)
        here = strings(tree)
        imported = {
            a.asname or a.name: (n.module, a.name)
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom) and n.module
            for a in n.names
        }
        for call in ast.walk(tree):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "load_store_setting"
            ):
                continue
            arg = (
                call.args[0]
                if call.args
                else next(
                    (k.value for k in call.keywords if k.arg == "overlay_id"), None
                )
            )
            name = (
                arg.value
                if isinstance(arg, ast.Constant)
                else here.get(getattr(arg, "id", ""))
            )
            if name is None and isinstance(arg, ast.Name) and arg.id in imported:
                module, original = imported[arg.id]
                base = package.parent / module.replace(".", "/")
                for path in (base.with_suffix(".py"), base / "__init__.py"):
                    if path.is_file():
                        name = strings(ast.parse(path.read_text(encoding="utf-8"))).get(
                            original
                        )
                        break
            if name:
                found[name].append(file)
            else:
                unresolved.append((file, ast.unparse(arg) if arg is not None else "?"))
    return found, unresolved


def problems(
    found, unresolved, rows, listed_records, listed_unresolved, package
) -> list[str]:
    msgs = []
    listed_rec_names = {r["record"] for r in listed_records}
    listed_unres_pairs = {(u["read_by"], u["argument"]) for u in listed_unresolved}

    for record, files in found.items():
        if record not in rows and record not in listed_rec_names:
            rel = [str(f.relative_to(package)) for f in files]
            msgs.append(
                f"Record '{record}' read in {', '.join(rel)} is not in settable_settings rows and not listed in unsettable_records.yaml"
            )

    for entry in listed_records:
        record = entry["record"]
        if record in rows:
            msgs.append(
                f"Listed record '{record}' (read in {entry['read_by']}) now has a settable_settings row and should be removed from unsettable_records.yaml"
            )

    for record, files in found.items():
        if record in listed_rec_names:
            entry = next(e for e in listed_records if e["record"] == record)
            listed_path = entry["read_by"]
            actual_paths = {str(f.relative_to(package)) for f in files}
            if listed_path not in actual_paths:
                msgs.append(
                    f"Listed record '{record}' has read_by '{listed_path}' but is read in {', '.join(sorted(actual_paths))}"
                )

    for entry in listed_records:
        record = entry["record"]
        if record not in found:
            msgs.append(
                f"Listed record '{record}' is no longer read (listed as read in {entry['read_by']}) and should be removed from unsettable_records.yaml"
            )

    for file, arg_expr in unresolved:
        rel = str(file.relative_to(package))
        if (rel, arg_expr) not in listed_unres_pairs:
            msgs.append(
                f"Unresolved call '{arg_expr}' in {rel} is not listed in unsettable_records.yaml"
            )

    for entry in listed_unresolved:
        pair = (entry["read_by"], entry["argument"])
        if pair not in {(str(f.relative_to(package)), a) for f, a in unresolved}:
            msgs.append(
                f"Listed unresolved entry '{entry['argument']}' in {entry['read_by']} is no longer present in product code"
            )

    return msgs


def _load_yaml():
    with open(YAML_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _get_rows():
    return {row["overlay_id"] for row in contract()["settable_settings"]}


def test_unsettable_record_problems_over_real_package_is_empty():
    data = _load_yaml()
    listed_records = data.get("records", [])
    listed_unresolved = data.get("unresolved", [])
    rows = _get_rows()
    found, unresolved = read_records(PACKAGE)
    msgs = problems(found, unresolved, rows, listed_records, listed_unresolved, PACKAGE)
    assert msgs == [], "\n".join(msgs)


def test_unsettable_record_frozen_set():
    data = _load_yaml()
    listed_records = data.get("records", [])
    listed_unresolved = data.get("unresolved", [])

    listed_names = {r["record"] for r in listed_records}
    listed_pairs = {(u["read_by"], u["argument"]) for u in listed_unresolved}

    assert listed_names - FROZEN_RECORDS == set(), (
        f"Records in YAML not in frozen set: {listed_names - FROZEN_RECORDS}"
    )
    assert listed_pairs - FROZEN_UNRESOLVED == set(), (
        f"Unresolved pairs in YAML not in frozen set: {listed_pairs - FROZEN_UNRESOLVED}"
    )

    assert len(listed_names) == len(listed_records), "Duplicate record names in YAML"
    assert len(listed_pairs) == len(listed_unresolved), (
        "Duplicate unresolved pairs in YAML"
    )

    for entry in listed_records:
        assert entry.get("decides"), f"Record '{entry['record']}' has empty decides"
    for entry in listed_unresolved:
        assert entry.get("decides"), (
            f"Unresolved '{entry['argument']}' has empty decides"
        )


def test_unsettable_record_planted_literal(tmp_path: Path) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "planted.py").write_text(
        'from x import load_store_setting\nload_store_setting("planted_record", object)\n',
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)
    msgs = problems(found, unresolved, set(), [], [], pkg)
    assert len(msgs) == 1
    assert "planted_record" in msgs[0]
    assert "planted.py" in msgs[0]


def test_unsettable_record_planted_imported_constant(tmp_path: Path) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "names.py").write_text('NAME = "planted_record"\n', encoding="utf-8")
    (pkg / "planted.py").write_text(
        "from x import load_store_setting\nfrom omnimarket.names import NAME\nload_store_setting(NAME, object)\n",
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)
    msgs = problems(found, unresolved, set(), [], [], pkg)
    assert len(msgs) == 1
    assert "planted_record" in msgs[0]
    assert "planted.py" in msgs[0]


def test_unsettable_record_planted_unresolved_call(tmp_path: Path) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "planted.py").write_text(
        "from x import load_store_setting\nload_store_setting(cfg.overlay_id, object)\n",
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)
    msgs = problems(found, unresolved, set(), [], [], pkg)
    assert len(msgs) == 1
    assert "cfg.overlay_id" in msgs[0]
    assert "planted.py" in msgs[0]


def test_unsettable_record_handmade_listed_with_row_and_no_longer_read(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "reads_a.py").write_text(
        'from x import load_store_setting\nload_store_setting("record_a", object)\n',
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)

    listed_records = [
        {"record": "record_a", "read_by": "reads_a.py", "decides": "something"},
        {"record": "record_gone", "read_by": "reads_a.py", "decides": "something"},
    ]
    rows = {"record_a"}

    msgs = problems(found, unresolved, rows, listed_records, [], pkg)
    assert any("record_a" in m and "row" in m for m in msgs), (
        f"Expected row message for record_a, got: {msgs}"
    )
    assert any("record_gone" in m and "no longer" in m for m in msgs), (
        f"Expected gone message for record_gone, got: {msgs}"
    )
