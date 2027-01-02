# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing watcher facts node's handler (OMN-23507).

The old landing controller gives a repository ruled out of its scope no facts, so the composed
landing workflow's snapshot step would read no pull request of a repository switched to it. This
handler reads the PR watcher's state (a projection of GitHub; no GitHub read here), keeps the open
pull requests of the repositories the overlay names, and writes them as one tick of landing facts,
the shape the snapshot step's facts source reads. It only reads and records: it never writes to
GitHub and never acts on a pull request.

A state that cannot be read, holds no pr table or an unreadable stamp, or is older than the
overlay's bound ends in the typed failed event, and nothing is written.

A pass that finds no goal rule writes its facts, which hold every pull request, before it
publishes a judgment, so a bus that fails cannot leave an older file that lets one land (OMN-28625).

The two facts sinks stand here: in memory, and AtomicLandingFactsFile, the landing facts file the
snapshot step's LandingFactsFileSource reads, replaced whole (a temporary file in the same directory,
then a rename), so a reader never sees a half-written file.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import yaml

from omnimarket.enums.enum_pr_landing_goal_verdict import EnumPrLandingGoalVerdict
from omnimarket.handlers.declared_write_logins import login_key
from omnimarket.models.goal_scope_admission import ModelGoalCandidate
from omnimarket.models.landing_decision import (
    SHA_PATTERN,
    EnumLandingCi,
    EnumLandingMergeState,
    EnumLandingPrState,
    EnumLandingSuspension,
    ModelLandingBlockerRef,
    ModelLandingFacts,
    ModelLandingLabLineFact,
    ModelLandingPrFacts,
)
from omnimarket.models.model_lab_line_rule import (
    ModelLabLineRule,
)
from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_errors import (
    WatcherFactsSourceError,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_ports import (
    GoalRuleOff,
    InMemoryWatcherFactsPublisher,
    InMemoryWatcherStateSource,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_sources import (
    EVENT_JOURNAL_NAME,
    JsonlEventJournalPublisher,
    WatcherStateFile,
    build_publisher,
    resolve_path,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    EnumWatcherFactsFailureReason,
    EnumWatcherFactsStatus,
    ModelGoalRuleNotLoaded,
    ModelWatcherFactsFailed,
    ModelWatcherFactsRequest,
    ModelWatcherFactsResult,
    ModelWatcherFactsWritten,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts_overlay import (
    EnumWatcherFactsBackend,
    ModelWatcherFactsOverlay,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.protocols.protocol_watcher_facts import (
    ProtocolGoalAdmissionSource,
    ProtocolLandingFactsSink,
    ProtocolWatcherFactsPublisher,
    ProtocolWatcherStateSource,
)

_log = logging.getLogger(__name__)
_GOAL_NOT_LOADED = (
    "goal rule not loaded: neither the rule nor the ticket scope was found"
)
_HEAD_NOT_FULL = "head is not a full commit id: not judged"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_SHA = re.compile(SHA_PATTERN)
_CI = {"GREEN": EnumLandingCi.GREEN, "RED": EnumLandingCi.RED}
_MERGE_STATE = {
    "CLEAN": EnumLandingMergeState.CLEAN,
    "UNSTABLE": EnumLandingMergeState.CLEAN,
    "HAS_HOOKS": EnumLandingMergeState.CLEAN,
    "BEHIND": EnumLandingMergeState.BEHIND,
    "DIRTY": EnumLandingMergeState.CONFLICTING,
    "BLOCKED": EnumLandingMergeState.BLOCKED,
}


def _stamp(value: object) -> datetime:
    try:
        return datetime.strptime(str(value), _STAMP).replace(tzinfo=UTC)
    except ValueError:
        raise WatcherFactsSourceError(f"stamp {value!r} unreadable") from None


def _table(state: object) -> tuple[datetime, Mapping[str, object]]:
    if not isinstance(state, dict) or not isinstance(state.get("prs"), dict):
        raise WatcherFactsSourceError("the watcher state holds no pr table")
    return _stamp(state.get("last_tick")), state["prs"]


_PASSED = frozenset({"success", "skipped", "neutral"})


def _passed_checks(ci: Mapping[str, object]) -> tuple[str, ...]:
    """Names of the head's check-runs whose newest copy passed, from the watcher's run rows."""
    runs = ci.get("runs")
    names = {
        str(row[0])
        for row in (runs if isinstance(runs, list) else [])
        if isinstance(row, list)
        and len(row) > 2
        and row[1] == "completed"
        and row[2] in _PASSED
    }
    return tuple(sorted(names))


_LAB_LINE = re.compile(r"^\s*Lab:(?P<rest>.*)$")
_LAB_HEAD = re.compile(r"\bhead=(?P<sha>[0-9a-f]{40})\b")


def _newest_lab_head(
    texts: Sequence[str], lab_rule: ModelLabLineRule | None
) -> tuple[str | None, bool]:
    """(the head the newest Lab line names, whether it records a pass) over texts ordered oldest first."""
    if lab_rule is None:
        # The older rule lacks the check on the head's own words, so there is no fallback to it.
        raise WatcherFactsSourceError("no lab_rule was handed to the mapping")
    named, passed = None, False
    for text in texts:
        lines = text.splitlines()
        for at, line in enumerate(lines):
            lab = _LAB_LINE.match(line)
            if lab is None:
                continue
            m = _LAB_HEAD.search(lab.group("rest"))
            named = m.group("sha") if m else None
            passed = lab_rule.passes(lab_rule.records(lines, at))
    return named, passed


def _lab_line_fact(
    body: object,
    comments: Sequence[str] | None,
    head: str,
    lab_rule: ModelLabLineRule | None = None,
) -> ModelLandingLabLineFact | None:
    """The newest Lab line as a fact (OMN-26736).

    A line that records no pass, or a failure or unfinished word, names no head (``ModelLabLineRule``), so the head
    it names is held. The watcher state holds the PR body but no comments. With ``comments`` unread (None) the fact is
    given only when the body's Lab line names the head; any other body reading stays unread, because
    a newer comment may name the head. With ``comments`` read, the newest Lab line over body then
    comments is the fact, and no Lab line at all is a fact naming no head.
    """
    texts = [body] if isinstance(body, str) else []
    if comments is None:
        named, passed = _newest_lab_head(texts, lab_rule)
        if named != head:
            return None
        return ModelLandingLabLineFact(named_head=named if passed else None)
    named, passed = _newest_lab_head([*texts, *comments], lab_rule)
    return ModelLandingLabLineFact(named_head=named if passed else None)


_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


def _base_tip(branches: Mapping[str, object], repo: object, base: str) -> str | None:
    """The base branch's head from the same state read as the PR's head; None when unread."""
    row = branches.get(f"{repo}@{base}")
    sha = row.get("sha") if isinstance(row, dict) else None
    return sha if isinstance(sha, str) and _FULL_SHA.match(sha) else None


def _base_has_merge_queue(
    settings: Mapping[str, object], repo: object, base: str
) -> bool:
    """Whether the base's branch rules, as the watcher read them, hold a merge queue (OMN-20497).

    Unread is False: the base is then judged by whether the PR sits in a queue now.
    """
    row = settings.get(str(repo))
    branches = row.get("branches") if isinstance(row, dict) else None
    branch = branches.get(base) if isinstance(branches, dict) else None
    rules = branch.get("rule_types") if isinstance(branch, dict) else None
    return isinstance(rules, list) and "merge_queue" in rules


def _pr_key(facts: Mapping[str, object], overlay: ModelWatcherFactsOverlay) -> str:
    return f"{overlay.owner}/{facts.get('repo')}#{facts.get('number')}"


def _usable_number(number: object) -> bool:
    """A positive integer. True, "7" and 7.0 are not numbers of a pull request."""
    return type(number) is int and number > 0


def _open_prs(
    table: Mapping[str, object], overlay: ModelWatcherFactsOverlay
) -> tuple[
    dict[str, Mapping[str, object]],
    dict[str, Mapping[str, object]],
    tuple[str, ...],
]:
    """The overlay's open entries, sorted out before any of them is keyed (OMN-28625).

    Keyed entries with a full head, keyed entries without one, and the state's names of the
    unusable entries: no usable number, or a bad head on a number another entry holds.
    """
    full: dict[str, Mapping[str, object]] = {}
    headless: list[tuple[str, Mapping[str, object]]] = []
    unusable: list[str] = []
    for name, entry in table.items():
        facts = entry.get("facts") if isinstance(entry, dict) else None
        if not isinstance(facts, dict):
            continue
        if (
            facts.get("repo") not in overlay.repositories
            or facts.get("state") != "OPEN"
        ):
            continue
        head = facts.get("head_sha")
        if not _usable_number(facts.get("number")):
            unusable.append(name)
        elif isinstance(head, str) and _FULL_SHA.fullmatch(head):
            full[_pr_key(facts, overlay)] = facts
        else:
            headless.append((name, facts))
    not_full: dict[str, Mapping[str, object]] = {}
    for name, facts in headless:
        key = _pr_key(facts, overlay)
        if key in full or key in not_full:
            unusable.append(name)
        else:
            not_full[key] = facts
    return full, not_full, tuple(sorted(unusable))


def goal_verdicts(
    state: object,
    overlay: ModelWatcherFactsOverlay,
    source: ProtocolGoalAdmissionSource,
    writers: frozenset[str],
) -> tuple[dict[str, str | None], bool]:
    """What the goal-scope rule answered for each open pull request (OMN-28008).

    The second value is true when no goal rule could be loaded (OMN-28625).

    None is admitted; a string is why it is kept out. An empty map is the rule
    switched off on purpose, which is no answer (OMN-20866).

    A person's pull request and a declared write login's are judged by the one rule, alike.
    A bot under any other login gets no writer treatment: it is never admitted. With neither
    rule nor scope found, every judged pull request is held (OMN-28625). A pull request
    without a full head is never judged and is held.
    """
    _, table = _table(state)
    full, not_full, _ = _open_prs(table, overlay)
    candidates: dict[str, ModelGoalCandidate] = {}
    undeclared: dict[str, str] = {}
    for key, facts in {**full, **not_full}.items():
        author = facts.get("author")
        if facts.get("author_is_bot") and login_key(author) not in writers:
            undeclared[key] = f"bot login {author} is not a declared write login"
        elif key in full:
            candidates[key] = ModelGoalCandidate(
                title=str(facts.get("title") or ""),
                body=str(facts.get("body") or ""),
            )
    request = source.admission_request(candidates)
    if request is None:
        return {}, False
    unjudged = {k: _HEAD_NOT_FULL for k in not_full if k not in undeclared}
    if isinstance(request, ModelGoalRuleNotLoaded):
        _log.error(
            "the goal rule is missing: %s; %d judged pull requests are held",
            _GOAL_NOT_LOADED,
            len(candidates),
        )
        return {
            **dict.fromkeys(candidates, _GOAL_NOT_LOADED),
            **unjudged,
            **undeclared,
        }, True
    verdict = source.admit(request)
    return {
        **dict.fromkeys(candidates),
        **unjudged,
        **undeclared,
        **verdict.not_admitted,
        **verdict.unread,
    }, False


def _goal_judgments(
    state: object,
    overlay: ModelWatcherFactsOverlay,
    verdicts: Mapping[str, str | None],
    correlation_id: UUID,
    at: datetime,
) -> list[ModelPrLandingGoalJudged]:
    """One judgment per judged pull request whose head the state names (OMN-20866)."""
    _, table = _table(state)
    judged: list[ModelPrLandingGoalJudged] = []
    full, _, _ = _open_prs(table, overlay)
    for key, facts in full.items():
        head, number = str(facts.get("head_sha")), facts.get("number")
        if key not in verdicts or not isinstance(number, int):
            continue
        reason = verdicts[key]
        judged.append(
            ModelPrLandingGoalJudged(
                correlation_id=correlation_id,
                repository=key.partition("#")[0],
                pr_number=number,
                head_sha=head,
                verdict=EnumPrLandingGoalVerdict.ADMITTED
                if reason is None
                else EnumPrLandingGoalVerdict.HELD,
                reason=reason or "",
                observed_at=at,
            )
        )
    return judged


def _pr_facts(
    entry: Mapping[str, object],
    overlay: ModelWatcherFactsOverlay,
    required: Mapping[str, Sequence[str]] | None = None,
    lab_comments: Mapping[str, Sequence[str]] | None = None,
    branches: Mapping[str, object] | None = None,
    settings: Mapping[str, object] | None = None,
    lab_rule: ModelLabLineRule | None = None,
    *,
    operator: str,
    writers: frozenset[str] | None,
    stack_tips: Mapping[tuple[str, str, str], list[str]],
) -> ModelLandingPrFacts | None:
    facts = entry.get("facts")
    if not isinstance(facts, dict):
        return None
    repo, head = facts.get("repo"), facts.get("head_sha")
    if repo not in overlay.repositories or facts.get("state") != "OPEN":
        return None
    if not isinstance(head, str) or not _SHA.match(head):
        return None
    ci_raw = entry.get("ci")
    ci = ci_raw if isinstance(ci_raw, dict) and ci_raw.get("sha") == head else {}
    verdict = _CI.get(str(ci.get("verdict")), EnumLandingCi.PENDING)
    runs: list[int] = []
    for row in ci.get("red_facts") or []:
        if isinstance(row, list) and len(row) > 2 and str(row[2]).isdigit():
            run = int(row[2])
            if run not in runs:
                runs.append(run)
    review = entry.get("review")
    merge_raw = review.get("merge_state") if isinstance(review, dict) else None
    merge_state = _MERGE_STATE.get(str(merge_raw), EnumLandingMergeState.UNKNOWN)
    red = verdict is EnumLandingCi.RED
    node_id = facts.get("node_id")
    contexts = None if required is None else required.get(f"{repo}:{facts.get('base')}")
    pr_key = _pr_key(facts, overlay)
    base_ref = str(facts.get("base") or "") or None
    base_sha = None if base_ref is None else _base_tip(branches or {}, repo, base_ref)
    suspensions = (EnumLandingSuspension.DRAFT,) if facts.get("draft") else ()
    if base_sha is None:
        suspensions = (*suspensions, EnumLandingSuspension.BASE_UNREAD)
    # A plain user can have the same name as a writer App. Compare the
    # normalized App name only for a bot or an App-shaped login.
    author = str(facts.get("author") or "").strip().lower()
    key = login_key(author)
    if facts.get("author_is_bot") or key != author:
        own = bool(key and writers and key in writers)
    else:
        own = bool(author and author == operator)
    # Older recorded inputs to the pure mapper predate both identity fields.
    # The live handler always supplies a writer set, including an empty one.
    identity_read = writers is not None or bool(operator) or "author" in facts
    parents = tuple(
        parent
        for parent in stack_tips.get((str(repo), base_ref or "", base_sha or ""), ())
        if parent != pr_key
    )
    return ModelLandingPrFacts(
        pr=pr_key,
        collaborator=identity_read and not own,
        parents=parents,
        open_parents=parents,
        blocker_refs=tuple(
            ModelLandingBlockerRef(ref=parent, state="OPEN", head_sha=base_sha)
            for parent in parents
        ),
        lab_line=_lab_line_fact(
            facts.get("body"),
            None if lab_comments is None else lab_comments.get(pr_key),
            head,
            lab_rule,
        ),
        head_sha=head,
        base_ref=base_ref,
        base_sha=base_sha,
        state=EnumLandingPrState.OPEN,
        ci=verdict,
        red_class=overlay.unclassified_red_class if red else None,
        red_checks=tuple(str(c) for c in ci.get("red") or ()) if red else (),
        cancelled_checks=tuple(str(c) for c in ci.get("cancelled") or ()),
        required_contexts=None if contexts is None else tuple(contexts),
        passed_checks=_passed_checks(ci),
        merge_state=merge_state,
        suspensions=suspensions,
        merge_queue=bool(entry.get("queued"))
        or _base_has_merge_queue(settings or {}, repo, base_ref or ""),
        created_at=_stamp(facts.get("created_at")),
        pr_node_id=str(node_id) if node_id else None,
        failed_run_ids=tuple(runs),
    )


def map_watcher_state(
    state: object,
    overlay: ModelWatcherFactsOverlay,
    required: Mapping[str, Sequence[str]] | None = None,
    lab_comments: Mapping[str, Sequence[str]] | None = None,
    held: Mapping[str, str] | None = None,
    lab_rule: ModelLabLineRule | None = None,
    *,
    writers: frozenset[str] | None = None,
) -> ModelLandingFacts:
    """The watcher state's open pull requests of the overlay's repositories, as one tick of landing facts.

    The tick is the watcher's last_tick in epoch seconds, so the same state gives the same tick.
    ``required`` maps ``repo:base`` to the contexts that base branch requires, as the snapshot
    reader read them from branch protection and rulesets; a base it does not name is unread.
    ``lab_comments`` maps a PR (``owner/repo#n``) to its comment bodies, oldest first, for the
    newest Lab line; a PR it does not name has its comments unread. ``lab_rule`` is the rule that reads that line.
    """
    at, table = _table(state)
    operator = (
        str(state.get("operator") or "").strip().lower()
        if isinstance(state, dict)
        else ""
    )
    raw = state.get("branches") if isinstance(state, dict) else None
    branches = raw if isinstance(raw, dict) else {}
    raw_settings = state.get("settings") if isinstance(state, dict) else None
    settings = raw_settings if isinstance(raw_settings, dict) else {}
    # Index before goal filtering. A draft or held PR can still be the
    # base of another PR. Match the repository, branch and its observed tip.
    stack_tips: dict[tuple[str, str, str], list[str]] = {}
    full, _, _ = _open_prs(table, overlay)
    for key, row in sorted(full.items()):
        if ref := row.get("head_ref"):
            tip = (str(row["repo"]), str(ref), str(row["head_sha"]))
            stack_tips.setdefault(tip, []).append(key)
    prs = [
        pr
        for entry in table.values()
        # Held and unusable entries leave before any facts are built (OMN-28625).
        if isinstance(entry, dict)
        and isinstance(facts := entry.get("facts"), dict)
        and _usable_number(facts.get("number"))
        and _pr_key(facts, overlay) not in (held or {})
        and (
            pr := _pr_facts(
                entry,
                overlay,
                required,
                lab_comments,
                branches,
                settings,
                lab_rule,
                operator=operator,
                writers=writers,
                stack_tips=stack_tips,
            )
        )
        is not None
    ]
    return ModelLandingFacts(
        tick=int(at.timestamp()),
        observed_at=at,
        prs=tuple(sorted(prs, key=lambda p: p.pr)),
    )


_OVERLAY_PATH = (
    Path(__file__).resolve().parents[1] / "watcher_facts.overlay.example.yaml"
)


def default_overlay() -> ModelWatcherFactsOverlay:
    """The node's shipped example overlay: the in-memory default when none is injected."""
    return ModelWatcherFactsOverlay.model_validate(
        yaml.safe_load(_OVERLAY_PATH.read_text(encoding="utf-8"))
    )


class InMemoryLandingFactsSink:
    """Keeps every facts it is given."""

    def __init__(self) -> None:
        self.written: list[ModelLandingFacts] = []

    def write(self, facts: ModelLandingFacts) -> str:
        self.written.append(facts)
        return "memory"

    def standing(self) -> tuple[str, datetime] | None:
        return ("memory", self.written[-1].observed_at) if self.written else None


class AtomicLandingFactsFile:
    """The landing facts file, replaced whole on every write."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def write(self, facts: ModelLandingFacts) -> str:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=self._path.parent, prefix=f".{self._path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(facts.model_dump_json())
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return str(self._path)

    def standing(self) -> tuple[str, datetime] | None:
        try:
            modified = self._path.stat().st_mtime
        except OSError:
            return None
        return str(self._path), datetime.fromtimestamp(modified, tz=UTC)


def build_watcher_facts_ports(
    overlay: ModelWatcherFactsOverlay,
) -> tuple[WatcherStateFile, AtomicLandingFactsFile, ProtocolWatcherFactsPublisher]:
    """The file backend's ports, every path from the overlay."""
    if overlay.backend is not EnumWatcherFactsBackend.FILE:
        raise ValueError("the in-memory backend's ports are injected, not built")
    if not (
        overlay.watcher_state_path and overlay.facts_path and overlay.emission_journal
    ):
        raise ValueError("the file backend needs its overlay fields")
    return (
        WatcherStateFile(resolve_path(overlay.watcher_state_path)),
        AtomicLandingFactsFile(resolve_path(overlay.facts_path)),
        build_publisher(
            overlay,
            JsonlEventJournalPublisher(
                resolve_path(overlay.emission_journal).with_name(EVENT_JOURNAL_NAME)
            ),
        ),
    )


_RULE_OFF = GoalRuleOff()


def utc_now() -> datetime:
    """The default clock of one pass."""
    return datetime.now(UTC)


class HandlerPrLandingWatcherFacts:
    """One pass: read the watcher's state, write the overlay's repositories' landing facts."""

    def __init__(
        self,
        overlay: ModelWatcherFactsOverlay | None = None,
        state_source: ProtocolWatcherStateSource | None = None,
        sink: ProtocolLandingFactsSink | None = None,
        publisher: ProtocolWatcherFactsPublisher | None = None,
        now: Callable[[], datetime] = utc_now,
        required_contexts: Mapping[str, Sequence[str]] | None = None,
        goal_admission: ProtocolGoalAdmissionSource = _RULE_OFF,
        lab_rule: ModelLabLineRule | None = None,
    ) -> None:
        self._goal = goal_admission
        self._lab_rule = lab_rule
        self._required = required_contexts
        self._overlay = default_overlay() if overlay is None else overlay
        self._source = state_source or InMemoryWatcherStateSource({})
        self._sink = sink or InMemoryLandingFactsSink()
        self._publisher = publisher or InMemoryWatcherFactsPublisher()
        self._now = now

    def _fail(
        self,
        request: ModelWatcherFactsRequest,
        reason: EnumWatcherFactsFailureReason,
        detail: str,
    ) -> ModelWatcherFactsResult:
        self._publisher.publish(
            self._overlay.failed_topic,
            ModelWatcherFactsFailed(
                correlation_id=request.correlation_id, reason=reason, detail=detail
            ),
        )
        return ModelWatcherFactsResult(
            status=EnumWatcherFactsStatus.FAILED,
            correlation_id=request.correlation_id,
            failure_reason=reason,
            failure_detail=detail,
        )

    def _write_facts(
        self, state: object, held: Mapping[str, str], writers: frozenset[str]
    ) -> tuple[ModelLandingFacts, str]:
        facts = map_watcher_state(
            state,
            self._overlay,
            self._required,
            held=held,
            lab_rule=self._lab_rule,
            writers=writers,
        )
        return facts, self._sink.write(facts)

    def _standing_file(self) -> str:
        """The facts file an unwritable pass leaves in force, with its age."""
        standing = self._sink.standing()
        if standing is None:
            return "no older facts file could be read"
        path, written_at = standing
        age = int((self._now() - written_at).total_seconds())
        return f"older facts file {path} stands, written {age}s ago"

    def handle(self, request: ModelWatcherFactsRequest) -> ModelWatcherFactsResult:
        try:
            state = self._source.read_state()
            at, _ = _table(state)
        except WatcherFactsSourceError as exc:
            return self._fail(
                request, EnumWatcherFactsFailureReason.STATE_UNREADABLE, str(exc)
            )
        age = (self._now() - at).total_seconds()
        if age > self._overlay.watcher_max_age_seconds:
            return self._fail(
                request,
                EnumWatcherFactsFailureReason.STATE_STALE,
                f"the watcher state is {int(age)}s old, past its bound of "
                f"{self._overlay.watcher_max_age_seconds}s",
            )
        try:
            writers = frozenset(
                key
                for name in self._goal.declared_write_logins()
                if (key := login_key(name))
            )
            verdicts, rule_missing = goal_verdicts(
                state, self._overlay, self._goal, writers
            )
        except WatcherFactsSourceError as exc:
            return self._fail(
                request, EnumWatcherFactsFailureReason.GOAL_UNREADABLE, str(exc)
            )
        held = {key: why for key, why in verdicts.items() if why is not None}
        unusable = _open_prs(_table(state)[1], self._overlay)[2]
        if unusable:
            # Neither the facts file nor the written event can carry these.
            _log.error(
                "%d unusable open watcher entries are neither written nor held: %s",
                len(unusable),
                ", ".join(unusable),
            )
        # OMN-28625: with no rule the facts hold every pull request, so writing them
        # can let nothing land. They go before the bus, which may fail.
        wrote: tuple[ModelLandingFacts, str] | None = None
        unwritable: str | None = None
        if rule_missing:
            try:
                wrote = self._write_facts(state, held, writers)
            except (OSError, WatcherFactsSourceError) as exc:
                unwritable = f"{type(exc).__name__}: {exc}; {self._standing_file()}"
        # OMN-20866: with a rule the judgments go first. One that is not acknowledged
        # ends the pass in the failed event, with no facts file and no written event.
        if self._overlay.goal_judged_topic is not None:
            try:
                for judged in _goal_judgments(
                    state, self._overlay, verdicts, request.correlation_id, at
                ):
                    self._publisher.publish(self._overlay.goal_judged_topic, judged)
            except Exception as exc:  # whatever the bus raises, it did not acknowledge
                # An unwritable facts file is the worse failure and is reported instead.
                if unwritable is None:
                    return self._fail(
                        request,
                        EnumWatcherFactsFailureReason.GOAL_UNPUBLISHED,
                        f"{type(exc).__name__}: {exc}",
                    )
        if unwritable is not None:
            return self._fail(
                request, EnumWatcherFactsFailureReason.FACTS_UNWRITABLE, unwritable
            )
        if wrote is None:
            try:
                wrote = self._write_facts(state, held, writers)
            except (OSError, WatcherFactsSourceError) as exc:
                return self._fail(
                    request,
                    EnumWatcherFactsFailureReason.FACTS_UNWRITABLE,
                    f"{type(exc).__name__}: {exc}",
                )
        facts, where = wrote
        written = ModelWatcherFactsWritten(
            correlation_id=request.correlation_id,
            tick=facts.tick,
            prs=len(facts.prs),
            repositories=self._overlay.repositories,
            facts_path=where,
            goal_held=held,
        )
        self._publisher.publish(self._overlay.written_topic, written)
        return ModelWatcherFactsResult(
            status=EnumWatcherFactsStatus.WRITTEN,
            correlation_id=request.correlation_id,
            written=written,
            facts=facts,
        )


__all__: list[str] = [
    "AtomicLandingFactsFile",
    "HandlerPrLandingWatcherFacts",
    "InMemoryLandingFactsSink",
    "build_watcher_facts_ports",
    "default_overlay",
    "map_watcher_state",
]
