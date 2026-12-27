# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab's fact sources for piece 11 (OMN-22958): merges from the clone, receipts from the lane-health
projection, the probe from the runtime's health answer and its recorded build commit, the running dev build, its
infra commit and its serving answer from the dev namespace and the image's labels (OMN-27834, OMN-28342).

Each source returns what it read and, when it could not read, the reason: a source that cannot be read is
never an empty list. The receipt source reads the projection's one row per lane, which holds the lane's newest
receipt only; an older merge's receipt is not on that row.
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.lab_dev_build_decision import LabDevBuildError
from omnimarket.handlers.lab_dev_build_reads import (
    HttpImageTagSource,
    ProtocolRegistryReader,
    make_fetch,
)
from omnimarket.handlers.lab_rollout_decision import parse_build_tag
from omnimarket.models.model_dev_deploy_reading import (
    ModelDeployAgentFacts,
    ModelDeployAgentRule,
    ModelDeploySource,
    ModelLabPassReceiptFact,
    ModelLineageFact,
    ModelRuntimeMerge,
    ModelRuntimeProbeFact,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.models.model_dev_deploy_reading_run import (
    ModelDevDeployFacts,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
    ModelDeployAgentSettings,
    ModelDevDeployReadingOverlay,
    ModelMergeSettings,
    ModelProbeSettings,
    ModelReceiptSettings,
)

Runner = Callable[
    [Sequence[str], bytes | None, int], "subprocess.CompletedProcess[bytes]"
]
Fetch = Callable[[str, int], str]
RegistryFactory = Callable[[str, int], ProtocolRegistryReader]
_START = "\x01"
#: The label the lab dev build writes on a runtime image: the base it was laid on.
LABEL_RUNTIME_BASE = "com.omninode.dev_build.runtime_base"
#: An infra runtime base is tagged ``<stamp>-<the omnibase_infra commit>``.
_INFRA_BASE = re.compile(r"(?:^|/)infra-runtime-base:\d{8}T\d{6}Z-([0-9a-f]{40})$")


def http_registry(base_url: str, timeout: int) -> ProtocolRegistryReader:
    return HttpImageTagSource(base_url, make_fetch(timeout))


def split_image(image: str) -> tuple[str, str, str]:
    """``<registry>/<repository>:<tag>`` or ``@<digest>`` into (registry, repository, tag or digest)."""
    registry, _, rest = image.partition("/")
    repository, _, ref = rest.partition("@") if "@" in rest else rest.rpartition(":")
    if not (registry and repository and ref):
        raise ValueError("the image reference names no registry, repository and tag")
    return registry, repository, ref


def registry_address(settings: ModelDeployAgentSettings, registry: str) -> str:
    """Where the registry answers: the setting, else the host's mirror of it, else its own name over HTTP."""
    if settings.registry_url:
        return settings.registry_url
    path = Path(settings.registry_mirrors_path)
    if path.is_file():
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            return str(document["mirrors"][registry]["endpoint"][0])
        except (yaml.YAMLError, KeyError, IndexError, TypeError):
            pass
    return f"http://{registry}"


def run_process(
    argv: Sequence[str], stdin: bytes | None, timeout: int
) -> subprocess.CompletedProcess[bytes]:
    """The one subprocess boundary of these sources; tests replace it."""
    return subprocess.run(
        list(argv), input=stdin, capture_output=True, timeout=timeout, check=False
    )


def http_get(url: str, timeout: int) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        body: bytes = response.read()
    return body.decode("utf-8")


def glob_regex(glob: str) -> re.Pattern[str]:
    """``**`` crosses directories, ``*`` and ``?`` stay inside one."""
    out = []
    index = 0
    while index < len(glob):
        if glob.startswith("**", index):
            out.append(".*")
            index += 2
        elif glob[index] == "*":
            out.append("[^/]*")
            index += 1
        elif glob[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(glob[index]))
            index += 1
    return re.compile("".join(out))


def _walk(document: Any, path: Sequence[str]) -> Any:
    node = document
    for key in path:
        if not isinstance(node, Mapping) or key not in node:
            raise KeyError(".".join(path))
        node = node[key]
    return node


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def _parse_git_log(
    text: str, patterns: tuple[re.Pattern[str], ...]
) -> list[tuple[str, datetime, bool]]:
    """Parse the ``--format=\x01%H\t%cI`` log into (sha, committer time, runtime-affecting)."""
    out: list[tuple[str, datetime, bool]] = []
    for chunk in text.split(_START)[1:]:
        head, *files = chunk.split("\n")
        sha, stamp = head.split("\t")
        out.append(
            (
                sha,
                _utc(stamp),
                any(p.fullmatch(f) for f in files if f for p in patterns),
            )
        )
    return out


class GitRuntimeMergeSource:
    """First-parent commits of the ref inside the lookback, each marked runtime-affecting by its changed files."""

    def __init__(
        self,
        settings: ModelMergeSettings,
        environ: Mapping[str, str],
        run: Runner = run_process,
    ) -> None:
        self._settings = settings
        self._environ = environ
        self._run = run
        self._patterns = tuple(glob_regex(g) for g in settings.runtime_path_globs)

    def read(self, now: datetime) -> tuple[tuple[ModelRuntimeMerge, ...], str | None]:
        settings = self._settings
        clone = self._environ.get(settings.clone_path_env, "").strip()
        if not clone:
            return (), f"{settings.clone_path_env} is not set"
        since = (now - timedelta(seconds=settings.lookback_seconds)).isoformat()
        try:
            done = self._run(
                [
                    "git",
                    "-C",
                    str(Path(clone)),
                    "log",
                    "--first-parent",
                    "-m",
                    "--name-only",
                    f"--since={since}",
                    f"--format={_START}%H%x09%cI",
                    settings.ref,
                    "--",
                ],
                None,
                settings.git_timeout_seconds,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return (), f"git log failed: {type(exc).__name__}"
        if done.returncode:
            return (), f"git log exited {done.returncode}"
        try:
            parsed = _parse_git_log(done.stdout.decode(), self._patterns)
        except (ValueError, ValidationError) as exc:
            return (), f"git log output unreadable: {type(exc).__name__}"
        return (
            tuple(
                ModelRuntimeMerge(sha=sha, merged_at=stamp, runtime_affecting=affecting)
                for sha, stamp, affecting in parsed
            ),
            None,
        )


class GitLineageSource:
    """The clone's reading of ancestry between two exact shas, and the runtime-affecting commits between them."""

    def __init__(
        self,
        settings: ModelMergeSettings,
        environ: Mapping[str, str],
        run: Runner = run_process,
    ) -> None:
        self._settings = settings
        self._environ = environ
        self._run = run
        self._patterns = tuple(glob_regex(g) for g in settings.runtime_path_globs)

    def _clone(self) -> str:
        return self._environ.get(self._settings.clone_path_env, "").strip()

    def pair(self, base_sha: str, head_sha: str) -> ModelLineageFact:
        settings = self._settings
        clone = self._clone()
        if not clone:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"{settings.clone_path_env} is not set",
            )
        try:
            done = self._run(
                [
                    "git",
                    "-C",
                    str(Path(clone)),
                    "merge-base",
                    "--is-ancestor",
                    base_sha,
                    head_sha,
                ],
                None,
                settings.git_timeout_seconds,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"git merge-base failed: {type(exc).__name__}",
            )
        if done.returncode not in (0, 1):
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"git merge-base exited {done.returncode}",
            )
        if done.returncode == 1:
            return ModelLineageFact(
                base_sha=base_sha, head_sha=head_sha, relation="not-ancestor"
            )
        try:
            count = self._run(
                [
                    "git",
                    "-C",
                    str(Path(clone)),
                    "rev-list",
                    "--first-parent",
                    "--count",
                    f"{base_sha}..{head_sha}",
                ],
                None,
                settings.git_timeout_seconds,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"git rev-list failed: {type(exc).__name__}",
            )
        if count.returncode:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"git rev-list exited {count.returncode}",
            )
        try:
            commits_between = int(count.stdout.decode().strip())
        except ValueError:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason="git rev-list count is not an integer",
            )
        return ModelLineageFact(
            base_sha=base_sha,
            head_sha=head_sha,
            relation="ancestor",
            commits_between=commits_between,
        )

    def pair_with_runtime(self, base_sha: str, head_sha: str) -> ModelLineageFact:
        fact = self.pair(base_sha, head_sha)
        if fact.relation != "ancestor":
            return fact
        settings = self._settings
        clone = self._clone()
        try:
            done = self._run(
                [
                    "git",
                    "-C",
                    str(Path(clone)),
                    "log",
                    "--first-parent",
                    "-m",
                    "--name-only",
                    f"--format={_START}%H%x09%cI",
                    f"{base_sha}..{head_sha}",
                    "--",
                ],
                None,
                settings.git_timeout_seconds,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"git log failed: {type(exc).__name__}",
            )
        if done.returncode:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"git log exited {done.returncode}",
            )
        try:
            parsed = _parse_git_log(done.stdout.decode(), self._patterns)
        except (ValueError, ValidationError) as exc:
            return ModelLineageFact(
                base_sha=base_sha,
                head_sha=head_sha,
                relation="unread",
                unread_reason=f"git log output unreadable: {type(exc).__name__}",
            )
        return ModelLineageFact(
            base_sha=base_sha,
            head_sha=head_sha,
            relation="ancestor",
            commits_between=fact.commits_between,
            runtime_affecting_between=tuple(
                sha for sha, _, affecting in parsed if affecting
            ),
        )


class LaneHealthReceiptSource:
    """The lane's newest lab pass receipt from the lab runtime's lane-health projection."""

    def __init__(
        self, settings: ModelReceiptSettings, lane: str, fetch: Fetch = http_get
    ) -> None:
        self._settings = settings
        self._lane = lane
        self._fetch = fetch

    def read(self) -> tuple[tuple[ModelLabPassReceiptFact, ...], str | None]:
        try:
            rows = json.loads(
                self._fetch(
                    self._settings.projection_url, self._settings.timeout_seconds
                )
            )["rows"]
            found: list[ModelLabPassReceiptFact] = []
            for row in rows:
                if row.get("lane") != self._lane or not row.get("receipt_sha"):
                    continue
                found.append(
                    ModelLabPassReceiptFact(
                        sha=row["receipt_sha"],
                        lane=self._lane,
                        result=row["receipt_result"],
                        finished_at=_utc(row["receipt_observed_at"]),
                    )
                )
        except ValidationError:
            return (
                (),
                "lane-health receipt row is not a PASS or FAIL receipt for an exact sha",
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return (), f"lane-health projection unreadable: {type(exc).__name__}"
        return tuple(found), None


class RuntimeProbeSource:
    """One functional probe: the runtime answers its health and names the commit its build was made from."""

    def __init__(
        self,
        settings: ModelProbeSettings,
        environ: Mapping[str, str],
        fetch: Fetch = http_get,
        run: Runner = run_process,
    ) -> None:
        self._settings = settings
        self._environ = environ
        self._fetch = fetch
        self._run = run

    def build_record(self) -> dict[str, Any]:
        s = self._settings
        host = self._environ.get(s.ssh_host_env, "").strip()
        if not host:
            raise ValueError(f"{s.ssh_host_env} is not set")
        script = "\n".join(
            [
                "set -eu",
                "RT=$(docker ps --filter "
                f"label=com.docker.compose.project={s.compose_project} --filter "
                f"label=com.docker.compose.service={s.provenance_service} "
                "--filter status=running --format '{{.Names}}' | head -1)",
                '[ -n "$RT" ]',
                f'docker exec -i "$RT" cat {s.provenance_path}',
            ]
        )
        done = self._run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=10",
                "--",
                host,
                "bash -s",
            ],
            script.encode(),
            s.timeout_seconds,
        )
        if done.returncode:
            raise ValueError(f"the runtime host read exited {done.returncode}")
        document = json.loads(done.stdout)
        if not isinstance(document, dict):
            raise ValueError("the provenance file is not an object")
        return document

    def read(
        self,
        now: datetime,
        expected_sha: str,
    ) -> tuple[tuple[ModelRuntimeProbeFact, ...], str | None]:
        s = self._settings
        try:
            healthy = _walk(
                json.loads(self._fetch(s.health_url, s.timeout_seconds)),
                s.health_ok_path,
            )
            observed = _walk(self.build_record(), s.sha_path)
            if not isinstance(healthy, bool):
                raise ValueError("the health answer's serving flag is not a boolean")
            fact = ModelRuntimeProbeFact(
                probe_id=f"probe-{now.strftime('%Y%m%dT%H%M%SZ')}",
                probed_at=now,
                expected_sha=expected_sha,
                observed_sha=observed if isinstance(observed, str) else None,
                ok=healthy,
            )
        except ValidationError:
            return (
                (),
                "runtime probe unreadable: the recorded build commit is not an exact sha",
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ) as exc:
            return (), f"runtime probe unreadable: {type(exc).__name__}"
        return (fact,), None


class OnexDevDeploySource:
    """The running dev build, read from the dev namespace: the runtime deployment's image and its pods (OMN-27834).

    The running omnibase_infra commit is the one the running image's runtime base label records (OMN-28342); the tag's
    8 hex name another repository and are never read as it. The image asked about is the one a pod of the deployment runs
    under the read tag, by its digest, else the deployment's own. A namespace or label that cannot be read is named with
    its cause and never a pass or a fail. The namespace holds no deploy job, so the rollout that put the tag in place
    stands as the one finished job: ``namespace:<tag>``.
    """

    def __init__(
        self,
        settings: ModelDeployAgentSettings,
        merges: ModelMergeSettings,
        environ: Mapping[str, str],
        run: Runner = run_process,
        registry: RegistryFactory = http_registry,
    ) -> None:
        self._settings = settings
        self._merges = merges
        self._environ = environ
        self._run = run
        self._registry = registry

    def _held(self, commit: str, clone_path_env: str) -> str:
        """The commit as the clone holds it; a commit the clone does not hold is named, never guessed."""
        clone = self._environ.get(clone_path_env, "").strip()
        if not clone:
            raise ValueError(f"{clone_path_env} is not set")
        done = self._run(
            [
                "git",
                "-C",
                str(Path(clone)),
                "rev-parse",
                "--verify",
                "--quiet",
                f"{commit}^{{commit}}",
            ],
            None,
            self._merges.git_timeout_seconds,
        )
        if done.returncode:
            raise ValueError(f"commit {commit} is not in the clone")
        return done.stdout.decode().strip()

    def _get(self, *args: str) -> Any:
        s = self._settings
        if not (s.kubectl_command and s.namespace and s.deployment):
            raise ValueError("the overlay names no namespace reader")
        done = self._run(
            [*s.kubectl_command, "-n", s.namespace, "get", *args, "-o", "json"],
            None,
            s.timeout_seconds,
        )
        if done.returncode:
            raise ValueError(f"kubectl exited {done.returncode}")
        return json.loads(done.stdout)

    def deployment(self) -> tuple[str, str]:
        """The deployment's image and the label selector of its pods."""
        document = self._get("deploy", self._settings.deployment)
        try:
            image = str(document["spec"]["template"]["spec"]["containers"][0]["image"])
            labels = document["spec"]["selector"]["matchLabels"]
            selector = ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ValueError("the deployment names no image and pod selector") from None
        if not (image and selector):
            raise ValueError("the deployment names no image and pod selector")
        return image, selector

    def pods_running(self, image: str, selector: str) -> list[tuple[bool, str]]:
        """(ready, image digest reference or empty) of each live pod of the deployment that runs ``image``."""
        document = self._get("pods", "-l", selector)
        found: list[tuple[bool, str]] = []
        for pod in document["items"]:
            containers = pod["spec"]["containers"]
            if pod["metadata"].get("deletionTimestamp") or (
                containers[0]["image"] != image
            ):
                continue
            status = pod.get("status", {})
            ready = any(
                c.get("type") == "Ready" and c.get("status") == "True"
                for c in status.get("conditions", ())
            )
            name = containers[0].get("name")
            image_id = next(
                (
                    str(c.get("imageID", ""))
                    for c in status.get("containerStatuses", ())
                    if c.get("name") == name
                ),
                "",
            )
            found.append((ready, image_id if "@sha256:" in image_id else ""))
        return found

    def base_commit(self, image: str) -> str:
        """The omnibase_infra commit the image's runtime base label records; an absent or unread label raises."""
        registry, repository, ref = split_image(image)
        address = registry_address(self._settings, registry)
        try:
            labels = self._registry(
                address, self._settings.timeout_seconds
            ).image_labels(repository, ref)
        except (
            LabDevBuildError,
            OSError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
        ) as exc:
            raise ValueError(
                f"the running image's labels are unread ({type(exc).__name__})"
            ) from None
        base = labels.get(LABEL_RUNTIME_BASE, "")
        if not base:
            raise ValueError(f"the running image records no {LABEL_RUNTIME_BASE} label")
        match = _INFRA_BASE.search(base)
        if match is None:
            raise ValueError(
                f"the runtime base label names no omnibase_infra commit: {base}"
            )
        return match.group(1)

    def read_serving(
        self, now: datetime, running_sha: str, tag: str
    ) -> tuple[tuple[ModelRuntimeProbeFact, ...], str | None]:
        """Serving is the Ready condition of a dev runtime pod that runs the read tag; no address is asked."""
        try:
            image, selector = self.deployment()
            if image.rsplit(":", 1)[-1] != tag:
                raise ValueError("the deployment's tag moved during the read")
            pods = self.pods_running(image, selector)
            if not pods:
                raise ValueError(f"no dev runtime pod runs {tag}")
            fact = ModelRuntimeProbeFact(
                probe_id=f"probe-{now.strftime('%Y%m%dT%H%M%SZ')}",
                probed_at=now,
                expected_sha=running_sha,
                observed_sha=running_sha,
                ok=any(ready for ready, _ in pods),
            )
        except subprocess.TimeoutExpired:
            return (), "runtime probe unreadable: timeout"
        except (
            OSError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            subprocess.SubprocessError,
        ) as exc:
            return (), f"runtime probe unreadable: {exc}"
        return (fact,), None

    def read_facts(
        self, provenance_section: str, source_repo: str, clone_path_env: str
    ) -> tuple[ModelDeployAgentFacts | None, str | None]:
        if provenance_section != "build_context":
            return None, (
                f"dev runtime base label names the {self._settings.source_repo} commit only, "
                f"not {source_repo}'s"
            )
        try:
            image, selector = self.deployment()
            tag = image.rsplit(":", 1)[-1]
            parsed = parse_build_tag(tag)
            if parsed is None:
                return None, "dev namespace unreadable: image tag does not parse"
            stamp = parsed[0]
            pods = self.pods_running(image, selector)
            digests = [digest for _, digest in sorted(pods, reverse=True) if digest]
            commit = self.base_commit(digests[0] if digests else image)
            return (
                ModelDeployAgentFacts(
                    running_sha=self._held(commit, clone_path_env),
                    build_time=stamp,
                    in_flight_job_id=None,
                    in_flight_started_at=None,
                    commands_ahead=0,
                    commands_ahead_unread_reason=None,
                    last_job_id=f"namespace:{tag}",
                    last_job_status="success",
                    last_job_completed_at=stamp,
                ),
                None,
            )
        except ValidationError:
            return (
                None,
                "dev namespace unreadable: a fact is not in its declared shape",
            )
        except subprocess.TimeoutExpired:
            return None, "dev namespace unreadable: timeout"
        except (
            OSError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            subprocess.SubprocessError,
        ) as exc:
            return None, f"dev namespace unreadable: {exc}"

    def source(
        self, provenance_section: str, source_repo: str, clone_path_env: str
    ) -> ModelDeploySource:
        facts, reason = self.read_facts(provenance_section, source_repo, clone_path_env)
        return ModelDeploySource(
            rule=ModelDeployAgentRule(
                idle_grace_seconds=self._settings.idle_grace_seconds
            ),
            facts=facts,
            unread_reason=reason,
        )


def read_tag(facts: ModelDeployAgentFacts) -> str:
    """The image tag the namespace read named, as its one finished job records it."""
    return (facts.last_job_id or "").removeprefix("namespace:")


class LabDevDeployFacts:
    """All three sources together. The probe expects the newest runtime-affecting merge past its deadline."""

    def __init__(
        self,
        overlay: ModelDevDeployReadingOverlay,
        environ: Mapping[str, str],
        *,
        run: Runner = run_process,
        fetch: Fetch = http_get,
        registry: RegistryFactory = http_registry,
    ) -> None:
        self._deadline = timedelta(seconds=overlay.thresholds.receipt_deadline_seconds)
        self._merges = GitRuntimeMergeSource(overlay.merges, environ, run)
        self._receipts = LaneHealthReceiptSource(
            overlay.receipts, overlay.thresholds.required_lane, fetch
        )
        self._probe = RuntimeProbeSource(overlay.probe, environ, fetch, run)
        self._lineage = GitLineageSource(overlay.merges, environ, run)
        self._lineage_rule = overlay.lineage
        self._required_lane = overlay.thresholds.required_lane
        self._overlay = overlay
        self._deploy = OnexDevDeploySource(
            overlay.deploy_agent, overlay.merges, environ, run, registry
        )

    def _merges_clone_env(self, source_repo: str) -> str:
        for repo in self._overlay.deploy_agent.merge_repos:
            if repo.source_repo == source_repo:
                return repo.clone_path_env
        return self._overlay.merges.clone_path_env

    def _read_deploy_agent(self, now: datetime) -> ModelDevDeployFacts:
        """The deploy-agent rule's facts: containment of each runtime-affecting merge in the running build, no receipts read."""
        merges, merges_error = self._merges.read(now)
        agent = self._overlay.deploy_agent
        deploy = self._deploy.source(
            agent.provenance_section,
            agent.source_repo,
            self._merges_clone_env(agent.source_repo),
        )
        lineage: list[ModelLineageFact] = []
        probes: tuple[ModelRuntimeProbeFact, ...] = ()
        probes_error: str | None
        if deploy.facts is None:
            probes_error = f"no running sha to expect: {deploy.unread_reason}"
        else:
            probes, probes_error = self._deploy.read_serving(
                now, deploy.facts.running_sha, read_tag(deploy.facts)
            )
            if merges_error is None:
                lineage = [
                    self._lineage.pair(merge.sha, deploy.facts.running_sha)
                    for merge in merges
                    if merge.runtime_affecting
                ]
        return ModelDevDeployFacts(
            merges=merges,
            receipts=(),
            probes=probes,
            lineage=tuple(lineage),
            receipts_unread_reason=merges_error
            and f"merges unreadable ({merges_error})",
            probes_unread_reason=probes_error,
            deploy_source=deploy,
        )

    def read(self, now: datetime) -> ModelDevDeployFacts:
        if self._overlay.source_rule == "deploy_agent":
            return self._read_deploy_agent(now)
        merges, merges_error = self._merges.read(now)
        receipts, receipts_error = self._receipts.read()
        settled = sorted(
            (
                m
                for m in merges
                if m.runtime_affecting and now - m.merged_at > self._deadline
            ),
            key=lambda m: m.merged_at,
        )
        probes: tuple[ModelRuntimeProbeFact, ...] = ()
        probes_error: str | None
        if merges_error is not None:
            probes_error = f"no sha to expect: merges unreadable ({merges_error})"
        elif not settled:
            probes_error = (
                "no settled runtime-affecting merge in the lookback to expect"
            )
        else:
            probes, probes_error = self._probe.read(now, settled[-1].sha)
        lineage: list[ModelLineageFact] = []
        if self._lineage_rule.receipt_covers_descendant and merges_error is None:
            for merge in merges:
                if not merge.runtime_affecting:
                    continue
                for receipt in receipts:
                    if (
                        receipt.lane == self._required_lane
                        and receipt.result == "PASS"
                        and receipt.sha != merge.sha
                    ):
                        lineage.append(self._lineage.pair(merge.sha, receipt.sha))
        if (
            self._lineage_rule.probe_accepts_descendant
            and probes_error is None
            and probes
        ):
            probe = probes[0]
            if (
                probe.observed_sha is not None
                and probe.observed_sha != probe.expected_sha
            ):
                lineage.append(
                    self._lineage.pair_with_runtime(
                        probe.expected_sha, probe.observed_sha
                    )
                )
        return ModelDevDeployFacts(
            merges=merges,
            receipts=receipts,
            probes=probes,
            lineage=tuple(lineage),
            receipts_unread_reason=receipts_error
            or (merges_error and f"merges unreadable ({merges_error})"),
            probes_unread_reason=probes_error,
        )


__all__ = [
    "LABEL_RUNTIME_BASE",
    "GitLineageSource",
    "GitRuntimeMergeSource",
    "LabDevDeployFacts",
    "LaneHealthReceiptSource",
    "OnexDevDeploySource",
    "RuntimeProbeSource",
    "glob_regex",
    "read_tag",
    "registry_address",
    "split_image",
]
