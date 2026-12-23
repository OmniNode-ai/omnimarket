# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one node's recorded cases in a fresh interpreter, healthy or with one fault planted.

``python -m tests.chains.scenarios.recorded_trial.run_node <node> <healthy|M1|M2|M3> <dir>``
prints one JSON object: case name to ``null`` when the case holds, else why it is red.
A fresh interpreter keeps a planted fault out of every other import.
"""

from __future__ import annotations

import asyncio
import importlib.abc
import importlib.machinery
import importlib.util
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from types import CodeType, ModuleType

import yaml

from tests.chains.scenarios.recorded_trial.faults import PLANTED_FAULTS

HERE = Path(__file__).parent
NODES_PACKAGE = "omnimarket.nodes."
RESULT_PREFIX = "RECORDED "


class _FaultLoader(importlib.machinery.SourceFileLoader):
    """Compiles the module's source with the replacements, never from cached bytecode."""

    def __init__(
        self, name: str, path: str, edits: tuple[tuple[str, str], ...]
    ) -> None:
        super().__init__(name, path)
        self._edits = edits

    def get_code(self, fullname: str) -> CodeType:
        path = self.get_filename(fullname)
        source = Path(path).read_text(encoding="utf-8")
        for old, new in self._edits:
            found = source.count(old)
            if found != 1:
                raise ImportError(f"planted fault matches {found} times in {path}")
            source = source.replace(old, new)
        return compile(source, path, "exec", dont_inherit=True)


class _FaultFinder(importlib.abc.MetaPathFinder):
    def __init__(self, target: str, edits: tuple[tuple[str, str], ...]) -> None:
        self._target = target
        self._edits = edits
        self.planted = False

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname != self._target:
            return None
        found = importlib.machinery.PathFinder.find_spec(fullname, path)
        if found is None or found.origin is None:
            return None
        self.planted = True
        loader = _FaultLoader(fullname, found.origin, self._edits)
        return importlib.util.spec_from_file_location(
            fullname, found.origin, loader=loader
        )


def write_contract(node: str, directory: Path) -> Path:
    """The node's own contract with the recorded scenarios, written for the runner."""
    package = importlib.util.find_spec(NODES_PACKAGE + node)
    if package is None or package.origin is None:
        raise SystemExit(f"no node package {node}")
    document = yaml.safe_load(
        (Path(package.origin).parent / "contract.yaml").read_text(encoding="utf-8")
    )
    document.update(
        json.loads((HERE / "cases" / f"{node}.json").read_text(encoding="utf-8"))
    )
    path = directory / f"{node}.contract.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


async def run_cases(node: str, directory: Path) -> dict[str, str | None]:
    from omnimarket.handlers.chain_scenarios.assertions import assert_scenario
    from omnimarket.handlers.chain_scenarios.model_chain_scenario_overlay import (
        load_overlay,
    )
    from omnimarket.handlers.chain_scenarios.runner import ChainScenarioNode

    runner = ChainScenarioNode(write_contract(node, directory), load_overlay())
    verdicts: dict[str, str | None] = {}
    for case in runner.scenario.cases:
        try:
            assert_scenario(await runner.run(case), case, runner.scenario)
        except Exception as exc:  # any refusal or raise is this case's red verdict
            verdicts[case.case_name] = f"{type(exc).__name__}: {exc}"[:400]
        else:
            verdicts[case.case_name] = None
    return verdicts


def main(node: str, variant: str, directory: str) -> None:
    finder: _FaultFinder | None = None
    if variant != "healthy":
        module, faults = PLANTED_FAULTS[node]
        finder = _FaultFinder(f"{NODES_PACKAGE}{node}.{module}", faults[variant])
        sys.meta_path.insert(0, finder)
    verdicts = asyncio.run(run_cases(node, Path(directory)))
    if finder is not None and not finder.planted:
        raise SystemExit(f"{node} {variant}: the faulted module was never imported")
    sys.stdout.write("\n" + RESULT_PREFIX + json.dumps(verdicts) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:4])
