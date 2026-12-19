# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reads of the lab dev build: omnimarket's dev head over HTTPS, the lab registry, and the shell answer (OMN-27641).

The head is read with git protocol v2 ``ls-refs`` through the smart HTTP endpoint (read-only, anonymous, no clone and
no runner). The registry is read over its plain v2 API. Each build of ours records, in its own image labels, the dev
head, the pinned commits and the infra base it was made from, so the registry is the only state and a lost pod loses
nothing. The decision itself is ``omnimarket.handlers.lab_dev_build_decision``.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Protocol

from omnimarket.handlers.lab_dev_build_decision import (
    LabDevBuildError,
    extras_fingerprint,
)
from omnimarket.models.lab_dev_build import (
    ModelDevBuild,
    ModelLabDevBuildDecisionResult,
    ModelRegistryReading,
)

LABEL_HEAD = "com.omninode.dev_build.head"
LABEL_EXTRAS = "com.omninode.dev_build.extras"
LABEL_BASE = "com.omninode.dev_build.base"

MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
    )
)

#: The tag shape the lab rollout decision ranks: a stamp (minutes, optionally seconds), then 8 hex.
_RANKABLE_TAG = re.compile(r"^(\d{8}T\d{4})(\d{2})?Z-([0-9a-f]{8})$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_FLUSH = 0
_DELIM = 1

Fetch = Callable[[urllib.request.Request], bytes]


class ProtocolRegistryReader(Protocol):
    """The two reads of a registry the dev build needs."""

    def tags(self, repository: str) -> tuple[str, ...]: ...

    def image_labels(self, repository: str, tag: str) -> Mapping[str, str]: ...


def _pkt(text: str) -> bytes:
    data = text.encode()
    return f"{len(data) + 4:04x}".encode() + data


def ls_refs_request(branch: str) -> bytes:
    """The protocol v2 ``ls-refs`` request for one branch: the command, a delimiter, one prefix, a flush."""
    return (
        _pkt("command=ls-refs\n")
        + _pkt("agent=lab-dev-build\n")
        + b"0001"
        + _pkt(f"ref-prefix refs/heads/{branch}\n")
        + b"0000"
    )


def parse_ls_refs(body: bytes, branch: str) -> str:
    """The object id ``refs/heads/<branch>`` points at in a ``ls-refs`` answer, or a typed refusal."""
    wanted = f"refs/heads/{branch}"
    position = 0
    while position + 4 <= len(body):
        try:
            length = int(body[position : position + 4], 16)
        except ValueError:
            msg = "the ls-refs answer is not pkt-line framed"
            raise LabDevBuildError(msg) from None
        if length in (_FLUSH, _DELIM):
            position += 4
            if length == _FLUSH:
                break
            continue
        line = body[position + 4 : position + length].decode().rstrip("\n")
        position += length
        oid, _, rest = line.partition(" ")
        ref = rest.split(" ", 1)[0]
        if not _COMMIT.match(oid):
            msg = f"the ls-refs answer carries a malformed object id for {ref}"
            raise LabDevBuildError(msg)
        if ref == wanted:
            return oid
    msg = f"the ls-refs answer does not list {wanted}"
    raise LabDevBuildError(msg)


def make_fetch(timeout_seconds: int) -> Fetch:
    """A fetch that reads one request's body within the timeout, and says which address it could not read."""

    def fetch(request: urllib.request.Request) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                return bytes(response.read())
        except urllib.error.URLError as error:
            msg = f"cannot read {request.full_url}: {error}"
            raise LabDevBuildError(msg) from error

    return fetch


def fetch_dev_head(branch: str, *, url: str, fetch: Fetch) -> str:
    """The commit the branch points at on GitHub, read anonymously over HTTPS."""
    request = urllib.request.Request(
        url,
        data=ls_refs_request(branch),
        method="POST",
        headers={
            "Content-Type": "application/x-git-upload-pack-request",
            "Accept": "application/x-git-upload-pack-result",
            "Git-Protocol": "version=2",
            "User-Agent": "git/2.45.0",
        },
    )
    return parse_ls_refs(fetch(request), branch)


class HttpImageTagSource:
    """The lab registry over its plain HTTP v2 API (cluster-internal, anonymous read)."""

    def __init__(self, base_url: str, fetch: Fetch) -> None:
        self._base = base_url.rstrip("/")
        self._fetch = fetch

    def _get(self, path: str, accept: str = "application/json") -> object:
        request = urllib.request.Request(
            f"{self._base}{path}", headers={"Accept": accept}
        )
        return json.loads(self._fetch(request))

    def tags(self, repository: str) -> tuple[str, ...]:
        body = self._get(f"/v2/{repository}/tags/list")
        listed = body.get("tags") if isinstance(body, dict) else None
        return tuple(str(tag) for tag in listed or ())

    def image_labels(self, repository: str, tag: str) -> Mapping[str, str]:
        manifest = self._get(f"/v2/{repository}/manifests/{tag}", MANIFEST_ACCEPT)
        if isinstance(manifest, dict) and "manifests" in manifest:
            digest = manifest["manifests"][0]["digest"]
            manifest = self._get(
                f"/v2/{repository}/manifests/{digest}", MANIFEST_ACCEPT
            )
        if not isinstance(manifest, dict):
            msg = f"{repository}:{tag} has no readable manifest"
            raise LabDevBuildError(msg)
        config = self._get(f"/v2/{repository}/blobs/{manifest['config']['digest']}")
        inner = config.get("config") if isinstance(config, dict) else None
        labels = (inner or {}).get("Labels") or {}
        return {str(key): str(value) for key, value in labels.items()}


def _rank(tag: str) -> tuple[str, str] | None:
    match = _RANKABLE_TAG.match(tag)
    if match is None:
        return None
    return match.group(1) + (match.group(2) or "00"), match.group(3)


def read_registry(
    registry: ProtocolRegistryReader, repository: str
) -> ModelRegistryReading:
    """The base tag and the newest build of ours: walk the rankable tags newest first to a tag that is not ours.

    A tag of ours carries the build labels; the first one that does not is the infra runtime base (an overlay is
    never laid on an overlay, because the overlay copies its source over what is already there).
    """
    ranked = sorted(
        (tag for tag in registry.tags(repository) if _rank(tag) is not None),
        key=lambda tag: _rank(tag) or ("", ""),
        reverse=True,
    )
    newest: ModelDevBuild | None = None
    for tag in ranked:
        labels = registry.image_labels(repository, tag)
        if LABEL_HEAD not in labels:
            return ModelRegistryReading(base_tag=tag, newest_build=newest)
        if newest is None:
            newest = ModelDevBuild(
                tag=tag,
                head=labels[LABEL_HEAD],
                extras=labels.get(LABEL_EXTRAS, "-"),
                base=labels.get(LABEL_BASE, ""),
            )
    msg = (
        f"{repository} lists no base tag (a rankable tag with no build labels of ours)"
    )
    raise LabDevBuildError(msg)


def render_env(decision: ModelLabDevBuildDecisionResult) -> str:
    """The shell-sourceable answer: shell-safe words only, one ``KEY=value`` per line, ``ACTION`` first."""
    lines = (
        ("ACTION", decision.action.value),
        ("HEAD", decision.head),
        ("TAG", decision.tag),
        ("BASE_TAG", decision.base_tag),
        ("EXTRAS", ",".join(decision.extras)),
        ("EXTRAS_FINGERPRINT", extras_fingerprint(decision.extras)),
    )
    return "".join(f"{key}={value}\n" for key, value in lines)


__all__: list[str] = [
    "LABEL_BASE",
    "LABEL_EXTRAS",
    "LABEL_HEAD",
    "HttpImageTagSource",
    "ProtocolRegistryReader",
    "fetch_dev_head",
    "ls_refs_request",
    "make_fetch",
    "parse_ls_refs",
    "read_registry",
    "render_env",
]
