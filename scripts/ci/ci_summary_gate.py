# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fail-closed verdict for the ``CI Summary`` required-context poller (OMN-14127 fan-out).

Why this exists
---------------
``CI Summary`` is a required branch-protection context on ``omnimarket``'s
``dev`` and ``main`` branches. It used to be a ``needs``-gated aggregator job
(``needs: [occ-preflight, zone-filter, lint, ...28 upstream jobs]``, with a
shell loop over ``needs.<job>.result``). A ``needs``-gated job gets **no**
GitHub check-run until its ``needs`` reach a terminal state, so under
self-hosted runner-fleet saturation the gate jobs never terminalized and
``CI Summary`` was **absent** — a required context that never reports leaves the
PR wedged ``BLOCKED`` forever with no auto-recovery. This is the *exact* failure
class OMN-14127 fixed in ``omnibase_core`` (#1397), ``omnibase_infra`` (#2230),
and ``omniclaude`` (#1870); ``omnimarket`` was never ported and is the last
``needs``-gated ``ci-summary`` on the fleet. This module + the no-``needs``
poller job in ``ci.yml`` close that gap here.

The ``ci-summary`` workflow job is now a NO-``needs``, GitHub-hosted poller: its
check-run instantiates immediately (so the required context can never be
absent), and it calls this module in a loop against the current run's job list
until a terminal verdict is reached (or a bounded deadline fires → fail-closed).

Verdict policy — DEFAULT-DENY, FAIL-CLOSED
------------------------------------------
This module reproduces the *exact* strictness of the old needs-based
``ci-summary`` pass/fail loop and then adds a strictly-stronger safety net.
Four independent checks; all must be satisfied for success:

1. **Strict aggregate gates.** :data:`STRICT_GATE_JOBS` must each be *present*,
   *completed*, and conclude ``success`` — a ``skipped``/``failure``/
   ``cancelled`` conclusion fails the gate. These jobs carry **no legitimate
   ``if:`` skip path** in ``omnimarket``'s ``ci.yml`` (they are gated only on
   ``needs: occ-preflight`` and run on every ``pull_request``/``merge_group``/
   ``push``); a skip here is anomalous and fails closed. This mirrors the old
   loop's strict ``== "success"`` blocks (contract-topic-graph OMN-14640,
   no-noncanonical-lifecycle-classes OMN-14350, coverage-sweep-gate OMN-14645,
   the OMN-14590 drift trio, merge-reason-code-gate OMN-14765) *and* promotes
   the jobs the old loose loop tolerated as ``skipped`` — none of which can
   legitimately skip — to the same strict posture.

2. **Skippable aggregate gates.** :data:`SKIPPABLE_GATE_JOBS` must each be
   *present*, *completed*, and conclude ``success`` **or** ``skipped`` — these
   jobs carry a legitimate skip path in ``ci.yml``: each is gated behind
   ``needs.zone-filter.outputs.docs_only != 'true'`` (directly, or via a
   ``needs`` on ``detect-changes`` which is itself docs-only-gated), so a
   docs-only PR legitimately skips them. This matches the old loop's
   ``success || skipped`` acceptance for exactly this set.

3. **Test-matrix completeness.** The ``test`` job is a *dynamic* matrix
   (``Tests (Split N/M)``) created only after ``Detect Changes`` completes, so
   it has no stable name to anchor on. Rule: if ``Detect Changes`` is
   present+completed+``success`` (a non-docs PR), at least one
   ``Tests (Split …)`` job must exist and every present split must be completed
   — zero splits present, or any split still running, is PENDING (splits are
   created asynchronously). ``detect_test_paths`` always emits ``split_count
   >= 1`` when it runs, so "detect-changes success + zero splits present" is
   always the transient creation window, never a legitimate empty matrix. If
   ``Detect Changes`` skipped (docs-only) or is not ``success``, the matrix is
   waived here (a docs-only skip is legitimate; a ``detect-changes`` failure is
   already caught by check (2)). A *failed* split is caught by check (4).

4. **Default-deny failure sweep.** Any *other* job in the run that is *present*,
   *completed*, and whose conclusion is not ``success``/``skipped`` fails the
   gate — UNLESS it is the poller itself or one of a small, explicit
   :data:`SOFT_ALLOWLIST` of jobs that already exist in ``ci.yml`` as non-gating
   (advisory / shadow / not in the old ``ci-summary`` ``needs``). This sweep is
   what makes the poller *stricter* than the old gate: any failed ``ci.yml`` job
   not on the allowlist fails the summary, even one the old ``needs`` loop never
   listed. Failed ``Tests (Split …)`` splits are caught here too. Non-exempt
   running rows hold the verdict PENDING and are re-polled until completed.

The strict + skippable gates together are the **completeness anchor**: requiring
them present+good proves the whole substantive matrix actually ran and passed,
which prevents a *false green* before late-created jobs have even been
instantiated. If a gate is missing or still running, the verdict is PENDING
(poll again). At the caller's deadline, PENDING is converted to FAILURE
(fail-closed): the required context always reaches a terminal state.

LAYER 4 — ``EXPECTED_EXTERNAL_CONTEXTS`` (enforce-everything gate, 2026-08)
---------------------------------------------------------------------------
``CI Summary`` polls the jobs of **its own workflow run** (``ci.yml``) via
``actions/runs/{run_id}/jobs`` — layers 1-3 above. That covers every job that
lives *inside* ``ci.yml``. It does NOT, by itself, see jobs produced by any of
omnimarket's ~60 *other* workflow files — those run in separate workflow runs
the in-run poller never observes. Until this layer existed, the poller merely
*disclosed* that gap (a hand-maintained, unenforced ``UNSUMMARIZED_REQUIRED_CONTEXTS``
doc-only list) instead of closing it — so a required context silently dropped
from branch protection (as 19 rows were on 2026-07-25) had nothing checking
that it stayed required, and a genuinely never-required validator
(fsm-handler-drift, skill-mapping-input-coverage-gate,
node-migration-vendor-parity-gate, node-drift-gate on dev, contract-validation
on dev, deploy-gate on dev, ``Runtime Profiles / validate``) could report red
on every PR forever with zero effect on mergeability.

:data:`EXPECTED_EXTERNAL_CONTEXTS` closes that gap: it is an ASSERTED tuple,
resolved against the PR head SHA's ``commits/{sha}/check-runs`` (a different
API surface than the in-run jobs list — this is what lets the poller see
check-runs produced by OTHER workflow files' runs), each required **present +
completed + conclusion == "success"** (:data:`EXTERNAL_GOOD_CONCLUSIONS` — a
*stricter* set than :data:`GOOD_CONCLUSIONS`: an externally skipped context
fails closed here, because none of the L4 entries carry a legitimate skip
precondition this gate re-derives — a skip is either a real failure-to-run or
a producer-side ``if:`` this gate does not re-verify, so it is not eligible
for the SKIPPABLE (L2) treatment). Missing or still-running is PENDING,
converted to FAILURE at the caller's deadline exactly like layers 1-3. An
unfetchable check-runs response (``check_runs is None``) is treated as
*every* L4 context unobserved — never a blind pass.

:data:`ACTOR_CONDITIONAL_CONTEXTS` names legitimate producer-side absences
in this set — a context whose producing workflow's own ``if:`` is false for a
named actor, so no check-run is ever created for that actor's PRs. It is an
applicability rule, not a bypass: scoped per context, per actor. The registry
is EMPTY as of OMN-16933; its only entry was the removed CodeRabbit thread
gate, whose caller carried ``if: github.actor != 'dependabot[bot]'``.

LAYER 5 — external default-deny sweep (OMN-17427)
------------------------------------------------
Every head check-run not owned by this run, the event's asserted contexts,
:data:`SOFT_ALLOWLIST`, or CI Summary is judged with a success-only bar.
Running rows and due replacements hold PENDING. Only known non-PR workflow
run events exempt a row; unresolved provenance is swept. Dated, validated
the resolved sweep exclusions stop excluding on their expiry date.

Jobs produced by other workflow files that are NOT in
:data:`EXPECTED_EXTERNAL_CONTEXTS` also carry an explicit, reasoned
classification — see ``tests/unit/scripts/ci/test_ci_summary_gate.py``'s
``EXEMPT_CONTEXTS`` and its completeness test
(``test_every_pr_triggered_job_is_classified``), which enumerates every job
reachable from ``on.pull_request`` across ``.github/workflows/*.yml`` and
proves STRICT | SKIPPABLE | EXTERNAL | EXEMPT covers it, apart from the two
retained OCC validator workflows whose contexts OMN-20073 S6 explicitly
retires. The test pins that exact uncovered census; a new, unclassified
workflow job fails until it is triaged.

COVERAGE HONESTY — what ``CI Summary`` does not see even with L4
------------------------------------------------------------------
``EXPECTED_EXTERNAL_CONTEXTS`` is a fixed, curated tuple, not derived live
from branch protection. If a context is added to ``required_status_checks``
without a matching addition here (or removed from protection but left here),
the two drift apart silently — ``.github/required-checks.yaml`` plus its
``required-check-skip-guard`` gate is the durable cross-check for that drift;
this module does not read branch protection directly.

Exit codes: ``0`` success, ``1`` failure, ``2`` pending.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from fnmatch import fnmatchcase
from pathlib import Path

# OMN-23079: the job and context tables are overlay data in
# ci_summary_rules.json beside this file (stdlib json: the poller runs with no
# third-party packages). Each entry keeps the derivation note it carried here.
# A missing, unparsable or malformed table raises at import: CI Summary fails
# closed rather than gating on an empty table.
RULES_FILE = Path(__file__).with_name("ci_summary_rules.json")


class CiSummaryRules:
    """Read the named tables of the CI Summary rules overlay."""

    def __init__(self, path: Path) -> None:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("contract") != "ci_summary_rules" or doc.get("version") != 1:
            raise ValueError(f"{path.name}: not a version-1 ci_summary_rules overlay")
        self._rules: dict[str, object] = doc["rules"]

    def _names(self, name: str, kind: str) -> list[str]:
        table = self._rules[name]
        if not isinstance(table, dict) or table.get("kind") != kind:
            raise ValueError(f"{RULES_FILE.name}: {name} is not a {kind} table")
        names = [entry["name"] for entry in table["entries"]]
        if not all(isinstance(n, str) and n for n in names):
            raise ValueError(
                f"{RULES_FILE.name}: {name} has an empty or non-text entry"
            )
        if len(set(names)) != len(names):
            raise ValueError(f"{RULES_FILE.name}: {name} repeats an entry")
        return names

    def tuple(self, name: str) -> tuple[str, ...]:
        return tuple(self._names(name, "tuple"))

    def frozenset(self, name: str) -> frozenset[str]:
        return frozenset(self._names(name, "frozenset"))


RULES = CiSummaryRules(RULES_FILE)

# The poller's own job — excluded to avoid self-deadlock.
SELF_JOB_NAME = "CI Summary"

# The dynamic test-matrix jobs surface as "Tests (Split N/M)".
TEST_SPLIT_PREFIX = "Tests (Split "

# The selector job whose success proves the test matrix should exist.
DETECT_CHANGES_JOB = "Detect Changes"

STRICT_GATE_JOBS: tuple[str, ...] = RULES.tuple("STRICT_GATE_JOBS")
# OMN-26424: strict rows whose skip is declared on a fork head; see the rules overlay.
FORK_SKIPPABLE_GATE_JOBS: tuple[str, ...] = RULES.tuple("FORK_SKIPPABLE_GATE_JOBS")

SKIPPABLE_GATE_JOBS: tuple[str, ...] = RULES.tuple("SKIPPABLE_GATE_JOBS")

QUEUE_HEAVY_GATE_JOBS: tuple[str, ...] = RULES.tuple("QUEUE_HEAVY_GATE_JOBS")
DEV_SUITE_REUSE_JOB = "Dev Push Full Suite Reuse"

# --------------------------------------------------------------------------- #
# OMN-16662: the docs-only skip tier.
# --------------------------------------------------------------------------- #
#
# Operator ruling: a Markdown / badge / README PR must not pay for the heavy
# code-verification suite, while the doc gates keep running. Measured on the
# docs-only PR #2148 (head 67d49549): ``Coverage Sweep Gate`` alone burned 22 of
# ci.yml's 55 runner-minutes. ci.yml's own header already calls it "the
# longest-pole job (3 fresh sibling clones + ``uv sync --all-extras`` + full
# ``pytest --cov``)". A Markdown diff cannot move a coverage census.
#
# WHY THIS IS NOT JUST A MOVE INTO ``SKIPPABLE_GATE_JOBS``
# -------------------------------------------------------
# ``Coverage Sweep Gate``'s STRICT membership is load-bearing for OMN-16217:
# that draft-state admission gate depends on "a ``skipped`` conclusion --
# draft-induced or otherwise -- still fails CI Summary closed", so a draft PR's
# gate reads RED rather than green-by-skip. An unconditional move to
# ``SKIPPABLE_GATE_JOBS`` would silently delete that property. The relaxation
# therefore has to be CONDITIONAL on the diff actually being docs-only, and the
# name stays in ``STRICT_GATE_JOBS`` (asserted by
# ``test_docs_only_tier_is_subset_of_strict_gates``).
#
# WHY A MARKER JOB AND NOT ``needs.zone-filter.outputs.docs_only``
# ---------------------------------------------------------------
# omnibase_core's OMN-16625 pilot could gate its ``quality-gate`` aggregator by
# adding ``needs: [zone-filter]`` and reading the output directly. That is not
# available here: ``ci-summary`` is a NO-``needs`` poller *on purpose*
# (OMN-14127 -- a ``needs``-gated job gets no check-run until its needs
# terminalize, which is exactly how the old gate went ABSENT under fleet
# saturation and wedged PRs BLOCKED with 0 failing / 0 pending), and job
# OUTPUTS do not appear in the ``actions/runs/{id}/jobs`` payload this module
# reads. So the bit is carried by a job the poller can already see:
# ``docs-only-marker``, whose own ``if:`` is
# ``always() && needs.zone-filter.outputs.docs_only == 'true'``.
#
# FAIL-CLOSED BY CONSTRUCTION, not by an added guard: the ONLY state that
# relaxes anything is a marker that actually RAN and concluded ``success``.
# Absent, in_progress, ``skipped``, ``cancelled``, ``failure`` -- every one of
# them means "not docs-only", so the default on every ordinary code PR (where
# the marker's ``if:`` is false) is full strictness. The marker is not a
# caller-supplied flag and cannot be set by hand; its authority is the reusable
# zone-filter classifier, which requires EVERY changed path to classify
# ``EnumFileZone.DOCS``.
#
# The relaxation is PER-NAME, never a blanket ``|| skipped`` -- the same policy
# ``tests-gate`` already applies per-upstream (OMN-15315). Every gate outside
# this tier must still be exactly ``success`` on a docs-only diff, which is what
# keeps the contract/doc/evidence gates (``Contract Compliance Check``, the
# sweeps, ``Leaked Literals Gate``) running -- the half of the
# operator ruling that is not about saving minutes.
DOCS_ONLY_MARKER_JOB = "Docs-Only Marker (OMN-16662)"

DOCS_ONLY_SKIPPABLE_GATE_JOBS: tuple[str, ...] = RULES.tuple(
    "DOCS_ONLY_SKIPPABLE_GATE_JOBS"
)

# Every job the completeness anchor must observe present+good for SUCCESS.
GATE_JOBS: tuple[str, ...] = STRICT_GATE_JOBS + SKIPPABLE_GATE_JOBS

SOFT_ALLOWLIST: frozenset[str] = RULES.frozenset("SOFT_ALLOWLIST")

# OMN-23079: this table stays a literal in this file. The advisory-job gate
# (omniclaude scripts/advisory_job_gate.py, pinned by advisory-job-gate.yml) and
# two other omniclaude audit scripts read it with ast.literal_eval; a call into
# the overlay fails them with "is not a literal". It moves to overlay data when
# those readers read the overlay.
EXPECTED_EXTERNAL_CONTEXTS: tuple[str, ...] = (
    # OMN-20073 S6: repo-owned evidence gates PR admission without OCC contexts.
    "repo-evidence / dod-verify",
    # OMN-18434: git-env-scrub.yml, standalone and unconditional on
    # pull_request, so it carries no paths filter and is always present. A test
    # that shells out to git inherits GIT_DIR from the hook running it and
    # rewrites this repository; the conftest scrub neutralises the call sites
    # already written and this gate refuses a new one. Registered here because
    # on this repo the CI Summary umbrella IS the enforcement surface, and a
    # context missing from this tuple is silently unenforced.
    "Git env scrub gate",
    # OMN-18796 (epic OMN-18775): the no-new-advisory-job gate, called from
    # .github/workflows/advisory-job-gate.yml against the omniclaude reusable
    # pinned by commit. Standalone and unconditional on pull_request -- no
    # `branches:` filter and no `paths:` filter -- so it reports on every
    # pull-request shape and cannot be legitimately absent. Registered here for
    # the reason the Git env scrub gate entry above records: on this repo the
    # CI Summary umbrella IS the enforcement surface, and a context missing
    # from this tuple is silently unenforced. The census counted 9 advisory
    # settings and 21 pull-request-reachable verification jobs here.
    "advisory-job-gate / advisory-job-gate",
    "Architectural Compliance Lint",
    # OMN-18311 (byok-catalogue-no-house-entry.yml): release criterion C12's
    # third clause — no customer catalogue row resolves to a HOUSE credential.
    # C12's other two clauses are carried by OMN-17353, whose suite is enforced
    # only incidentally by the generic split `test` job; this one is a named
    # gate so the clause has a carrier that can turn red. Lives in its own
    # workflow file, so the in-run poller (layers 1-3) never sees it and this L4
    # assertion is its enforcement surface on omnimarket dev, exactly as it is
    # for `Routing Tier Bindability` below.
    "BYOK Catalogue No House Entry",
    "Canonical Inference Gate",
    "CI Naming Convention",
    "Dep Provenance Gate",
    # OMN-20287 (deployment-fact-gate.yml): no new deployment fact (backend,
    # endpoint, model name, secret ref, provider, tier or per-class order) in
    # the packaged routing configs. Its own workflow file, so this L4 assertion
    # is its enforcement surface, as for `Routing Tier Bindability` below.
    "Deployment Fact Gate",
    "Ecosystem Integration Validation",
    "Enforce validator-requirements.yaml (OMN-13291)",
    "Leaked Literals Gate",
    "Legacy Compatibility Check",
    "No Faked Boundary Gate",
    # OMN-20173: enforce the standalone endpoint validator before merge.
    "No Coding Plan Endpoint",
    "Omni Standards Gate",
    # OMN-20073 S6: branch protection no longer requires this one, but it tests
    # the ticket-contract schema compatibility and reads no PR's companion, so
    # CI Summary keeps enforcing it. OMN-20885: the schema-compatibility job now
    # reads the ticket-contract schema from omnibase_core, its owner, and checks
    # out no onex_change_control; it keeps its context name.
    "ONEX Change Control Schema Compatibility",
    "PR Arch Review Gate",
    "Node Trigger Declaration Check",
    "Precommit Fail-Loud Gate",
    "Projection Exposure Drift Gate",
    "Repository Structure Validation",
    "Resolve Bot Token",
    # OMN-16833 (routing-tier-bindability.yml): a tier may only reference a
    # backend some lane in the fleet can actually bind. `_load_bifrost_endpoints`
    # drops an unbindable backend SILENTLY, so without this the cheapest-first
    # ladder degrades to paid-first with nothing reporting it. Lives in its own
    # workflow file, so the in-run poller (layers 1-3) never sees it and this L4
    # assertion is its enforcement surface on omnimarket dev.
    "Routing Tier Bindability",
    "Stale TODO Gate",
    "URL Authority Gate",
    "call / validate-docs",
    # OMN-20073: the scan's reusable no longer nests the change-control
    # preflight (omniclaude#2540), so `call-reject-skip-token / occ-preflight /
    # eligibility` has no producer. S6 also retires the standalone preflight.
    "call-reject-skip-token / scan / reject-skip-gate-token",
    "contract-validation",
    "deploy-gate / deploy-gate",
    "dispatcher-route-coverage",
    "fsm-handler-drift",
    # OMN-18013 (contract-topic-closure.yml): the four wired gates that make a
    # topic/category/event-type mismatch impossible rather than detectable. They live
    # in their own workflow file, so the in-run poller (layers 1-3) never sees them —
    # this L4 assertion is their enforcement surface on omnimarket dev, exactly as it
    # is for subscriber-dispatcher-resolution below.
    "handler-event-type-source",
    "imperative-contract-guard / Imperative Contract Guard",
    # OMN-21478: enforce the core reusable's internal sibling pin policy.
    "internal-sibling-pins / Internal Sibling Pins",
    # OMN-17888 (contract-topic-closure.yml): two routes may not claim one local-ingress
    # alias. Same workflow file and same L4 reasoning as handler-event-type-source above.
    "local-ingress-alias-collision",
    "main-target-guard",
    "mixed-category-routing",
    "no-baseline-refreeze",
    "no-literal-event-type-in-tests",
    # OMN-18908 (contract-topic-closure.yml): every projection exposure declares
    # its key grain, no mutable-grain writer publishes a constant source
    # coordinate, and an immutable claim is backed by a content-addressing
    # assertion rather than by a docstring. Same workflow file and same L4
    # reasoning as handler-event-type-source above -- without this entry the
    # gate would run on a context nobody requires, which is detection.
    "key-grain-declared",
    "node-drift-gate",
    "node-migration-vendor-parity-gate",
    "non-dev-base-guard",
    "pr-title / check-title",
    # OMN-20781 (public-repo-hygiene.yml): five internal-content classes fail
    # the run on the lines a pull request adds. The caller is a single job with
    # no `name:` over the reusable's job `public-repo-hygiene`, so the check-run
    # reads "<caller job id> / <called job name>". It was exempt while the gate
    # recorded findings and exited 0; it blocks now, and on this repo the CI
    # Summary umbrella IS the enforcement surface, so a context missing from
    # this tuple is silently unenforced.
    "public-repo-hygiene / public-repo-hygiene",
    # OMN-20940 (public-repo-hygiene.yml): the deployment-config job of the same
    # reusable. No deployment or lab configuration lives in a shipped repository;
    # the job reads no vocabulary and no secret, so it runs on a fork, and it is a
    # required context on dev. Same single-job-over-reusable naming as above.
    "public-repo-hygiene / deployment-config",
    "receipt-honesty",
    # OMN-17427 (reviewer-eval.yml): scores the hostile reviewer against its
    # eval set and fails on a recall or false-block regression, a case with no
    # verdict, or a dropped case, flipped label or lowered baseline against the
    # base branch's copy. An ordinary job, so the check-run carries the job's own
    # name; no `paths:` filter, so it reports on every pull-request shape.
    "reviewer-eval",
    # OMN-17888 (contract-topic-closure.yml): a routing entry may not declare one input
    # model for two message categories. Same workflow file and same L4 reasoning as
    # handler-event-type-source above.
    "routing-input-model-fit",
    "required-check-skip-guard / check-skip-vectors",
    "skill-mapping-input-coverage-gate",
    "state-coverage-gate",
    "subscriber-dispatcher-resolution",
    "validate",
    # OMN-18865 (wheel-content-parity.yml): the pre-merge twin of the
    # OMN-14631 workspace content-parity gate, calling an omnibase_infra
    # composite ACTION pinned by commit. It proves this repository's built
    # wheel carries byte-for-byte the tracked tree under src/omnimarket plus
    # its declared force-includes.
    #
    # THE STRING IS A SINGLE SEGMENT, and that is load-bearing. The job runs
    # the action in its own steps rather than being a `uses:` job, so the
    # check-run carries the job's own name with no "<caller> / <inner job>"
    # prefix. This entry briefly read "wheel-content-parity /
    # wheel-content-parity", left over from an earlier reusable-workflow
    # design of the same gate, and all 63 tests here passed with it: nothing
    # in this repository knows what GitHub will name the run. It was caught
    # by reading the live check-run name off an open pull request, and had it
    # merged the poller would have waited for a context nothing mints and
    # wedged `dev` at the deadline. Verify against a live run before changing
    # this string.
    #
    # ADMISSION IS BY CONSTRUCTION PLUS A MEASURED REPLAY. The caller carries
    # no `paths:` filter, no `branches:` filter and no job-level `if:`, and
    # triggers on `merge_group` as well, so it reports on every pull-request
    # shape and cannot be legitimately absent. Its ability to REFUSE is not a
    # claim: this repository at the #2670 merge commit (61187c8c) reds on
    # exactly ['adapters/codex/skills/merge-sweep/SKILL.md'], the same single
    # path the image build refused at 21:19Z on 2026-09-19, and the repaired
    # tree at #2694 (823bae76) passes -- one leading slash apart. Its ability
    # to PASS is measured on this repository's dev head: 4312 files, 1.8
    # seconds. Unresolvable cases exit non-zero, never zero.
    "wheel-content-parity",
    # OMN-19655 (pin-resolvability-gate.yml): the pre-merge twin of the
    # "Verify PyPI dependency-pin resolvability" step that release.yml and
    # release-cut.yml (formerly release-on-merge.yml, retired under OMN-18010)
    # run before tagging. It builds the pull request's
    # wheel and runs the SAME script, so a floor raise no published sibling can
    # co-resolve fails before merge. Twice it did not: #2819 (2026-09-24,
    # omnibase-core>=0.47.22) and #2896 (2026-09-25, >=0.47.23) merged green and
    # then failed Release on Merge on every dev push until omnibase_infra
    # re-released. A single-segment string: the job is an ordinary job, so the
    # check-run carries the job's own name.
    #
    # ADMISSION IS BY CONSTRUCTION PLUS A MEASURED REPLAY. The caller carries
    # no `paths:` filter, no `branches:` filter and no job-level `if:`, and
    # triggers on `merge_group`, so it reports on every pull-request shape; a
    # change touching no declared dependency is judged not applicable and
    # succeeds, since it cannot change what resolves. Its ability to REFUSE:
    # this repository at the #2896 merge commit (933d0ca8), with the index held
    # to 2026-09-25T18:00Z, exits 1 naming the >=0.47.23 floor against
    # omnibase-infra 0.38.57's ==0.47.22 pin; the parent commit exits 0.
    "pypi-pin-resolvability",
    # OMN-21588 (runtime-boot-composed.yml): composed-runtime-boot boots the
    # omnimarket runtime on pinned omnibase_infra and checks consumer liveness,
    # service health with a stopped-service negative control, kernel /health and
    # a crash-loop phase. It is verification and was unenforced. It triggers on
    # pull_request, merge_group and workflow_dispatch with no paths, branches or
    # job-level if, so it reports on every pull-request shape. Asserting it makes
    # the roughly 31-minute composed boot part of every pull request's CI Summary
    # (operator choice, 2026-10-30).
    "composed-runtime-boot (omnimarket on infra)",
    # OMN-22126 (prompt-cost-estimate-contract.yml): import schema, token
    # provenance and both runtime profiles of the prompt cost estimate node.
    # Unconditional on pull_request and merge_group; an in-job scope step skips
    # the checks when the node is untouched, so the context is never absent.
    "prompt-cost-estimate-contract",
)

# Conclusions that count as "provably passed" for an L4 external context. A
# STRICTER set than GOOD_CONCLUSIONS: no L4 entry carries a skip precondition
# this gate re-derives, so "skipped" is not eligible for L2-style leniency here
# — it fails closed.
EXTERNAL_GOOD_CONCLUSIONS: frozenset[str] = frozenset({"success"})

# OMN-18355 -- how long a `cancelled` L4 external context is treated as
# "awaiting its replacement" rather than as this head's answer.
#
# A cancellation is not a verdict. The producer was stopped before it could
# decide, and in the measured shape it was stopped BY the thing that is about
# to re-run it: a PR-body PATCH fires a second `pull_request` run of a workflow
# whose `types:` include `edited`, GitHub cancels the in-flight first run under
# the same concurrency group, and the replacement posts its own check-run
# seconds later. This repository's body-reading producers carry `edited` in
# their `pull_request` `types:` (see `drop_superseded_skips`), so the door is
# the same one OMN-18062 came through.
#
# 10 minutes is deliberately SHORTER than the window below: a cancellation's
# replacement is already running when the cancellation is written, whereas a
# companion-race red waits on a separate automation cycle.
CANCELLED_SUPERSESSION_GRACE_S: int = 600

# OMN-17864 -- how long a `failure` or `skipped` L4 external context is treated
# as "a verdict a re-run is about to replace" rather than as this head's answer.
#
# MECHANISM, measured on omnibase_infra#3779 and replayed in that repository's
# tests/fixtures/omn17864/: on a ticketed PR the change-control evidence
# companion is minted by AUTOMATION after the PR opens. Until it lands the PR
# body carries no evidence-source stamp and the Receipt Gate (`verify / verify`)
# is legitimately red. When the companion merges, automation PATCHes the PR
# body; every workflow whose `types:` include `edited` re-fires; the Receipt
# Gate re-runs and goes green ON ITS OWN. `CI Summary` polled inside that
# window, recorded FAILURE on a row that had completed 47 seconds earlier, and
# exited. The replacement row concluded `success` three minutes later. Only a
# human rerun cleared it, and that rerun passed with NO CHANGE TO THE PR --
# which is the proof that nothing was ever wrong with the head.
#
# THIS IS THE SURVIVING HALF OF OMN-15727 ON THIS REPOSITORY. That ticket's
# symptom 1 has two parts: reading a STALE attempt when a newer one exists, and
# EXITING on a red that a re-run is about to replace. The first part is already
# fixed here -- `dedup_latest_check_runs` resolves latest-wins, and the exact
# omnimarket#2024 timeline (failure, failure, failure, success, success on one
# head) already resolves SUCCESS on the pre-OMN-18808 module; a test pins that
# rather than claiming credit for it. The second part is this constant.
#
# THE WINDOW IS MEASURED, NOT CHOSEN. Over the 30 merged `dev` PRs sampled in
# omnibase_infra, 16 exhibited this shape; every one recovered, the slowest in
# 6.8 minutes, the median in 1.9. 20 minutes is ~3x the slowest observed and
# still well under this poller's own deadline.
#
# THIS RELAXES NOTHING THAT WAS EVER A STABLE VERDICT: a red older than the
# window still fails, an absent/unparseable/future `completed_at` still fails,
# `timed_out` and `action_required` are untouched, a missing clock restores the
# strict pre-grace reading, the poller's deadline still converts a sustained
# PENDING into FAILURE, and NOTHING here can resolve a context green -- only a
# real green check-run can.
EXTERNAL_FAILURE_SUPERSESSION_GRACE_S: int = 1200

#: Conclusions a re-run of the same producer can replace, and which therefore
#: get the OMN-17864 window. `failure` is the measured companion race.
#: `skipped` is the same race reached by a different route, measured on
#: omnibase_infra#3793: a producer whose job `needs:` a gate that failed for the
#: same unmerged companion is SKIPPED rather than run, so its row is a statement
#: about its DEPENDENCY, never about this head. Its rerun concluded `success` 38
#: seconds after `CI Summary` had already recorded FAILURE on the stale skip.
#: This repository was exposed to exactly that shape while
#: `call-reject-skip-token / scan / reject-skip-gate-token`'s job `needs:`-ed
#: a nested occ-preflight gate; the pinned reusable dropped that edge under
#: OMN-20073 (omniclaude#2540), and any other producer that `needs:` a failed
#: gate keeps the same exposure.
#:
#: THIS DOES NOT REOPEN THE SKIP-AS-PASS VECTOR (OMN-15057 / OMN-14854). That
#: vector is `skipped` read as SUCCESS. Here it is read as NO VERDICT YET: the
#: context is held PENDING, a real verdict may supersede it, and if none arrives
#: it still FAILS at the window. :data:`EXTERNAL_GOOD_CONCLUSIONS` is untouched
#: -- only `success` ever passes.
#:
#: `cancelled` is absent deliberately: it has its own, shorter window
#: (:data:`CANCELLED_SUPERSESSION_GRACE_S`). `timed_out` and `action_required`
#: are absent because neither is produced by a producer that an automatic re-run
#: replaces.
SUPERSEDABLE_CONCLUSIONS: frozenset[str] = frozenset({"failure", "skipped"})

# Contexts that are legitimately ABSENT (no check-run at all) for one specific
# actor, because the producer's own `if:` skips the job for that actor before
# any check-run is created. An applicability rule, not a bypass — scoped per
# context, per actor.
# EMPTY BY CONSTRUCTION as of OMN-16933, not by omission: the only entry was
# `gate / CodeRabbit Thread Check`, whose caller carried
# `if: github.actor != 'dependabot[bot]'`. CodeRabbit was removed entirely
# (operator ruling 2026-08-29) and cr-thread-gate*.yml are deleted, so no live
# producer is actor-scoped. The MECHANISM stays — `evaluate_external` still
# takes `actor_conditional`, ci.yml still passes `--actor`, and the tests
# still exercise it through an injected synthetic registry — because the next
# actor-scoped producer needs it and re-deriving it costs a wedged lane.
ACTOR_CONDITIONAL_CONTEXTS: dict[str, frozenset[str]] = {}

# Conclusions that count as "provably passed".
GOOD_CONCLUSIONS: frozenset[str] = frozenset({"success", "skipped"})

# OMN-17427 — LAYER 5: default-deny over the head's external check-runs.
# Layers 1-3 own this run's jobs; layer 4 only looks up registered contexts.
# Every remaining name is judged here, including rows with unknown provenance.
# The polarity matters: only a KNOWN non-PR event exempts a row.
# The set is data in ci_summary_sweep_non_pr_events.json (OMN-21588: the
# baselined gate file only shrinks); CI restores it with the gate file.
SWEEP_NON_PR_EVENTS_FILE = Path(__file__).with_name(
    "ci_summary_sweep_non_pr_events.json"
)
SWEEP_NON_PR_EVENTS: frozenset[str] = frozenset(
    json.loads(SWEEP_NON_PR_EVENTS_FILE.read_text(encoding="utf-8"))
)
SWEEP_GOOD_CONCLUSIONS: frozenset[str] = frozenset({"success"})


@dataclass(frozen=True)
class SweepExclusion:
    """A reasoned, ticketed, dated and expiring exception to the strict sweep."""

    reason: str
    ticket: str
    added: str
    expires: str


SWEEP_EXCLUSION_MAX_DAYS: int = 90

# Both registries (the sweep exclusions and each check's advisory or blocking mode,
# ruling 2026-11-08) are resolved by node_ci_summary_registry_compute (OMN-23505): the
# workflow step feeds the files through the node's runtime module and writes its answer
# beside this file. The gate holds no loader of the files; it reads the answer, and an
# absent or malformed answer raises, and any refusal the node reported fails closed.
# A neutral passes only for a declared-advisory check; undeclared stays denied.
REGISTRY_FILE = Path(__file__).with_name("ci_summary_registry.resolved.json")


def load_resolved_registry(path: Path) -> tuple[dict, dict, list[str]]:
    # Raises on an absent or malformed file, which fails the gate (exit 1) like the
    # loader this replaces; the node's own refusals come back in the third item.
    raw = json.loads(path.read_text(encoding="utf-8"))
    exclusions = {n: SweepExclusion(**e) for n, e in raw["exclusions"].items()}
    return exclusions, raw["check_modes"], list(raw["refusals"])


_SWEEP_TICKET_RE = re.compile(r"^OMN-\d+$")
_SWEEP_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CANCELLED_WITHOUT_REPLACEMENT = "cancelled_without_replacement"


EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_PENDING = 2


@dataclass(frozen=True)
class JobState:
    """The latest-attempt state of a single workflow job."""

    name: str
    status: str  # queued | in_progress | completed | waiting | ...
    conclusion: str | None  # success | failure | cancelled | skipped | timed_out | None
    run_attempt: int
    completed_at: str | None = None


def has_newer_pull_request_run(
    workflow_runs: list[dict[str, object]] | None,
    *,
    current_run_id: int,
    pr_number: int,
) -> bool:
    """Whether the same pull request has a newer CI workflow run.

    The caller scopes ``workflow_runs`` to ``ci.yml``. Missing, malformed, or
    unresolvable input returns ``False`` so a cancellation stays fail-closed.
    """

    if workflow_runs is None or current_run_id <= 0 or pr_number <= 0:
        return False
    for raw in workflow_runs:
        run_id = _run_int(raw, "id")
        if run_id <= current_run_id or raw.get("event") != "pull_request":
            continue
        pull_requests = raw.get("pull_requests")
        if not isinstance(pull_requests, list):
            continue
        for pull_request in pull_requests:
            if not isinstance(pull_request, dict):
                continue
            candidate = _run_int(pull_request, "number")
            if candidate == pr_number:
                return True
    return False


def _own_cancellation_is_provisional(
    state: JobState,
    *,
    now: datetime | None,
    superseded_by_newer_run: bool,
) -> bool:
    """Hold a recent own-job cancellation only when a newer PR run exists."""

    if state.conclusion != "cancelled" or not superseded_by_newer_run or now is None:
        return False
    if not state.completed_at:
        return False
    try:
        completed = datetime.fromisoformat(state.completed_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=UTC)
    age_s = (now - completed).total_seconds()
    return -CANCELLED_SUPERSESSION_GRACE_S <= age_s <= CANCELLED_SUPERSESSION_GRACE_S


def _state_severity(job: JobState) -> int:
    """Rank same-attempt duplicate jobs by the most blocking state."""

    if job.status != "completed":
        return 2
    if job.conclusion not in GOOD_CONCLUSIONS:
        return 3
    return 1


def dedup_latest(
    jobs: list[dict[str, object]],
    *,
    run_attempt: int | None = None,
) -> dict[str, JobState]:
    """Collapse the raw ``/runs/{id}/jobs`` array to one entry per job name.

    When ``run_attempt`` is provided, only rows from that workflow attempt are
    considered. This prevents stale failed/cancelled rows from an earlier
    attempt from becoming authoritative for a current rerun. Within the same
    attempt, duplicate display names keep the most blocking state so a failed
    matrix leg cannot be hidden by a later same-name success.
    """

    latest: dict[str, JobState] = {}
    for raw in jobs:
        name = str(raw.get("name") or "")
        if not name:
            continue
        try:
            attempt = int(str(raw.get("run_attempt") or 1))
        except (TypeError, ValueError):
            attempt = 1
        if run_attempt is not None and attempt != run_attempt:
            continue
        prev = latest.get(name)
        if prev is not None and attempt < prev.run_attempt:
            continue
        conclusion = raw.get("conclusion")
        current = JobState(
            name=name,
            # OMN-26563: a row whose conclusion is set is done, even while the
            # API still reads status in_progress beside it.
            status=str(raw.get("status") or "") if conclusion is None else "completed",
            conclusion=None if conclusion is None else str(conclusion),
            run_attempt=attempt,
            completed_at=(
                None
                if raw.get("completed_at") is None
                else str(raw.get("completed_at"))
            ),
        )
        if (
            prev is not None
            and attempt == prev.run_attempt
            and _state_severity(current) < _state_severity(prev)
        ):
            continue
        latest[name] = current
    return latest


def _is_allowlisted(name: str, allowlist: frozenset[str]) -> bool:
    """Prefix-aware allowlist check.

    A reusable-workflow caller's inner jobs surface in the jobs API as
    ``"<caller display name> / <inner job name>"``; matching the caller segment
    lets a single allowlist entry cover all of its inner jobs.
    """

    if name in allowlist:
        return True
    caller = name.split(" / ", 1)[0]
    return caller in allowlist


def _evaluate_test_matrix(
    latest: dict[str, JobState],
    *,
    detect_changes_job: str = DETECT_CHANGES_JOB,
    split_prefix: str = TEST_SPLIT_PREFIX,
    require_full_suite: bool = False,
) -> str:
    """Return one of ``"ok"``, ``"pending"``, ``"waived"`` for the test matrix.

    * ``waived``  — ``Detect Changes`` is not present+completed+``success`` (a
      docs-only skip, or a failure already caught by the skippable-gate check).
      The dynamic matrix is not required.
    * ``pending`` — ``Detect Changes`` succeeded but the splits are not all
      terminal yet (or none created yet). Keep polling.
    * ``ok``      — ``Detect Changes`` succeeded and every present split job is
      completed (at least one exists). A *failed* split is NOT flagged here —
      it is caught by the default-deny sweep — so ``ok`` means "the matrix ran
      to completion", not "the matrix passed".
    """

    dc = latest.get(detect_changes_job)
    if dc is None or dc.status != "completed" or dc.conclusion != "success":
        return "waived"

    splits = [s for name, s in latest.items() if name.startswith(split_prefix)]
    if not splits:
        # detect_test_paths always emits split_count >= 1 when it runs, so zero
        # splits present after a successful detect-changes is always the
        # asynchronous creation window — never a legitimate empty matrix.
        return "pending"
    if any(s.status != "completed" for s in splits):
        return "pending"
    if require_full_suite and {
        name for name in latest if name.startswith(split_prefix)
    } != {f"Tests (Split {i}/20)" for i in range(1, 21)}:
        return "pending"
    return "ok"


def evaluate(
    jobs: list[dict[str, object]],
    *,
    run_attempt: int | None = None,
    now: datetime | None = None,
    superseded_by_newer_run: bool = False,
    self_name: str = SELF_JOB_NAME,
    strict_gates: tuple[str, ...] = STRICT_GATE_JOBS,
    skippable_gates: tuple[str, ...] = SKIPPABLE_GATE_JOBS,
    allowlist: frozenset[str] = SOFT_ALLOWLIST,
    docs_only_marker: str = DOCS_ONLY_MARKER_JOB,
    docs_only_gates: tuple[str, ...] = DOCS_ONLY_SKIPPABLE_GATE_JOBS,
    event: str | None = None,
    ref_name: str | None = None,
    head_is_fork: bool = False,
) -> tuple[int, str]:
    """Return ``(exit_code, human_report)`` for the current job snapshot."""

    # OMN-26424: on a fork head the declared fork-skip rows accept success or skipped (a
    # failure or cancellation still refuses); omitted, every strict skip refuses.
    fork = FORK_SKIPPABLE_GATE_JOBS if head_is_fork else ()
    strict_gates = tuple(g for g in strict_gates if g not in fork)
    skippable_gates += fork
    latest = dedup_latest(jobs, run_attempt=run_attempt)
    queue_run = event == "merge_group"
    dev_push = event == "push" and ref_name == "dev"
    reuse_state = latest.get(DEV_SUITE_REUSE_JOB)
    dev_reuse = (
        dev_push
        and reuse_state is not None
        and reuse_state.status == "completed"
        and reuse_state.conclusion == "success"
    )
    # A job-level skipped reusable caller has no inner job rows. The verdict
    # job below waits for the caller and verifies its outputs; these optional
    # inner rows remain covered by the default-deny failure/running sweep.
    skippable_gates = tuple(
        g for g in skippable_gates if not g.startswith("Dev Full Suite Reuse / ")
    )
    if queue_run:
        strict_gates = tuple(dict.fromkeys((*strict_gates, *QUEUE_HEAVY_GATE_JOBS)))
        skippable_gates = tuple(g for g in skippable_gates if g not in strict_gates)
    gate_names = frozenset(strict_gates) | frozenset(skippable_gates)
    provisional_own_cancellations = sorted(
        name
        for name, state in latest.items()
        if name != self_name
        and _own_cancellation_is_provisional(
            state,
            now=now,
            superseded_by_newer_run=superseded_by_newer_run,
        )
    )
    provisional_names = frozenset(provisional_own_cancellations)

    # OMN-16662: derive docs_only from the in-run marker job, never from a
    # caller-supplied argument. ONLY a marker that ran and concluded success
    # relaxes anything — absent / in_progress / skipped / cancelled / failure
    # all leave every gate strict. A running marker leaves a tier skip pending
    # until its classification is known. See the DOCS_ONLY_MARKER_JOB block for
    # why the bit travels as a job rather than as `needs.<job>.outputs`.
    marker_state = latest.get(docs_only_marker)
    docs_only = (
        not queue_run
        and marker_state is not None
        and marker_state.status == "completed"
        and marker_state.conclusion == "success"
    )
    # Relaxed ⊆ strict_gates: a name that is not strict cannot be "relaxed" into
    # existence, so a tier entry dropped from STRICT_GATE_JOBS degrades to a
    # no-op here instead of silently becoming permanently skippable.
    relaxed = frozenset(docs_only_gates if docs_only else ()) & frozenset(strict_gates)
    # A verified tree pass admits only the heavy tier NOT running on this dev
    # push: each strict heavy gate it relaxes must have concluded `skipped`.
    # Any other conclusion (success, failure, cancelled, neutral) means the gate
    # ran here, outside the reuse contract, and keeps the strict verdict.
    reuse_skips = (
        frozenset(QUEUE_HEAVY_GATE_JOBS) & frozenset(strict_gates)
        if dev_reuse
        else frozenset()
    )
    # The tier can skip before the marker finishes on another runner. Only
    # postpone a skipped tier gate while that marker is visibly in flight;
    # failures and terminal/absent markers retain the strict verdict.
    pending_docs_only_skips = frozenset(
        g
        for g in frozenset(docs_only_gates) & frozenset(strict_gates)
        if not queue_run
        and marker_state is not None
        and marker_state.status != "completed"
        and (st := latest.get(g)) is not None
        and st.status == "completed"
        and st.conclusion == "skipped"
    )
    if dev_push and (reuse_state is None or reuse_state.status != "completed"):
        pending_docs_only_skips |= frozenset(
            g
            for g in QUEUE_HEAVY_GATE_JOBS
            if g in strict_gates
            and (st := latest.get(g)) is not None
            and st.status == "completed"
            and st.conclusion == "skipped"
        )

    # (1) Strict aggregate gates: present + completed + conclusion == success.
    #     Members of `relaxed` widen to success/skipped for THIS run only; a
    #     `failure`/`cancelled` conclusion is never admitted, docs-only or not.
    strict_failures = sorted(
        g
        for g in strict_gates
        if (
            (st := latest.get(g)) is not None
            and st.status == "completed"
            and g not in provisional_names
            and g not in pending_docs_only_skips
            and (
                st.conclusion != "skipped"
                if g in reuse_skips
                else st.conclusion not in GOOD_CONCLUSIONS
                if g in relaxed
                else st.conclusion != "success"
            )
        )
    )

    # (2) Skippable aggregate gates: present + completed + success/skipped.
    skippable_failures = sorted(
        g
        for g in skippable_gates
        if (
            (st := latest.get(g)) is not None
            and st.status == "completed"
            and g not in provisional_names
            and st.conclusion not in GOOD_CONCLUSIONS
        )
    )

    # (4) Default-deny sweep over every OTHER present job: fail completed
    #     refusals and WAIT for running rows (PENDING, re-polled). Failed
    #     "Tests (Split N/M)" splits are caught here (they are not gate_names
    #     and not allowlisted).
    sweep_failures = sorted(
        j.name
        for name, j in latest.items()
        if name != self_name
        and name not in gate_names
        and not _is_allowlisted(name, allowlist)
        and j.status == "completed"
        and name not in provisional_names
        and j.conclusion not in GOOD_CONCLUSIONS
    )
    if queue_run:
        sweep_failures.extend(
            name
            for name, state in latest.items()
            if name.startswith(TEST_SPLIT_PREFIX)
            and state.status == "completed"
            and state.conclusion == "skipped"
        )
    # A dev push has no heavy fallback: only a verified tree pass admits it.
    if (
        dev_push
        and not dev_reuse
        and reuse_state is not None
        and reuse_state.status == "completed"
    ):
        sweep_failures.append(DEV_SUITE_REUSE_JOB)
    sweep_running = sorted(
        j.name
        for name, j in latest.items()
        if name != self_name
        and name not in gate_names
        and not _is_allowlisted(name, allowlist)
        and j.status != "completed"
        and name not in provisional_names
    )

    # (3) Test-matrix completeness (dynamic split jobs).
    # OMN-26446: a dev push whose Detect Changes succeeded ran the Tests shards itself (no queue
    # run recorded its tree), so its matrix must be the whole full suite; a partial one waits.
    matrix = _evaluate_test_matrix(latest, require_full_suite=queue_run or dev_push)

    # Completeness anchor: every named gate present AND completed.
    gate_missing_or_pending = [
        g
        for g in (*strict_gates, *skippable_gates)
        if (
            latest.get(g) is None
            or latest[g].status != "completed"
            or g in pending_docs_only_skips
        )
    ]

    all_failures = strict_failures + skippable_failures + sweep_failures

    def _rep(verdict: str) -> str:
        return _report(
            verdict,
            latest,
            strict_gates,
            skippable_gates,
            strict_failures,
            skippable_failures,
            sweep_failures,
            gate_missing_or_pending,
            matrix,
            docs_only=docs_only,
            relaxed=relaxed,
            reuse_skips=reuse_skips,
            sweep_running=sweep_running,
            provisional_own_cancellations=provisional_own_cancellations,
        )

    # Failures win over pending: a proven bad job is terminal, no need to wait.
    if all_failures:
        return EXIT_FAILURE, _rep("FAILURE")
    if (
        gate_missing_or_pending
        or sweep_running
        or matrix == "pending"
        or provisional_own_cancellations
    ):
        return EXIT_PENDING, _rep("PENDING")
    return EXIT_SUCCESS, _rep("SUCCESS")


def _report(
    verdict: str,
    latest: dict[str, JobState],
    strict_gates: tuple[str, ...],
    skippable_gates: tuple[str, ...],
    strict_failures: list[str],
    skippable_failures: list[str],
    sweep_failures: list[str],
    gate_missing_or_pending: list[str],
    matrix_state: str,
    *,
    docs_only: bool = False,
    relaxed: frozenset[str] = frozenset(),
    reuse_skips: frozenset[str] = frozenset(),
    sweep_running: list[str] | None = None,
    provisional_own_cancellations: list[str] | None = None,
) -> str:
    lines = [f"CI Summary verdict: {verdict}", f"  jobs observed: {len(latest)}"]
    # OMN-16662: make the relaxation visible in the job summary. A reviewer must
    # be able to read off WHY a strict gate was allowed to skip, and see the
    # marker state that authorised it — silent relaxation is how a skip tier
    # turns into an unnoticed bypass.
    marker_state = latest.get(DOCS_ONLY_MARKER_JOB)
    lines.append(
        "  docs-only marker: "
        + (
            "<absent>"
            if marker_state is None
            else f"{marker_state.status}/{marker_state.conclusion}"
        )
        + f" -> docs_only={str(docs_only).lower()}"
    )
    if relaxed:
        lines.append(
            "  docs-only skip tier ACTIVE (success|skipped accepted for): "
            + ", ".join(sorted(relaxed))
        )
    if reuse_skips:
        lines.append(
            "  dev tree-reuse tier ACTIVE (only skipped accepted for): "
            + ", ".join(sorted(reuse_skips))
        )
    lines.append("  strict gates (must be completed + success):")
    for g in strict_gates:
        st = latest.get(g)
        marker = (
            "  [dev tree-reuse tier]"
            if g in reuse_skips
            else "  [docs-only tier]"
            if g in relaxed
            else ""
        )
        lines.append(
            f"    - {g}: <absent>{marker}"
            if st is None
            else f"    - {g}: {st.status}/{st.conclusion}{marker}"
        )
    lines.append("  skippable gates (completed + success/skipped):")
    for g in skippable_gates:
        st = latest.get(g)
        row = f"{st.status}/{st.conclusion}" if st else "<absent>"
        lines.append(
            f"    - {'declared fork skip: ' * (g in FORK_SKIPPABLE_GATE_JOBS)}{g}: {row}"
        )
    lines.append(f"  test matrix: {matrix_state}")
    if strict_failures:
        lines.append(f"  strict-gate failures: {', '.join(strict_failures)}")
    if skippable_failures:
        lines.append(f"  skippable-gate failures: {', '.join(skippable_failures)}")
    if sweep_failures:
        lines.append(f"  default-deny sweep failures: {', '.join(sweep_failures)}")
    if sweep_running:
        lines.append(
            "  default-deny sweep rows still running (PENDING, re-polled): "
            + ", ".join(sweep_running)
        )
    if gate_missing_or_pending:
        lines.append(f"  gates missing/pending: {', '.join(gate_missing_or_pending)}")
    if provisional_own_cancellations:
        lines.append(
            "  own-job cancellations awaiting the newer run: "
            + ", ".join(provisional_own_cancellations)
        )
    lines.append(
        "  NOTE: the in-run layers above (1-3) summarize ci.yml jobs ONLY; "
        f"{len(EXPECTED_EXTERNAL_CONTEXTS)} contexts from OTHER workflow files "
        "are asserted separately as L4 EXPECTED_EXTERNAL_CONTEXTS — see the "
        "external-context section of this report if present."
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Layer 4: external contexts (other workflow files), via commits/{sha}/check-runs.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CheckRunState:
    """The latest-attempt state of a single GitHub check-run (by display name)."""

    name: str
    status: str  # queued | in_progress | completed | ...
    conclusion: str | None
    started_at: str  # ISO-8601; the primary recency signal between duplicates.
    # GitHub's check-run id, monotonically increasing. The LAST tiebreak, after
    # started_at and severity -- see :func:`dedup_latest_check_runs` for why it
    # is last here and first in sibling repositories' copies.
    id: int = 0
    # ISO-8601; the instant this row concluded. The OMN-17864 / OMN-18355
    # supersession windows are measured against it.
    completed_at: str | None = None
    # The Actions workflow run that wrote the row, from its URL. OMN-17427
    # reads it to tell whether that producer is running again on this head.
    workflow_run_id: int | None = None


def _check_run_severity(state: CheckRunState) -> int:
    """Rank a check-run row by how blocking it is: bad > incomplete > good.

    A more-recent-but-less-blocking row (e.g. a fresh success superseding a
    stale in-flight rerun row) still wins by ``started_at`` — see
    :func:`dedup_latest_check_runs`. This ranking only breaks ties when two
    rows are otherwise indistinguishable in time, and guarantees a completed
    non-good conclusion is never silently dropped in favor of an incomplete
    duplicate row for the same check name.
    """

    if state.status != "completed":
        return 1
    if state.conclusion not in EXTERNAL_GOOD_CONCLUSIONS:
        return 2
    return 0


def _is_skipped_row(raw: dict[str, object]) -> bool:
    """True for a completed check-run whose conclusion is ``skipped``."""

    return (
        str(raw.get("status") or "") == "completed"
        and str(raw.get("conclusion") or "") == "skipped"
    )


def _skip_partition_key(raw: dict[str, object]) -> tuple[str, str]:
    """Partition key for skip supersession: ``(context name, head SHA)``.

    The head SHA is load-bearing, not decoration. A ``skipped`` row is only a
    re-trigger artifact when a non-skipped row exists for the same name ON THE
    SAME HEAD; a non-skipped row on a DIFFERENT head is a verdict about a
    different commit and must not clear it. Partitioning by name alone would
    let a ``success`` recorded on an earlier head silently suppress a
    ``skipped`` on the head actually being gated — the exact
    skip-as-pass vector (OMN-15057 / OMN-14854) the strict external bar
    exists for, re-opened through the fix for OMN-18062.

    Rows carrying no ``head_sha`` field all share the ``""`` partition, so a
    payload without head SHAs behaves exactly as it did before this guard.
    Unreachable through the sanctioned caller — it fetches
    ``commits/{sha}/check-runs`` for one head — but the safety of that
    rested on convention, and this makes it a property of the function.
    """

    return (str(raw.get("name") or ""), str(raw.get("head_sha") or ""))


def drop_superseded_skips(
    check_runs: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Drop ``skipped`` rows for names that also carry a non-skipped row (OMN-18062).

    MECHANISM this closes, measured on onex_change_control#8709 (2026-09-08): a
    ``gh pr edit`` of the PR body fires a SECOND ``pull_request`` run of a
    workflow whose ``types:`` include ``edited``. A job in that run whose own
    ``if:`` excludes ``edited`` is SKIPPED, and GitHub writes a FRESH check-run
    with conclusion ``skipped`` onto the same, unchanged head SHA where that
    very job reported ``success`` 64 seconds earlier. Latest-wins resolution
    picks the skip, :data:`EXTERNAL_GOOD_CONCLUSIONS` admits only ``success``,
    and ``CI Summary`` fails closed on a head nothing regressed on. Re-running
    ``CI Summary`` cannot clear it — the skip is and stays the newest row for
    that name — so only a new head SHA can, and every lane that edits a PR body
    (OCC autobind stamps, union-resolves) pays a re-push cycle. This repo is
    exposed through the same door: ``call-reject-skip.yml``,
    ``pr-title-check.yml``, ``main-target-guard.yml``, ``non-dev-base-guard.yml``
    all carry ``edited`` in their ``pull_request`` ``types:``.

    A ``skipped`` row is evidence about a WORKFLOW RUN — a job's ``if:`` was
    false for that run's event — not about the head. When a non-skipped row for
    the same name exists on the same head, that row is the verdict about the
    head and the skip is a re-trigger artifact.

    What this deliberately does NOT relax:

    * ``skipped`` with **no** non-skipped row for that name still stands and
      still fails closed — a producer whose ``if:`` was false for the whole life
      of the head never ran, which is exactly the skip-as-pass vector
      (OMN-15057 / OMN-14854) the strict external bar exists for.
    * A ``failure`` (or ``cancelled``) after a ``success`` still wins on
      recency — a failure IS a verdict about the head.
    * A still-running row is non-skipped, so a later skip can never suppress
      PENDING into a stale green.
    * A skip on a DIFFERENT head SHA. Supersession is partitioned by
      ``(name, head_sha)``, not by name alone — see
      :func:`_skip_partition_key`.
    """

    non_skipped_keys = {
        _skip_partition_key(raw)
        for raw in check_runs
        if str(raw.get("name") or "") and not _is_skipped_row(raw)
    }
    return [
        raw
        for raw in check_runs
        if not (_is_skipped_row(raw) and _skip_partition_key(raw) in non_skipped_keys)
    ]


def drop_draft_era_rows(
    check_runs: list[dict[str, object]], ready_since: str
) -> list[dict[str, object]]:
    """Drop verdicts other than success concluded before the PR was marked ready.

    OMN-26815. A draft run skips the jobs that may be skipped and fails the
    required ones at their first step, so the rows it leaves on the head say
    nothing about that head. Without this, a context whose ready run has no row
    yet reads as the draft's skip or failure and fails closed. A dropped row
    leaves its context unobserved, which is PENDING and never a pass.
    ``ready_since`` is empty on every event but ``ready_for_review``.
    """

    since = _parse_timestamp(ready_since)
    if since is None:
        return check_runs
    kept = []
    for raw in check_runs:
        done = _parse_timestamp(str(raw.get("completed_at") or ""))
        if raw.get("conclusion") != "success" and done is not None and done < since:
            continue
        kept.append(raw)
    return kept


def _resolution_key(state: CheckRunState) -> tuple[str, int, int]:
    """The ordering a same-name check-run row is resolved by: latest wins.

    ``(started_at, severity, id)``, and the ORDER OF THOSE THREE IS THE POINT.

    ``started_at`` first: the newest attempt is the verdict about this head,
    which is what lets a rerun clear a transient red instead of a red wedging
    the gate forever.

    ``severity`` SECOND, and deliberately ahead of ``id``: when producers
    post within the same second, ``started_at`` ties are not a rerun history.
    The more-blocking row wins so id ordering cannot hide a simultaneous red
    behind a green row. This preserves the existing fail-closed tie policy
    after OMN-20073 retires the multiply-produced OCC preflight context.

    ``id`` LAST, and it is the only thing this change adds to the ordering.
    Before OMN-16332 a tie on ``(started_at, severity)`` was resolved by
    whichever row happened to come last in the payload array, and the
    check-runs endpoint guarantees no ordering. That is a non-signal deciding a
    required merge gate. The check-run id is monotonically increasing, so it
    makes the outcome deterministic without displacing either rule above it. A
    row carrying no id sorts as ``0`` and therefore loses such a tie rather
    than winning it by position.
    """

    return (state.started_at, _check_run_severity(state), state.id)


_RUN_ID_RE = re.compile(r"/actions/runs/(\d+)(?:/|$)")


def check_run_workflow_run_id(raw: dict[str, object]) -> int | None:
    """The Actions workflow-run id that wrote this check-run, or ``None``.

    Read from the row's ``html_url``/``details_url``
    (``.../actions/runs/<run id>/job/<job id>``). ``None`` for a row no Actions
    run wrote, or whose URL and check suite carry no readable run id.
    """

    for key in ("html_url", "details_url"):
        match = _RUN_ID_RE.search(str(raw.get(key) or ""))
        if match:
            return int(match.group(1))
    suite = raw.get("check_suite")
    if isinstance(suite, dict):
        run = suite.get("workflow_run")
        run_id = (
            run.get("id") if isinstance(run, dict) else suite.get("workflow_run_id")
        )
        try:
            return int(str(run_id))
        except (TypeError, ValueError):
            pass
    return None


def _run_int(raw: dict[str, object], key: str) -> int:
    try:
        return int(str(raw.get(key) or 0))
    except (TypeError, ValueError):
        return 0


# True while the producer of this non-green row is running AGAIN on this head.
#
# OMN-17427. The OMN-18355 / OMN-17864 windows guess from a clock that a
# replacement is coming; ``actions/runs?head_sha=`` says so outright, for as
# long as it is true.
#
# PREVENTION, NOT A MEASURED OMNIMARKET INCIDENT. The shape was measured on
# omnibase_infra (omnibase_infra#4225): on omnibase_infra#4216 head 09f3839a
# the Hostile Reviewer run 36336140596 was cancelled at 17:17:59Z by run
# 36336398239 of the same workflow for the same head, which waited for a
# runner, and CI Summary run 36336140897 attempt 1 failed at 17:28:35Z while
# that replacement was still queued; a rerun with no change passed. This
# repository evaluates its Hostile Reviewer contexts the same way. No
# omnimarket instance was measured on 2026-09-27. omnimarket#2913 (CI run
# 36349798545 attempt 1, ``external-context failures: Hostile Review Gate,
# Hostile Reviewer (adversarial gate)`` at 21:17:34Z) is NOT one: Hostile
# Reviewer run 36349797572 attempt 1 had failed at 20:57:15Z and its attempt
# 2 did not start until 21:37:52Z, so nothing was in flight and this
# function leaves that red a failure (the replay in the test module).
#
# Two shapes count, and only two:
#
# * the row's own run is not ``completed`` and its CURRENT attempt started
#   after the row concluded -- a re-run attempt of the same run;
# * a NEWER run (higher id) of the same ``workflow_id``, for the same event,
#   is not ``completed`` -- a re-trigger such as the ``edited`` event.
#
# OMN-27895: ``own_run_ids`` names the runs this gate is itself part of
# (``--current-run-id`` and the run ids on its own jobs). Such a run is never
# the replacement in flight: CI Summary is a job of the very run it would
# otherwise wait for, so counting it held every cancelled row of an earlier
# run PENDING until the poller's deadline (omnimarket#8199, CI Summary job
# 155200975307, 14:22Z to 15:53Z) while the summary it printed said SUCCESS.
#
# FAIL-CLOSED: no run URL on the row, a run missing from the payload, or no
# payload at all is not in flight. This never greens a row: when the running
# execution finishes, its row wins latest-wins, and if it wrote none the red
# stands and fails on the next poll. The poller's deadline still converts a
# sustained PENDING into FAILURE.
#
def replacement_run_in_flight(
    state: CheckRunState,
    head_workflow_runs: list[dict[str, object]] | None,
    *,
    own_run_ids: frozenset[int] = frozenset(),
) -> bool:
    """True while the producer of this non-green row is running AGAIN on this head (OMN-17427)."""

    if not head_workflow_runs or state.workflow_run_id is None:
        return False
    run_id = state.workflow_run_id
    if run_id in own_run_ids:
        return False
    own = next((r for r in head_workflow_runs if _run_int(r, "id") == run_id), None)
    if own is None:
        return False
    if str(own.get("status") or "") != "completed":
        started_raw = own.get("run_started_at")
        attempt_started = _parse_timestamp(
            None if started_raw is None else str(started_raw)
        )
        row_completed = _parse_timestamp(state.completed_at)
        if (
            attempt_started is not None
            and row_completed is not None
            and attempt_started > row_completed
        ):
            return True
    workflow_id = _run_int(own, "workflow_id")
    if not workflow_id:
        return False
    event = str(own.get("event") or "")
    return any(
        _run_int(r, "workflow_id") == workflow_id
        and _run_int(r, "id") > run_id
        and _run_int(r, "id") not in own_run_ids
        and str(r.get("event") or "") == event
        and str(r.get("status") or "") != "completed"
        for r in head_workflow_runs
    )


# Whether a cancelled row with an unfilled matrix name was replaced.
#
# OMN-27895. A run cancelled before its matrix expanded leaves a row named by
# the template itself (``Tests (Split ${{ matrix.split }}/${{ ... }})``), and no
# later run ever writes a row of that exact name: the expanded jobs carry
# ``Tests (Split 3/4)``. Waiting for a same-named replacement can therefore
# never end well. The row counts as replaced when the jobs its template
# expands to, written by the SAME workflow on this head, all passed.
#
# Returns ``"replaced"`` when at least one expanded job exists and every one
# is ``completed`` + ``success``; ``"pending"`` while none failed but some have
# not finished; ``None`` otherwise (not a cancelled template row, no expanded
# job, a failed one, an unresolvable workflow, or no run index). ``None`` keeps
# the row on the existing failure path, so this never widens what passes
# beyond a template row whose own jobs are green.
#
def unexpanded_template_replacement(
    state: CheckRunState,
    latest: dict[str, CheckRunState],
    head_workflow_runs: list[dict[str, object]] | None,
) -> str | None:
    """Whether a cancelled row with an unfilled matrix name was replaced (OMN-27895)."""

    if state.conclusion != "cancelled" or "${{" not in state.name:
        return None
    runs = head_workflow_runs or []
    workflow_of = {_run_int(r, "id"): _run_int(r, "workflow_id") for r in runs}
    workflow_id = workflow_of.get(state.workflow_run_id or 0, 0)
    parts = re.split(r"\$\{\{.*?\}\}", state.name)
    pattern = re.compile(".+?".join(map(re.escape, parts)))
    expanded = [
        other
        for name, other in latest.items()
        if workflow_id
        and "${{" not in name
        and pattern.fullmatch(name)
        and workflow_of.get(other.workflow_run_id or 0, 0) == workflow_id
    ]
    done = [o for o in expanded if o.status == "completed"]
    if not expanded or any(o.conclusion not in EXTERNAL_GOOD_CONCLUSIONS for o in done):
        return None
    return "replaced" if len(done) == len(expanded) else "pending"


def dedup_latest_check_runs(
    check_runs: list[dict[str, object]],
) -> dict[str, CheckRunState]:
    """Collapse a raw ``commits/{sha}/check-runs`` array to one row per name.

    The GitHub API call this feeds is expected to pass ``filter=latest``
    (one row per check name already), so this is defense-in-depth: rows are
    kept by most-recent ``started_at``; a tie in ``started_at`` is broken by
    the more-blocking row (:func:`_check_run_severity`) so a stale duplicate
    can never hide a real failure.

    Rows are read after :func:`drop_superseded_skips`, so a re-trigger skip
    cannot supersede a real conclusion already recorded for that name on this
    head (OMN-18062).
    """

    latest: dict[str, CheckRunState] = {}
    for raw in drop_superseded_skips(check_runs):
        name = str(raw.get("name") or "")
        if not name:
            continue
        conclusion = raw.get("conclusion")
        try:
            run_id = int(str(raw.get("id") or 0))
        except (TypeError, ValueError):
            run_id = 0
        completed_at = raw.get("completed_at")
        current = CheckRunState(
            name=name,
            status=str(raw.get("status") or ""),
            conclusion=None if conclusion is None else str(conclusion),
            started_at=str(raw.get("started_at") or ""),
            id=run_id,
            completed_at=None if completed_at is None else str(completed_at),
            workflow_run_id=check_run_workflow_run_id(raw),
        )
        prev = latest.get(name)
        if prev is None or _resolution_key(current) > _resolution_key(prev):
            latest[name] = current
    return latest


def _parse_timestamp(raw: str | None) -> datetime | None:
    """Parse a GitHub ISO-8601 ``Z`` timestamp, or ``None`` if unreadable."""

    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


# OMN-16084: set by :func:`main` from the verdict of this run's OWN jobs (layers
# 1-3) and read by :func:`_within`. While those jobs are still running, the
# supersession windows below are measured by the jobs' state, not by the wall
# clock: a replacement producer queues behind the same slow runners the run's own
# jobs are waiting on, so the closing of a window says nothing about whether the
# replacement is coming. Only the UPPER bound lifts; the lower bound (a completion
# time in the future of the poller's clock) still fails now. It is False unless
# main() proves the own jobs PENDING, so every other caller reads the strict
# clock. The poller's deadline (DEADLINE_MINUTES in ci.yml) still ends the wait,
# and once the own jobs settle the windows read the wall clock again.
OWN_JOBS_PENDING: bool = False


def _within(state: CheckRunState, now: datetime | None, grace_s: int) -> bool:
    """True when ``state`` concluded within ``grace_s`` either side of ``now``.

    The symmetric bound is not sloppiness. A ``completed_at`` slightly in the
    future is ordinary clock skew between GitHub and the runner and must stay
    provisional; a ``completed_at`` further in the future than the window is a
    clock so wrong the row cannot be reasoned about, and fails now rather than
    waiting forever on it.
    """

    completed = _parse_timestamp(state.completed_at)
    if now is None or completed is None:
        return False
    delta = (now - completed).total_seconds()
    return -grace_s <= delta and (OWN_JOBS_PENDING or delta <= grace_s)


def cancellation_is_provisional(state: CheckRunState, now: datetime | None) -> bool:
    """True while a ``cancelled`` L4 row is still awaiting its replacement.

    OMN-18355. See :data:`CANCELLED_SUPERSESSION_GRACE_S` for the mechanism.
    """

    if state.conclusion != "cancelled":
        return False
    return _within(state, now, CANCELLED_SUPERSESSION_GRACE_S)


def supersedable_verdict_is_provisional(
    state: CheckRunState, now: datetime | None
) -> bool:
    """True while a supersedable L4 row is inside its re-run window.

    OMN-17864. See :data:`SUPERSEDABLE_CONCLUSIONS` for which conclusions
    qualify and why, and :data:`EXTERNAL_FAILURE_SUPERSESSION_GRACE_S` for the
    measurement behind the window.
    """

    if state.conclusion not in SUPERSEDABLE_CONCLUSIONS:
        return False
    return _within(state, now, EXTERNAL_FAILURE_SUPERSESSION_GRACE_S)


def verdict_is_provisional(state: CheckRunState, now: datetime | None) -> bool:
    """True when this row is a verdict an automatic replacement is due to replace.

    The union of the two windows, and the single place the poller's "keep
    waiting" decision is made, so the two cannot drift apart.

    FAIL-CLOSED IN EVERY UNCERTAIN CASE:

    * ``now is None`` (no clock supplied) -> not provisional -> fails now, so a
      caller that forgets the time enforces the OLD, stricter behaviour.
    * an absent or unparseable ``completed_at`` -> not provisional -> fails now.
    * a row older than its window -> not provisional -> fails now.
    * a ``completed_at`` further in the FUTURE than its window -> fails now.
    * a conclusion in neither graced set -> fails now.

    And the poller's own deadline still converts a sustained PENDING into
    FAILURE, so nothing here can make a required context green or absent.
    """

    return cancellation_is_provisional(state, now) or (
        supersedable_verdict_is_provisional(state, now)
    )


# OMN-18963: pinned producer triggers, checked against workflow YAML in CI.
# Branch filters matter: a main-only producer cannot mint on a dev push.
# The merge-group bridge keeps the existing queue policy; it is not a push
# producer. Admission events retain their current asserted set below.
# The table is data in ci_summary_external_producers.json beside this script
# (OMN-20304: the baselined gate file only shrinks); CI restores both files.
@dataclass(frozen=True)
class ExternalContextProducer:
    workflow: str
    events: tuple[str, ...]
    push_branches: tuple[str, ...]


EXTERNAL_CONTEXT_PRODUCERS_FILE = Path(__file__).with_name(
    "ci_summary_external_producers.json"
)
EXTERNAL_CONTEXT_PRODUCERS: dict[str, ExternalContextProducer] = {
    context: ExternalContextProducer(
        row["workflow"], tuple(row["events"]), tuple(row["push_branches"])
    )
    for context, row in json.loads(
        EXTERNAL_CONTEXT_PRODUCERS_FILE.read_text(encoding="utf-8")
    ).items()
}


MERGE_ADMISSION_EVENTS: frozenset[str] = frozenset({"pull_request", "merge_group"})
_KNOWN_NON_ADMISSION_EVENTS: frozenset[str] = frozenset(
    {"push", "schedule", "workflow_dispatch"}
)


def external_layer_applies(event: str | None) -> bool:
    """Whether the event has asserted contexts; absent/unknown is strict."""

    return bool(expected_external_contexts(event))


def expected_external_contexts(
    event: str | None, *, ref_name: str | None = None
) -> tuple[str, ...]:
    """Resolve mintable contexts without changing PR or queue admission.

    Producer event and push-branch declarations are pinned above and verified
    against their workflow files. Missing event or branch information retains
    the stricter set. A producer trigger is necessary for minting, never proof
    of a successful check: each applicable context must still be observed.
    """

    if event == "merge_group":
        # The existing repo-evidence caller cannot produce queue evidence.
        return tuple(
            context
            for context in EXPECTED_EXTERNAL_CONTEXTS
            if context != "repo-evidence / dod-verify"
        )
    if event not in _KNOWN_NON_ADMISSION_EVENTS:
        return EXPECTED_EXTERNAL_CONTEXTS

    applicable: list[str] = []
    for context in EXPECTED_EXTERNAL_CONTEXTS:
        producer = EXTERNAL_CONTEXT_PRODUCERS[context]
        if event not in producer.events:
            continue
        if (
            event == "push"
            and ref_name
            and producer.push_branches
            and not any(
                fnmatchcase(ref_name, pattern) for pattern in producer.push_branches
            )
        ):
            continue
        applicable.append(context)
    return tuple(applicable)


# Return ``(exit_code, human_report)`` for the L4 external-context layer.
#
# ``check_runs is None`` means the ``commits/{sha}/check-runs`` fetch itself
# failed — every expected context is treated as unobserved (PENDING), never
# as a blind pass.
#
# OMN-17864 / OMN-18355: a non-success row still inside its re-run window
# (:func:`verdict_is_provisional`) is PENDING rather than a failure — a
# replacement is demonstrably due and the poller should look again. Nothing
# here can make such a row SUCCEED: it stays out of the success path, it is
# re-read on the next poll, and it fails as soon as its window closes.
#
# ``now`` is the observation time those windows are measured against.
# Omitting it is the strict, pre-OMN-17864 reading: every non-success row
# fails on the poll that observes it.
#
def evaluate_external(
    check_runs: list[dict[str, object]] | None,
    *,
    actor: str | None = None,
    expected: tuple[str, ...] = EXPECTED_EXTERNAL_CONTEXTS,
    actor_conditional: dict[str, frozenset[str]] = ACTOR_CONDITIONAL_CONTEXTS,
    now: datetime | None = None,
    head_workflow_runs: list[dict[str, object]] | None = None,
    own_run_ids: frozenset[int] = frozenset(),
) -> tuple[int, str]:
    """Return ``(exit_code, human_report)`` for the L4 external-context layer."""

    if check_runs is None:
        lines = [
            "External contexts verdict: PENDING",
            "  check-runs fetch failed or not yet attempted; "
            f"{len(expected)} expected external contexts unobserved.",
        ]
        return EXIT_PENDING, "\n".join(lines)

    latest = dedup_latest_check_runs(check_runs)
    failures: list[str] = []
    missing: list[str] = []
    provisional: list[str] = []

    for name in expected:
        st = latest.get(name)
        if st is None:
            allowed_actors = actor_conditional.get(name)
            if (
                allowed_actors is not None
                and actor is not None
                and actor in allowed_actors
            ):
                continue  # legitimately absent for this actor — not a gap.
            missing.append(name)
            continue
        if st.status != "completed":
            missing.append(name)
            continue
        if st.conclusion in EXTERNAL_GOOD_CONCLUSIONS:
            continue
        if verdict_is_provisional(st, now) or replacement_run_in_flight(
            st, head_workflow_runs, own_run_ids=own_run_ids
        ):
            missing.append(name)
            provisional.append(name)
        else:
            failures.append(name)

    lines = [f"External contexts asserted: {len(expected)}"]
    if failures:
        lines.append(f"  external-context failures: {', '.join(sorted(failures))}")
    if missing:
        lines.append(
            f"  external-context missing/pending: {', '.join(sorted(missing))}"
        )
    if provisional:
        # Distinct from the line above on purpose: "pending because a red is
        # about to be replaced by an automatic re-run" and "pending because
        # nothing has started" are different diagnoses of a wedged PR, and one
        # line reads the same for both.
        lines.append(
            "  external contexts awaiting an automatic replacement (cancelled, "
            "or failed or skipped inside the re-run window, or their workflow is "
            "running again on this head): " + ", ".join(sorted(provisional))
        )

    if failures:
        return EXIT_FAILURE, "\n".join(lines)
    if missing:
        return EXIT_PENDING, "\n".join(lines)
    lines.append("  all external contexts present + success.")
    return EXIT_SUCCESS, "\n".join(lines)


def _parse_exclusion_date(raw: object) -> date | None:
    """Parse a ``YYYY-MM-DD`` exclusion date, or ``None`` if unreadable."""

    if not isinstance(raw, str) or not _SWEEP_DATE_RE.fullmatch(raw.strip()):
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def validate_sweep_exclusions(
    exclusions: Mapping[str, object],
) -> list[str]:
    """Refusal reasons for malformed sweep exclusion entries.

    A non-empty return FAILS the gate. That is the point: an exclusion nobody
    could have reviewed is worse than no exclusion, because it reads as a
    considered decision. The four fields are checked for PRESENCE and SHAPE
    only — no check here can tell whether a reason is a good one.

    Expiry is deliberately NOT a finding. An entry past its date is not
    malformed, it is spent: :func:`active_sweep_exclusions` drops it and the
    name is swept again, so the gate RE-ARMS rather than breaking. The repo's
    own suite pins the shipped entries against a fixed observation time.
    """

    findings: list[str] = []
    for name, entry in sorted(exclusions.items()):
        if not isinstance(entry, SweepExclusion):
            findings.append(f"{name}: not a SweepExclusion instance")
            continue
        findings.extend(_validate_exclusion_fields(name, entry))
    return findings


def _validate_exclusion_fields(name: str, entry: SweepExclusion) -> list[str]:
    """Validate the reason, owner and bounded expiry of a sweep exclusion."""

    findings: list[str] = []
    if not isinstance(entry.reason, str) or not entry.reason.strip():
        findings.append(f"{name}: reason is empty")
    ticket = entry.ticket if isinstance(entry.ticket, str) else ""
    if not _SWEEP_TICKET_RE.fullmatch(ticket.strip()):
        findings.append(
            f"{name}: ticket {entry.ticket!r} is not an OMN-<number> reference"
        )
    added = _parse_exclusion_date(entry.added)
    expires = _parse_exclusion_date(entry.expires)
    if added is None:
        findings.append(f"{name}: added {entry.added!r} is not a YYYY-MM-DD date")
    if expires is None:
        findings.append(f"{name}: expires {entry.expires!r} is not a YYYY-MM-DD date")
    if added is None or expires is None:
        return findings
    window, cap = (expires - added).days, SWEEP_EXCLUSION_MAX_DAYS
    if window <= 0:
        findings.append(
            f"{name}: expires {entry.expires} is not after added {entry.added}"
        )
    elif window > cap:
        findings.append(f"{name}: window {window}d exceeds the {cap}d cap")
    return findings


def active_sweep_exclusions(
    exclusions: Mapping[str, object],
    *,
    now: datetime | None,
) -> tuple[frozenset[str], tuple[str, ...]]:
    """Return ``(names still excluding, names whose entry has expired)``.

    An entry excludes on every day STRICTLY BEFORE its ``expires`` date, and
    stops on that date. ``now is None`` excludes NOTHING — a caller with no
    clock cannot judge an expiry, and the fail-closed answer to that is to
    enforce, which is the same rule :func:`cancellation_is_provisional` applies
    to a missing clock.
    """

    if now is None:
        return frozenset(), tuple(sorted(exclusions))
    today = now.date()
    active: set[str] = set()
    expired: list[str] = []
    for name, entry in exclusions.items():
        if not isinstance(entry, SweepExclusion):
            expired.append(name)
            continue
        expires = _parse_exclusion_date(entry.expires)
        spent = expires is None or today >= expires
        if spent or _validate_exclusion_fields(name, entry):
            expired.append(name)
        else:
            active.add(name)
    return frozenset(active), tuple(sorted(expired))


def check_run_event_index(
    workflow_runs: list[dict[str, object]] | None,
) -> dict[int, str]:
    """Index triggering events by Actions run id; an absent index exempts nothing."""

    index: dict[int, str] = {}
    for raw in workflow_runs or []:
        run_id = _run_int(raw, "id")
        event = str(raw.get("event") or "")
        if run_id and event:
            index[run_id] = event
    return index


def resolve_check_run_event(
    raw: dict[str, object], events: dict[int, str]
) -> str | None:
    """Unknown provenance is swept, including App rows and missing run ids."""

    run_id = check_run_workflow_run_id(raw)
    return None if run_id is None else events.get(run_id)


def _sweep_failure_reason(name: str, state: CheckRunState, now: datetime | None) -> str:
    """One refusal line, naming the remedy when the remedy is a re-run.

    Every other conclusion reports as ``<name> (<conclusion>)``. A settled
    cancellation reports its own token plus how long past the grace it is, so
    the line says what to do rather than only what happened.
    """

    if state.conclusion != "cancelled":
        if state.status != "completed":
            return f"{name} ({state.conclusion} while status is {state.status})"
        return f"{name} ({state.conclusion})"
    completed = _parse_timestamp(state.completed_at)
    if completed is None or now is None:
        return (
            f"{name} ({CANCELLED_WITHOUT_REPLACEMENT}: no replacement row on this "
            f"head and no readable completion time; re-run the producer)"
        )
    age_s = int((now - completed).total_seconds())
    return (
        f"{name} ({CANCELLED_WITHOUT_REPLACEMENT}: cancelled {age_s}s ago, past the "
        f"{CANCELLED_SUPERSESSION_GRACE_S}s re-run grace, and no replacement row "
        f"exists on this head; re-running the producer clears it)"
    )


def evaluate_external_sweep(
    check_runs: list[dict[str, object]] | None,
    *,
    expected: tuple[str, ...] = EXPECTED_EXTERNAL_CONTEXTS,
    in_run_names: frozenset[str] = frozenset(),
    own_run_ids: frozenset[int] = frozenset(),
    self_name: str = SELF_JOB_NAME,
    sweep_exclusions: Mapping[str, object] | None = None,
    workflow_runs: list[dict[str, object]] | None = None,
    now: datetime | None = None,
    event: str | None = None,
) -> tuple[int, str]:
    """Return the layer-5 verdict for every external name earlier layers omit.

    OMN-17427: only success passes. Unknown row events are swept; known
    non-PR events are exempt. Missing poller event information stays strict,
    while push, schedule and workflow_dispatch keep their existing L4 policy.
    An unavailable check-runs fetch is unobserved, never an empty success.
    """

    loaded, check_modes, mode_refusals = load_resolved_registry(REGISTRY_FILE)
    notes = json.loads(REGISTRY_FILE.read_bytes()).get("mode_notes", {})
    if event is not None and event != "pull_request":
        # The poller fetches the head's workflow-run index for pull_request
        # only, so a merge_group sweep would judge every queue-commit row with
        # unresolved provenance. An unknown event stays strict. OMN-27674: a
        # declared check's admitted red is still named here.
        named = [
            f"  {notes[n]}: {n}"
            for n, s in dedup_latest_check_runs(check_runs or []).items()
            if s.conclusion in check_modes.get(n, ()) and n in notes
        ]
        head = "External default-deny sweep: not applicable to this event."
        return EXIT_SUCCESS, "\n".join([head, *named])
    sweep_exclusions = loaded if sweep_exclusions is None else sweep_exclusions
    findings = validate_sweep_exclusions(sweep_exclusions)
    active, expired = active_sweep_exclusions(sweep_exclusions, now=now)
    accounted = frozenset(expected) | in_run_names | SOFT_ALLOWLIST | {self_name}
    events = check_run_event_index(workflow_runs)
    # OMN-17427: scope before collapsing so a newer non-PR success cannot
    # hide a PR failure under the same name. Reuse the existing skip policy.
    rows = [
        raw
        for raw in check_runs or []
        if str(raw.get("name") or "") not in accounted
        and check_run_workflow_run_id(raw) not in own_run_ids
        and resolve_check_run_event(raw, events) not in SWEEP_NON_PR_EVENTS
    ]
    # A row a declared-advisory check's mode admits lands in ``excluded`` as
    # "name (conclusion, declared advisory)"; an unreadable registry is a failure.
    failures = [f"CI Summary registry {r}" for r in mode_refusals]
    running: list[str] = []
    swept: list[str] = []
    excluded: list[str] = []
    provisional: list[str] = []
    every_latest = dedup_latest_check_runs(check_runs or [])
    for name, state in sorted(dedup_latest_check_runs(rows).items()):
        if name in active:
            excluded.append(name)
            continue
        swept.append(name)
        if state.status != "completed":
            running.append(name)
        elif state.conclusion in SWEEP_GOOD_CONCLUSIONS:
            continue
        elif state.conclusion in check_modes.get(name, ()):
            excluded.append(
                f"{name} ({state.conclusion}, {notes.get(name, 'declared advisory')})"
            )
        elif (
            tpl := unexpanded_template_replacement(state, every_latest, workflow_runs)
        ) == "replaced":
            excluded.append(f"{name} (cancelled, replaced by expanded jobs)")
        elif (
            tpl == "pending"
            or verdict_is_provisional(state, now)
            or replacement_run_in_flight(state, workflow_runs, own_run_ids=own_run_ids)
        ):
            provisional.append(name)
        else:
            failures.append(_sweep_failure_reason(name, state, now))

    lines = [
        f"  external default-deny sweep: {len(swept)} unregistered context(s) judged"
    ]
    for label, names in (
        ("  external sweep failures (red, and named by NOTHING else): ", failures),
        ("  external sweep exclusions applied: ", excluded),
        ("  external sweep exclusions EXPIRED (no longer excluding): ", expired),
        (
            "  external sweep rows awaiting an automatic replacement "
            "(PENDING, re-polled): ",
            provisional,
        ),
        ("  external sweep rows still running (PENDING, re-polled): ", running),
    ):
        if names:
            lines.append(label + ", ".join(names))
    if findings:
        lines.append(
            "  external sweep exclusion registry REFUSED: " + "; ".join(findings)
        )
    if check_runs is None:
        lines.append(
            "  check-runs fetch failed or not yet attempted; sweep unobserved."
        )
    if failures or findings:
        return EXIT_FAILURE, "\n".join(lines)
    if running or provisional or check_runs is None:
        return EXIT_PENDING, "\n".join(lines)
    return EXIT_SUCCESS, "\n".join(lines)


def _worse(a: int, b: int) -> int:
    """FAILURE beats PENDING beats SUCCESS, regardless of numeric exit value."""

    return max(a, b, key={EXIT_FAILURE: 2, EXIT_PENDING: 1, EXIT_SUCCESS: 0}.get)


def _load_jobs(path: str | None) -> list[dict[str, object]]:
    source = "/dev/stdin" if path in (None, "-") else str(path)
    data = json.loads(Path(source).read_text("utf-8"))
    # Accept either the raw endpoint object ({"jobs": [...]}) or a bare array.
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    if not isinstance(jobs, list):
        raise ValueError("jobs payload must be a list or an object with a 'jobs' array")
    return jobs


def _load_check_runs(path: str | None) -> list[dict[str, object]] | None:
    """Load a ``commits/{sha}/check-runs`` payload. ``None`` means "not fetched"."""

    if path is None:
        return None
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    if not raw.strip():
        return None
    data = json.loads(raw)
    check_runs = data.get("check_runs", []) if isinstance(data, dict) else data
    if not isinstance(check_runs, list):
        raise ValueError(
            "check-runs payload must be a list or an object with a 'check_runs' array"
        )
    return check_runs


def _load_workflow_runs(path: str | None) -> list[dict[str, object]] | None:
    """Load a workflow-runs payload. ``None`` means unavailable (fail-closed)."""

    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    workflow_runs = data.get("workflow_runs", []) if isinstance(data, dict) else data
    if not isinstance(workflow_runs, list):
        return None
    return [run for run in workflow_runs if isinstance(run, dict)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--jobs-file",
        default="-",
        help="Path to the GitHub Actions jobs JSON (default: stdin). Accepts the "
        "raw endpoint object or a bare array of job objects.",
    )
    parser.add_argument(
        "--check-runs-file",
        default=None,
        help="Path to the commits/{sha}/check-runs JSON for the PR head SHA "
        "(L4/L5 external-context layers). Omit to skip external evaluation "
        "(exit code reflects layers 1-3 only) — used by the unit tests and by "
        "any caller not yet wired for L4.",
    )
    parser.add_argument(
        "--actor",
        default=None,
        help="github.actor for the current run, used to resolve "
        "ACTOR_CONDITIONAL_CONTEXTS (a legitimately-absent context for one "
        "specific actor).",
    )
    parser.add_argument(
        "--event",
        default=None,
        help="github.event_name for the current run. The L4 external-context "
        "set on non-admission events includes only producers declaring that "
        "trigger. Omitting it asserts the full layer, fail-closed.",
    )
    parser.add_argument(
        "--ref-name",
        default=None,
        help="github.ref_name; resolves producer branch filters on push. "
        "Omitting it retains every push producer, fail-closed.",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Print the verdict report and exit 0 regardless (diagnostics only).",
    )
    parser.add_argument(
        "--run-attempt",
        type=int,
        default=None,
        help="Evaluate only rows for this GitHub Actions run_attempt.",
    )
    parser.add_argument(
        "--workflow-runs-file",
        default=None,
        help="Path to recent ci.yml workflow runs for own-job cancellation "
        "supersession. Also supplies L5 event provenance when no head "
        "workflow-runs file is supplied.",
    )
    parser.add_argument(
        "--current-run-id",
        type=int,
        default=0,
        help="github.run_id for own-job cancellation supersession.",
    )
    parser.add_argument(
        "--head-workflow-runs-file",
        default=None,
        help="Path to actions/runs?head_sha=<PR head> JSON for external "
        "replacement holds and L5 event provenance (OMN-17427). "
        "Missing/unreadable holds nothing and exempts no sweep rows.",
    )
    parser.add_argument("--head-is-fork", action="store_true")
    parser.add_argument(
        "--ready-since",
        default="",
        help="When the pull request was marked ready (OMN-26815); empty on every "
        "other event.",
    )
    parser.add_argument(
        "--pr-number",
        type=int,
        default=0,
        help="github.event.pull_request.number for own-job cancellation supersession.",
    )
    args = parser.parse_args(argv)

    jobs = _load_jobs(args.jobs_file)
    observation_time = datetime.now(UTC)
    workflow_runs = _load_workflow_runs(args.workflow_runs_file)
    superseded_by_newer_run = (
        args.event == "pull_request"
        and has_newer_pull_request_run(
            workflow_runs, current_run_id=args.current_run_id, pr_number=args.pr_number
        )
    )
    code, report = evaluate(
        jobs,
        run_attempt=args.run_attempt,
        now=observation_time,
        superseded_by_newer_run=superseded_by_newer_run,
        event=args.event,
        ref_name=args.ref_name,
        head_is_fork=args.head_is_fork,
    )
    print(report)
    global OWN_JOBS_PENDING
    OWN_JOBS_PENDING = code == EXIT_PENDING

    if args.check_runs_file is not None:
        check_runs = _load_check_runs(args.check_runs_file)
        if check_runs is not None:
            check_runs = drop_draft_era_rows(check_runs, args.ready_since)
        # The observation time the OMN-17864 / OMN-18355 windows are measured
        # against. It is the process's own wall clock and has NO CLI surface --
        # deliberately, because a caller-assertable time would let a long-dead
        # red be held provisional indefinitely, which is the one way these
        # windows could become a bypass.
        #
        # OMITTING IT SILENTLY DISABLES BOTH. `verdict_is_provisional` returns
        # False on `now is None` by design -- fail-closed, so a forgetful
        # caller enforces the old strict reading rather than waiting. That is
        # the right default and a terrible silent outcome: the first port of
        # this change into a sibling repository changed the gate module and not
        # its poller, and the gate shipped completely inert with every unit
        # test green.
        head_workflow_runs = _load_workflow_runs(args.head_workflow_runs_file)
        # OMN-17427: the full head index owns event scoping in production.
        # A caller supplying only the workflow-runs file can still resolve
        # provenance; an explicitly unavailable head index exempts nothing.
        # OMN-27895: the same set is the runs the gate is part of, which are
        # never the replacement in flight.
        own_run_ids = {
            run_id
            for raw in jobs
            if (run_id := _run_int(raw, "run_id") or check_run_workflow_run_id(raw))
        }
        if args.current_run_id:
            own_run_ids.add(args.current_run_id)
        ext_code, ext_report = evaluate_external(
            check_runs,
            expected=expected_external_contexts(args.event, ref_name=args.ref_name),
            actor=args.actor,
            now=observation_time,
            head_workflow_runs=head_workflow_runs,
            own_run_ids=frozenset(own_run_ids),
        )
        print(ext_report)
        code = _worse(code, ext_code)
        sweep_code, sweep_report = evaluate_external_sweep(
            check_runs,
            expected=expected_external_contexts(args.event, ref_name=args.ref_name),
            in_run_names=frozenset(dedup_latest(jobs, run_attempt=args.run_attempt)),
            own_run_ids=frozenset(own_run_ids),
            workflow_runs=head_workflow_runs,
            now=observation_time,
            event=args.event,
        )
        print(sweep_report)
        code = _worse(code, sweep_code)

    if args.report_only:
        return EXIT_SUCCESS
    return code


if __name__ == "__main__":
    raise SystemExit(main())
