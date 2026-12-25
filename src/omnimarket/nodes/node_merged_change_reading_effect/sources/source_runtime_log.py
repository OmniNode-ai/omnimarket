# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime facts of the merged-change reading, read from the runtime container's log and the units' state.

``parse_runtime_log`` is pure: log text in, loaded nodes, joined consumers, subscribed topics and published results
out, by the patterns the effect's contract declares. ``SourceRuntimeFacts`` fetches the text and unit state over ssh
and names every fact group it could not read, so a reader outage is an unread verdict downstream and never a
not-running one.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime

from omnimarket.models.model_merged_change_reading import (
    ModelMcrLoadedNode,
    ModelMcrPublished,
    ModelMcrRunner,
    ModelMcrRuntimeFacts,
    ModelMcrSubscription,
    ModelMcrTopicSeen,
    ModelMcrUnitRun,
)
from omnimarket.models.model_runtime_host_reads import ModelRuntimeHostReadOverlay
from omnimarket.nodes.node_merged_change_reading_effect.models.model_merged_change_reading_run import (
    ModelMcrKubernetesRead,
    ModelMcrLogLabels,
    ModelMcrUnitHost,
)
from omnimarket.nodes.node_merged_change_reading_effect.sources.source_runtime_kubernetes import (
    read_kubernetes_log,
)

Runner = Callable[
    [Sequence[str], bytes | None, int], "subprocess.CompletedProcess[bytes]"
]


def run_process(
    argv: Sequence[str], stdin: bytes | None, timeout: int
) -> subprocess.CompletedProcess[bytes]:
    """The one subprocess boundary of this reader; tests replace it."""
    return subprocess.run(
        list(argv), input=stdin, capture_output=True, timeout=timeout, check=False
    )


def _stamp(text: str, labels: ModelMcrLogLabels) -> datetime:
    return datetime.strptime(text, labels.time_format).replace(tzinfo=UTC)


def parse_runtime_log(text: str, labels: ModelMcrLogLabels) -> ModelMcrRuntimeFacts:
    """Loaded nodes, joined consumers, held topics and the last output event per topic, from the runtime's log text."""
    loaded_re = re.compile(labels.loaded_pattern)
    joined_re = re.compile(labels.subscribed_pattern)
    subscription_state_re = re.compile(labels.subscription_state_pattern)
    published_re = re.compile(labels.published_pattern)
    health_re = re.compile(labels.health_pattern)
    health = ""
    loaded: dict[str, datetime] = {}
    joined: dict[tuple[str, str], datetime] = {}
    topics_in_subscription: dict[str, datetime] = {}
    published: dict[str, tuple[datetime, int]] = {}
    for line in text.splitlines():
        hit = loaded_re.search(line)
        if hit:
            loaded.setdefault(hit["node"], _stamp(hit["ts"], labels))
            continue
        hit = joined_re.search(line)
        if hit:
            joined[(hit["node"], hit["topic"])] = _stamp(hit["ts"], labels)
            continue
        hit = subscription_state_re.search(line)
        if hit:
            at = _stamp(hit["ts"], labels)
            for topic in re.findall(r"'([^']+)'", hit["topics"]):
                topics_in_subscription[topic] = max(
                    topics_in_subscription.get(topic, at), at
                )
            continue
        hit = health_re.search(line)
        if hit:
            health = hit["status"]
            continue
        hit = published_re.search(line)
        if hit:
            at = _stamp(hit["ts"], labels)
            last, count = published.get(hit["topic"], (at, 0))
            published[hit["topic"]] = (max(last, at), count + 1)
    # A runtime that is booting or degraded has not attached every consumer: what it has not joined or published yet
    # is not a fact. The facts it did show still count; only their absence is unread.
    settled = health == labels.healthy_status
    return ModelMcrRuntimeFacts(
        unread=() if settled else ("subscriptions", "published"),
        loaded_nodes=tuple(
            ModelMcrLoadedNode(node=n, loaded_at=at) for n, at in sorted(loaded.items())
        ),
        subscriptions=tuple(
            ModelMcrSubscription(node=n, topic=t, joined_at=at)
            for (n, t), at in sorted(joined.items())
        ),
        topics_in_subscription=tuple(
            ModelMcrTopicSeen(topic=t, last_at=at)
            for t, at in sorted(topics_in_subscription.items())
        ),
        published=tuple(
            ModelMcrPublished(topic=t, last_at=at, count=count)
            for t, (at, count) in sorted(published.items())
        ),
    )


def parse_unit_state(
    output: str, unit: str, labels: ModelMcrLogLabels
) -> ModelMcrUnitRun:
    """``systemctl show`` lines (KEY=value) into the last run: its exit time and the result template filled in."""
    values: dict[str, str] = {}
    for line in output.splitlines():
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    stamp = values.get("ExecMainExitTimestamp", "")
    if not stamp:
        raise ValueError(f"{unit}: no exit timestamp")
    when = datetime.strptime(stamp, labels.unit_time_format).replace(tzinfo=UTC)
    return ModelMcrUnitRun(
        unit=unit,
        last_run_at=when,
        result=labels.unit_result_template.format(**values),
        ok=values.get("Result") == labels.unit_ok_result,
    )


class SourceRuntimeFacts:
    """Reads the runtime's log and build start and the units' last runs.

    With ``kubernetes`` set the log and the build start come from the dev deployment (kubectl ``get`` and ``logs``
    only, no ssh or docker); the manifest and checkout-ancestry reads and the units still go over ssh.
    """

    def __init__(
        self,
        *,
        overlay: ModelRuntimeHostReadOverlay,
        labels: ModelMcrLogLabels,
        unit_hosts: Sequence[ModelMcrUnitHost],
        environ: Mapping[str, str],
        manifest_url: str = "",
        kubernetes: ModelMcrKubernetesRead | None = None,
        run: Runner = run_process,
    ) -> None:
        self._kubernetes = kubernetes
        self._manifest_url = manifest_url
        self._overlay = overlay
        self._labels = labels
        self._unit_hosts = {h.host: h for h in unit_hosts}
        self._environ = environ
        self._run = run

    def _ssh(self, env_name: str, script: str, timeout: int) -> str:
        host = self._environ.get(env_name, "").strip()
        if not host:
            raise ValueError(f"{env_name} is not set")
        argv = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            "--",
            host,
            "bash -s",
        ]
        code = 0
        for _ in range(self._labels.ssh_attempts):
            done = self._run(argv, script.encode(), timeout)
            if done.returncode == 0:
                return done.stdout.decode(errors="replace")
            code = done.returncode
        raise ValueError(f"the read on {env_name} exited {code}")

    def _container(self) -> str:
        o = self._overlay
        return (
            "RT=$(docker ps --filter "
            f"label=com.docker.compose.project={o.compose_project} --filter "
            f"label=com.docker.compose.service={o.provenance_service} "
            "--filter status=running --format '{{.Names}}' | head -1)\n"
            '[ -n "$RT" ]\n'
        )

    def build_started_at(self) -> datetime:
        """When the running container started, by the template the contract declares."""
        script = (
            "set -eu\n"
            + self._container()
            + "docker inspect \"$RT\" --format '{{.State.StartedAt}}'\n"
        )
        text = self._ssh(
            self._overlay.ssh_host_env, script, self._labels.docker_timeout_seconds
        ).strip()
        return datetime.strptime(text[:19], self._labels.started_at_template).replace(
            tzinfo=UTC
        )

    def manifest_names(self) -> dict[str, str]:
        """Every name the runtime lists a contract under, mapped to the entry point name that loads it.

        Consumer groups and discovery lines carry the contract's own name; the node map carries the entry point name
        (the node's directory), so a join is credited to both.
        """
        return self._manifest()[0]

    def manifest_subscriptions(self) -> dict[str, tuple[str, ...]]:
        """The declared subscribe topics under each contract and entry point name."""
        return self._manifest()[1]

    def _manifest(self) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
        """Fetch and parse names and declared subscriptions together, once per read."""
        labels = self._labels
        text = self._ssh(
            self._overlay.ssh_host_env,
            f"curl {labels.manifest_fetch_options} {shlex.quote(self._manifest_url)}\n",
            labels.docker_timeout_seconds,
        )
        document = json.loads(text)
        names: dict[str, str] = {}
        subscriptions: dict[str, tuple[str, ...]] = {}
        for item in document[labels.manifest_contracts_key]:
            keys = [
                item[k]
                for k in labels.manifest_name_keys
                if isinstance(item.get(k), str)
            ]
            if not keys:
                continue
            entry = keys[-1]
            # A contract whose event bus block is absent or not shaped as expected declares no subscription; it never
            # makes the whole manifest unreadable, because the loaded-node fact rides on the same document.
            event_bus = item.get(labels.manifest_event_bus_key)
            declared = (
                event_bus.get(labels.manifest_subscribe_topics_key)
                if isinstance(event_bus, dict)
                else None
            )
            topics = (
                tuple(t for t in declared if isinstance(t, str))
                if isinstance(declared, list)
                else ()
            )
            for key in keys:
                names[key] = entry
                subscriptions[key] = topics
        if not names:
            raise ValueError("the manifest lists no contracts")
        return names, subscriptions

    def manifest_nodes(self) -> tuple[str, ...]:
        """The names of the contracts the runtime serves in its introspection manifest."""
        return tuple(sorted(self.manifest_names()))

    def checkout_ancestry(
        self, path: str, shas: Sequence[str]
    ) -> dict[str, bool | None]:
        """Whether each sha is in the history of the checkout's head on the runtime host (None: the host could not say)."""
        quoted = shlex.quote(path)
        lines = ["set -u", f"H=$(git -C {quoted} rev-parse HEAD) || exit 3"]
        for sha in shas:
            lines.append(
                f'git -C {quoted} merge-base --is-ancestor {shlex.quote(sha)} "$H"; '
                f"echo {shlex.quote(sha)} $?"
            )
        out = self._ssh(
            self._overlay.ssh_host_env,
            "\n".join(lines) + "\n",
            self._labels.docker_timeout_seconds,
        )
        answers: dict[str, bool | None] = dict.fromkeys(shas)
        for line in out.splitlines():
            sha, _, code = line.partition(" ")
            if sha in answers and code.strip() in ("0", "1"):
                answers[sha] = code.strip() == "0"
        return answers

    def _read_log(self) -> tuple[ModelMcrRuntimeFacts, datetime]:
        """The runtime log's facts and the build start: from the dev deployment, or the Docker copy over ssh."""
        if self._kubernetes is not None:
            kube = read_kubernetes_log(self._kubernetes, self._labels, self._run)
            facts = parse_runtime_log(kube.text, self._labels).model_copy(
                update={"log_first_at": kube.first_at, "log_last_at": kube.last_at}
            )
            return facts, kube.started_at
        script = (
            "set -eu\n"
            + self._container()
            + f'docker logs "$RT" 2>&1 | grep -E {shlex.quote(self._labels.filter_regex)} || true\n'
        )
        text = self._ssh(
            self._overlay.ssh_host_env, script, self._labels.docker_timeout_seconds
        )
        return parse_runtime_log(text, self._labels), self.build_started_at()

    def read(
        self, runners: Sequence[ModelMcrRunner]
    ) -> tuple[ModelMcrRuntimeFacts, datetime | None]:
        """The facts and the build start. A group a read failed on is named in ``unread``."""
        unread: list[str] = []
        facts = ModelMcrRuntimeFacts()
        started: datetime | None = None
        cause = ""
        try:
            facts, started = self._read_log()
            unread.extend(facts.unread)
            # One pod's log with no publish line cannot say a node never ran.
            silent = self._kubernetes is not None and not facts.published
            if silent and "published" not in unread:
                unread.append("published")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            unread.extend(("loaded_nodes", "subscriptions", "published"))
            cause = f"{type(exc).__name__}: {exc}"
        if self._manifest_url:
            try:
                aliases, declared = self._manifest()
                known = {item.node for item in facts.loaded_nodes}
                joined = {(s.node, s.topic) for s in facts.subscriptions}
                subscriptions = list(facts.subscriptions)
                for s in facts.subscriptions:
                    if s.node in aliases and (aliases[s.node], s.topic) not in joined:
                        subscriptions.append(
                            ModelMcrSubscription(
                                node=aliases[s.node],
                                topic=s.topic,
                                joined_at=s.joined_at,
                            )
                        )
                        joined.add((aliases[s.node], s.topic))
                seen = {t.topic: t.last_at for t in facts.topics_in_subscription}
                for node, topics in sorted(declared.items()):
                    for topic in topics:
                        if topic in seen and (node, topic) not in joined:
                            subscriptions.append(
                                ModelMcrSubscription(
                                    node=node, topic=topic, joined_at=seen[topic]
                                )
                            )
                            joined.add((node, topic))
                facts = ModelMcrRuntimeFacts(
                    loaded_nodes=(
                        *facts.loaded_nodes,
                        *(
                            ModelMcrLoadedNode(node=n)
                            for n in sorted(aliases)
                            if n not in known
                        ),
                    ),
                    subscriptions=tuple(subscriptions),
                    topics_in_subscription=facts.topics_in_subscription,
                    published=facts.published,
                    log_first_at=facts.log_first_at,
                    log_last_at=facts.log_last_at,
                )
                if "loaded_nodes" in unread:
                    unread.remove("loaded_nodes")
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                subprocess.SubprocessError,
            ):
                if "loaded_nodes" not in unread:
                    unread.append("loaded_nodes")
        # A runtime that shows no loaded node is a read that lost its lines (the container log rotates), never a fact.
        if not facts.loaded_nodes and "loaded_nodes" not in unread:
            unread.append("loaded_nodes")
        units: list[ModelMcrUnitRun] = []
        wanted = sorted({(r.unit, r.host) for r in runners if r.unit})
        for unit, host in wanted:
            entry = self._unit_hosts.get(host)
            try:
                if entry is None:
                    raise ValueError(f"no ssh target is declared for host {host!r}")
                out = self._ssh(
                    entry.ssh_host_env,
                    f"systemctl show {self._labels.unit_show_options} -p {self._labels.unit_show_properties} {shlex.quote(unit)}\n",
                    self._labels.docker_timeout_seconds,
                )
                units.append(parse_unit_state(out, unit, self._labels))
            except (OSError, ValueError, subprocess.SubprocessError):
                if "unit_runs" not in unread:
                    unread.append("unit_runs")
        return (
            ModelMcrRuntimeFacts(
                loaded_nodes=facts.loaded_nodes,
                subscriptions=facts.subscriptions,
                topics_in_subscription=facts.topics_in_subscription,
                published=facts.published,
                unit_runs=tuple(units),
                unread=tuple(unread),
                unread_cause=cause,
                log_first_at=facts.log_first_at,
                log_last_at=facts.log_last_at,
            ),
            started,
        )
