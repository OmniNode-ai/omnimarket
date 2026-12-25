# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""omnimarket runs the hard-coded model guard it hosts, against a baseline that only shrinks.

The guard is ``check-hardcoded-model-config-compute`` of omnibase_core. Four
surfaces carry it here and each is asserted: the pre-commit hook, the
``hardcoded-model-config`` job of ``ci.yml`` (a local call of the reusable
workflow this repository hosts), that job's row in the CI Summary strict table,
and ``config/hardcoded_model_config_baseline.yaml``. The planted cases hand the
guard a source file per form of model choice and require a finding; the
registry-wide rule is a pure function over a repository tree, applied to this
tree and to planted trees, so it needs no other clone and runs on every runner.

The guard is pinned at the omnibase_core commit the CI job names, which the hook rev
names too. It judges families M, E, E-LAN, T and N (model ids, inference endpoints, private addresses, tier
aliases, engine names) and the operational-literal families O, G, F, P, S, H and B
(OMN-28038, operator ruling 2026-12-21T12:03:22Z: a limit, timeout, interval, threshold,
URL, host, port or model name lives only as a contract default). Every finding of those
families the repository held when it adopted them sits in the baseline, whose entry count
only falls.

OMN-28228 adopts the wider rules of OMN-28040 (families O and B widened, A generic hosts),
pod quantities of OMN-28034 (family K) and the faster scan of OMN-28216, once. The library
this test process imports is the repository's lock, which predates them, so every claim about
the pinned guard runs that commit's own command through ``uv tool run``, the way the CI job
does.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml
from omnibase_core.handlers.handler_private_vocabulary_resolution import (
    build_container,
    capture_environment,
    resolve_private_vocabulary,
)
from omnibase_core.validation.hardcoded_model_config import (
    runtime_hardcoded_model_config as runtime,
)
from omnibase_core.validation.hardcoded_model_config.handler import (
    added_entries,
    scan,
)
from omnibase_core.validation.hardcoded_model_config.models import (
    ModelHardcodedModelConfigBaselineEntry,
    ModelHardcodedModelConfigPolicy,
)
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
REUSABLE = REPO_ROOT / ".github" / "workflows" / "hardcoded-model-config-reusable.yml"
PRECOMMIT = REPO_ROOT / ".pre-commit-config.yaml"
RULES = REPO_ROOT / "scripts" / "ci" / "ci_summary_rules.json"
BASELINE = REPO_ROOT / "config" / "hardcoded_model_config_baseline.yaml"

HOOK_ID = "check-hardcoded-model-config-compute"
JOB_KEY = "hardcoded-model-config"
STRICT_ROW = "hardcoded-model-config / hardcoded-model-config"
REUSABLE_USE = "./.github/workflows/hardcoded-model-config-reusable.yml"
CORE_REPO = "https://github.com/OmniNode-ai/omnibase_core"

# The families the pinned guard judges and the baseline may therefore hold.
ENROLLED_FAMILIES = frozenset(
    {"M", "E", "E-LAN", "T", "N", "O", "G", "F", "P", "S", "H", "B", "K", "A"}
)
# The operational-literal families adopted by OMN-28038; the baseline holds their findings at adoption.
OPERATIONAL_FAMILIES = frozenset({"O", "G", "F", "P", "S", "H", "B"})
# The baseline's entry count before the wider rules were adopted, the count the guard's own
# --write-baseline gave at adoption (OMN-28228), and the count it holds now. The shrink-only rule
# of CI (--base) refuses a new line against the base branch; the ceiling is the same fact as a
# number a reader can see, and a change that moves a literal into a contract default lowers it here
# in the same pull request.
COUNT_BEFORE_ADOPTION = 8235
ADOPTION_COUNT = 10619
BASELINE_CEILING = 10588
# The rules this repository ran before the adoption, and the number of entries that sit on a line
# those rules find. An entry of an older rule added to the list raises the number.
RULES_BEFORE_ADOPTION = "c0b38edbe005433ded0e31522e18d9cb3d87f278"
OLDER_RULE_ENTRY_CEILING = 8235

GUARD_MODULE = (
    "omnibase_core.validation.hardcoded_model_config.runtime_hardcoded_model_config"
)


class _Entry(NamedTuple):
    """One baseline row, read as data: the locked library rejects the newer families."""

    path: str
    family: str
    content_sha1: str


def _precommit_repos() -> list[dict[str, Any]]:
    config = yaml.safe_load(PRECOMMIT.read_text(encoding="utf-8"))
    repos: list[dict[str, Any]] = config["repos"]
    return repos


def _hook_rev() -> str:
    revs = [
        str(repo["rev"])
        for repo in _precommit_repos()
        if repo.get("repo") == CORE_REPO
        and any(hook["id"] == HOOK_ID for hook in repo["hooks"])
    ]
    assert len(revs) == 1, revs
    return revs[0]


def _job() -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][
        JOB_KEY
    ]
    return job


def _strict_jobs() -> tuple[str, ...]:
    doc = json.loads(RULES.read_text(encoding="utf-8"))
    return tuple(e["name"] for e in doc["rules"]["STRICT_GATE_JOBS"]["entries"])


def _entries_of(path: Path) -> list[_Entry]:
    document = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.CSafeLoader)
    return [_Entry(**row) for row in document["entries"] or []]


def _baseline_entries() -> list[_Entry]:
    return _entries_of(BASELINE)


def _core_ref() -> str:
    return str(_job()["with"]["core_ref"])


def _guard(
    commit: str,
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the guard of the omnibase_core ``commit``, installed the way the CI job installs it."""
    uv = os.environ.get("UV") or shutil.which("uv")
    assert uv, "uv is required to run the pinned guard"
    child = scrub_git_location_env(os.environ)
    for key in ("PYTHONPATH", "VIRTUAL_ENV"):
        child.pop(key, None)
    child.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    child.update(env or {})
    source = f"git+https://github.com/OmniNode-ai/omnibase_core@{commit}"
    return subprocess.run(
        [uv, "tool", "run", "--from", source, "python", "-m", GUARD_MODULE, *args],
        cwd=cwd,
        env=child,
        capture_output=True,
        text=True,
        check=False,
    )


EMPTY_BASELINE = "---\nschema_version: 1\nentries: []\n"


def _git(root: Path, *args: str) -> None:
    identity = ["-c", "user.name=planted", "-c", "user.email=planted@example.invalid"]
    subprocess.run(
        ["git", *identity, *args],
        cwd=root,
        env={
            **scrub_git_location_env(os.environ),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        },
        check=True,
        capture_output=True,
    )


def _scratch_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    return root


# --- AC1: the guard runs on every pull request, inside CI Summary -------------


def test_the_ci_job_calls_the_hosted_reusable_unconditionally() -> None:
    job = _job()
    assert job["uses"] == REUSABLE_USE
    assert job.get("if") in (None, "${{ !github.event.pull_request.draft }}")
    assert "needs" not in job
    assert "continue-on-error" not in job
    assert REUSABLE.is_file()


def test_the_job_is_a_strict_gate_of_ci_summary() -> None:
    assert STRICT_ROW in _strict_jobs()


def test_no_path_is_exempt_from_the_hook() -> None:
    hooks = [
        hook
        for repo in _precommit_repos()
        for hook in repo["hooks"]
        if hook["id"] == HOOK_ID
    ]
    narrowing = {"args", "files", "exclude", "types", "types_or", "exclude_types"}
    assert not narrowing & set(hooks[0]), hooks[0]


@pytest.mark.timeout(600)
def test_the_pinned_guard_runs_git_only_for_files_with_a_finding(
    tmp_path: Path,
) -> None:
    """The faster scan of OMN-28216: a staged file with no finding costs no ``git diff``."""
    clean = [f"src/pkg/mod_{n}.py" for n in range(5)]
    repo = _scratch_repo(
        tmp_path / "repo",
        {**dict.fromkeys(clean, "VALUE = 1\n"), "baseline.yaml": EMPTY_BASELINE},
    )
    trace = tmp_path / "git.trace"
    result = _guard(
        _core_ref(),
        ["--baseline", "baseline.yaml", *clean],
        cwd=repo,
        env={"GIT_TRACE": str(trace)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "diff --cached" not in (trace.read_text() if trace.exists() else "")
    # Control: a staged file with a finding is diffed, so the trace would show it.
    (repo / clean[0]).write_text("request_timeout_seconds = 30\n", encoding="utf-8")
    _git(repo, "add", "-A")
    refused = _guard(
        _core_ref(),
        ["--baseline", "baseline.yaml", *clean],
        cwd=repo,
        env={"GIT_TRACE": str(trace)},
    )
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert "diff --cached" in trace.read_text()


def test_the_ci_pin_and_the_hook_rev_name_one_core_commit() -> None:
    core_ref = str(_job()["with"]["core_ref"])
    assert re.fullmatch(r"[0-9a-f]{40}", core_ref)
    # The hook rev is a dev-merge tag whose last segment is the commit's first 12 hex.
    assert core_ref.startswith(_hook_rev().rsplit("-", 1)[-1])


def test_the_hook_scans_the_baseline_and_rewrites_nothing() -> None:
    hooks = [
        hook
        for repo in _precommit_repos()
        for hook in repo["hooks"]
        if hook["id"] == HOOK_ID
    ]
    assert len(hooks) == 1
    assert "--fix" not in str(hooks[0])
    assert hooks[0].get("stages", ["pre-commit"]) == ["pre-commit"]


def test_the_reusable_judges_the_whole_tree_and_refuses_a_grown_baseline() -> None:
    text = REUSABLE.read_text(encoding="utf-8")
    assert "--all" in text
    assert "config/hardcoded_model_config_baseline.yaml" in text
    assert '--base "${PR_BASE_SHA}"' in text or "--base ${PR_BASE_SHA}" in text
    job = yaml.safe_load(text)["jobs"][JOB_KEY]
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in job["steps"])
    assert all("if" not in step for step in job["steps"] if "Run the" in step["name"])


# --- AC3: the baseline only shrinks -------------------------------------------


def test_the_baseline_holds_only_enrolled_families_and_no_retired_value() -> None:
    entries = _baseline_entries()
    assert entries, "an empty baseline means the guard was never run over this tree"
    families = {e.family for e in entries}
    assert families <= ENROLLED_FAMILIES, families - ENROLLED_FAMILIES
    assert "R" not in families


def test_the_baseline_holds_the_operational_literal_findings_of_adoption() -> None:
    families = {e.family for e in _baseline_entries()}
    assert {"O", "B"} <= families, "families O and B are enrolled but baselined nothing"
    assert families & OPERATIONAL_FAMILIES


def test_baseline_shrank_below_the_count_of_adoption() -> None:
    count = len(_baseline_entries())
    assert count < ADOPTION_COUNT, (
        f"{count} baseline entries; adoption held {ADOPTION_COUNT} and entries only leave"
    )


def test_the_baseline_holds_the_wider_rule_findings_of_adoption() -> None:
    families = {e.family for e in _baseline_entries()}
    assert {"A", "K"} <= families, "the list was not taken with the wider rules"


def test_the_counts_of_adoption_are_recorded_and_in_order() -> None:
    assert COUNT_BEFORE_ADOPTION < ADOPTION_COUNT
    assert BASELINE_CEILING < ADOPTION_COUNT


def test_the_baseline_holds_no_more_entries_than_its_ceiling() -> None:
    count = len(_baseline_entries())
    assert count <= BASELINE_CEILING, (
        f"{count} baseline entries; the ceiling is {BASELINE_CEILING}, and the baseline never grows"
    )


def test_the_baseline_is_in_the_shape_the_guard_writes() -> None:
    entries = _baseline_entries()
    assert entries == sorted(entries)


def _entry(path: str, family: str, sha: str) -> ModelHardcodedModelConfigBaselineEntry:
    return ModelHardcodedModelConfigBaselineEntry(
        path=path,
        family=family,
        content_sha1=sha,
    )


def test_a_baseline_with_one_more_entry_than_its_base_is_refused() -> None:
    base = [_entry("src/a.py", "M", "1" * 40), _entry("src/b.py", "M", "2" * 40)]
    grown = [*base, _entry("src/c.py", "M", "3" * 40)]
    assert [e.path for e in added_entries(base, grown)] == ["src/c.py"]


def test_a_re_frozen_entry_is_refused_and_a_removed_entry_is_not() -> None:
    base = [_entry("src/a.py", "M", "1" * 40), _entry("src/b.py", "M", "2" * 40)]
    refrozen = [_entry("src/a.py", "M", "9" * 40), base[1]]
    assert [e.content_sha1 for e in added_entries(base, refrozen)] == ["9" * 40]
    assert added_entries(base, base[:1]) == []
    assert added_entries(base, base) == []


# --- OMN-28228 AC2: every entry added at adoption comes from a newer rule ------


def _older_rule_entries(root: Path, entries: list[_Entry], scratch: Path) -> int:
    """How many of ``entries`` sit on a line the rules before the adoption find."""
    paths = sorted({e.path for e in entries if (root / e.path).is_file()})
    workers = max(1, min(8, os.cpu_count() or 1, len(paths)))
    warm = _guard(RULES_BEFORE_ADOPTION, ["--help"], cwd=root)
    assert warm.returncode == 0, warm.stderr

    def scan_chunk(number: int) -> list[_Entry]:
        out = scratch / f"older-{number}.yaml"
        result = _guard(
            RULES_BEFORE_ADOPTION,
            ["--baseline", str(out), "--write-baseline", *paths[number::workers]],
            cwd=root,
        )
        assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
        return _entries_of(out)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        found = [e for chunk in pool.map(scan_chunk, range(workers)) for e in chunk]
    held = Counter((e.path, e.content_sha1) for e in entries)
    older = Counter((e.path, e.content_sha1) for e in found)
    return sum(min(count, older[key]) for key, count in held.items())


@pytest.mark.timeout(900)
def test_adoption_only_new_rules(tmp_path: Path) -> None:
    older = _older_rule_entries(REPO_ROOT, _baseline_entries(), tmp_path)
    assert older > 0, "the older rules found none of the listed lines"
    assert older <= OLDER_RULE_ENTRY_CEILING, (
        f"{older} entries sit on lines the older rules refuse; the ceiling is "
        f"{OLDER_RULE_ENTRY_CEILING}: fix the new literal instead of listing it"
    )


@pytest.mark.timeout(600)
def test_adoption_only_new_rules_counts_a_planted_older_rule_entry(
    tmp_path: Path,
) -> None:
    """Control: an added entry of an older rule raises the count the ceiling bounds."""
    repo = _scratch_repo(
        tmp_path / "repo",
        {
            "src/pkg/old.py": "request_timeout_seconds = 30\n",
            "src/pkg/new.py": "page_limit = 250\n",
        },
    )

    def listed(name: str) -> _Entry:
        line = (repo / name).read_text(encoding="utf-8").strip()
        return _Entry(name, "O", hashlib.sha1(line.encode()).hexdigest())

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    new_only = [listed("src/pkg/new.py")]
    assert _older_rule_entries(repo, new_only, scratch) == 0
    assert (
        _older_rule_entries(repo, [*new_only, listed("src/pkg/old.py")], scratch) == 1
    )


# --- OMN-28228 AC3: each new form is refused and the list only shrinks ---------

PLANTED_PARAMETERS: dict[str, dict[str, str]] = yaml.safe_load(
    (
        Path(__file__).parent / "fixtures" / "omn28228" / "planted_parameters.fixture"
    ).read_text(encoding="utf-8")
)


@pytest.mark.timeout(600)
@pytest.mark.parametrize("form", sorted(PLANTED_PARAMETERS))
def test_a_planted_new_parameter_is_refused(form: str, tmp_path: Path) -> None:
    planted = PLANTED_PARAMETERS[form]
    repo = _scratch_repo(
        tmp_path / "repo",
        {planted["path"]: planted["text"], "baseline.yaml": EMPTY_BASELINE},
    )
    result = _guard(_core_ref(), ["--all", "--baseline", "baseline.yaml"], cwd=repo)
    assert result.returncode == 1, f"{form}: {result.stdout}{result.stderr}"
    assert f"[{planted['family']} in SOURCE]" in result.stdout, result.stdout
    # Control: the same file without the planted choice passes.
    (repo / planted["path"]).write_text("VALUE = 1\n", encoding="utf-8")
    clean = _guard(_core_ref(), ["--all", "--baseline", "baseline.yaml"], cwd=repo)
    assert clean.returncode == 0, clean.stdout + clean.stderr


@pytest.mark.timeout(600)
def test_a_planted_entry_added_to_the_list_is_refused(tmp_path: Path) -> None:
    repo = _scratch_repo(
        tmp_path / "repo",
        {"src/pkg/a.py": PLANTED_PARAMETERS["limit"]["text"]},
    )
    write = ["--all", "--baseline", "baseline.yaml", "--write-baseline"]
    assert _guard(_core_ref(), write, cwd=repo).returncode == 0
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    check = ["--all", "--baseline", "baseline.yaml", "--base", "HEAD"]
    held = _guard(_core_ref(), check, cwd=repo)
    assert held.returncode == 0, held.stdout + held.stderr
    (repo / "src/pkg/b.py").write_text(
        PLANTED_PARAMETERS["port"]["text"], encoding="utf-8"
    )
    _git(repo, "add", "-A")
    assert _guard(_core_ref(), write, cwd=repo).returncode == 0
    grown = _guard(_core_ref(), check, cwd=repo)
    assert grown.returncode == 1, grown.stdout + grown.stderr
    assert "baseline entry added against HEAD" in grown.stdout


# --- AC2: a planted model choice is refused, in every form ---------------------


@pytest.fixture(scope="module")
def policy() -> ModelHardcodedModelConfigPolicy:
    container = build_container()
    return runtime.load_policy(
        resolve_private_vocabulary(
            container,
            "hardcoded_model_config_lab_denylist",
            environment=capture_environment(container),
            now=datetime.now(UTC),
        )
    )


PLANTED_FORMS_FILE = (
    Path(__file__).parent / "fixtures" / "omn26651" / "planted_forms.fixture"
)

# form -> {path, text, family}: one model choice per form, kept in a file the guard does not
# scan because the file exists to hold the choices the guard must refuse.
PLANTED_FORMS: dict[str, dict[str, str]] = yaml.safe_load(
    PLANTED_FORMS_FILE.read_text(encoding="utf-8")
)


@pytest.mark.parametrize("form", sorted(PLANTED_FORMS))
def test_a_planted_model_choice_is_refused(
    form: str, policy: ModelHardcodedModelConfigPolicy
) -> None:
    planted = PLANTED_FORMS[form]
    path, text, family = planted["path"], planted["text"], planted["family"]
    found = {
        f.family
        for f in scan(path, text, policy, runtime.load_literal_rule_set(policy))
    }
    assert family in found, f"{form}: planted {text!r} gave {found}"


@pytest.mark.parametrize("form", sorted(PLANTED_FORMS))
def test_the_same_file_without_the_choice_is_clean(
    form: str, policy: ModelHardcodedModelConfigPolicy
) -> None:
    clean = scan(
        PLANTED_FORMS[form]["path"],
        "VALUE = 1\n",
        policy,
        runtime.load_literal_rule_set(policy),
    )
    assert clean == []


def test_the_planted_forms_are_refused_by_the_guard_this_repository_runs() -> None:
    # The two planted tests above judge the pinned guard alone, so they hold on a tree that
    # never runs it. This one ties them to this tree: the guard must be wired here.
    hook, call = guard_declarations(REPO_ROOT)
    assert hook, (
        "no check-hardcoded-model-config-compute hook in .pre-commit-config.yaml"
    )
    assert call, "no ci.yml job calls hardcoded-model-config-reusable.yml"
    assert BASELINE.is_file()


EXAMPLE_BAR = REPO_ROOT / "tests/nodes/node_memory_pilot_effect/example_set/bar.json"


def test_the_pilot_example_bar_names_no_model_id(
    policy: ModelHardcodedModelConfigPolicy,
) -> None:
    # A frozen bar names the lab models by role: the guard reads a model id in its prose as
    # a model choice and has no suppression marker.
    rel = EXAMPLE_BAR.relative_to(REPO_ROOT).as_posix()
    found = scan(rel, EXAMPLE_BAR.read_text(encoding="utf-8"), policy)
    assert found == [], [(f.line, f.family) for f in found]


# --- AC4: a registry repository with source runs the guard ---------------------


def guard_declarations(repo_root: Path) -> tuple[bool, bool]:
    """(runs the hook, calls the reusable) for the repository tree at ``repo_root``."""
    precommit = repo_root / ".pre-commit-config.yaml"
    hook = False
    if precommit.is_file():
        config = yaml.safe_load(precommit.read_text(encoding="utf-8")) or {}
        hook = any(
            h.get("id") == HOOK_ID
            for repo in config.get("repos", [])
            for h in repo.get("hooks", [])
        )
    call = False
    for workflow in sorted((repo_root / ".github" / "workflows").glob("*.y*ml")):
        document = yaml.safe_load(workflow.read_text(encoding="utf-8")) or {}
        for job in (document.get("jobs") or {}).values():
            uses = str(job.get("uses", "")) if isinstance(job, dict) else ""
            if uses.split("@")[0].endswith("hardcoded-model-config-reusable.yml"):
                call = True
    return hook, call


def has_source(repo_root: Path) -> bool:
    src = repo_root / "src"
    return src.is_dir() and any(
        p.suffix in {".py", ".ts", ".tsx"} for p in src.rglob("*")
    )


def refusal(repo_root: Path) -> str | None:
    """Why this tree is refused: it has source and declares neither the hook nor the call."""
    if not has_source(repo_root):
        return None
    hook, call = guard_declarations(repo_root)
    if hook or call:
        return None
    return "declares neither the check-hardcoded-model-config-compute hook nor the reusable call"


def _plant(root: Path, *, hook: bool, call: bool, source: bool) -> Path:
    (root / ".github" / "workflows").mkdir(parents=True)
    if source:
        (root / "src" / "pkg").mkdir(parents=True)
        (root / "src" / "pkg" / "mod.py").write_text("X = 1\n", encoding="utf-8")
    hooks = f"      - id: {HOOK_ID}\n" if hook else "      - id: other-hook\n"
    (root / ".pre-commit-config.yaml").write_text(
        f"repos:\n  - repo: {CORE_REPO}\n    rev: v1\n    hooks:\n{hooks}",
        encoding="utf-8",
    )
    uses = (
        "OmniNode-ai/omnimarket/.github/workflows/hardcoded-model-config-reusable.yml@abc"
        if call
        else "OmniNode-ai/omnimarket/.github/workflows/other.yml@abc"
    )
    (root / ".github" / "workflows" / "ci.yml").write_text(
        f"jobs:\n  guard:\n    uses: {uses}\n", encoding="utf-8"
    )
    return root


def test_this_repository_declares_the_hook_and_the_reusable_call() -> None:
    assert has_source(REPO_ROOT)
    assert guard_declarations(REPO_ROOT) == (True, True)
    assert refusal(REPO_ROOT) is None


def test_a_repository_with_source_and_neither_declaration_is_refused(
    tmp_path: Path,
) -> None:
    root = _plant(tmp_path / "bare", hook=False, call=False, source=True)
    assert refusal(root) is not None


@pytest.mark.parametrize(("hook", "call"), [(True, False), (False, True), (True, True)])
def test_a_repository_with_source_and_either_declaration_is_accepted(
    tmp_path: Path, hook: bool, call: bool
) -> None:
    root = _plant(tmp_path / "enrolled", hook=hook, call=call, source=True)
    assert guard_declarations(root) == (hook, call)
    assert refusal(root) is None


def test_a_repository_with_no_source_is_not_judged(tmp_path: Path) -> None:
    root = _plant(tmp_path / "docs-only", hook=False, call=False, source=False)
    assert refusal(root) is None


def test_removing_the_call_from_this_tree_is_refused(tmp_path: Path) -> None:
    """Control: the same rule, fed this repository's tree minus both declarations."""
    root = tmp_path / "market-without-guard"
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "mod.py").write_text("X = 1\n", encoding="utf-8")
    ci = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    del ci["jobs"][JOB_KEY]
    (root / ".github" / "workflows" / "ci.yml").write_text(
        yaml.safe_dump(ci), encoding="utf-8"
    )
    config = yaml.safe_load(PRECOMMIT.read_text(encoding="utf-8"))
    for repo in config["repos"]:
        repo["hooks"] = [h for h in repo["hooks"] if h["id"] != HOOK_ID]
    (root / ".pre-commit-config.yaml").write_text(
        yaml.safe_dump(config), encoding="utf-8"
    )
    assert guard_declarations(root) == (False, False)
    assert refusal(root) is not None
