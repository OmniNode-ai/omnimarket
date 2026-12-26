# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Nodes the lab manifests exclude while the running member still selects them (OMN-27589).

A manifest change reaches a running member only when a lab update applies it. Two read-only sides are compared, per
member (deployment): the exclusion lists the manifests declare at the clone's ref, and the selection and exclusion lists
the running deployment holds. A member with no selection list loads by its profiles, so it still selects every node its
own exclusion list does not name. A side that cannot be read reads unknown with its cause, never an empty list.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_dev_deploy_reading_effect.adapters.adapter_process import (
    Runner,
    run_process,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.models.model_dev_deploy_reading_run import (
    ModelRecordedOffReading,
    ModelStillLoadedNode,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
    ModelDeployAgentSettings,
    ModelRecordedOffSettings,
)

# name, replicas, selection value, exclusion value, selection reference, exclusion reference
_LIVE_COLUMNS = 6


def _names(value: str) -> frozenset[str]:
    return frozenset(value.replace(",", " ").split())


def _deployments(document: object) -> Iterator[dict[str, Any]]:
    """The Deployment documents of one manifest document, inline kustomize patches included."""
    if not isinstance(document, dict):
        return
    if document.get("kind") == "Deployment":
        yield document
    for patch in document.get("patches") or ():
        if isinstance(patch, dict) and isinstance(patch.get("patch"), str):
            for inner in yaml.safe_load_all(patch["patch"]):
                yield from _deployments(inner)


class RecordedOffSource:
    """The reading; ``read`` never raises."""

    def __init__(
        self,
        settings: ModelRecordedOffSettings | None,
        namespace_reader: ModelDeployAgentSettings,
        environ: Mapping[str, str],
        run: Runner = run_process,
    ) -> None:
        self._settings = settings
        self._reader = namespace_reader
        self._environ = environ
        self._run = run

    def read(self) -> ModelRecordedOffReading:
        if self._settings is None:
            return ModelRecordedOffReading(
                state="unknown", unread_reason="the overlay names no manifests"
            )
        try:
            declared = self._declared(self._settings)
        except (
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            yaml.YAMLError,
            subprocess.SubprocessError,
        ) as exc:
            return self._unknown("manifests unreadable", exc)
        try:
            live = self._live(self._settings)
            if declared and not declared.keys() & live.keys():
                raise ValueError("no member the manifests exclude on is deployed")
            found = self._compare(declared, live)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return self._unknown("running members unreadable", exc)
        return ModelRecordedOffReading(state="read", still_loaded=found)

    @staticmethod
    def _unknown(side: str, exc: Exception) -> ModelRecordedOffReading:
        cause = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        if isinstance(exc, yaml.YAMLError):
            cause = "a manifest is not YAML"
        return ModelRecordedOffReading(
            state="unknown", unread_reason=f"{side}: {cause}"
        )

    def _git(self, clone: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
        return self._run(
            ["git", "-C", str(clone), *args], None, self._reader.timeout_seconds
        )

    def _declared(self, s: ModelRecordedOffSettings) -> dict[str, frozenset[str]]:
        """Member name to the nodes its manifests exclude, at the clone's ref."""
        root = self._environ.get(s.clone_path_env, "").strip()
        if not root:
            raise ValueError(f"{s.clone_path_env} is not set")
        clone = Path(root)
        listed = self._git(
            clone, "ls-tree", "-r", "--name-only", s.ref, "--", s.manifest_path
        )
        files = [
            name
            for name in listed.stdout.decode().splitlines()
            if name.endswith((".yaml", ".yml"))
        ]
        if listed.returncode or not files:
            raise ValueError(f"no manifest at {s.ref}:{s.manifest_path} in the clone")
        # git grep exits 1 when no file holds the name.
        matched = self._git(
            clone,
            "grep",
            "-l",
            "-F",
            s.exclusion_env,
            s.ref,
            "--",
            s.manifest_path,
        )
        if matched.returncode not in (0, 1):
            raise ValueError(f"git grep exited {matched.returncode}")
        declared: dict[str, frozenset[str]] = {}
        for line in matched.stdout.decode().splitlines():
            name = line.removeprefix(f"{s.ref}:")
            if name not in files:
                continue
            shown = self._git(clone, "show", f"{s.ref}:{name}")
            if shown.returncode:
                raise ValueError(f"git show exited {shown.returncode}")
            self._collect(shown.stdout.decode(), declared, s.exclusion_env)
        return declared

    @staticmethod
    def _collect(text: str, declared: dict[str, frozenset[str]], wanted: str) -> None:
        parsed = 0
        for document in yaml.safe_load_all(text):
            for deployment in _deployments(document):
                member = (deployment.get("metadata") or {}).get("name")
                pod = ((deployment.get("spec") or {}).get("template") or {}).get("spec")
                for container in (pod or {}).get("containers") or ():
                    for env in container.get("env") or ():
                        if env.get("name") != wanted:
                            continue
                        value = env.get("value")
                        if not isinstance(member, str) or not isinstance(value, str):
                            raise ValueError(f"{wanted} is not a literal list")
                        names = _names(value)
                        if declared.setdefault(member, names) != names:
                            raise ValueError(f"{member} is given two different lists")
                        parsed += 1
        uncommented = (
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        )
        if not parsed and any(wanted in line for line in uncommented):
            raise ValueError(f"{wanted} is set in a form this reading does not parse")

    def _live(self, s: ModelRecordedOffSettings) -> dict[str, tuple[str, ...]]:
        """Deployment name to its six columns; only the two node lists are asked for, no other variable."""
        r = self._reader
        if not (r.kubectl_command and r.namespace):
            raise ValueError("the overlay names no namespace reader")

        def column(env: str, field: str) -> str:
            return (
                f'{{.spec.template.spec.containers[*].env[?(@.name=="{env}")].{field}}}'
            )

        cells = (
            "{.metadata.name}",
            "{.spec.replicas}",
            column(s.selection_env, "value"),
            column(s.exclusion_env, "value"),
            column(s.selection_env, "valueFrom"),
            column(s.exclusion_env, "valueFrom"),
        )
        template = "{range .items[*]}" + '{"\\t"}'.join(cells) + '{"\\n"}{end}'
        done = self._run(
            [
                *r.kubectl_command,
                "-n",
                r.namespace,
                "get",
                "deploy",
                "-o",
                f"jsonpath={template}",
            ],
            None,
            r.timeout_seconds,
        )
        if done.returncode:
            raise ValueError(f"kubectl exited {done.returncode}")
        live: dict[str, tuple[str, ...]] = {}
        for line in done.stdout.decode().splitlines():
            columns = tuple(line.split("\t"))
            if len(columns) != _LIVE_COLUMNS:
                raise ValueError("the namespace answer is not in its declared shape")
            live[columns[0]] = columns
        return live

    def _compare(
        self,
        declared: Mapping[str, frozenset[str]],
        live: Mapping[str, tuple[str, ...]],
    ) -> tuple[ModelStillLoadedNode, ...]:
        found: list[ModelStillLoadedNode] = []
        for member in sorted(declared.keys() & live.keys()):
            _, replicas, selection, exclusion, *references = live[member]
            if replicas == "0":
                continue
            if any(references):
                raise ValueError(f"{member}: a node list is set by reference")
            selected = _names(selection)
            for node in sorted(declared[member] - _names(exclusion)):
                if not selected or node in selected:
                    found.append(ModelStillLoadedNode(member=member, node=node))
        return tuple(found)


__all__ = ["RecordedOffSource"]
