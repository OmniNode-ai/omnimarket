# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EFFECT handler: read the wheel, the source tree and the clean venv into the compute node's typed input.

The only place the installed-wheel import check touches the filesystem or starts a
process. The paired COMPUTE node (``node_installed_wheel_import_check_compute``)
receives explicit facts and decides; nothing here decides.

The import probe runs in the clean venv's interpreter with ``-I`` (no user site, no
script directory, no current directory on ``sys.path``) from an empty temporary
directory, so a module can only import from the installed wheel. A module that
imports from anywhere outside ``site-packages`` is reported as a failure too.
"""

import json
import re
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Final

from omnimarket.models.installed_wheel_import_check import (
    ModelImportProbeOutcome,
    ModelInstalledWheelImportCheckInput,
    ModelSourceModule,
)
from omnimarket.nodes.node_installed_wheel_import_check_compute.handlers.handler_installed_wheel_import_check import (
    normalise_distribution,
)
from omnimarket.nodes.node_installed_wheel_import_check_effect.models import (
    ModelInstalledWheelImportGatherRequest,
)

_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
_PROBE_TIMEOUT_SECONDS: Final[int] = 900

# Runs inside the clean venv. stdin: JSON list of modules (a wheel ships thousands, past the
# per-argument limit); argv: project distribution name.
# stdout: one JSON object {failures, resolved_import_names}.
_PROBE: Final[str] = r"""
import importlib, importlib.metadata as md, json, re, sys
from pathlib import Path
modules = json.loads(sys.stdin.read())
dist = sys.argv[1]
failures = []
for module in modules:
    try:
        imported = importlib.import_module(module)
    except BaseException as exc:
        failures.append({"module": module, "error_type": type(exc).__name__,
                         "message": str(exc)[:500],
                         "missing_name": getattr(exc, "name", None) or "",
                         "packaging_error": isinstance(exc, (ImportError, SyntaxError, NameError, AttributeError))})
        continue
    origin = getattr(imported, "__file__", None)
    if origin is not None and "site-packages" not in Path(origin).parts:
        failures.append({"module": module, "error_type": "NotInstalled", "message": "", "origin": origin})
name_re = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
def norm(n):
    return re.sub(r"[-_.]+", "_", n).lower()
closure, queue = set(), []
for req in md.requires(dist) or []:
    if "extra ==" in req.replace("'", '"').replace('extra==', 'extra =='):
        continue
    queue.append(norm(name_re.match(req).group(0)))
while queue:
    cur = queue.pop()
    if cur in closure:
        continue
    closure.add(cur)
    try:
        sub = md.requires(cur) or []
    except md.PackageNotFoundError:
        continue
    for req in sub:
        if "extra ==" in req.replace("'", '"').replace('extra==', 'extra =='):
            continue
        queue.append(norm(name_re.match(req).group(0)))
names = sorted(i for i, ds in md.packages_distributions().items() if any(norm(d) in closure for d in ds))
print(json.dumps({"failures": failures, "resolved_import_names": names}))
"""


def _requirement_name(requirement: str) -> str | None:
    match = _NAME_RE.match(requirement.strip())
    return normalise_distribution(match.group(0)) if match else None


def wheel_module_names(wheel: Path) -> list[str]:
    modules: set[str] = set()
    with zipfile.ZipFile(wheel) as archive:
        for entry in archive.namelist():
            if not entry.endswith(".py") or ".data/" in entry or ".dist-info/" in entry:
                continue
            parts = entry.removesuffix(".py").split("/")
            if parts[-1] == "__main__":
                continue
            if parts[-1] == "__init__":
                parts = parts[:-1]
            if parts:
                modules.add(".".join(parts))
    return sorted(modules)


class HandlerInstalledWheelImportGather:
    def handle(
        self, request: ModelInstalledWheelImportGatherRequest
    ) -> ModelInstalledWheelImportCheckInput:
        root = Path(request.root)
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]
        modules = wheel_module_names(Path(request.wheel))
        requirements: list[str] = list(project.get("dependencies", []))
        for group in project.get("optional-dependencies", {}).values():
            requirements.extend(group)
        declared = sorted(
            {n for r in requirements if (n := _requirement_name(r)) is not None}
        )
        # Packaged test modules import the repo-root ``tests``/``scripts`` packages, which
        # no wheel ships; they are not runtime code, so the probe skips them.
        probe_modules = [m for m in modules if "tests" not in m.split(".")]
        probe = self._probe(request.venv_python, probe_modules, project["name"])
        shipped = sorted({m.split(".")[0] for m in modules})
        return ModelInstalledWheelImportCheckInput(
            wheel_modules=tuple(modules),
            import_failures=probe.failures,
            sources=tuple(self._sources(root, shipped)),
            shipped_packages=tuple(shipped),
            declared_distributions=tuple(declared),
            resolved_import_names=probe.resolved_import_names,
            stdlib_modules=tuple(sorted(sys.stdlib_module_names)),
        )

    @staticmethod
    def _probe(
        venv_python: str, modules: list[str], dist: str
    ) -> ModelImportProbeOutcome:
        with tempfile.TemporaryDirectory() as empty:
            done = subprocess.run(
                [venv_python, "-I", "-c", _PROBE, dist],
                input=json.dumps(modules),
                cwd=empty,
                capture_output=True,
                text=True,
                timeout=_PROBE_TIMEOUT_SECONDS,
                check=False,
            )
        if done.returncode != 0:
            raise RuntimeError(
                f"the import probe exited {done.returncode} in the clean venv: {done.stderr[-2000:]}"
            )
        return ModelImportProbeOutcome.model_validate_json(
            done.stdout.strip().splitlines()[-1]
        )

    @staticmethod
    def _sources(root: Path, shipped: list[str]) -> list[ModelSourceModule]:
        sources: list[ModelSourceModule] = []
        for package in shipped:
            for base in (root / "src" / package, root / package):
                if base.is_dir():
                    sources.extend(
                        ModelSourceModule(
                            path=path.relative_to(root).as_posix(),
                            text=path.read_text(encoding="utf-8"),
                        )
                        for path in sorted(base.rglob("*.py"))
                    )
                    break
        return sources
