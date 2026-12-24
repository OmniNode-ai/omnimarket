# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One round: refresh the copy, run the existing sweeps, read each claim twice (OMN-28236).

The handler runs only the declared sweep commands and ``git`` on its own copy.
The models are sent text and have no tool. Nothing is pushed, no ticket or pull
request is opened and nobody is messaged: the list is the whole output.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import subprocess
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

import yaml

from omnimarket.nodes.node_ab_inference_effect.models.model_inference_request import (
    ModelInferenceRequest,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.candidates import (
    candidate_key,
    interleave,
    normalize,
    parse_sweep,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.judging import (
    JUDGE_SYSTEM,
    READER_SYSTEM,
    SEVERITIES,
    excerpt,
    judge_prompt,
    last_object,
    reader_prompt,
    verified_evidence,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.list_page import (
    render_page,
)
from omnimarket.nodes.node_code_finding_round_effect.models.model_code_finding_round import (
    ModelCandidate,
    ModelCodeFinding,
    ModelCodeFindingRoundRequested,
    ModelCodeFindingRoundResult,
    ModelFindingModel,
    ModelPlace,
    ModelRoundSettings,
    ModelRoundState,
)
from omnimarket.nodes.node_code_finding_round_effect.protocols.protocol_code_finding_round import (
    ProtocolCodeFindingRoundPorts,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

logger = logging.getLogger(__name__)

_TICKET = re.compile(r"\bOMN-\d+\b")
_TOPIC = re.compile(r"^onex\.[a-z0-9._-]+$")
_MAX_USES = 5
_BRANCH_DAYS = 7
# A Protocol is the container's service key; it is never instantiated here.
PORTS_PROTOCOL: type[Any] = ProtocolCodeFindingRoundPorts


def is_lab_address(url: str) -> bool:
    host = urlparse(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return host.endswith((".local", ".lan")) or host == "localhost"


def in_quiet_window(hour: int, start: int, end: int) -> bool:
    """``start`` inclusive, ``end`` exclusive; the window may cross midnight."""
    if start == end:
        return True
    return start <= hour < end if start < end else hour >= start or hour < end


class HandlerCodeFindingRound:
    """Runs one round for one agent."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _ports(self) -> ProtocolCodeFindingRoundPorts:
        ports: ProtocolCodeFindingRoundPorts = self._container.get_service(
            PORTS_PROTOCOL
        )
        return ports

    async def handle(
        self, request: ModelCodeFindingRoundRequested
    ) -> ModelCodeFindingRoundResult:
        settings = self._ports.settings()
        state_dir = Path(settings.state_dir)
        state_dir.mkdir(parents=True, exist_ok=True)
        state = load_state(state_dir)

        def done(status: str, reason: str) -> ModelCodeFindingRoundResult:
            return ModelCodeFindingRoundResult.model_validate(
                {
                    "correlation_id": request.correlation_id,
                    "agent": settings.agent,
                    "status": status,
                    "reason": reason,
                }
            )

        now = self._ports.now()
        if state.day != now.date().isoformat():
            state.day, state.runs_today = now.date().isoformat(), 0
        limits = settings.limits
        if state.halted:
            return done("halted", "halted after repeated failures; `resume` clears it")
        if not request.ignore_quiet_hours and not in_quiet_window(
            now.hour, limits.quiet_start_hour, limits.quiet_end_hour
        ):
            return done("skipped", "outside the quiet hours")
        if state.runs_today >= limits.max_runs_per_day:
            return done("skipped", "the day's runs are used")
        refusal = self._privacy_refusal(settings)
        if refusal:
            return done("refused", refusal)
        review = [r.name for r in settings.repos if r.review]
        repo = request.repo or review[state.next_repo % len(review)]
        if repo not in review:
            return done("refused", f"{repo} is not a repository this agent reviews")

        state.runs_today += 1
        state.next_repo += 1
        save_state(state_dir, state)  # a round that dies still counts against the day

        topics = self._ports.topics()
        events: list[tuple[str, dict[str, object]]] = []
        try:
            result = await self._round(settings, state, request, repo, events, topics)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            logger.exception("code finding round failed")
            result = done("failed", f"{type(exc).__name__}: {exc}").model_copy(
                update={"repo": repo}
            )

        if result.status == "failed":
            state.consecutive_failures += 1
            events.append((topics["round-failed"], result.model_dump(mode="json")))
            if state.consecutive_failures >= limits.max_consecutive_failures:
                state.halted = True  # one alarm: a halted agent publishes nothing more
                events.append((topics["round-halted"], result.model_dump(mode="json")))
        else:
            state.consecutive_failures = 0
            events.append((topics["round-completed"], result.model_dump(mode="json")))
        save_state(state_dir, state)
        (state_dir / "list.md").write_text(render_page([state]), encoding="utf-8")
        return result.model_copy(
            update={"published": await self._send(settings, state_dir, events)}
        )

    @staticmethod
    def _privacy_refusal(settings: ModelRoundSettings) -> str:
        readers: tuple[ModelFindingModel, ...] = (
            settings.judge,
            settings.second_reader,
        )
        for model in readers:
            if model.locality == "lab" and not is_lab_address(model.base_url):
                return (
                    f"{model.model_id} is declared lab but its address is not a lab one"
                )
        private = sorted(r.name for r in settings.repos if r.visibility == "private")
        cloud = sorted(m.model_id for m in readers if m.locality != "lab")
        if private and cloud:
            return f"private repositories {private} may not go to a cloud model {cloud}"
        return ""

    async def _send(
        self,
        settings: ModelRoundSettings,
        state_dir: Path,
        events: list[tuple[str, dict[str, object]]],
    ) -> str:
        with (state_dir / "outbox.jsonl").open("a", encoding="utf-8") as outbox:
            for topic, payload in events:
                outbox.write(json.dumps({"topic": topic, "payload": payload}) + "\n")
        if settings.bus_lane is None:
            return "outbox"
        try:
            await self._ports.publish(events, settings.bus_lane)
        except Exception as exc:  # the list is kept; the result says it did not go out
            logger.warning("publish failed: %s", exc)
            return f"outbox only, bus publish failed: {type(exc).__name__}: {exc}"
        return f"bus:{settings.bus_lane}"

    def _git(self, cwd: Path, *args: str) -> tuple[int, str, str]:
        return self._ports.run(("git", *args), cwd, {"GIT_TERMINAL_PROMPT": "0"}, 600)

    def _refresh(self, settings: ModelRoundSettings) -> dict[str, str]:
        """Bring the agent's own copy to each declared ref; never writes to the source."""
        commits = {}
        for repo in settings.repos:
            copy = Path(settings.code_root) / repo.name
            copy.mkdir(parents=True, exist_ok=True)
            steps: list[tuple[str, ...]] = []
            if not (copy / ".git").exists():
                steps.append(("init", "--quiet"))
            steps += [
                (
                    "fetch",
                    "--quiet",
                    "--prune",
                    "--no-tags",
                    repo.source,
                    repo.source_refspec,
                ),
                ("checkout", "--quiet", "--force", "--detach", repo.ref),
            ]
            for step in steps:
                code, _, err = self._git(copy, *step)
                if code != 0:
                    raise ValueError(
                        f"git {step[0]} of {repo.name} failed: {err[-300:]}"
                    )
            commits[repo.name] = self._git(copy, "rev-parse", "HEAD")[1].strip()
        return commits

    def _sweeps(
        self, settings: ModelRoundSettings, repo: str
    ) -> tuple[list[ModelCandidate], set[str], list[str]]:
        root = Path(settings.code_root)
        env = {
            "OMNI_HOME": str(root),
            "ONEX_STATE_DIR": str(Path(settings.state_dir) / "sweeps"),
        }
        values = {
            "python": settings.python,
            "code_root": str(root),
            "repo": repo,
            "repo_path": str(root / repo),
        }
        found: list[ModelCandidate] = []
        ran: set[str] = set()
        failed: list[str] = []
        for spec in settings.sweeps:
            argv = [part.format(**values) for part in spec.argv]
            try:
                _, out, _ = self._ports.run(
                    argv, root, env, settings.limits.sweep_timeout_seconds
                )
                claims = parse_sweep(spec.parser, out, repo, root, spec.include_types)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                yaml.YAMLError,
                subprocess.SubprocessError,
            ) as exc:
                logger.warning("sweep %s failed: %s", spec.id, exc)
                failed.append(spec.id)
                continue
            found += claims
            ran.add(spec.id)
        return found, ran, failed

    def _leads(self, settings: ModelRoundSettings, repo: str) -> list[ModelCandidate]:
        copy = Path(settings.code_root) / repo
        found = []
        for lead in settings.leads:
            code, out, err = self._git(
                copy,
                "grep",
                "-n",
                "-I",
                "-E",
                "-e",
                lead.pattern,
                "--",
                *lead.pathspecs,
            )
            if code not in (0, 1):
                raise ValueError(f"lead {lead.id} failed: {err[-300:]}")
            for row in out.splitlines():
                path, line, text = row.split(":", 2)
                found.append(
                    ModelCandidate(
                        repo=repo,
                        check_id=lead.id,
                        symbol=normalize(text)[:200],
                        detail=f"the line reads: {normalize(text)[:200]}",
                        places=(ModelPlace(path=f"{repo}/{path}", line=int(line)),),
                    )
                )
        return found

    def _uses(self, settings: ModelRoundSettings, symbol: str) -> list[ModelPlace]:
        """Other places naming a topic, so both sides of a boundary are on the page."""
        if not _TOPIC.match(symbol):
            return []
        places = []
        for repo in settings.repos:
            _, out, _ = self._git(
                Path(settings.code_root) / repo.name,
                "grep", "-n", "-I", "-F", "-e", symbol, "--", "src", ":!*test*",
            )  # fmt: skip
            for row in out.splitlines()[:_MAX_USES]:
                path, line, _ = row.split(":", 2)
                places.append(ModelPlace(path=f"{repo.name}/{path}", line=int(line)))
        return places[:_MAX_USES]

    def _branches(
        self, settings: ModelRoundSettings, repo: str
    ) -> dict[str, list[str]]:
        """Paths changed by branches committed to lately: an open change that may cover one."""
        copy = Path(settings.code_root) / repo
        _, out, _ = self._git(
            copy,
            "for-each-ref",
            "--format=%(refname:short) %(committerdate:unix)",
            "refs/remotes/origin",
        )
        cutoff = (self._ports.now() - timedelta(days=_BRANCH_DAYS)).timestamp()
        changed: dict[str, list[str]] = {}
        for row in out.splitlines():
            name, _, stamp = row.rpartition(" ")
            if name in {"origin", "origin/dev", "origin/main", "origin/HEAD"}:
                continue
            if not stamp.isdigit() or int(stamp) < cutoff:
                continue
            _, diff, _ = self._git(copy, "diff", "--name-only", f"HEAD...{name}")
            for path in diff.splitlines():
                changed.setdefault(f"{repo}/{path}", []).append(
                    name.removeprefix("origin/")
                )
        return changed

    def _tickets(
        self, settings: ModelRoundSettings, repo: str, path: str, code: str
    ) -> tuple[str, ...]:
        relative = path.split("/", 1)[1]
        _, out, _ = self._git(
            Path(settings.code_root) / repo,
            "grep",
            "-l",
            "-F",
            "-e",
            relative,
            "--",
            "contracts",
        )
        named = {m for row in out.splitlines() for m in _TICKET.findall(row)}
        return tuple(sorted(named | set(_TICKET.findall(code))))[:6]

    async def _ask(
        self,
        settings: ModelRoundSettings,
        model: ModelFindingModel,
        system: str,
        prompt: str,
        correlation_id: str,
        key: str,
    ) -> tuple[str, float, str]:
        answer = await self._ports.ask(
            ModelInferenceRequest(
                model_key=model.model_id,
                endpoint_url=model.base_url,
                model_id=model.model_id,
                protocol="openai_compatible",
                system_prompt=system,
                prompt=prompt,
                correlation_id=correlation_id,
                timeout_seconds=model.timeout_seconds,
            )
        )
        record = {
            "key": key,
            "model": model.model_id,
            "seconds": answer.latency_ms / 1000,
            "error": answer.error,
            "reply": answer.raw_output,
        }
        with (Path(settings.state_dir) / "replies.jsonl").open(
            "a", encoding="utf-8"
        ) as replies:
            replies.write(json.dumps(record) + "\n")
        return answer.raw_output, answer.latency_ms / 1000, answer.error

    async def _round(
        self,
        settings: ModelRoundSettings,
        state: ModelRoundState,
        request: ModelCodeFindingRoundRequested,
        repo: str,
        events: list[tuple[str, dict[str, object]]],
        topics: Mapping[str, str],
    ) -> ModelCodeFindingRoundResult:
        root = Path(settings.code_root)
        commit = self._refresh(settings)[repo]
        swept, ran, failed = self._sweeps(settings, repo)
        leads = self._leads(settings, repo)
        claims: dict[str, ModelCandidate] = {}
        for claim in [*swept, *leads]:
            claims.setdefault(candidate_key(claim), claim)

        closed = self._close(settings, state, repo, commit, ran, set(claims))
        for finding in closed:
            events.append((topics["closed"], finding.model_dump(mode="json")))

        def place_hash(claim: ModelCandidate) -> str:
            return hashlib.sha256(
                excerpt(root, claim.places, 3, 3).encode()
            ).hexdigest()

        unread_claims = [
            (key, claim)
            for key, claim in claims.items()
            if not (key in state.findings and state.findings[key].status != "closed")
            and state.refused.get(key) != place_hash(claim)
            and state.dismissed.get(key) != place_hash(claim)
        ]
        lead_ids = {lead.id for lead in settings.leads}
        by_claim = {id(c): k for k, c in unread_claims}
        ordered = interleave([c for _, c in unread_claims])
        picked: list[ModelCandidate] = []
        leads_picked = 0
        for claim in ordered:
            if claim.check_id in lead_ids:
                if leads_picked >= settings.limits.max_leads:
                    continue
                leads_picked += 1
            picked.append(claim)
        picked = picked[: settings.limits.max_candidates]

        branches = self._branches(settings, repo) if picked else {}
        seconds = 0.0
        judged = added = refused = dismissed = unread = errors = 0
        for claim in picked:
            if seconds >= settings.limits.max_model_seconds:
                break
            # A round stopped from outside keeps what it has already read.
            save_state(Path(settings.state_dir), state)
            key = by_claim[id(claim)]
            places = [*claim.places, *self._uses(settings, claim.symbol)]
            code = excerpt(root, places, 12, 24)
            judged += 1
            text, took, error = await self._ask(
                settings,
                settings.judge,
                JUDGE_SYSTEM,
                judge_prompt(
                    f"{settings.brief}\nToday is {self._ports.now():%Y-%m-%d}.",
                    claim,
                    code,
                ),
                request.correlation_id,
                key,
            )
            seconds += took
            verdict = None if error else last_object(text, "finding")
            if verdict is None:
                errors += bool(error)
                unread += 1
                if errors >= settings.limits.max_model_errors:
                    break
                continue
            if verdict["finding"] is not True:
                state.dismissed[key] = place_hash(claim)
                dismissed += 1
                continue
            evidence = verified_evidence(root, verdict.get("evidence"))
            if len(evidence) < 2:
                state.refused[key] = place_hash(claim)
                state.refused_total += 1
                refused += 1
                continue
            if any(
                f.status == "open"
                and {(e.path, e.line) for e in f.evidence}
                == {(e.path, e.line) for e in evidence}
                for f in state.findings.values()
            ):
                continue
            sentence = normalize(str(verdict.get("sentence", "")))[:400]
            breaks = normalize(str(verdict.get("breaks", "")))[:300]
            # The second reader sees the whole page the first one saw and more
            # around each cited line: a later line often makes a claim false.
            wider = (
                code
                + "\n"
                + excerpt(
                    root,
                    [ModelPlace(path=e.path, line=e.line) for e in evidence],
                    30,
                    40,
                )
            )
            text, took, error = await self._ask(
                settings,
                settings.second_reader,
                READER_SYSTEM,
                reader_prompt(sentence, breaks, evidence, wider),
                request.correlation_id,
                key,
            )
            seconds += took
            answer = None if error else last_object(text, "stands")
            if answer is None:  # unchecked never enters the list; it is read again
                errors += bool(error)
                unread += 1
                if errors >= settings.limits.max_model_errors:
                    break
                continue
            if answer["stands"] is not True:
                state.refused[key] = place_hash(claim)
                state.refused_total += 1
                refused += 1
                continue
            severity = str(verdict.get("severity"))
            first = evidence[0]
            finding = ModelCodeFinding(
                key=key,
                repo=repo,
                commit=commit,
                check_id=claim.check_id,
                agent=settings.agent,
                path=first.path,
                line=first.line,
                sentence=sentence,
                breaks=breaks,
                severity=severity if severity in SEVERITIES else "untidy",
                evidence=tuple(evidence),
                second_reader=(
                    f"{settings.second_reader.model_id}: "
                    f"{normalize(str(answer.get('reason', '')))[:300]}"
                ),
                covered_by_tickets=self._tickets(
                    settings, repo, claim.places[0].path, code
                ),
                covered_by_branches=tuple(branches.get(first.path, []))[:4],
                tracker_searched=False,
                status="open",
                first_seen=self._ports.now().isoformat(timespec="seconds"),
            )
            state.findings[key] = finding
            events.append((topics["recorded"], finding.model_dump(mode="json")))
            added += 1

        reason = ""
        if settings.sweeps and not ran:
            reason = "every sweep failed"
        elif errors and errors >= min(judged, settings.limits.max_model_errors):
            reason = "the model did not answer"
        return ModelCodeFindingRoundResult(
            correlation_id=request.correlation_id,
            agent=settings.agent,
            status="failed" if reason else "completed",
            reason=reason,
            repo=repo,
            commit=commit,
            candidates=len(claims),
            judged=judged,
            added=added,
            refused=refused,
            dismissed=dismissed,
            unread=unread,
            closed=len(closed),
            open_total=sum(f.status == "open" for f in state.findings.values()),
            model_seconds=round(seconds, 1),
            sweeps_failed=tuple(failed),
            refused_total=state.refused_total,
        )

    def _close(
        self,
        settings: ModelRoundSettings,
        state: ModelRoundState,
        repo: str,
        commit: str,
        ran: set[str],
        keys: set[str],
    ) -> list[ModelCodeFinding]:
        """An entry closes when its check ran and no longer raises it."""
        sweep_checks_complete = len(ran) == len(settings.sweeps)
        lead_ids = {lead.id for lead in settings.leads}
        closed = []
        for key, finding in state.findings.items():
            if finding.status != "open" or finding.repo != repo or key in keys:
                continue
            if finding.check_id not in lead_ids and not sweep_checks_complete:
                continue
            updated = finding.model_copy(
                update={"status": "closed", "closed_at_commit": commit}
            )
            state.findings[key] = updated
            closed.append(updated)
        return closed


def load_state(state_dir: Path) -> ModelRoundState:
    path = state_dir / "state.json"
    if not path.is_file():
        return ModelRoundState()
    return ModelRoundState.model_validate_json(path.read_text(encoding="utf-8"))


def save_state(state_dir: Path, state: ModelRoundState) -> None:
    partial = state_dir / "state.json.partial"
    partial.write_text(state.model_dump_json(indent=1), encoding="utf-8")
    partial.replace(state_dir / "state.json")
