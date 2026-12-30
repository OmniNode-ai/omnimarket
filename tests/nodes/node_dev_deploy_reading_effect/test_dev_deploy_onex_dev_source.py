# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Piece 11's deploy source against a real clone and the dev namespace's own answer (OMN-27834).

Exemplar for shape: test_dev_deploy_lineage_facts.py (a real git fixture, injected ``fetch`` and ``run``). The running dev
build is the image of the dev ``omninode-runtime`` deployment and its pods, read with ``readonly-kubectl ... -o json``;
the omnibase_infra commit is the one the image's runtime base label records (OMN-28342). The recorded Docker deploy agent answers of
2026-12-18 (the idle restore job onto the pinned 2026-12-14 image) are in the fixtures to show they are never read. A namespace
that cannot be read reads UNKNOWN with its cause, never a pass and never a fail.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.models.model_reading import EnumReadingVerdict as V
from omnimarket.nodes.node_dev_deploy_reading_effect import (
    runtime_dev_deploy_reading as cli,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.adapters import (
    LabDevDeployFacts,
    OnexDevDeploySource,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.adapters.adapter_lab_facts import (
    LABEL_RUNTIME_BASE,
    run_process,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.handlers.handler_dev_deploy_merge_probe import (
    HandlerDevDeployMergeProbe,
    ModelDevDeployMergeProbeCommand,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.handlers.handler_dev_deploy_reading_run import (
    HandlerDevDeployReadingRun,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.models.model_dev_deploy_reading_run import (
    ModelDevDeployReadingCommand,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_dev_deploy_reading_effect.dev_deploy_effect_support import (
    document,
    overlay,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
JOB_LAST = "11111111-1111-4111-8111-111111111111"
JOB_LIVE = "22222222-2222-4222-8222-222222222222"
HEALTH = "http://agent.test/health"  # the retired Docker deploy agent, never read
QUEUE = "http://agent.test/queue"
RUNTIME = "http://runtime.test/health"
ENVIRON = {"TEST_CLONE": "", "TEST_SSH_HOST": "lab@host.test"}


def _git(repo: str, *args: str, **extra_env: str) -> str:
    done = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(
            {
                **os.environ,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
                **extra_env,
            }
        ),
    )
    return done.stdout.strip()


def _commit(repo: str, name: str, date: str) -> str:
    full = Path(repo) / "src" / name
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(name, encoding="utf-8")
    _git(repo, "add", f"src/{name}")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        name,
        GIT_AUTHOR_DATE=date,
        GIT_COMMITTER_DATE=date,
    )
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path: Path) -> dict[str, str]:
    """A clone whose origin/dev holds two runtime-affecting commits, ``old`` (08:00) and ``new`` (10:00)."""
    repo = str(tmp_path)
    _git(repo, "init", "-q")
    old = _commit(repo, "old.py", "2026-11-08T08:00:00Z")
    new = _commit(repo, "new.py", "2026-11-08T10:00:00Z")
    _git(repo, "update-ref", "refs/remotes/origin/dev", new)
    return {"repo": repo, "old": old, "new": new}


#: The image tag of the dev runtime deployment read on 2026-12-18, and the Docker deploy agent's answers of the same day
#: (job requested_by agent/idle-restore, infra_vcs_ref 4086189d) trimmed of fields no reader uses.
LIVE_TAG = "20261218T010017Z-7b28780a"
LIVE_IMAGE = "registry.example.invalid/omninode/omninode-runtime:" + LIVE_TAG
DOCKER_HEALTH = json.dumps(
    {
        "active_job": None,
        "last_result": {
            "correlation_id": "719d8367-0000-4000-8000-000000000000",
            "status": "success",
            "requested_by": "agent/idle-restore",
            "completed_at": "2026-12-18T02:04:42+00:00",
        },
    }
)
DOCKER_PROVENANCE = json.dumps(
    {"build_time": "2026-12-14T00:00:00Z", "infra_vcs_ref": "4086189d" + "0" * 32}
)


def base_label(sha: str) -> str:
    """The runtime base label of an image laid on the infra base built from ``sha``."""
    return f"team/infra-runtime-base:20261108T080000Z-{sha}"


def deploy_json(image: str) -> str:
    return json.dumps(
        {
            "spec": {
                "selector": {"matchLabels": {"app": "omninode-runtime"}},
                "template": {"spec": {"containers": [{"image": image}]}},
            }
        }
    )


def pod_json(image: str, *, ready: bool = True, digest: str = "") -> dict[str, Any]:
    return {
        "metadata": {"name": "omninode-runtime-0"},
        "spec": {"containers": [{"name": "runtime", "image": image}]},
        "status": {
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "containerStatuses": [{"name": "runtime", "imageID": digest}],
        },
    }


class FakeRegistry:
    """The labels of any image asked for; records what was asked."""

    def __init__(self, base: object, asked: list[tuple[str, str]]) -> None:
        self._base = base
        self._asked = asked

    def image_labels(self, repository: str, tag: str) -> dict[str, str]:
        self._asked.append((repository, tag))
        if isinstance(self._base, Exception):
            raise self._base
        return {} if self._base is None else {LABEL_RUNTIME_BASE: str(self._base)}


def canned(tag: str, sha: str) -> Callable[..., Any]:
    """A runner whose kubectl answers an image with ``tag`` and whose git answers ``sha``."""
    image = f"registry.test/img:{tag}"

    def run(argv: Sequence[str], _stdin: bytes | None, _timeout: int) -> Any:
        if argv[0] == "git":
            out = sha
        elif "pods" in argv:
            out = json.dumps({"items": [pod_json(image)]})
        else:
            out = deploy_json(image)
        return subprocess.CompletedProcess(list(argv), 0, out.encode(), b"")

    return run


def canned_registry(sha: str) -> Callable[[str, int], FakeRegistry]:
    return lambda _url, _timeout: FakeRegistry(base_label(sha), [])


def tag_for(sha: str, stamp: str = "20261108T090017Z") -> str:
    return f"{stamp}-{sha[:8]}"


def namespace_answers(
    sha: str,
    *,
    tag: str | None = None,
    kubectl: str | Exception | tuple[int, str] | None = None,
) -> dict[str, Any]:
    """The namespace's answer (an image laid on the base of ``sha``) beside the Docker agent's, which must go unread."""
    if kubectl is None:
        kubectl = "registry.example.invalid/omninode/omninode-runtime:" + (
            tag or tag_for(sha)
        )
    return {
        "kubectl": kubectl,
        "base": base_label(sha),
        "ready": True,
        "labels_asked": [],
        HEALTH: DOCKER_HEALTH,
        QUEUE: json.dumps({"commands_ahead": 3, "control_topic_lag_reason": ""}),
        RUNTIME: json.dumps({"details": {"healthy": True}}),
        "ssh": DOCKER_PROVENANCE,
        "fetched": [],
        "ran": [],
    }


def fakes(
    answers: dict[str, Any],
) -> tuple[Callable[[str, int], str], Callable[..., Any]]:
    def fetch(url: str, timeout: int) -> str:
        answers["fetched"].append(url)
        got = answers[url]
        if isinstance(got, Exception):
            raise got
        return str(got)

    def run(argv: Sequence[str], stdin: bytes | None, timeout: int) -> Any:
        answers["ran"].append(argv[0])
        if argv[0] == "readonly-kubectl":
            assert list(argv[1:4]) == ["-n", "test-ns", "get"]
            got = answers["kubectl"]
            if isinstance(got, Exception):
                raise got
            if isinstance(got, tuple):
                return subprocess.CompletedProcess(
                    list(argv), got[0], got[1].encode(), b"forbidden"
                )
            if argv[4] == "pods":
                assert list(argv[5:7]) == ["-l", "app=omninode-runtime"]
                pods = [pod_json(got, ready=answers["ready"])]
                out = json.dumps({"items": answers.get("pods", pods)})
            else:
                assert argv[4:6] == ["deploy", "omninode-runtime"]
                out = deploy_json(got)
            return subprocess.CompletedProcess(list(argv), 0, out.encode(), b"")
        assert argv[0] != "ssh", "the Docker compose build record is never read"
        return run_process(argv, stdin, timeout)

    return fetch, run


def registry_of(answers: dict[str, Any]) -> Callable[[str, int], FakeRegistry]:
    return lambda _url, _timeout: FakeRegistry(answers["base"], answers["labels_asked"])


def probe_merge(
    clone: dict[str, str],
    answers: dict[str, Any],
    commit: str,
    repo: str = "repo-a",
    now: datetime = NOW,
):
    fetch, run = fakes(answers)
    environ = {**ENVIRON, "TEST_CLONE": clone["repo"]}
    return HandlerDevDeployMergeProbe(
        overlay(),
        environ,
        lambda: now,
        run=run,
        fetch=fetch,
        registry=registry_of(answers),
    ).handle(ModelDevDeployMergeProbeCommand(source_repo=repo, commit=commit))


def docker_unread(answers: dict[str, Any]) -> None:
    assert HEALTH not in answers["fetched"]
    assert QUEUE not in answers["fetched"]
    assert "ssh" not in answers["ran"]


# --- AC1 and AC4: the running tag ------------------------------------------------------------------------------


def test_onex_dev_running_tag_dates_the_build_and_the_label_names_the_commit() -> None:
    full = "4086189d" + "c" * 32

    def run(argv: Sequence[str], stdin: bytes | None, timeout: int) -> Any:
        if argv[0] == "git":
            assert argv[-1] == f"{full}^{{commit}}"
            return subprocess.CompletedProcess(list(argv), 0, full.encode(), b"")
        out = (
            json.dumps({"items": [pod_json(LIVE_IMAGE)]})
            if "pods" in argv
            else deploy_json(LIVE_IMAGE)
        )
        return subprocess.CompletedProcess(list(argv), 0, out.encode(), b"")

    source = OnexDevDeploySource(
        overlay().deploy_agent,
        overlay().merges,
        {"TEST_CLONE": "/x"},
        run,
        canned_registry(full),
    )
    facts, reason = source.read_facts("build_context", "repo-a", "TEST_CLONE")
    assert reason is None
    assert facts is not None
    assert facts.running_sha == full
    assert facts.build_time == datetime(2026, 12, 18, 1, 0, 17, tzinfo=UTC)
    assert facts.last_job_id == f"namespace:{LIVE_TAG}"


def test_onex_dev_running_tag_a_merge_the_running_commit_contains_reads_deployed(
    clone: dict[str, str],
) -> None:
    answers = namespace_answers(clone["new"])
    got = probe_merge(clone, answers, clone["old"][:12])
    assert got.verdict is V.WORKING
    assert got.reasons == ()
    assert got.running_sha == clone["new"]


@pytest.mark.parametrize(
    "tag",
    [
        "20261218T0100Z-7b28780a",
        "20261218T010017Z-7b28780a",
        "20261218T235959Z-00000000",
    ],
)
def test_tag_stamp_seconds_and_minutes_both_parse_as_the_roll_decision_reads_them(
    tag: str,
) -> None:
    stamp = build_time(tag)
    assert stamp is not None
    source = OnexDevDeploySource(
        overlay().deploy_agent,
        overlay().merges,
        {"TEST_CLONE": "/x"},
        canned(tag, "a" * 40),
        canned_registry("a" * 40),
    )
    facts, reason = source.read_facts("build_context", "repo-a", "TEST_CLONE")
    assert reason is None
    assert facts is not None
    assert facts.build_time == stamp
    assert facts.build_time.second == (
        17 if "010017" in tag else (59 if "235959" in tag else 0)
    )


@pytest.mark.parametrize(
    "tag",
    [
        "20261218T01Z-7b28780a",
        "20261218T010017Z-7b2878",
        "20261218T010017Z-7B28780A",
        "20261218T0100170Z-7b28780a",
        "latest",
        "20261318T010017Z-7b28780a",
    ],
)
def test_tag_stamp_seconds_a_tag_the_roll_decision_refuses_is_refused_here(
    tag: str,
) -> None:
    assert build_time(tag) is None
    source = OnexDevDeploySource(
        overlay().deploy_agent,
        overlay().merges,
        {"TEST_CLONE": "/x"},
        canned(tag, "a" * 40),
    )
    facts, reason = source.read_facts("build_context", "repo-a", "TEST_CLONE")
    assert facts is None
    assert reason == "dev namespace unreadable: image tag does not parse"


# --- AC2: the retired Docker deploy agent is no source ---------------------------------------------------------


def test_docker_idle_restore_ignored_the_verdict_depends_only_on_the_namespace_answer(
    clone: dict[str, str],
) -> None:
    ledger = InMemoryLedger()
    answers = namespace_answers(clone["new"])
    result = hourly(clone, answers, ledger)
    assert result.verdict is V.WORKING
    assert (result.merges_checked, result.merges_receipted) == (2, 2)
    assert "kubectl" not in answers["ran"]  # the fake records argv[0]: the wrapper name
    assert "readonly-kubectl" in answers["ran"]
    docker_unread(answers)
    # The same namespace answer with the Docker answers removed reads the same.
    bare = namespace_answers(clone["new"])
    for key in (HEALTH, QUEUE):
        bare[key] = OSError("connection refused")
    again = hourly(clone, bare, InMemoryLedger())
    assert (again.verdict, again.reasons) == (result.verdict, result.reasons)


def test_docker_idle_restore_ignored_a_merge_the_namespace_lacks_is_not_judged_by_the_docker_job(
    clone: dict[str, str],
) -> None:
    # The namespace runs the old commit; the Docker idle restore job says success. Within the grace the merge is unknown,
    # past it not deployed: the Docker job never turns either into a pass.
    answers = namespace_answers(clone["old"])
    got = probe_merge(clone, answers, clone["new"][:12])
    assert got.verdict is V.UNKNOWN
    assert got.reasons[0].startswith(f"deploy-not-started:{clone['new'][:12]}")
    late = probe_merge(
        clone,
        namespace_answers(clone["old"]),
        clone["new"][:12],
        now=datetime(2026, 11, 8, 20, 0, tzinfo=UTC),
    )
    assert late.verdict is V.NOT_WORKING
    assert late.reasons[0].startswith(
        f"not-deployed:{clone['new'][:12]}:idle-agent-age-"
    )
    docker_unread(answers)


# --- AC3: a namespace that cannot be read ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kubectl", "cause"),
    [
        ((1, ""), "kubectl exited 1"),
        (subprocess.TimeoutExpired("kubectl", 5), "timeout"),
        ("", "the deployment names no image"),
        ("img-with-no-tag", "image tag does not parse"),
        ("img:latest", "image tag does not parse"),
        (OSError("no such file"), "no such file"),
    ],
)
def test_onex_dev_unreadable_unknown_with_the_cause_never_a_pass_or_a_fail(
    clone: dict[str, str], kubectl: Any, cause: str
) -> None:
    answers = namespace_answers(clone["new"], kubectl=kubectl)
    got = probe_merge(clone, answers, clone["old"][:12])
    assert got.verdict is V.UNKNOWN
    assert got.reasons[0].startswith("deploy-source-unread:dev namespace unreadable")
    assert cause in got.reasons[0]
    ledger = InMemoryLedger()
    result = hourly(clone, namespace_answers(clone["new"], kubectl=kubectl), ledger)
    assert result.verdict is V.UNKNOWN
    assert result.verdict not in (V.WORKING, V.NOT_WORKING)


def test_onex_dev_unreadable_unknown_a_base_commit_the_clone_lacks_reads_unknown(
    clone: dict[str, str],
) -> None:
    answers = namespace_answers(clone["new"])
    answers["base"] = base_label("deadbeef" * 5)
    got = probe_merge(clone, answers, clone["old"][:12])
    assert got.verdict is V.UNKNOWN
    assert f"commit {'deadbeef' * 5} is not in the clone" in got.reasons[0]


def test_onex_dev_unreadable_unknown_a_repo_the_tag_does_not_name_reads_unknown(
    clone: dict[str, str],
) -> None:
    got = probe_merge(
        clone, namespace_answers(clone["new"]), clone["old"][:12], repo="repo-b"
    )
    assert got.verdict is V.UNKNOWN
    assert "names the repo-a commit only, not repo-b's" in got.reasons[0]


def test_error_chain_a_commit_outside_the_clone_or_an_unnamed_repo_is_refused(
    clone: dict[str, str],
) -> None:
    answers = namespace_answers(clone["new"])
    missing = probe_merge(clone, answers, "deadbeef")
    assert missing.verdict is None
    assert missing.failure is not None
    other = probe_merge(clone, answers, clone["old"][:12], repo="repo-zzz")
    assert other.failure == "the overlay names no such merge repository"


# --- the hourly reading and its row ----------------------------------------------------------------------------


def hourly(clone: dict[str, str], answers: dict[str, Any], ledger: InMemoryLedger):
    fetch, run = fakes(answers)
    environ = {**ENVIRON, "TEST_CLONE": clone["repo"]}
    test_overlay = overlay(source_rule="deploy_agent")
    return HandlerDevDeployReadingRun(
        overlay=test_overlay,
        source=LabDevDeployFacts(
            test_overlay, environ, run=run, fetch=fetch, registry=registry_of(answers)
        ),
        appender=ledger,
        clock=lambda: NOW,
        host="test-host",
    ).handle(ModelDevDeployReadingCommand(correlation_id="c-1", write=True))


def test_golden_chain_the_hourly_reading_with_every_merge_deployed_writes_a_working_row(
    clone: dict[str, str],
) -> None:
    ledger = InMemoryLedger()
    result = hourly(clone, namespace_answers(clone["new"]), ledger)
    assert result.status == "completed"
    assert result.verdict is V.WORKING
    assert (result.merges_checked, result.merges_receipted) == (2, 2)
    assert result.row is not None
    assert "source_rule=deploy_agent" in result.row
    assert "verdict=WORKING" in result.row
    assert document()["source_rule"] == "lab_pass_receipt"


def test_error_chain_the_hourly_reading_with_an_unreadable_namespace_writes_an_unknown_row(
    clone: dict[str, str],
) -> None:
    ledger = InMemoryLedger()
    answers = namespace_answers(clone["new"], kubectl=(1, ""))
    result = hourly(clone, answers, ledger)
    assert result.verdict is V.UNKNOWN
    assert result.row is not None
    assert "verdict=UNKNOWN" in result.row


# --- seams ------------------------------------------------------------------------------------------------------


def test_seam_the_request_and_the_effects_facts_carry_the_same_deploy_source_shape() -> (
    None
):
    """Fails when either side of the facts-to-request hand-over changes the deploy source's type."""
    from omnimarket.models.model_dev_deploy_reading import ModelDevDeployReadingRequest
    from omnimarket.nodes.node_dev_deploy_reading_effect.models.model_dev_deploy_reading_run import (
        ModelDevDeployFacts,
    )

    assert (
        ModelDevDeployFacts.model_fields["deploy_source"].annotation
        == ModelDevDeployReadingRequest.model_fields["deploy_source"].annotation
    )


def test_seam_the_row_the_effect_writes_reads_unknown_through_the_reading_writers_rule(
    clone: dict[str, str],
) -> None:
    """Fails when the row's cells (src, drill, verdict) or the reading compute's unknown_when rule change shape."""
    from datetime import timedelta

    from omnimarket.models.model_reading import (
        ModelCellPredicate,
        ModelPieceReadingSpec,
        ModelReadingComputeRequest,
        ModelReadingSource,
        ModelReadingSourceRows,
    )
    from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
        HandlerReadingCompute,
    )
    from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
        evidence_row_from_text,
    )

    ledger = InMemoryLedger()
    answers = namespace_answers(clone["new"], kubectl=(1, ""))
    result = hourly(clone, answers, ledger)
    assert result.row is not None
    parsed = evidence_row_from_text(result.row, None)
    assert parsed is not None
    spec = ModelPieceReadingSpec(
        piece=11,
        name="lab deploy receipts",
        readable_today=True,
        sources=(
            ModelReadingSource(
                source_id="dev_deploy_reading",
                row_type="STATUS",
                lane="dev-deploy-reading",
                cells={"src": "dev-deploy-reading", "drill": "no"},
                mode="newest",
                unknown_when=(
                    ModelCellPredicate(cell="verdict", op="eq", value="UNKNOWN"),
                ),
                pass_when=(
                    ModelCellPredicate(cell="verdict", op="eq", value="WORKING"),
                ),
                max_age_seconds=7200,
            ),
        ),
        injected_fault="No PASS receipt within an hour",
    )
    end = parsed.stamp + timedelta(minutes=5)
    reading = HandlerReadingCompute().handle(
        ModelReadingComputeRequest(
            spec=spec,
            window_start=end - timedelta(hours=1),
            window_end=end,
            cutoff=end + timedelta(minutes=10),
            order_hash="o",
            overlay_hash="h",
            revision="1.0.0",
            sources=(
                ModelReadingSourceRows(
                    source_id="dev_deploy_reading", rows=(parsed,), error=None
                ),
            ),
        )
    )
    assert reading.verdict is V.UNKNOWN
    assert reading.reasons == ("source-unknown:dev_deploy_reading",)


# --- the probe-merge verb itself, end to end over the agent's answers -------------------------------------


def _run_probe_merge_verb(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clone: dict[str, str],
    answers: dict[str, Any],
    shas: Sequence[str],
) -> tuple[int, list[dict[str, Any]]]:
    """Run ``main(["probe-merge", ...])`` as the command line does; only the overlay file and the two network reads are injected."""
    fetch, run = fakes(answers)
    monkeypatch.setenv("TEST_CLONE", clone["repo"])
    monkeypatch.setenv("TEST_SSH_HOST", "lab@host.test")
    monkeypatch.setattr(cli, "load_reading_overlay", overlay)
    monkeypatch.setattr(
        cli,
        "HandlerDevDeployMergeProbe",
        lambda ov, environ, _clock: HandlerDevDeployMergeProbe(
            ov,
            environ,
            lambda: NOW,
            run=run,
            fetch=fetch,
            registry=registry_of(answers),
        ),
    )
    args = ["probe-merge", "--repo", "repo-a"]
    for sha in shas:
        args += ["--sha", sha]
    code = cli.main(args)
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
    return code, lines


def test_probe_merge_verb_prints_one_verdict_per_sha_and_exits_zero(
    clone: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answers = namespace_answers(clone["old"])
    code, lines = _run_probe_merge_verb(
        monkeypatch, capsys, clone, answers, [clone["old"][:12], clone["new"][:12]]
    )
    assert code == 0
    assert [x["commit"] for x in lines] == [clone["old"][:12], clone["new"][:12]]
    assert [x["verdict"] for x in lines] == ["WORKING", "UNKNOWN"]
    assert lines[1]["reasons"][0].startswith(f"deploy-not-started:{clone['new'][:12]}")


def test_error_chain_probe_merge_verb_exits_non_zero_when_the_namespace_is_unreadable(
    clone: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answers = namespace_answers(clone["new"], kubectl=(1, ""))
    code, lines = _run_probe_merge_verb(
        monkeypatch, capsys, clone, answers, [clone["old"][:12]]
    )
    assert code == 3
    assert lines[0]["verdict"] == "UNKNOWN"
    assert lines[0]["reasons"][0].startswith("deploy-source-unread:")


def test_error_chain_probe_merge_verb_exits_one_for_a_commit_outside_the_clone(
    clone: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, lines = _run_probe_merge_verb(
        monkeypatch, capsys, clone, namespace_answers(clone["new"]), ["deadbeef"]
    )
    assert code == 1
    assert lines[0]["failure"]


def test_onex_dev_legacy_overlay_shape_still_loads_and_its_docker_urls_are_never_read() -> (
    None
):
    """The overlay still on main names the retired Docker agent's URLs; the model must load it until the overlay is updated."""
    from tests.nodes.node_dev_deploy_reading_effect.dev_deploy_effect_support import (
        document,
    )

    doc = document()
    for key in ("kubectl_command", "namespace", "deployment"):
        doc["deploy_agent"].pop(key, None)
    doc["deploy_agent"]["health_url"] = "http://docker-agent.invalid:8098/health"
    doc["deploy_agent"]["queue_url"] = "http://docker-agent.invalid:8098/queue"
    from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
        ModelDevDeployReadingOverlay,
    )

    loaded = ModelDevDeployReadingOverlay.model_validate(doc)
    assert loaded.deploy_agent.namespace == ""
    assert loaded.deploy_agent.deployment == "omninode-runtime"
    assert loaded.deploy_agent.kubectl_command == ()
    assert "health_url" not in loaded.deploy_agent.model_dump()


def test_onex_dev_unreadable_unknown_an_overlay_naming_no_namespace_reader_reads_unknown() -> (
    None
):
    from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
        ModelDevDeployReadingOverlay,
    )
    from tests.nodes.node_dev_deploy_reading_effect.dev_deploy_effect_support import (
        document,
    )

    doc = document()
    doc["deploy_agent"].pop("kubectl_command", None)
    legacy = ModelDevDeployReadingOverlay.model_validate(doc)
    ran: list[Any] = []

    def run(argv: Sequence[str], stdin: bytes | None, timeout: int) -> Any:
        ran.append(argv)
        raise AssertionError("nothing may run")

    source = OnexDevDeploySource(legacy.deploy_agent, legacy.merges, {}, run)
    facts, reason = source.read_facts("build_context", "repo-a", "TEST_CLONE")
    assert facts is None
    assert reason is not None
    assert "no namespace reader" in reason
    assert not ran


def test_onex_dev_reader_defaults_overlay_without_deploy_agent_block_loads() -> None:
    """Popping the whole deploy_agent key still loads; every field falls back to its contract default."""
    from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
        ModelDevDeployReadingOverlay,
    )
    from tests.nodes.node_dev_deploy_reading_effect.dev_deploy_effect_support import (
        document,
    )

    doc = document()
    doc.pop("deploy_agent")

    loaded = ModelDevDeployReadingOverlay.model_validate(doc)

    assert loaded.deploy_agent.timeout_seconds == 10
    assert loaded.deploy_agent.idle_grace_seconds == 7200
    assert loaded.deploy_agent.provenance_section == "build_context"
    assert loaded.deploy_agent.source_repo == "omnibase_infra"
    assert loaded.deploy_agent.namespace == ""
    assert loaded.deploy_agent.deployment == "omninode-runtime"
    assert loaded.deploy_agent.kubectl_command == ()
    assert len(loaded.deploy_agent.merge_repos) == 1
    assert loaded.deploy_agent.merge_repos[0].source_repo == "omnibase_infra"
