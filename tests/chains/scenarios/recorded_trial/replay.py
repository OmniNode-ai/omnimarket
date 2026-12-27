# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one node's recorded cases, with or without one planted fault (OMN-28227).

``python -m tests.chains.scenarios.recorded_trial.replay <node> [<fault>]`` prints one
line of JSON: for each case, null when it holds, else why it does not. A fault is
applied to the module's text in memory before the module is first imported, so each
run is a fresh interpreter and the source tree is never written.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import CodeType, ModuleType

from tests.chains.scenarios.recorded_trial.faults import FAULTS

_SOURCE = Path(__file__).resolve().parents[4] / "src"
RESULT_PREFIX = "REPLAY "


def faulted_text(node_name: str, fault: str) -> tuple[str, Path, str]:
    """The faulted module's name, its file and its text with the fault applied."""
    relative, faults = FAULTS[node_name]
    path = _SOURCE / "omnimarket" / "nodes" / node_name / relative
    text = path.read_text(encoding="utf-8")
    for old, new in faults[fault]:
        if text.count(old) != 1:
            raise AssertionError(
                f"{node_name} {fault}: the text to replace is there "
                f"{text.count(old)} times, not once"
            )
        text = text.replace(old, new)
    module = ".".join(path.relative_to(_SOURCE).with_suffix("").parts)
    return module, path, text


class _FaultedLoader(importlib.machinery.SourceFileLoader):
    def __init__(self, name: str, path: str, text: str) -> None:
        super().__init__(name, path)
        self._text = text
        self.loaded = False

    def get_code(self, fullname: str) -> CodeType:
        # Never the cached byte code of the unfaulted file, and never a new one.
        self.loaded = True
        return compile(self._text, self.path, "exec")


class _FaultedFinder(importlib.abc.MetaPathFinder):
    def __init__(self, loader: _FaultedLoader) -> None:
        self._loader = loader

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname != self._loader.name:
            return None
        return importlib.util.spec_from_file_location(
            fullname, self._loader.path, loader=self._loader
        )


def _plant(node_name: str, fault: str) -> _FaultedLoader:
    module, path, text = faulted_text(node_name, fault)
    if module in sys.modules:
        raise AssertionError(f"{module} was imported before the fault was planted")
    loader = _FaultedLoader(module, str(path), text)
    sys.meta_path.insert(0, _FaultedFinder(loader))
    return loader


async def _replay(node_name: str, folder: Path) -> dict[str, str | None]:
    assertions = importlib.import_module(
        "omnimarket.handlers.chain_scenarios.assertions"
    )
    errors = importlib.import_module("omnimarket.handlers.chain_scenarios.errors")
    recorded = importlib.import_module("tests.chains.scenarios.recorded_trial.loader")
    subject = recorded.recorded_node(node_name, folder)
    verdicts: dict[str, str | None] = {}
    for case in subject.scenario.cases:
        try:
            run = await subject.run(case)
            assertions.assert_scenario(run, case, subject.scenario)
        except errors.ChainScenarioAssertionError as exc:
            verdicts[case.case_name] = f"{exc.code.value}: {exc}"[:600]
        except Exception as exc:  # the case could not be run: it stays counted
            verdicts[case.case_name] = f"CANNOT_RUN: {type(exc).__name__}: {exc}"[:600]
        else:
            verdicts[case.case_name] = None
    return verdicts


def main(arguments: Sequence[str]) -> None:
    node_name, *rest = arguments
    loader = _plant(node_name, rest[0]) if rest else None
    sets = importlib.import_module("tests.chains.scenarios.recorded_trial.sets")
    os.environ.update(sets.LANE_SETTINGS.get(node_name, {}))
    with tempfile.TemporaryDirectory(prefix="recorded-trial-") as folder:
        verdicts = asyncio.run(_replay(node_name, Path(folder)))
    if loader is not None and not loader.loaded:
        raise AssertionError(f"{loader.name} was never imported: no fault was run")
    sys.stdout.write(RESULT_PREFIX + json.dumps(verdicts) + "\n")


if __name__ == "__main__":
    main(sys.argv[1:])
