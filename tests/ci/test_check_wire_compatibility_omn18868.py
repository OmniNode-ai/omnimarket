# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Controls for the wire-compatibility gate (OMN-18868).

Every test here is either a FALSIFIER -- a tree the gate must refuse -- or a
POSITIVE CONTROL -- a tree it must pass. A gate with only falsifiers is a
blanket freeze that gets switched off; a gate with only positive controls has
never been proven able to fail.

Two of them run against this repository's REAL history rather than a fixture,
because the defect OMN-18868 exists for is a real one with a real release
boundary: ``published_at`` entered ``ModelDelegateSkillRequest`` after
``v0.4.133`` and the deployed consumer at that release refused it live with
``published_at: Extra inputs are not permitted``. A fixture can show the
mechanism; only the real tags show it catching the actual incident.

OMN-21901: the second control used to grade dev against the newest RELEASE, so
a producer adding a field was refused until a release was cut, which the
2026-11-01 ruling (releases are optional) rules out. It is replaced by
``test_real_published_at_replay_through_a_dev_merge_tag_pin``: the same real
OMN-18852 history, replayed through the dev-merge tag pin path. The first
control keeps the release mechanism (``--grade-release-tag``) proven.

WHERE THE TWO REAL-HISTORY CONTROLS ACTUALLY EXECUTE

They need tags and an unshallow history, and the shard job has neither: it
checks out at depth 1 with no tags, so ``git tag --merged`` answers nothing
there. That is a fact about the checkout, not a verdict about the tree, and
the controls must not read as a refusal because of it -- an earlier revision
of this file let one of them do exactly that, and it reddened the pull
request with ``WIRE_COMPAT_RELEASE_UNRESOLVABLE`` while the gate itself was
sound.

So both skip on a checkout with no release history, both are recorded in
``config/skip_count_baseline.yaml`` with that provenance, and both EXECUTE in
the ``Wire Compatibility Gate`` job, which checks out at ``fetch-depth: 0``
and is a strict gate job. That job asserts they ran rather than trusting the
exit status, because two skipped tests also exit zero.
:func:`test_the_gate_job_runs_the_real_history_controls` is what keeps the
arrangement from being quietly undone, and unlike the two controls it runs in
every checkout.
"""

from __future__ import annotations

import copy
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "ci"))

from check_wire_compatibility import (
    OUTCOME_NO_WIRE_CHANGE,
    OUTCOME_PASS,
    OUTCOME_PROBE_FAILED,
    OUTCOME_REFUSED,
    OUTCOME_RELEASE_UNREADABLE,
    OUTCOME_RELEASE_UNRESOLVABLE,
    PINNED_CONSUMERS,
    WIRE_MODEL_ROOTS,
    GateError,
    _run_probe,
    main,
    materialise_release,
)
from ci_summary_gate import STRICT_GATE_JOBS

from omnimarket.handlers.handler_wire_consumer_pin import (
    OUTCOME_PIN_REFUSED,
    OUTCOME_PIN_UNRESOLVABLE,
    HandlerWireConsumerPin,
    consumer_files,
)
from omnimarket.models.model_wire_consumer_pin import ModelWireConsumerPinRequest

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The last release cut BEFORE ``published_at`` entered the delegate-skill
#: request model. ``v0.4.137`` is the first release that carries it, so this is
#: the exact boundary the OMN-18852 outage straddled.
PRE_PUBLISHED_AT_RELEASE = "v0.4.133"

WIRE_MODULE = "src/omnimarket/models/delegation/wire/model_delegate_skill_request.py"

#: ``ReadinessState`` moved into this repository after ``v0.4.133`` was cut
#: (OMN-14108), and the package the release tree imported it from is retired.
#: The release's wire module reaches it through ``omnimarket.events``, so the
#: real-history controls replay the release tree with that one import pointed
#: at the type's home here and the home's file added beside it; every other
#: byte of the released tree, ``ModelDelegateSkillRequest`` included, is the
#: release's own.
READINESS_HOME = "src/omnimarket/models/evidence_pipeline/wire/types.py"
#: The home's file is read from this commit, never from the checkout under test:
#: a baseline copied from head would carry every later edit to the type into the
#: tree the gate compares head against, so a change to it could never be refused.
READINESS_HOME_COMMIT = "ebb006955dd0301ecbd29974fa321682c359f5f8"
#: Where the CI gate step reads each consumer's own pin files from, per consumer.
CONSUMER_PIN_URL = "https://raw.githubusercontent.com/OmniNode-ai/{consumer}/dev/{name}"
#: The waits before each further try of one pin file download: eight, growing.
PIN_FETCH_WAITS_S = (1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0)
#: The answers of a file host that is briefly unable to serve.
TRANSIENT_PIN_FETCH_CODES = frozenset({429, 500, 502, 503, 504})
WIRE_MODULE_DOTTED = "omnimarket.models.delegation.wire.model_delegate_skill_request"
READINESS_HOME_MODULE = "omnimarket.models.evidence_pipeline.wire.types"
READINESS_IMPORTER = "src/omnimarket/events/runtime_deployment.py"
_READINESS_IMPORT_RE = re.compile(r"^from \S+ import ReadinessState$", re.MULTILINE)

#: Where a reader of a skipped real-history control is sent. A skip whose
#: reason does not say where the assertion DOES run is indistinguishable from
#: an assertion nobody makes.
GATE_JOB_NAME = "Wire Compatibility Gate"

_SKIP_REASON = (
    "this checkout carries no release history ({detail}); the two real-history "
    "controls execute in the " + repr(GATE_JOB_NAME) + " job, which checks out "
    "at fetch-depth 0 and asserts they were not skipped"
)


def _require_tag(tag: str) -> None:
    """Skip unless *tag* itself is present in this checkout.

    The anchored replay passes ``--tag-anchor`` explicitly, so it needs that
    one tag's objects and not the ancestry.
    """
    listed = subprocess.run(
        ["git", "tag", "--list", tag],
        cwd=str(REPO_ROOT),
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        check=False,
    )
    if tag not in listed.stdout.decode():
        pytest.skip(_SKIP_REASON.format(detail=tag + " is not fetched"))


FIXTURE_PACKAGE = "wirefixture"
FIXTURE_MODULE_PATH = f"src/{FIXTURE_PACKAGE}/wire/model_thing.py"
FIXTURE_WIRE_ROOT = f"src/{FIXTURE_PACKAGE}/wire"


def _model_source(*, fields: str, extra: str) -> str:
    return (
        "from __future__ import annotations\n"
        "\n"
        "from pydantic import BaseModel, ConfigDict\n"
        "\n"
        "\n"
        "class ModelThing(BaseModel):\n"
        f'    model_config = ConfigDict(extra="{extra}")\n'
        "\n"
        f"{fields}"
    )


GATE_TEST_NAME = "wire compatibility gate test"
GATE_TEST_EMAIL = "gate@omninode.ai"
GATE_TEST_IDENTITY = f"{GATE_TEST_NAME} <{GATE_TEST_EMAIL}>"


#: A machine's own ``GIT_AUTHOR_*`` or ``GIT_COMMITTER_*`` would win over ``-c user.*``,
#: so the identity is stated in both places and the asserted one is the one used.
GATE_IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": GATE_TEST_NAME,
    "GIT_AUTHOR_EMAIL": GATE_TEST_EMAIL,
    "GIT_COMMITTER_NAME": GATE_TEST_NAME,
    "GIT_COMMITTER_EMAIL": GATE_TEST_EMAIL,
}


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            f"user.email={GATE_TEST_EMAIL}",
            "-c",
            f"user.name={GATE_TEST_NAME}",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=str(repo),
        # Git exports GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE into every hook
        # environment and they OVERRIDE both ``cwd=`` and ``git -C``. Without
        # this scrub a fixture run under a pre-push hook would build its
        # "release" commits in the REAL invoking worktree rather than in
        # tmp_path (OMN-14891 / OMN-18434).
        env=scrub_git_location_env({**os.environ, **GATE_IDENTITY_ENV}),
        capture_output=True,
        check=True,
    )
    return result.stdout.decode().strip()


def _write(repo: Path, relative: str, body: str) -> None:
    target = repo / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


def _retargeted_release_clone(
    tmp_path: Path,
    *,
    source: Path = REPO_ROOT,
    release: str = PRE_PUBLISHED_AT_RELEASE,
    home_commit: str = READINESS_HOME_COMMIT,
) -> tuple[Path, str]:
    """Clone ``source`` and move the ``release`` tag onto its retargeted tree.

    Returns the clone and the commit the moved tag now names: a child of the real
    release commit whose only change is the ``ReadinessState`` import pointed at
    :data:`READINESS_HOME_MODULE`, with the home's file, as ``home_commit`` holds it,
    added. The real-history controls use this repository, its release tag and
    ``READINESS_HOME_COMMIT``; the controls of the helper itself use a scratch
    repository of the same shape, so they need no tags and run in every checkout.
    """
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "--quiet", str(source), str(clone)],
        env=scrub_git_location_env({**os.environ, **GATE_IDENTITY_ENV}),
        capture_output=True,
        check=True,
    )
    released = _git(clone, "rev-parse", f"{release}^{{commit}}")
    tree = tmp_path / "released"
    _git(clone, "worktree", "add", "--quiet", "--detach", str(tree), released)
    importer = tree / READINESS_IMPORTER
    source = importer.read_text(encoding="utf-8")
    retargeted, count = _READINESS_IMPORT_RE.subn(
        f"from {READINESS_HOME_MODULE} import ReadinessState", source
    )
    assert count == 1, (
        f"{READINESS_IMPORTER} at {released} no longer imports ReadinessState once"
    )
    importer.write_text(retargeted, encoding="utf-8")
    _write(
        tree,
        READINESS_HOME,
        subprocess.run(
            ["git", "show", f"{home_commit}:{READINESS_HOME}"],
            cwd=str(clone),
            env=scrub_git_location_env({**os.environ, **GATE_IDENTITY_ENV}),
            capture_output=True,
            text=True,
            check=True,
        ).stdout,
    )
    _git(tree, "add", READINESS_IMPORTER, READINESS_HOME)
    _git(
        tree,
        "commit",
        "-q",
        "-m",
        f"{release} with ReadinessState from its home",
    )
    retargeted_sha = _git(tree, "rev-parse", "HEAD")
    _git(clone, "tag", "-f", release, retargeted_sha)
    return clone, retargeted_sha


@pytest.fixture
def wire_repo(tmp_path: Path) -> Path:
    """A git repository with one importable wire package and no release yet."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _write(repo, f"src/{FIXTURE_PACKAGE}/__init__.py", "")
    _write(repo, f"src/{FIXTURE_PACKAGE}/wire/__init__.py", "")
    return repo


def _release(repo: Path, *, tag: str, fields: str, extra: str) -> None:
    """Commit a wire model and tag it, making it 'the released consumer'."""
    _write(repo, FIXTURE_MODULE_PATH, _model_source(fields=fields, extra=extra))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"release {tag}")
    _git(repo, "tag", tag)


def _producer(repo: Path, *, fields: str, extra: str) -> None:
    """Rewrite the WORKING TREE's wire model -- the producer under review."""
    _write(repo, FIXTURE_MODULE_PATH, _model_source(fields=fields, extra=extra))


def _run(repo: Path, *, changed: str = FIXTURE_MODULE_PATH) -> int:
    return main(
        [
            "--repo-root",
            str(repo),
            "--grade-release-tag",
            "--changed-file",
            changed,
            "--wire-root",
            FIXTURE_WIRE_ROOT,
        ]
    )


# --------------------------------------------------------------------------
# Falsifiers -- trees the gate MUST refuse
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_new_field_absent_from_the_released_consumer_is_refused(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The OMN-18852 shape: a field the released extra-forbid model refuses.

    Falsifier: the gate passes, which is the defect it exists for.
    """
    _release(wire_repo, tag="v1.0.0", fields="    prompt: str\n", extra="forbid")
    _producer(
        wire_repo,
        fields="    prompt: str\n    published_at: str | None = None\n",
        extra="forbid",
    )

    assert _run(wire_repo) == 1

    captured = capsys.readouterr()
    assert OUTCOME_REFUSED in captured.err
    assert "published_at" in captured.err
    assert "v1.0.0" in captured.err


@pytest.mark.unit
def test_dropping_a_field_the_release_still_requires_is_refused(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The mirror-image break: the producer stops emitting a required key.

    A deployed consumer refuses that payload at the same decode boundary, for
    the same reason, so a gate that graded only added fields would be half a
    gate. Falsifier: a removal passes.
    """
    _release(
        wire_repo,
        tag="v1.0.0",
        fields="    prompt: str\n    correlation_id: str\n",
        extra="forbid",
    )
    _producer(wire_repo, fields="    prompt: str\n", extra="forbid")

    assert _run(wire_repo) == 1

    captured = capsys.readouterr()
    assert OUTCOME_REFUSED in captured.err
    assert "correlation_id" in captured.err


@pytest.mark.unit
def test_release_is_resolved_from_the_release_never_from_the_tree(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC3: a tree that accepts its own payload does not make the gate pass.

    This is THE test that separates this gate from the 771 golden chains that
    could not see OMN-18852. The working tree's own model tolerates extras and
    already declares the new field, so every same-commit check -- unit,
    integration, golden chain -- is green. The RELEASED model forbids extras
    and has never heard of the field. The gate must still refuse.

    The first assertion proves the tree really is blind, so that a later
    reading of this test cannot mistake the second assertion for a restatement
    of something the tree already caught.
    """
    _release(wire_repo, tag="v2.0.0", fields="    prompt: str\n", extra="forbid")
    _producer(
        wire_repo,
        fields="    prompt: str\n    published_at: str | None = None\n",
        extra="ignore",
    )

    # The tree, checked against itself, is perfectly happy -- the same-commit
    # blindness, demonstrated rather than asserted.
    tree_check = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.path.insert(0, sys.argv[1]);"
            f"from {FIXTURE_PACKAGE}.wire.model_thing import ModelThing;"
            "ModelThing.model_validate("
            "{'prompt': 'x', 'published_at': 'x'})",
            str(wire_repo / "src"),
        ],
        capture_output=True,
        check=False,
    )
    assert tree_check.returncode == 0, tree_check.stderr.decode()

    assert _run(wire_repo) == 1

    captured = capsys.readouterr()
    assert OUTCOME_REFUSED in captured.err
    assert "published_at" in captured.err
    assert "v2.0.0" in captured.err


@pytest.mark.integration
def test_real_published_at_replay_against_the_release_that_predates_it(
    tmp_path: Path,
) -> None:
    """AC1/AC2: the actual incident, replayed against the actual release.

    ``omnimarket#2692`` put ``published_at`` on the delegate-skill request. The
    consumer deployed at ``v0.4.133`` refused it live at
    2026-09-20T01:43:38Z with ``published_at: Extra inputs are not permitted``.
    The gate must reproduce that refusal from this repository's own history.

    Falsifier: the gate passes on a payload shape a deployed consumer was
    measured refusing.
    """
    _require_tag(PRE_PUBLISHED_AT_RELEASE)
    clone, _ = _retargeted_release_clone(tmp_path)

    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "ci" / "check_wire_compatibility.py"),
            "--repo-root",
            str(clone),
            "--grade-release-tag",
            "--tag-anchor",
            PRE_PUBLISHED_AT_RELEASE,
            "--changed-file",
            WIRE_MODULE,
        ],
        capture_output=True,
        check=False,
    )
    stderr = completed.stderr.decode()
    assert completed.returncode == 1, completed.stdout.decode() + stderr
    assert OUTCOME_REFUSED in stderr
    assert "published_at" in stderr
    assert PRE_PUBLISHED_AT_RELEASE in stderr
    # The live terminal's own words, so a reader can match the gate's output
    # against the incident record without translating between them.
    assert "Extra inputs are not permitted" in stderr


# --------------------------------------------------------------------------
# Positive controls -- trees the gate MUST pass
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_field_the_released_consumer_already_declares_passes(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC4: consumer-first done correctly is not refused.

    Falsifier: every wire change is refused, which makes the gate a blanket
    freeze and gets it disabled.
    """
    _release(
        wire_repo,
        tag="v1.0.0",
        fields="    prompt: str\n    published_at: str | None = None\n",
        extra="forbid",
    )
    _producer(
        wire_repo,
        fields="    prompt: str\n    published_at: str | None = None\n"
        "    note: str = ''\n",
        extra="forbid",
    )

    # ``note`` is new in the tree AND absent from the release, so this control
    # would pass vacuously if the gate ignored added fields. Prove it does not:
    # the same tree against a release WITHOUT ``note`` is refused.
    assert _run(wire_repo) == 1
    capsys.readouterr()

    _producer(
        wire_repo,
        fields="    prompt: str\n    published_at: str | None = None\n",
        extra="forbid",
    )
    assert _run(wire_repo) == 0
    assert OUTCOME_PASS in capsys.readouterr().out


@pytest.mark.unit
def test_released_consumer_that_tolerates_extras_passes(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC4: a release whose model ignores extras absorbs the new field."""
    _release(wire_repo, tag="v1.0.0", fields="    prompt: str\n", extra="ignore")
    _producer(
        wire_repo,
        fields="    prompt: str\n    published_at: str | None = None\n",
        extra="ignore",
    )

    assert _run(wire_repo) == 0
    assert OUTCOME_PASS in capsys.readouterr().out


@pytest.mark.unit
def test_a_change_outside_the_wire_package_is_not_graded(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A gate that graded every change would be refused adoption on cost."""
    _release(wire_repo, tag="v1.0.0", fields="    prompt: str\n", extra="forbid")
    _write(wire_repo, "src/wirefixture/unrelated.py", "VALUE = 1\n")

    assert _run(wire_repo, changed="src/wirefixture/unrelated.py") == 0
    assert OUTCOME_NO_WIRE_CHANGE in capsys.readouterr().out


@pytest.mark.unit
def test_a_module_the_release_does_not_contain_is_noted_not_refused(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A brand-new wire module has no deployed consumer to skew against.

    Refusing it would make the first pull request of any new wire contract
    impossible to land, which is the blanket-freeze failure in another shape.
    """
    _write(wire_repo, "README.md", "fixture\n")
    _git(wire_repo, "add", "-A")
    _git(wire_repo, "commit", "-q", "-m", "release v1.0.0")
    _git(wire_repo, "tag", "v1.0.0")
    _producer(wire_repo, fields="    prompt: str\n", extra="forbid")

    assert _run(wire_repo) == 0
    captured = capsys.readouterr()
    assert OUTCOME_PASS in captured.out
    assert "no module" in captured.out


@pytest.mark.integration
def test_real_published_at_replay_through_a_dev_merge_tag_pin(tmp_path: Path) -> None:
    """OMN-21901: the pin path catches the real incident, not just a fixture.

    The previous second control graded dev against the newest RELEASE and
    refused every producer that added a field before a release was cut, which
    is the opposite of the ruling that releases are optional. Whether dev
    decodes on the tags consumers REALLY pin is what the gate step itself
    answers, from the consumers' own files. This control proves the same path
    refuses the real OMN-18852 shape: ``v0.4.133``'s commit is given a
    dev-merge tag name in a scratch clone and pinned by a planted consumer, and
    the tree that carries ``published_at`` must be refused with the live
    terminal's own words.

    Falsifier: the pin path passes a payload a deployed consumer was measured
    refusing.
    """
    _require_tag(PRE_PUBLISHED_AT_RELEASE)
    clone, pre = _retargeted_release_clone(tmp_path)
    tag = f"dev-20260920000000-{pre[:12]}"
    _git(clone, "tag", tag, pre)

    flags = _pin_files(
        tmp_path,
        "incident-consumer",
        source=f'{{ git = "{OMNIMARKET_GIT}", tag = "{tag}" }}',
        lock_source=f'{{ git = "{OMNIMARKET_GIT}?tag={tag}#{pre}" }}',
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "ci" / "check_wire_compatibility.py"),
            "--repo-root",
            str(clone),
            "--changed-file",
            WIRE_MODULE,
            "--required-consumer",
            "incident-consumer",
            *flags,
        ],
        capture_output=True,
        check=False,
    )
    stderr = completed.stderr.decode()
    assert completed.returncode == 1, completed.stdout.decode() + stderr
    assert OUTCOME_REFUSED in stderr
    assert f"pin-verdict REFUSED: {tag} (pinned by incident-consumer)" in stderr
    assert "published_at" in stderr
    assert "Extra inputs are not permitted" in stderr

    _assert_every_required_consumers_pinned_tag_imports(tmp_path)


# --------------------------------------------------------------------------
# Fail-closed arms (AC5) -- the gate must never read as green when it did not run
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_no_release_tag_fails_closed(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC5: an unresolvable release is UNPROVEN, never compatible."""
    _write(
        wire_repo,
        FIXTURE_MODULE_PATH,
        _model_source(fields="    prompt: str\n", extra="forbid"),
    )
    _git(wire_repo, "add", "-A")
    _git(wire_repo, "commit", "-q", "-m", "no tags here")

    assert _run(wire_repo) == 1
    assert OUTCOME_RELEASE_UNRESOLVABLE in capsys.readouterr().err


@pytest.mark.unit
def test_a_release_carrying_no_source_tree_fails_closed(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC5: an unreadable release must not read as 'every model is new'.

    The release is tagged on a commit that carries no ``src/`` at all, so the
    extraction yields nothing. The permissive reading of nothing -- "no
    released consumer defines this model, so none can refuse it" -- is exactly
    the quiet green this epic exists to end, and it is only one ``git archive``
    failure away from being the gate's answer for EVERY model at once.

    Note the ordering: ``git add README.md`` and not ``git add -A``, so the
    fixture's own package stubs stay out of the tagged tree. An earlier draft
    of this test used ``-A`` and tagged a commit that DID carry ``src/``; it
    then measured the ordinary absent-module path and passed for the wrong
    reason.
    """
    _write(wire_repo, "README.md", "fixture\n")
    _git(wire_repo, "add", "README.md")
    _git(wire_repo, "commit", "-q", "-m", "docs only, no source tree")
    _git(wire_repo, "tag", "v1.0.0")
    _producer(wire_repo, fields="    prompt: str\n", extra="forbid")

    assert _run(wire_repo) == 1
    assert OUTCOME_RELEASE_UNREADABLE in capsys.readouterr().err


@pytest.mark.unit
def test_a_released_module_that_will_not_import_fails_closed(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC5: an unloadable released model is UNPROVEN, never compatible.

    Falsifier: the gate treats an import failure as 'nothing refused it'.
    """
    _write(
        wire_repo,
        FIXTURE_MODULE_PATH,
        "raise RuntimeError('this release cannot be imported')\n",
    )
    _git(wire_repo, "add", "-A")
    _git(wire_repo, "commit", "-q", "-m", "release v1.0.0")
    _git(wire_repo, "tag", "v1.0.0")
    _producer(wire_repo, fields="    prompt: str\n", extra="forbid")

    assert _run(wire_repo) == 1
    assert OUTCOME_PROBE_FAILED in capsys.readouterr().err


@pytest.mark.unit
def test_the_probe_refuses_a_module_served_from_outside_its_src_root(
    tmp_path: Path,
) -> None:
    """The anti-self-comparison guard, exercised rather than assumed.

    If an editable install or a stale ``sys.modules`` entry ever served the
    working tree to the RELEASE probe, the gate would compare the tree against
    itself and pass everything. The probe refuses that outcome; this proves the
    refusal is live, because a guard no test has ever tripped is a guard nobody
    knows still works.
    """
    empty_root = tmp_path / "empty-src"
    empty_root.mkdir()
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "ci" / "_wire_compat_probe.py"),
            "--src-root",
            str(empty_root),
            "--module",
            "omnimarket.models.delegation.wire.model_delegate_skill_request",
            "--mode",
            "describe",
            "--out",
            str(tmp_path / "out.json"),
        ],
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 2
    assert "not under" in completed.stderr.decode()
    assert not (tmp_path / "out.json").exists()


# --------------------------------------------------------------------------
# Drift guard on the declared set
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_every_wire_package_in_the_tree_is_declared() -> None:
    """A new wire package must be enrolled deliberately, not by accident.

    The repository has no marker base class and no wire registry, so the
    graded set is a written declaration. This test is what keeps the
    declaration honest: adding a ``wire/`` package with pydantic payload
    modules turns it RED until someone decides, in writing, whether the new
    package is graded.
    """
    discovered = {
        str(path.parent.relative_to(REPO_ROOT))
        for path in (REPO_ROOT / "src").glob("**/wire/model_*.py")
    }
    assert discovered == set(WIRE_MODEL_ROOTS)


# --------------------------------------------------------------------------
# The wiring control -- the one test here that runs in EVERY checkout
# --------------------------------------------------------------------------

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
GATE_JOB_ID = "wire-compatibility-gate"
GATE_SCRIPT = "scripts/ci/check_wire_compatibility.py"
THIS_TEST_FILE = "tests/ci/test_check_wire_compatibility_omn18868.py"


def _run_steps(job: dict[str, Any]) -> list[str]:
    return [str(step.get("run", "")) for step in job.get("steps", [])]


def assert_gate_job_wired(
    workflow: dict[str, Any], strict_jobs: tuple[str, ...]
) -> None:
    """Raise unless the gate job can actually refuse a pull request.

    Five separate ways this gate could exist and enforce nothing, each with
    its own assertion: the job absent, its name out of the strict set (a
    failure the CI Summary sweep then never reads), the job made conditional
    so a skip reads as success, its checkout thinned so the released consumer
    cannot be resolved, and the real-history controls silently skipped inside
    a job that still exits zero.
    """
    jobs = workflow.get("jobs", {})
    job = jobs.get(GATE_JOB_ID)
    assert job is not None, f"{GATE_JOB_ID} is gone from {WORKFLOW.name}"

    name = job.get("name")
    assert name in strict_jobs, (
        f"{name!r} is not in STRICT_GATE_JOBS, so CI Summary reads a skipped "
        "or absent wire check as success"
    )

    conditional = "the gate job became conditional; a skipped conclusion is then "
    conditional += "indistinguishable from a pass"
    assert "needs" not in job, conditional
    assert job.get("if") in (None, "${{ !github.event.pull_request.draft }}"), (
        conditional
    )

    checkouts = [
        step.get("with") or {}
        for step in job.get("steps", [])
        if "actions/checkout" in str(step.get("uses", ""))
    ]
    assert checkouts, "the gate job no longer checks the repository out"
    assert checkouts[0].get("fetch-depth") == 0, (
        "the gate job must check out at fetch-depth 0; without the tags the "
        "released consumer is unresolvable and every pull request reddens for "
        "the fetch depth rather than for a wire break"
    )

    runs = _run_steps(job)
    assert any(GATE_SCRIPT in run for run in runs), (
        f"no step in the gate job runs {GATE_SCRIPT}"
    )

    control_runs = [
        run for run in runs if THIS_TEST_FILE in run and "-m integration" in run
    ]
    assert control_runs, (
        "the gate job no longer executes the two real-history controls, and "
        "the shard job skips them, so nothing would run them at all"
    )
    assert any("junit-xml" in run for run in control_runs), (
        "the gate job runs the controls but never reads the report, so two "
        "SKIPPED controls would exit zero and the job would print and pass"
    )


@pytest.mark.unit
def test_the_gate_job_runs_the_real_history_controls() -> None:
    """The gate is wired in as blocking, asserted against the workflow tree.

    Falsifier: the gate exists and enforces nothing -- unregistered,
    conditional, shallow, or running controls that skip.
    """
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert_gate_job_wired(workflow, STRICT_GATE_JOBS)


@pytest.mark.unit
@pytest.mark.parametrize(
    "unwire",
    [
        pytest.param(lambda job: job.pop("name"), id="name-dropped"),
        pytest.param(
            lambda job: job.__setitem__("if", "github.event_name == 'push'"),
            id="made-conditional",
        ),
        pytest.param(
            lambda job: next(s for s in job["steps"] if "with" in s)[
                "with"
            ].__setitem__("fetch-depth", 1),
            id="checkout-thinned",
        ),
        pytest.param(
            lambda job: job["steps"].pop(),
            id="controls-step-removed",
        ),
        pytest.param(
            lambda job: job["steps"][-1].__setitem__(
                "run", "uv run pytest " + THIS_TEST_FILE + " -m integration -q"
            ),
            id="report-not-read",
        ),
    ],
)
def test_an_unwired_gate_job_is_caught(unwire: Any) -> None:
    """The negative control for the test above, on the live workflow.

    Without these, a wiring assertion that had quietly stopped checking
    anything would look exactly like a wired gate.
    """
    workflow = copy.deepcopy(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")))
    unwire(workflow["jobs"][GATE_JOB_ID])
    with pytest.raises(AssertionError):
        assert_gate_job_wired(workflow, STRICT_GATE_JOBS)


# --------------------------------------------------------------------------
# AC6 -- the gate is a REQUIRED context on dev, declared where the fleet reads it
# --------------------------------------------------------------------------

REQUIRED_CHECKS_MANIFEST = REPO_ROOT / ".github" / "required-checks.yaml"


def assert_gate_declared_required_on_dev(manifest: dict[str, Any]) -> None:
    """Raise unless the manifest declares the gate REQUIRED on ``dev``.

    ``.github/required-checks.yaml`` is the declaration the required-check
    skip-vector guard reads and the one ``reconcile_manifest_vs_live.py``
    diffs against live branch protection. A context that is live-required but
    undeclared is drift the reconcile reports; a context declared anything but
    REQUIRED, or declared on ``main`` only, is the advisory shape AC6's
    falsifier names. ``skip_semantics: never`` is what makes the skip guard
    refuse a later edit that gives the job a ``needs``/``if`` skip vector.
    """
    rows = [
        row for row in manifest.get("gates", []) if row.get("name") == GATE_JOB_NAME
    ]
    assert len(rows) == 1, (
        f"{GATE_JOB_NAME!r} must be declared exactly once in "
        f"{REQUIRED_CHECKS_MANIFEST.name}, found {len(rows)}"
    )
    row = rows[0]
    assert row.get("mode") == "REQUIRED", (
        f"{GATE_JOB_NAME!r} is declared {row.get('mode')!r}; anything but "
        "REQUIRED is the advisory shape AC6 refuses"
    )
    assert row.get("branch", "dev") == "dev", (
        f"{GATE_JOB_NAME!r} is declared on {row.get('branch')!r} only; pull "
        "requests land on dev, so that is where it must be required"
    )
    assert row.get("workflow") == WORKFLOW.name
    assert row.get("job_path") == [GATE_JOB_ID]
    assert row.get("skip_semantics") == "never"


@pytest.mark.unit
def test_the_gate_is_declared_required_on_dev() -> None:
    """AC6: the gate is a declared REQUIRED context on dev.

    Falsifier: the check exists and is advisory -- present in the workflow,
    absent from the required set -- which Rule 5 says will be ignored.
    """
    manifest = yaml.safe_load(REQUIRED_CHECKS_MANIFEST.read_text(encoding="utf-8"))
    assert_gate_declared_required_on_dev(manifest)


@pytest.mark.unit
@pytest.mark.parametrize(
    "undeclare",
    [
        pytest.param(
            lambda rows: rows.__setitem__(
                slice(None),
                [r for r in rows if r.get("name") != GATE_JOB_NAME],
            ),
            id="row-removed",
        ),
        pytest.param(
            lambda rows: _gate_row(rows).__setitem__("mode", "ADVISORY"),
            id="made-advisory",
        ),
        pytest.param(
            lambda rows: _gate_row(rows).__setitem__("branch", "main"),
            id="main-only",
        ),
        pytest.param(
            lambda rows: _gate_row(rows).__setitem__("skip_semantics", "neutral_ok"),
            id="skip-tolerated",
        ),
        pytest.param(
            lambda rows: rows.append(dict(_gate_row(rows))),
            id="declared-twice",
        ),
    ],
)
def test_an_undeclared_gate_is_caught(undeclare: Any) -> None:
    """The negative control for the AC6 declaration, on the live manifest."""
    manifest = copy.deepcopy(
        yaml.safe_load(REQUIRED_CHECKS_MANIFEST.read_text(encoding="utf-8"))
    )
    undeclare(manifest["gates"])
    with pytest.raises(AssertionError):
        assert_gate_declared_required_on_dev(manifest)


def _gate_row(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return next(row for row in rows if row.get("name") == GATE_JOB_NAME)


def _commit_consumer(repo: Path, *, fields: str, extra: str) -> str:
    """Commit a consumer without a release tag and return its full SHA."""
    _write(repo, FIXTURE_MODULE_PATH, _model_source(fields=fields, extra=extra))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "commit pinned consumer")
    return _git(repo, "rev-parse", "HEAD")


# --------------------------------------------------------------------------
# OMN-21901 -- the baseline is the dev-merge tag each consumer pins
# --------------------------------------------------------------------------

PROMPT_ONLY = "    prompt: str\n"
WITH_PUBLISHED_AT = "    prompt: str\n    published_at: str | None = None\n"
OMNIMARKET_GIT = "https://github.com/OmniNode-ai/omnimarket.git"


def _dev_tag(repo: Path, stamp: str) -> str:
    """Cut the dev-merge tag dev-merge-tag.yml would cut for HEAD."""
    sha = _git(repo, "rev-parse", "HEAD")
    tag = f"dev-{stamp}-{sha[:12]}"
    _git(repo, "tag", tag, sha)
    return tag


def _pin_files(
    tmp_path: Path,
    label: str,
    *,
    source: str,
    lock_source: str | None = None,
) -> list[str]:
    """Write one consumer's pyproject.toml and uv.lock; return the CLI flags."""
    pyproject = tmp_path / f"{label}.pyproject.toml"
    pyproject.write_text(
        f"[tool.uv.sources]\nomnimarket = {source}\n", encoding="utf-8"
    )
    if lock_source is None:
        named = re.search(r'tag = "([^"]+)"', source)
        lock_source = (
            f'{{ git = "{OMNIMARKET_GIT}?tag={named.group(1)}" }}' if named else source
        )
    lock = tmp_path / f"{label}.uv.lock"
    lock.write_text(
        f'[[package]]\nname = "omnimarket"\nversion = "0.4.0"\n'
        f"source = {lock_source}\n",
        encoding="utf-8",
    )
    return [
        "--consumer-pyproject",
        f"{label}={pyproject}",
        "--consumer-lock",
        f"{label}={lock}",
    ]


def _tag_pin(tmp_path: Path, repo: Path, label: str, tag: str) -> list[str]:
    commit = _git(repo, "rev-parse", f"{tag}^{{commit}}")
    return _pin_files(
        tmp_path,
        label,
        source=f'{{ git = "{OMNIMARKET_GIT}", tag = "{tag}" }}',
        lock_source=f'{{ git = "{OMNIMARKET_GIT}?tag={tag}#{commit}" }}',
    )


def _gate(repo: Path, *flags: str) -> int:
    return main(
        [
            "--repo-root",
            str(repo),
            "--changed-file",
            FIXTURE_MODULE_PATH,
            "--wire-root",
            FIXTURE_WIRE_ROOT,
            *flags,
        ]
    )


def _two_pins(wire_repo: Path, tmp_path: Path) -> tuple[str, str, list[str]]:
    """An older pin that lacks published_at and a newer pin that has it."""
    _commit_consumer(wire_repo, fields=PROMPT_ONLY, extra="forbid")
    old = _dev_tag(wire_repo, "20261101000001")
    _commit_consumer(wire_repo, fields=WITH_PUBLISHED_AT, extra="forbid")
    new = _dev_tag(wire_repo, "20261101000002")
    flags = [
        *_tag_pin(tmp_path, wire_repo, "old-consumer", old),
        *_tag_pin(tmp_path, wire_repo, "new-consumer", new),
        "--required-consumer",
        "old-consumer",
        "--required-consumer",
        "new-consumer",
    ]
    return old, new, flags


@pytest.mark.unit
def test_consumer_tag_pin_resolves_and_is_graded(
    wire_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC1: a dev-merge tag pin resolves and is the baseline that is graded."""
    _commit_consumer(wire_repo, fields=PROMPT_ONLY, extra="forbid")
    tag = _dev_tag(wire_repo, "20261101000001")
    _producer(wire_repo, fields=WITH_PUBLISHED_AT, extra="forbid")

    rc = _gate(
        wire_repo,
        *_tag_pin(tmp_path, wire_repo, "omniclaude", tag),
        "--required-consumer",
        "omniclaude",
    )

    assert rc == 1
    refused = capsys.readouterr().err
    assert OUTCOME_REFUSED in refused
    assert f"pin-verdict REFUSED: {tag} (pinned by omniclaude)" in refused
    assert "published_at" in refused

    _producer(wire_repo, fields=PROMPT_ONLY, extra="forbid")
    rc = _gate(
        wire_repo,
        *_tag_pin(tmp_path, wire_repo, "omniclaude", tag),
        "--required-consumer",
        "omniclaude",
    )
    assert rc == 0
    assert f"pin-verdict PASS: {tag} (pinned by omniclaude)" in capsys.readouterr().out


@pytest.mark.unit
@pytest.mark.parametrize(
    ("case", "source", "lock_source", "outcome"),
    [
        pytest.param(
            "sha-rev",
            f'{{ git = "{OMNIMARKET_GIT}", rev = "{"a" * 40}" }}',
            None,
            OUTCOME_PIN_REFUSED,
            id="sha-pin",
        ),
        pytest.param(
            "release-tag",
            f'{{ git = "{OMNIMARKET_GIT}", tag = "v0.4.0" }}',
            None,
            OUTCOME_PIN_REFUSED,
            id="release-pin",
        ),
        pytest.param(
            "sha-as-tag",
            f'{{ git = "{OMNIMARKET_GIT}", tag = "{"b" * 40}" }}',
            None,
            OUTCOME_PIN_REFUSED,
            id="sha-named-as-tag",
        ),
        pytest.param(
            "branch",
            f'{{ git = "{OMNIMARKET_GIT}", branch = "dev" }}',
            None,
            OUTCOME_PIN_REFUSED,
            id="branch-pin",
        ),
        pytest.param(
            "registry",
            '"0.4.320"',
            None,
            OUTCOME_PIN_REFUSED,
            id="registry-release",
        ),
        pytest.param(
            "lock-sha",
            f'{{ git = "{OMNIMARKET_GIT}", tag = "dev-20261101000001-{"c" * 12}" }}',
            f'{{ git = "{OMNIMARKET_GIT}?rev={"c" * 40}#{"c" * 40}" }}',
            OUTCOME_PIN_REFUSED,
            id="lock-locks-a-sha",
        ),
        pytest.param(
            "lock-other-tag",
            f'{{ git = "{OMNIMARKET_GIT}", tag = "dev-20261101000001-{"c" * 12}" }}',
            f'{{ git = "{OMNIMARKET_GIT}?tag=dev-20261101000009-{"d" * 12}#{"d" * 40}" }}',
            OUTCOME_PIN_REFUSED,
            id="lock-disagrees-with-pyproject",
        ),
        pytest.param(
            "unfetched",
            f'{{ git = "{OMNIMARKET_GIT}", tag = "dev-20261101000001-{"e" * 12}" }}',
            None,
            OUTCOME_PIN_UNRESOLVABLE,
            id="tag-not-in-the-repository",
        ),
    ],
)
def test_consumer_tag_refuses_a_pin_that_is_not_a_resolvable_dev_tag(
    wire_repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    case: str,
    source: str,
    lock_source: str | None,
    outcome: str,
) -> None:
    """AC1: a planted sha, release, branch or registry pin is refused.

    A release tag exists in the repository the whole time and the producer adds
    a field it refuses, so a fall-back to the release would read RED and a
    fall-back that passed would read GREEN; the only acceptable answer is the
    pin's own refusal token, and no verdict line at all.
    """
    _release(wire_repo, tag="v1.0.0", fields=PROMPT_ONLY, extra="forbid")
    _producer(wire_repo, fields=WITH_PUBLISHED_AT, extra="forbid")

    rc = _gate(
        wire_repo,
        *_pin_files(tmp_path, case, source=source, lock_source=lock_source),
        "--required-consumer",
        case,
    )

    assert rc == 1
    captured = capsys.readouterr()
    assert outcome in captured.err
    assert "pin-verdict" not in captured.err + captured.out
    assert "v1.0.0" not in captured.err + captured.out


@pytest.mark.unit
def test_consumer_tag_moved_tag_is_refused(
    wire_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A tag whose name carries one sha12 but points elsewhere proves nothing."""
    first = _commit_consumer(wire_repo, fields=PROMPT_ONLY, extra="forbid")
    _commit_consumer(wire_repo, fields=WITH_PUBLISHED_AT, extra="forbid")
    moved = f"dev-20261101000001-{first[:12]}"
    _git(wire_repo, "tag", moved, "HEAD")
    _producer(wire_repo, fields=WITH_PUBLISHED_AT, extra="forbid")

    rc = _gate(
        wire_repo,
        *_pin_files(
            tmp_path,
            "omniclaude",
            source=f'{{ git = "{OMNIMARKET_GIT}", tag = "{moved}" }}',
        ),
        "--required-consumer",
        "omniclaude",
    )

    assert rc == 1
    assert OUTCOME_PIN_UNRESOLVABLE in capsys.readouterr().err


@pytest.mark.unit
def test_consumer_tag_missing_consumer_or_pin_fails_closed(
    wire_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No pin, an unlisted-away consumer and an unreadable file all refuse.

    The release tag below would grade green. Reaching it would be the quiet
    green; so the gate refuses instead of grading it.
    """
    _release(wire_repo, tag="v1.0.0", fields=WITH_PUBLISHED_AT, extra="forbid")
    _producer(wire_repo, fields=WITH_PUBLISHED_AT, extra="forbid")

    assert _gate(wire_repo) == 1
    assert OUTCOME_PIN_REFUSED in capsys.readouterr().err

    _commit_consumer(wire_repo, fields=PROMPT_ONLY, extra="forbid")
    tag = _dev_tag(wire_repo, "20261101000001")
    assert (
        _gate(
            wire_repo,
            *_tag_pin(tmp_path, wire_repo, "omniclaude", tag),
            "--required-consumer",
            "omniclaude",
            "--required-consumer",
            "omnimemory",
        )
        == 1
    )
    assert "omnimemory" in capsys.readouterr().err

    flags = _tag_pin(tmp_path, wire_repo, "omniclaude", tag)
    (tmp_path / "omniclaude.pyproject.toml").write_text("not = [toml", encoding="utf-8")
    assert _gate(wire_repo, *flags, "--required-consumer", "omniclaude") == 1
    assert OUTCOME_PIN_REFUSED in capsys.readouterr().err

    (tmp_path / "omniclaude.pyproject.toml").unlink()
    assert _gate(wire_repo, *flags, "--required-consumer", "omniclaude") == 1
    assert OUTCOME_PIN_REFUSED in capsys.readouterr().err


@pytest.mark.unit
def test_consumer_tag_pins_cannot_mix_with_the_release_mode() -> None:
    """The release path is a flag of its own and never rides along with a pin."""
    with pytest.raises(SystemExit) as exited:
        main(
            [
                "--grade-release-tag",
                "--consumer-pyproject",
                "omniclaude=/dev/null",
                "--changed-file",
                FIXTURE_MODULE_PATH,
            ]
        )
    assert exited.value.code == 2


@pytest.mark.unit
def test_consumer_tag_no_wire_change_needs_no_pin(
    wire_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A change outside the wire set is not blocked by a consumer's pin."""
    assert (
        main(
            [
                "--repo-root",
                str(wire_repo),
                "--changed-file",
                "README.md",
                "--wire-root",
                FIXTURE_WIRE_ROOT,
            ]
        )
        == 0
    )
    assert OUTCOME_NO_WIRE_CHANGE in capsys.readouterr().out


@pytest.mark.unit
def test_oldest_pin_refusal_is_not_masked_by_a_newer_pin(
    wire_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC2: the oldest pinned tag cannot decode the payload, so it is refused.

    The newer pin accepts published_at and passes on its own; grading only the
    newest tag would have admitted a payload the older consumer dead-letters.
    """
    old, new, flags = _two_pins(wire_repo, tmp_path)
    _producer(wire_repo, fields=WITH_PUBLISHED_AT, extra="forbid")

    assert _gate(wire_repo, *flags) == 1

    captured = capsys.readouterr()
    assert f"pin-verdict REFUSED: {old} (pinned by old-consumer)" in captured.err
    assert f"pin-verdict PASS: {new} (pinned by new-consumer)" in captured.out
    assert "published_at" in captured.err
    assert f"oldest pin {old}" in captured.err
    assert OUTCOME_REFUSED in captured.err

    # The control: the newest pin on its own would have passed this payload.
    assert (
        _gate(
            wire_repo,
            *_tag_pin(tmp_path, wire_repo, "new-consumer", new),
            "--required-consumer",
            "new-consumer",
        )
        == 0
    )


@pytest.mark.unit
def test_oldest_pin_passes_when_every_pin_decodes_the_payload(
    wire_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC2: a payload every pinned consumer decodes passes, one verdict per pin."""
    old, new, flags = _two_pins(wire_repo, tmp_path)
    _producer(wire_repo, fields=PROMPT_ONLY, extra="forbid")

    assert _gate(wire_repo, *flags) == 0

    out = capsys.readouterr().out
    assert f"pin-verdict PASS: {old} (pinned by old-consumer)" in out
    assert f"pin-verdict PASS: {new} (pinned by new-consumer)" in out
    assert OUTCOME_PASS in out
    assert out.index(old) < out.index(new)


@pytest.mark.unit
def test_oldest_pin_two_consumers_on_one_tag_are_graded_once(
    wire_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit_consumer(wire_repo, fields=PROMPT_ONLY, extra="forbid")
    tag = _dev_tag(wire_repo, "20261101000001")
    _producer(wire_repo, fields=PROMPT_ONLY, extra="forbid")

    assert (
        _gate(
            wire_repo,
            *_tag_pin(tmp_path, wire_repo, "a", tag),
            *_tag_pin(tmp_path, wire_repo, "b", tag),
            "--required-consumer",
            "a",
            "--required-consumer",
            "b",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert out.count("pin-verdict PASS") == 1
    assert "pinned by a, b" in out


def _readiness_fixture(tmp_path: Path) -> tuple[Path, str, str]:
    """A scratch repository shaped like the real one: a home commit, a release, a later head edit.

    Returns the repository, the commit that holds the type's home file as the baseline
    must carry it, and the release tag. The release's importer reaches ``ReadinessState``
    from a module the retargeting rewrites; the head commit edits the home file after it.
    """
    repo = tmp_path / "fixture-source"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _write(repo, READINESS_HOME, "READINESS_AT_HOME_COMMIT = True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "home commit")
    home_commit = _git(repo, "rev-parse", "HEAD")
    _write(repo, READINESS_IMPORTER, "from gone_package import ReadinessState\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "release")
    _git(repo, "tag", "v-fixture-release")
    _write(repo, READINESS_HOME, "READINESS_EDITED_AT_HEAD = True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "head edit to the type's home")
    return repo, home_commit, "v-fixture-release"


@pytest.mark.unit
def test_the_replayed_release_carries_the_pinned_baseline_not_heads_copy(
    tmp_path: Path,
) -> None:
    """A head edit to the type's home must not reach the baseline it is graded against."""
    source, home_commit, release = _readiness_fixture(tmp_path)
    clone, retargeted = _retargeted_release_clone(
        tmp_path / "replay", source=source, release=release, home_commit=home_commit
    )
    pinned = _git(source, "rev-parse", f"{home_commit}:{READINESS_HOME}")
    heads = _git(source, "rev-parse", f"HEAD:{READINESS_HOME}")
    assert pinned != heads
    assert _git(clone, "rev-parse", f"{retargeted}:{READINESS_HOME}") == pinned
    importer = _git(clone, "show", f"{retargeted}:{READINESS_IMPORTER}")
    assert importer == f"from {READINESS_HOME_MODULE} import ReadinessState"


@pytest.mark.unit
def test_the_replay_clone_commits_under_its_own_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retargeting commit needs no identity from the machine running it.

    The machine's own identity variables are set to a different person first, so
    the assertion fails if the helper ever lets the machine's identity through.
    """
    source, home_commit, release = _readiness_fixture(tmp_path)
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(name, "someone else")
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.setenv(name, "someone.else@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    clone, retargeted = _retargeted_release_clone(
        tmp_path / "replay", source=source, release=release, home_commit=home_commit
    )
    assert (
        _git(clone, "log", "-1", "--format=%an <%ae>", retargeted) == GATE_TEST_IDENTITY
    )
    assert (
        _git(clone, "log", "-1", "--format=%cn <%ce>", retargeted) == GATE_TEST_IDENTITY
    )


@contextmanager
def _pin_file_host(
    monkeypatch: pytest.MonkeyPatch, answers: list[int]
) -> Iterator[tuple[Counter[str], list[float]]]:
    """A local file host that gives each path the *answers* in turn, then the file.

    An answer of ``0`` drops the connection without a response. The waits between
    tries are recorded instead of slept.
    """
    asked: Counter[str] = Counter()
    waits: list[float] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked[self.path] += 1
            turn = asked[self.path]
            status = answers[turn - 1] if turn <= len(answers) else 200
            if status == 0:
                self.close_connection = True
                return
            body = self.path.encode() if status == 200 else b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(
        sys.modules[__name__],
        "CONSUMER_PIN_URL",
        f"http://127.0.0.1:{server.server_address[1]}/{{consumer}}/{{name}}",
    )
    monkeypatch.setattr("time.sleep", waits.append)
    try:
        yield asked, waits
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.unit
@pytest.mark.parametrize(
    "answers",
    [[503] * 4, [429], [500], [502], [504], [0] * 4],
    ids=["503x4", "429", "500", "502", "504", "lost-connection-x4"],
)
def test_pin_files_outlast_a_short_outage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: list[int]
) -> None:
    """OMN-21901: a short outage of the file host does not fail the gate's own test."""
    with _pin_file_host(monkeypatch, answers) as (asked, waits):
        pyproject, lock = _fetch_consumer_pin_files("planted", tmp_path)

    assert pyproject.read_bytes() == b"/planted/pyproject.toml"
    assert lock.read_bytes() == b"/planted/uv.lock"
    assert sorted(asked.values()) == [len(answers) + 1] * 2
    assert len(waits) == 2 * len(answers)
    per_file = waits[: len(answers)]
    assert per_file == sorted(set(per_file))


@pytest.mark.unit
def test_pin_files_outlast_nothing_on_a_404(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A missing file is not an outage: one request, and the answer is raised."""
    with (
        _pin_file_host(monkeypatch, [404]) as (asked, waits),
        pytest.raises(HTTPError) as refusal,
    ):
        _fetch_consumer_pin_files("planted", tmp_path)

    assert refusal.value.code == 404
    assert list(asked.values()) == [1]
    assert waits == []
    assert not list(tmp_path.iterdir())


@pytest.mark.unit
def test_pin_files_outlast_only_a_bounded_outage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An outage that does not end raises the last answer and names the address."""
    with (
        _pin_file_host(monkeypatch, [503] * 100) as (asked, waits),
        pytest.raises(HTTPError) as refusal,
    ):
        _fetch_consumer_pin_files("planted", tmp_path)

    assert refusal.value.code == 503
    assert list(asked.values()) == [9]
    assert len(waits) == 8
    assert any("/planted/pyproject.toml" in note for note in refusal.value.__notes__)
    assert not list(tmp_path.iterdir())


def _fetch_consumer_pin_files(consumer: str, into: Path) -> tuple[Path, Path]:
    """The consumer's own pin files, read the way the CI gate step reads them."""
    paths: list[Path] = []
    for name in ("pyproject.toml", "uv.lock"):
        target = into / f"{consumer}.{name}"
        url = CONSUMER_PIN_URL.format(consumer=consumer, name=name)
        target.write_bytes(_download_pin_file(url))
        paths.append(target)
    return paths[0], paths[1]


def _download_pin_file(url: str) -> bytes:
    """One pin file, tried again past a short outage of the file host.

    A passing answer (``TRANSIENT_PIN_FETCH_CODES``) or a lost connection is tried
    again after each wait in ``PIN_FETCH_WAITS_S``. Every other failure, and the
    last one, is raised as it came, with a note naming the address.
    """
    waits = iter(PIN_FETCH_WAITS_S)
    while True:
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                body: bytes = response.read()
                return body
        except (OSError, IncompleteRead) as exc:
            wait = next(waits, None) if _is_transient_fetch_failure(exc) else None
            if wait is None:
                exc.add_note(f"pin file address: {url}")
                raise
            time.sleep(wait)


def _is_transient_fetch_failure(exc: BaseException) -> bool:
    """Whether another request may be answered where this one was not."""
    if isinstance(exc, HTTPError):
        return exc.code in TRANSIENT_PIN_FETCH_CODES
    cause = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(
        cause, (ConnectionError, TimeoutError, IncompleteRead, ssl.SSLEOFError)
    )


def _assert_every_required_consumers_pinned_tag_imports(
    tmp_path: Path,
) -> None:
    """The gate probes a baseline tree that imports, for every consumer it requires.

    The tags are resolved by the gate's own resolver (``HandlerWireConsumerPin``) from
    each consumer in ``PINNED_CONSUMERS``, reading the consumer's own pin files; nothing
    here names a tag. Each resolved tag's wire module must import under this environment,
    or the gate reads ``WIRE_COMPAT_PROBE_FAILED`` while every test above passes on a
    doctored release. The released ``v0.4.133`` tree, unretargeted, is the control: it
    imports a package this repository no longer installs, and the probe says so.

    Called by ``test_real_published_at_replay_through_a_dev_merge_tag_pin``, which
    executes in the ``Wire Compatibility Gate`` job, which has the tags and the network;
    the shard job has neither and records that test as skipped.
    """
    pyprojects: list[str] = []
    locks: list[str] = []
    for consumer in PINNED_CONSUMERS:
        pyproject, lock = _fetch_consumer_pin_files(consumer, tmp_path)
        pyprojects.append(f"{consumer}={pyproject}")
        locks.append(f"{consumer}={lock}")
    baselines = (
        HandlerWireConsumerPin()
        .handle(
            ModelWireConsumerPinRequest(
                repo_root=str(REPO_ROOT),
                consumers=consumer_files(pyprojects, locks),
                required=tuple(PINNED_CONSUMERS),
            )
        )
        .baselines
    )
    assert baselines
    assert {name for item in baselines for name in item.consumers} == set(
        PINNED_CONSUMERS
    )
    for baseline in baselines:
        pinned = materialise_release(
            REPO_ROOT, baseline.tag, tmp_path / f"pinned-{baseline.commit[:12]}"
        )
        answer = _run_probe(
            src_root=pinned,
            module=WIRE_MODULE_DOTTED,
            mode="describe",
            workdir=tmp_path,
        )
        assert answer, f"{baseline.tag} (pinned by {baseline.consumers}) did not import"
    released = materialise_release(
        REPO_ROOT, PRE_PUBLISHED_AT_RELEASE, tmp_path / "released"
    )
    with pytest.raises(GateError) as refusal:
        _run_probe(
            src_root=released,
            module=WIRE_MODULE_DOTTED,
            mode="describe",
            workdir=tmp_path,
        )
    assert refusal.value.outcome == OUTCOME_PROBE_FAILED
