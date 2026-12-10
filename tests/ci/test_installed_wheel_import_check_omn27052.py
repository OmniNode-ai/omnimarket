# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27052: a packaged module that imports only from the source tree is refused.

The incident: omnibase_infra#6597 added ``import runtime_host_store_env as store``
inside the package. It resolved under pytest from the source tree and as a host
script, and raised ModuleNotFoundError from the installed wheel.
"""

import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from omnimarket.models.installed_wheel_import_check import (
    ModelImportFailure,
    ModelInstalledWheelImportCheckInput,
    ModelSourceModule,
)
from omnimarket.nodes.node_installed_wheel_import_check_compute.handlers.handler_installed_wheel_import_check import (
    RULE_BARE_IMPORT,
    RULE_WHEEL_IMPORT,
    RULE_ZERO_SCAN,
    HandlerInstalledWheelImportCheck,
)
from omnimarket.nodes.node_installed_wheel_import_check_effect.handlers.handler_installed_wheel_import_gather import (
    HandlerInstalledWheelImportGather,
    wheel_module_names,
)
from omnimarket.nodes.node_installed_wheel_import_check_effect.models import (
    ModelInstalledWheelImportGatherRequest,
)

pytestmark = [pytest.mark.unit]

NODES = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
PATH = "src/demo/nodes/node_x/runtime_gateway_store_compose.py"


def _facts(
    source: str = "",
    *,
    path: str = PATH,
    failures: tuple[ModelImportFailure, ...] = (),
    modules: tuple[str, ...] = ("demo", "demo.mod"),
) -> ModelInstalledWheelImportCheckInput:
    return ModelInstalledWheelImportCheckInput(
        wheel_modules=modules,
        import_failures=failures,
        sources=(ModelSourceModule(path=path, text=source),) if source else (),
        shipped_packages=("demo",),
        declared_distributions=("pyyaml", "opentelemetry_api", "a2a_sdk"),
        resolved_import_names=("pydantic",),
        stdlib_modules=tuple(sorted(sys.stdlib_module_names)),
    )


def _rules(facts: ModelInstalledWheelImportCheckInput) -> list[str]:
    return [f.rule for f in HandlerInstalledWheelImportCheck().handle(facts).findings]


def test_the_6597_sibling_import_is_refused_by_the_lint() -> None:
    source = "import runtime_host_store_env as store  # sibling module\n"
    assert _rules(_facts(source)) == [RULE_BARE_IMPORT]


def test_the_6597_failure_is_refused_by_the_wheel_import() -> None:
    failure = ModelImportFailure(
        module="demo.mod",
        error_type="ModuleNotFoundError",
        message="No module named 'runtime_host_store_env'",
        missing_name="runtime_host_store_env",
    )
    assert _rules(_facts(failures=(failure,))) == [RULE_WHEEL_IMPORT]


def test_a_module_that_refuses_at_import_for_a_config_reason_is_reported_not_failed() -> (
    None
):
    """An ASGI launcher that needs CORS_ORIGINS raises at import by design."""
    failure = ModelImportFailure(
        module="demo.launcher",
        error_type="ProtocolConfigurationError",
        message="CORS_ORIGINS must be configured",
        packaging_error=False,
    )
    result = HandlerInstalledWheelImportCheck().handle(_facts(failures=(failure,)))
    assert [f.rule for f in result.findings] == [RULE_WHEEL_IMPORT]
    assert result.passed


def test_a_module_imported_from_outside_site_packages_is_refused() -> None:
    failure = ModelImportFailure(
        module="demo.mod",
        error_type="NotInstalled",
        message="",
        origin="/repo/src/demo/mod.py",
    )
    result = HandlerInstalledWheelImportCheck().handle(_facts(failures=(failure,)))
    assert [f.rule for f in result.findings] == [RULE_WHEEL_IMPORT]
    assert "not from the installed wheel" in result.findings[0].message


@pytest.mark.parametrize(
    "source",
    [
        "import os\nfrom pathlib import Path\n",
        "import yaml\n",
        "import opentelemetry.trace\n",
        "import a2a\n",
        "import pydantic\n",
        "from demo import mod\n",
        "from . import sibling\n",
        "try:\n    import optional_thing\nexcept ImportError:\n    optional_thing = None\n",
        "def f():\n    import runtime_host_store_env\n",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import only_for_types\n",
    ],
)
def test_stdlib_declared_shipped_guarded_and_function_scoped_imports_pass(
    source: str,
) -> None:
    assert _rules(_facts(source)) == []


def test_a_guard_does_not_cover_the_except_branch() -> None:
    source = (
        "try:\n    import os\nexcept ImportError:\n    import runtime_host_store_env\n"
    )
    assert _rules(_facts(source)) == [RULE_BARE_IMPORT]


def test_test_support_modules_may_import_pytest_and_only_pytest() -> None:
    pytest_missing = ModelImportFailure(
        module="demo.tests.test_a",
        error_type="ModuleNotFoundError",
        message="No module named 'pytest'",
        missing_name="pytest",
    )
    other_missing = ModelImportFailure(
        module="demo.tests.test_a",
        error_type="ModuleNotFoundError",
        message="No module named 'sibling'",
        missing_name="sibling",
    )
    assert _rules(_facts(failures=(pytest_missing,))) == []
    assert _rules(_facts(failures=(other_missing,))) == [RULE_WHEEL_IMPORT]
    assert _rules(_facts("import pytest\n", path="src/demo/tests/test_a.py")) == []
    assert _rules(_facts("import pytest\n")) == [RULE_BARE_IMPORT]


def test_a_wheel_with_no_modules_is_not_a_pass() -> None:
    assert _rules(_facts(modules=())) == [RULE_ZERO_SCAN]


def test_wheel_module_names_list_every_python_module(tmp_path: Path) -> None:
    wheel = tmp_path / "demo-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name in (
            "demo/__init__.py",
            "demo/mod.py",
            "demo/sub/__init__.py",
            "demo/sub/leaf.py",
            "demo/__main__.py",
            "demo/data.yaml",
            "demo-0.dist-info/METADATA",
        ):
            archive.writestr(name, "")
    assert wheel_module_names(wheel) == [
        "demo",
        "demo.mod",
        "demo.sub",
        "demo.sub.leaf",
    ]


def test_the_probe_reports_a_missing_sibling_from_a_clean_interpreter(
    tmp_path: Path,
) -> None:
    """The effect boundary against a real interpreter: pydantic imports, a sibling-only name does not."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "pydantic"\nversion = "0"\ndependencies = ["pyyaml>=6"]\n',
        encoding="utf-8",
    )
    wheel = tmp_path / "pydantic-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pydantic/__init__.py", "")
        archive.writestr("runtime_host_store_env.py", "")
    facts = HandlerInstalledWheelImportGather().handle(
        ModelInstalledWheelImportGatherRequest(
            root=str(tmp_path), wheel=str(wheel), venv_python=sys.executable
        )
    )
    failed = {f.module: f for f in facts.import_failures}
    assert "pydantic" not in failed
    assert failed["runtime_host_store_env"].error_type == "ModuleNotFoundError"
    assert failed["runtime_host_store_env"].missing_name == "runtime_host_store_env"
    assert "pydantic_core" in facts.resolved_import_names
    assert "pyyaml" in facts.declared_distributions


def test_both_nodes_declare_their_shape_and_no_topics() -> None:
    compute = yaml.safe_load(
        (
            NODES / "node_installed_wheel_import_check_compute" / "contract.yaml"
        ).read_text(encoding="utf-8")
    )
    effect = yaml.safe_load(
        (
            NODES / "node_installed_wheel_import_check_effect" / "contract.yaml"
        ).read_text(encoding="utf-8")
    )
    assert compute["descriptor"]["purity"] == "pure"
    assert compute["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    assert effect["descriptor"]["purity"] == "side_effecting"
    assert effect["event_bus"] == {"subscribe_topics": [], "publish_topics": []}


REPO = Path(__file__).resolve().parents[2]


def test_ci_declares_the_installed_wheel_imports_job_strict_and_required() -> None:
    ci = yaml.safe_load(
        (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    job = ci["jobs"]["installed-wheel-imports"]
    assert job["name"] == "Installed Wheel Imports"
    assert job["if"] == "always()"
    rules = (REPO / "scripts" / "ci" / "ci_summary_rules.json").read_text(
        encoding="utf-8"
    )
    assert '"Installed Wheel Imports"' in rules
    manifest = yaml.safe_load(
        (REPO / ".github" / "required-checks.yaml").read_text(encoding="utf-8")
    )
    rows = [
        r
        for r in _manifest_rows(manifest)
        if r.get("name") == "Installed Wheel Imports"
    ]
    assert rows, "the required-checks manifest has no Installed Wheel Imports row"
    assert rows[0]["mode"] == "REQUIRED"


def _manifest_rows(manifest: object) -> list[dict[str, object]]:
    if isinstance(manifest, dict):
        found = [manifest] if "name" in manifest and "mode" in manifest else []
        for value in manifest.values():
            found.extend(_manifest_rows(value))
        return found
    if isinstance(manifest, list):
        return [row for item in manifest for row in _manifest_rows(item)]
    return []


def test_reusable_workflow_is_callable_and_runs_the_effect_node() -> None:
    text = (
        REPO / ".github" / "workflows" / "installed-wheel-imports-reusable.yml"
    ).read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    triggers = data.get("on") or data[True]
    assert "workflow_call" in triggers
    assert "uses:" not in text.replace("`uses:`", ""), (
        "a new workflow file may not introduce action pins"
    )
    assert "runtime_installed_wheel_import_check" in text


def test_a_wheel_with_thousands_of_modules_does_not_overflow_the_probe(
    tmp_path: Path,
) -> None:
    """omnibase_infra ships more modules than one argv entry can carry."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "pydantic"\nversion = "0"\ndependencies = []\n',
        encoding="utf-8",
    )
    wheel = tmp_path / "pydantic-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pydantic/__init__.py", "")
        for index in range(6000):
            archive.writestr(
                f"missing_pkg_with_a_long_name/mod_{index:05d}_padding.py", ""
            )
    facts = HandlerInstalledWheelImportGather().handle(
        ModelInstalledWheelImportGatherRequest(
            root=str(tmp_path), wheel=str(wheel), venv_python=sys.executable
        )
    )
    assert len(facts.wheel_modules) > 6000
    assert len(facts.import_failures) >= 6000


def test_packaged_test_modules_are_not_probed(tmp_path: Path) -> None:
    """A packaged test module imports the repo-root ``tests`` package no wheel ships."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "pydantic"\nversion = "0"\ndependencies = []\n',
        encoding="utf-8",
    )
    wheel = tmp_path / "pydantic-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pydantic/__init__.py", "")
        archive.writestr("pydantic/tests/__init__.py", "")
        archive.writestr("pydantic/tests/test_x.py", "from tests.helper import y\n")
    facts = HandlerInstalledWheelImportGather().handle(
        ModelInstalledWheelImportGatherRequest(
            root=str(tmp_path), wheel=str(wheel), venv_python=sys.executable
        )
    )
    assert "pydantic.tests.test_x" in facts.wheel_modules
    assert not [f for f in facts.import_failures if ".tests." in f.module]
