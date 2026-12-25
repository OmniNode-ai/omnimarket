# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The client release uploads only after the install check passed (OMN-27909).

One checker judges the parsed ``release-omninode-onex.yml``; it must accept the
real workflow and reject each of fifteen altered copies.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_WORKFLOW = (
    Path(__file__).resolve().parents[2] / ".github/workflows/release-omninode-onex.yml"
)
_CHECKOUT = "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803"
_UPLOAD_ARTIFACT = "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
_PUBLISH = [
    'if [ "$DECISION" != pass ]; then',
    'test "$DECISION" = resume',
    "exit 0",
    "fi",
    "uv publish --trusted-publishing always "
    "--check-url https://pypi.org/simple/ dist/*.whl dist/*.tar.gz",
]
_UPLOAD_ENV = {"DECISION": "${{ steps.install_check.outputs.decision }}"}
_CHECK_IF = "steps.tools_checkout.outcome == 'success'"
_CHECK_RUN = (
    "uv run python -m omnimarket.nodes.node_client_install_resolve_effect."
    "runtime_client_install_resolve --mode release "
    '--tag "${{ steps.tag.outputs.tag }}" '
    '--pyproject "${{ github.workspace }}/packages/omninode-onex/pyproject.toml" '
    '--dist "${{ github.workspace }}/dist/" '
    '--receipts "${{ runner.temp }}/install-receipts/"'
)

Workflow = dict[str, Any]
Steps = list[dict[str, Any]]


def _words(run: object) -> str:
    return " ".join(str(run or "").replace("\\\n", " ").split())


def _publishes(step: dict[str, Any]) -> bool:
    run = _words(step.get("run"))
    return (
        "uv publish" in run
        or "twine upload" in run
        or "pypi-publish" in str(step.get("uses", ""))
    )


def _index(steps: Steps, match: Callable[[dict[str, Any]], bool]) -> int | None:
    return next((i for i, step in enumerate(steps) if match(step)), None)


def check(workflow: Workflow) -> list[str]:
    """One reason per violation of the release order."""
    errors: list[str] = []
    job = workflow["jobs"]["release"]
    steps: Steps = job["steps"]
    positions = {
        "build": _index(steps, lambda s: _words(s.get("run")).startswith("uv build")),
        "pin": _index(
            steps,
            lambda s: "verify_pypi_pin_resolvability.py" in str(s.get("run", "")),
        ),
        "tools": _index(steps, lambda s: s.get("id") == "tools_checkout"),
        "check": _index(steps, lambda s: s.get("id") == "install_check"),
    }
    found = [p for p in positions.values() if p is not None]
    if len(found) != len(positions):
        return [f"missing step among {positions}"]
    if found != sorted(found):
        errors.append(f"wrong order: {positions}")
    tools_at, check_at = positions["tools"], positions["check"]
    assert tools_at is not None
    assert check_at is not None

    publishing = [
        step
        for each in workflow["jobs"].values()
        for step in each.get("steps", [])
        if _publishes(step)
    ]
    if len(publishing) != 1 or check_at + 1 >= len(steps):
        return [*errors, f"{len(publishing)} publishing steps"]
    upload = steps[check_at + 1]
    if upload is not publishing[0]:
        errors.append("the upload is not immediately after the install check")
    lines = str(upload.get("run", "")).replace("\\\n", " ").splitlines()
    if [_words(line) for line in lines if line.strip()] != _PUBLISH:
        errors.append("the upload command changed")
    if upload.get("env") != _UPLOAD_ENV:
        errors.append("the upload does not read the install check's decision")
    if "if" in upload or "continue-on-error" in upload or "shell" in upload:
        errors.append("the upload can run past a failure")
    if "working-directory" in upload:
        errors.append("the upload has a working-directory")
    for scope in (workflow, job):
        if "working-directory" in scope.get("defaults", {}).get("run", {}):
            errors.append("a default working-directory moves the upload's globs")

    tools = steps[tools_at]
    if tools.get("uses") != _CHECKOUT or tools.get("with") != {
        "repository": "${{ github.repository }}",
        "ref": "${{ github.sha }}",
        "path": ".release-tools",
    }:
        errors.append("the tools checkout changed")
    if "if" in tools or "continue-on-error" in tools:
        errors.append("the tools checkout can be skipped or ignored")
    package = _index(
        steps, lambda s: str(s.get("uses", "")).startswith("actions/checkout@")
    )
    if package is None or package >= tools_at:
        errors.append("the tools checkout does not follow the package checkout")

    install = steps[check_at]
    if install.get("if") != _CHECK_IF:
        errors.append("the install check condition changed")
    if "continue-on-error" in install or "shell" in install:
        errors.append("the install check can be ignored")
    if install.get("working-directory") != ".release-tools":
        errors.append("the install check does not run from .release-tools")
    if str(install.get("run", "")).strip() != _CHECK_RUN:
        errors.append("the install check command changed")

    tag = _index(steps, lambda s: s.get("id") == "tag")
    if tag is None or 'echo "tag=$TAG" >> "$GITHUB_OUTPUT"' not in steps[tag]["run"]:
        errors.append("no step id tag outputs tag")

    keep = _index(steps, lambda s: s.get("id") == "install_receipts")
    if keep is None or keep <= check_at + 1:
        return [*errors, "no install_receipts step after the upload"]
    receipts = steps[keep]
    with_ = receipts.get("with", {})
    if (
        receipts.get("if") != "always()"
        or receipts.get("uses") != _UPLOAD_ARTIFACT
        or with_.get("path") != "${{ runner.temp }}/install-receipts/"
        or with_.get("if-no-files-found") != "error"
    ):
        errors.append("the receipts are not kept")
    return errors


def _load() -> Workflow:
    data: Workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    return data


def _steps(workflow: Workflow) -> Steps:
    steps: Steps = workflow["jobs"]["release"]["steps"]
    return steps


def _step(workflow: Workflow, step_id: str) -> dict[str, Any]:
    return next(s for s in _steps(workflow) if s.get("id") == step_id)


def _upload(workflow: Workflow) -> dict[str, Any]:
    return next(s for s in _steps(workflow) if _publishes(s))


def _set(step_id: str, key: str, value: object) -> Callable[[Workflow], None]:
    def mutate(workflow: Workflow) -> None:
        _step(workflow, step_id)[key] = value

    return mutate


def _insert_before_upload(run: str) -> Callable[[Workflow], None]:
    def mutate(workflow: Workflow) -> None:
        steps = _steps(workflow)
        steps.insert(steps.index(_upload(workflow)), {"run": run})

    return mutate


def _publish_before_check(workflow: Workflow) -> None:
    steps = _steps(workflow)
    at = steps.index(_step(workflow, "install_check"))
    steps.insert(at, {"run": "uv publish dist/*"})


def _build_inside_upload(workflow: Workflow) -> None:
    upload = _upload(workflow)
    upload["run"] = "uv build --out-dir dist packages/omninode-onex\n" + upload["run"]


def _other_dist(workflow: Workflow) -> None:
    step = _step(workflow, "install_check")
    step["run"] = step["run"].replace(
        "${{ github.workspace }}/dist/", "${{ github.workspace }}/.release-tools/dist/"
    )


def _drop_guard(workflow: Workflow) -> None:
    upload = _upload(workflow)
    upload["run"] = upload["run"][upload["run"].index("uv publish") :]


def _ignore_exit(workflow: Workflow) -> None:
    step = _step(workflow, "install_check")
    step["run"] = step["run"].rstrip() + " || true"


MUTATIONS: dict[str, Callable[[Workflow], None]] = {
    "tools-checkout-if-false": _set("tools_checkout", "if", False),
    "tools-checkout-continue-on-error": _set(
        "tools_checkout", "continue-on-error", True
    ),
    "tools-checkout-other-action": _set("tools_checkout", "uses", "other/action@v1"),
    "build-between-check-and-upload": _insert_before_upload("uv build"),
    "build-inside-upload": _build_inside_upload,
    "upload-on-outcome": lambda w: _upload(w).update(
        {"env": {"DECISION": "${{ steps.install_check.outcome }}"}}
    ),
    "extra-publish": _publish_before_check,
    "check-if-false": _set("install_check", "if", False),
    "check-continue-on-error": _set("install_check", "continue-on-error", True),
    "upload-without-condition": _drop_guard,
    "upload-always": lambda w: _upload(w).update({"if": "always()"}),
    "check-other-dist": _other_dist,
    "check-ignores-exit": _ignore_exit,
    "upload-working-directory": lambda w: _upload(w).update(
        {"working-directory": ".release-tools"}
    ),
    "job-default-working-directory": lambda w: w["jobs"]["release"].update(
        {"defaults": {"run": {"working-directory": ".release-tools"}}}
    ),
}


def test_release_workflow_keeps_the_order() -> None:
    assert check(_load()) == []


def test_there_are_fifteen_altered_copies() -> None:
    assert len(MUTATIONS) == 15


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_altered_copy_is_rejected(name: str) -> None:
    original = _load()
    altered = copy.deepcopy(original)
    MUTATIONS[name](altered)
    assert altered != original
    assert check(altered)
