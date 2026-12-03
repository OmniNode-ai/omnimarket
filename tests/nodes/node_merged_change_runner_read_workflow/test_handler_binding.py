# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every handler module of the runner read node is bound by its contract (canonical file shape)."""

from pathlib import Path

import yaml

NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_merged_change_runner_read_workflow"
)


def test_every_handler_module_is_bound_by_the_contract() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    bound = {
        entry["handler"]["module"].rsplit(".", 1)[-1]
        for entry in contract["handler_routing"]["handlers"]
    }
    handlers = {p.stem for p in (NODE / "handlers").glob("handler_*.py")}
    assert handlers
    assert handlers <= bound, sorted(handlers - bound)
