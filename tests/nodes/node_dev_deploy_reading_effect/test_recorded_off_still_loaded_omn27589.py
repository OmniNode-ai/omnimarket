# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A node the lab dev manifests exclude while the running member still selects it (OMN-27589 AC90).

Exemplar for shape: test_dev_deploy_onex_dev_source.py (a real git fixture, an injected ``run``). The manifests come from a
real clone at its ref, the running members from the read-only namespace reader's own answer. Either side that cannot be
read reads unknown with its cause, never an empty list.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_dev_deploy_reading_effect.adapters import (
    LabDevDeployFacts,
    RecordedOffSource,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.adapters.adapter_process import (
    run_process,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.handlers.handler_dev_deploy_reading_run import (
    HandlerDevDeployReadingRun,
    events_of,
    load_topics,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.models.model_dev_deploy_reading_run import (
    ModelDevDeployReadingCommand,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
    ModelDeployAgentSettings,
    ModelRecordedOffSettings,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_dev_deploy_reading_effect.dev_deploy_effect_support import (
    RUN_AT,
    good_facts,
    handler,
    overlay,
    source,
)

pytestmark = pytest.mark.unit

SELECTION = "ONEX_RUNTIME_NODE_SELECTION"
EXCLUSION = "ONEX_RUNTIME_NODE_EXCLUSION"
CLONE_ENV = "TEST_MANIFEST_CLONE"
SETTINGS = ModelRecordedOffSettings(
    clone_path_env=CLONE_ENV, ref="origin/dev", manifest_path="manifests/lab"
)
AGENT = ModelDeployAgentSettings(kubectl_command=("readonly-kubectl",), namespace="dev")


def _deployment(name: str, **env: str) -> str:
    return yaml.safe_dump(
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": name},
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {
                                "name": name,
                                "env": [
                                    {"name": k, "value": v} for k, v in env.items()
                                ],
                            }
                        ]
                    }
                }
            },
        }
    )


def _clone(root: Path, files: dict[str, str]) -> Path:
    clone = root / "manifest-clone"
    clone.mkdir()

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(clone), *args],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(
                {
                    **os.environ,
                    "GIT_AUTHOR_NAME": "t",
                    "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@t",
                }
            ),
        )

    git("init", "-q")
    for name, text in files.items():
        path = clone / SETTINGS.manifest_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "manifests")
    git("update-ref", f"refs/remotes/{SETTINGS.ref}", "HEAD")
    return clone


def _source(
    root: Path, live: str | None, seen: list[list[str]] | None = None
) -> RecordedOffSource:
    """``live`` is the namespace reader's answer (name, replicas, selection, exclusion, two references); None fails it."""

    def run(
        argv: Sequence[str], stdin: bytes | None, timeout: int
    ) -> subprocess.CompletedProcess[bytes]:
        if argv[0] != "readonly-kubectl":
            return run_process(argv, stdin, timeout)
        if seen is not None:
            seen.append(list(argv))
        return subprocess.CompletedProcess(
            list(argv), 1 if live is None else 0, (live or "").encode(), b""
        )

    environ = {CLONE_ENV: str(root / "manifest-clone")}
    return RecordedOffSource(SETTINGS, AGENT, environ, run)


def _live(*members: tuple[str, int, str, str]) -> str:
    return "".join(f"{n}\t{r}\t{s}\t{x}\t\t\n" for n, r, s, x in members)


MANIFESTS = {
    "main/deployment.yaml": _deployment(
        "main", **{SELECTION: "a,b,c", EXCLUSION: "a,b"}
    ),
    "profile/deployment.yaml": _deployment("profile", **{EXCLUSION: "p"}),
    "kustomization.yaml": yaml.safe_dump(
        {"patches": [{"patch": _deployment("effects", **{EXCLUSION: "e"})}]}
    ),
}


def test_names_each_excluded_node_a_running_member_still_selects(
    tmp_path: Path,
) -> None:
    _clone(tmp_path, MANIFESTS)
    seen: list[list[str]] = []
    reading = _source(
        tmp_path,
        _live(
            ("main", 1, "a,b,c", "b"),  # b is applied, a is not
            ("profile", 1, "", ""),  # no selection list: its profile loads it
            ("effects", 1, "", ""),
            ("other", 1, "a", ""),  # the manifests exclude nothing on it
        ),
        seen,
    ).read()
    assert reading.state == "read"
    assert [(f.member, f.node) for f in reading.still_loaded] == [
        ("effects", "e"),
        ("main", "a"),
        ("profile", "p"),
    ]
    assert seen[0][:5] == ["readonly-kubectl", "-n", "dev", "get", "deploy"]


def test_applied_unselected_and_stopped_members_name_nothing(tmp_path: Path) -> None:
    _clone(tmp_path, MANIFESTS)
    reading = _source(
        tmp_path,
        _live(
            ("main", 1, "c", ""),
            ("profile", 0, "", ""),
            ("effects", 1, "", "e"),
        ),
    ).read()
    assert (reading.state, reading.still_loaded) == ("read", ())


@pytest.mark.parametrize(
    ("live", "cause"),
    [
        (None, "kubectl exited 1"),
        ("", "no member the manifests exclude on is deployed"),
        ("main\t1\t\t\tref\t\n", "set by reference"),
    ],
)
def test_an_unreadable_running_side_is_unknown(
    tmp_path: Path, live: str | None, cause: str
) -> None:
    _clone(tmp_path, MANIFESTS)
    reading = _source(tmp_path, live).read()
    assert reading.state == "unknown"
    assert cause in (reading.unread_reason or "")
    assert reading.still_loaded == ()


@pytest.mark.parametrize(
    ("files", "cause"),
    [
        (None, "manifests unreadable"),
        ({"main/notes.txt": "x"}, "manifests unreadable"),
        (
            {
                "k.yaml": yaml.safe_dump(
                    {"patches": [{"patch": f"- op: add\n  value: {EXCLUSION}\n"}]}
                )
            },
            "a form this reading does not parse",
        ),
        (
            {
                "one.yaml": _deployment("main", **{EXCLUSION: "a"}),
                "two.yaml": _deployment("main", **{EXCLUSION: "b"}),
            },
            "two different lists",
        ),
    ],
)
def test_an_unreadable_manifest_side_is_unknown(
    tmp_path: Path, files: dict[str, str] | None, cause: str
) -> None:
    if files is not None:
        _clone(tmp_path, files)
    reading = _source(tmp_path, _live(("main", 1, "a", ""))).read()
    assert reading.state == "unknown"
    assert cause in (reading.unread_reason or "")


@pytest.mark.parametrize(
    ("live", "cell"),
    [
        (_live(("main", 1, "a,b", "b")), "recorded_off=main:a |"),
        (_live(("main", 1, "a,b", "a,b")), "recorded_off=none |"),
        (None, "recorded_off=unknown | recorded_off_unread="),
    ],
)
def test_the_reading_row_and_event_carry_it_without_moving_the_verdict(
    tmp_path: Path, live: str | None, cell: str
) -> None:
    _clone(tmp_path, {"m.yaml": MANIFESTS["main/deployment.yaml"]})
    reading = _source(tmp_path, live).read()
    command = ModelDevDeployReadingCommand(correlation_id="c", write=True)
    plain: HandlerDevDeployReadingRun = handler(source(), InMemoryLedger())
    with_it = handler(
        source(good_facts().model_copy(update={"recorded_off": reading})),
        InMemoryLedger(),
    )
    result = with_it.handle(command)
    assert result.verdict == plain.handle(command).verdict
    assert cell in (result.row or "")
    completed = events_of(result, load_topics())[-1][1]
    assert completed["recorded_off"] == reading.model_dump(mode="json")


def test_the_hourly_fact_source_carries_the_reading(tmp_path: Path) -> None:
    clone = _clone(tmp_path, MANIFESTS)

    def run(
        argv: Sequence[str], stdin: bytes | None, timeout: int
    ) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "git" and str(clone) in argv:
            return run_process(argv, stdin, timeout)
        answer = _live(("main", 1, "a", "")) if argv[0] == "readonly-kubectl" else ""
        return subprocess.CompletedProcess(
            list(argv), 0 if answer else 1, answer.encode(), b""
        )

    def unreachable(url: str, timeout: int) -> str:
        raise OSError("unreachable")

    named = overlay(recorded_off=SETTINGS.model_dump())
    environ = {CLONE_ENV: str(clone)}
    facts = LabDevDeployFacts(named, environ, run=run, fetch=unreachable).read(RUN_AT)
    assert facts.recorded_off is not None
    assert [(f.member, f.node) for f in facts.recorded_off.still_loaded] == [
        ("main", "a")
    ]
    unnamed = LabDevDeployFacts(overlay(), {}, run=run, fetch=unreachable).read(RUN_AT)
    assert unnamed.recorded_off is not None
    assert unnamed.recorded_off.state == "unknown"
