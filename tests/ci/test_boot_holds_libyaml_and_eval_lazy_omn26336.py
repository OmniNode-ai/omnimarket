# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26336: two sources of 1.0 s to 2.2 s event-loop holds in the composed boot, read under CPU contention.

The bootstrap constructs every handler and imports every handler module on the loop. Under contention the stack
sampler named (a) the pure-Python YAML parse of a node contract inside a handler constructor and (b) the class
construction of the delegation eval run models, imported through the writer module. Both stay off the loop's critical
path here: the contract parse uses libyaml's loader, and the run models load when the first run event arrives.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_ci_red_triage import (
    HandlerCiRedTriage,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_dev_head_red_dispatch import (
    HandlerDevHeadRedDispatch,
)

RUN_MODEL = (
    "omnimarket.nodes.node_projection_delegation_eval.models.model_delegation_eval_run"
)
RUN_HANDLER = "omnimarket.nodes.node_projection_delegation_eval.handlers.handler_projection_delegation_eval_run"


def _no_pure_python_parse(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("pure-Python yaml.safe_load called while a handler was built")


@pytest.mark.parametrize(
    "build",
    [
        HandlerCiRedTriage,
        HandlerDevHeadRedDispatch,
        load_contract_config,
    ],
    ids=["ci_red_triage", "dev_head_red_dispatch", "pr_landing_contract_config"],
)
def test_contract_parse_in_constructor_uses_libyaml(
    build: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(yaml, "safe_load", _no_pure_python_parse)
    build()


def _run(code: str) -> str:
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def test_importing_the_eval_writer_loads_no_run_model() -> None:
    code = (
        "import sys, json\n"
        "import omnimarket.nodes.node_projection_delegation_eval.handlers.handler_delegation_eval_writer\n"
        f"print(json.dumps({{m: m in sys.modules for m in ({RUN_MODEL!r}, {RUN_HANDLER!r})}}))\n"
    )
    loaded = json.loads(_run(code))
    assert not any(loaded.values()), loaded


def test_building_the_eval_writer_loads_no_run_model() -> None:
    code = (
        "import sys, json\n"
        "from omnimarket.nodes.node_projection_delegation_eval.handlers.handler_delegation_eval_writer import DelegationEvalProjectionWriter\n"
        "DelegationEvalProjectionWriter()\n"
        f"print(json.dumps({{m: m in sys.modules for m in ({RUN_MODEL!r}, {RUN_HANDLER!r})}}))\n"
    )
    loaded = json.loads(_run(code))
    assert not any(loaded.values()), loaded


def test_eval_package_public_names_still_resolve() -> None:
    code = (
        "import omnimarket.nodes.node_projection_delegation_eval.models as m\n"
        "import omnimarket.nodes.node_projection_delegation_eval.handlers as h\n"
        "print([n for pkg in (m, h) for n in pkg.__all__ if getattr(pkg, n, None) is None])\n"
    )
    assert _run(code) == "[]"


def test_workflow_uploads_the_sampler_records_on_every_outcome() -> None:
    from pathlib import Path

    workflow = yaml.safe_load(
        (
            Path(__file__).resolve().parents[2]
            / ".github"
            / "workflows"
            / "runtime-boot-composed.yml"
        ).read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["composed-runtime-boot"]["steps"]
    uploads = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        and "boot-check-loop-holds" in str(step.get("with", {}).get("path", ""))
    ]
    assert len(uploads) == 1
    assert uploads[0]["if"] == "always()"
    names = [step.get("name") for step in steps]
    collect = next(n for n in names if n and "collect the loop-hold sampler" in n)
    assert names.index(collect) < names.index(uploads[0]["name"])
    assert steps[names.index(collect)]["if"] == "always()"
