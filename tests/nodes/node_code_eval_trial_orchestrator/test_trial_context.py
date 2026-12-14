# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The trial may read only the predeclared ancestral blobs, never the answer."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration import (
    trial_context as trial,
)

pytestmark = pytest.mark.unit

_BASE = "a" * 40
_REVISION = "b" * 40
_NODE = "node_demo_compute"
_TASK = "Count events per stream."
_HINTS = ("hidden_check.py", "handler_fix.py", "specific = answer")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, bytes]:
    # Synthetic port fixtures also run in shallow clones. The full trial resolves
    # the real, pinned excerpts against its supplied historical repository.
    example = "name: node_budget_policy_compute\nnode_type: compute\n"
    handler = "def handle(value): return value > 0\n"
    case = "assert handle(2)\n"
    other = "x" * len("\n".join((example, handler, case)))
    files = {
        f"{_BASE}:src/omnimarket/nodes/{_NODE}/contract.yaml": (
            b"name: demo_compute\nnode_type: compute\n"
        )
    }
    config = yaml.safe_load(trial._PLAN_PATH.read_text())
    config["revision"] = _REVISION
    config["length_chars"] = len(other)
    for label, parts in (
        ("exemplar_only", (example, handler, case)),
        ("distractor", (other,)),
    ):
        source = config[label]
        for spec, text in zip(source["excerpts"].values(), parts, strict=True):
            key = f"{_REVISION}:src/omnimarket/nodes/{source['node']}/{spec['path']}"
            files[key] = ("ignore\n" + text).encode()
            spec.update(
                first_line=2, last_line=len(text.splitlines()) + 1, sha256=_hash(text)
            )
    plan = tmp_path / "context.yaml"
    plan.write_text(yaml.safe_dump(config, sort_keys=False))
    monkeypatch.setattr(trial, "_PLAN_PATH", plan)
    files["ancestor"] = b""

    def git(root: Path, *argv: str) -> bytes | None:
        assert root == tmp_path
        if "merge-base" in argv:
            assert argv[-3:] == ("--is-ancestor", _REVISION, _BASE)
            return files.get("ancestor")
        assert argv[-3:-1] == ("cat-file", "blob")
        return files.get(argv[-1])

    monkeypatch.setattr(trial, "_git", git)
    return files


def _prepare(root: Path, arm: str, task: str = _TASK) -> trial.PreparedContext:
    return trial.prepare_trial_context(
        root, base_commit=_BASE, target_node=_NODE, task=task, arm=arm, forbidden=_HINTS
    )


@pytest.mark.usefixtures("repo")
def test_length_matched_verbatim_inputs(tmp_path: Path) -> None:
    base, example, control = (
        _prepare(tmp_path, arm) for arm in ("off", "exemplar_only", "distractor")
    )
    assert base.task_text == _TASK
    assert base.writable_globs == (f"src/omnimarket/nodes/{_NODE}/handlers/*.py",)
    assert example.writable_globs == control.writable_globs == base.writable_globs
    assert example.task_text.startswith(_TASK)
    assert "assert handle(2)" in example.task_text
    assert "ignore" not in example.task_text
    assert "assert handle(2)" not in control.task_text
    assert len(control.task_text) == len(example.task_text)
    assert [item.kind for item in example.manifest] == [
        "task",
        "contract",
        "handler",
        "fixture",
    ]
    assert [item.kind for item in control.manifest] == ["task", "distractor"]
    assert example.manifest[0] == control.manifest[0] == base.manifest[0]
    assert example.manifest[2].sha256 == _hash("def handle(value): return value > 0\n")
    assert example.manifest[2].revision == _REVISION
    assert base.context_pack_hash == ""
    assert example.context_pack_hash != control.context_pack_hash
    assert example == _prepare(tmp_path, "exemplar_only")
    assert _REVISION not in example.task_text
    assert "handler_budget_policy.py" not in example.task_text


@pytest.mark.parametrize(
    ("defect", "error"),
    [
        ("missing", "missing trial source"),
        ("changed", "differs from the frozen excerpt"),
        ("unrelated", "precede the task base"),
        ("wrong type", "matching compute-node contract"),
    ],
)
def test_rejects_untrusted_evidence(
    tmp_path: Path, repo: dict[str, bytes], defect: str, error: str
) -> None:
    key = next(path for path in repo if path.endswith("handler_budget_policy.py"))
    if defect == "missing":
        del repo[key]
    elif defect == "changed":
        repo[key] = repo[key].replace(b">", b"<")
    elif defect == "unrelated":
        del repo["ancestor"]
    else:
        repo[f"{_BASE}:src/omnimarket/nodes/{_NODE}/contract.yaml"] = (
            b"name: demo_compute\nnode_type: effect\n"
        )
    with pytest.raises(ValueError, match=error):
        _prepare(tmp_path, "exemplar_only")
    if defect != "wrong type":
        assert _prepare(tmp_path, "off").task_text == _TASK


@pytest.mark.usefixtures("repo")
@pytest.mark.parametrize("hint", _HINTS)
def test_rejects_hidden_material(tmp_path: Path, hint: str) -> None:
    with pytest.raises(ValueError, match="forbidden"):
        _prepare(tmp_path, "off", _TASK + hint)


@pytest.mark.parametrize("key", ["messages", "tools", "response_format"])
def test_verifies_entire_provider_payload(key: str) -> None:
    fixture = {
        "messages": [_TASK],
        "tools": [],
        "response_format": {"type": "json_object"},
    }
    assert (
        len(trial.verify_trial_payload(fixture, dict(reversed(fixture.items())))) == 64
    )
    with pytest.raises(ValueError, match="payload"):
        trial.verify_trial_payload(fixture, {**fixture, key: "different"})
    with pytest.raises(ValueError, match="forbidden"):
        trial.verify_trial_payload(fixture, fixture, forbidden=("json_object",))


@pytest.mark.usefixtures("repo")
@pytest.mark.parametrize(
    ("defect", "error"),
    [
        ("path", "invalid trial source path"),
        ("target", "target overlaps"),
        ("omitted", "missing or unordered"),
        ("length", "wrong length"),
        ("invalid", "unreadable trial context"),
        ("absent", "unreadable trial context"),
    ],
)
def test_context_config_fails_closed(tmp_path: Path, defect: str, error: str) -> None:
    path = trial._PLAN_PATH
    config = yaml.safe_load(path.read_text())
    example = config["exemplar_only"]
    if defect == "absent":
        path.unlink()
    elif defect == "invalid":
        path.write_text("bad: [")
    else:
        if defect == "path":
            example["excerpts"]["handler"]["path"] = "handlers/../../hidden.py"
        elif defect == "target":
            example["node"] = _NODE
        elif defect == "omitted":
            del config["exemplar_only"]
        else:
            config["length_chars"] += 1
        path.write_text(yaml.safe_dump(config, sort_keys=False))
    with pytest.raises(ValueError, match=error):
        _prepare(tmp_path, "exemplar_only")
    assert _prepare(tmp_path, "off").task_text == _TASK
    if defect == "omitted":
        assert _prepare(tmp_path, "distractor").manifest[1].kind == "distractor"


def test_never_expose_a_held_basename_or_omit_a_schema() -> None:
    request = {
        "messages": ["use handler_fix.py"],
        "response_format": {"type": "json_object"},
    }
    with pytest.raises(ValueError, match="forbidden"):
        trial.verify_trial_payload(
            request, request, forbidden=("src/pkg/handler_fix.py",)
        )
    with pytest.raises(ValueError, match="payload"):
        trial.verify_trial_payload({"messages": [_TASK]}, {"messages": [_TASK]})
