# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reads of the lab dev build: omnimarket's dev head over HTTPS, the lab registry, and the shell answer (OMN-27641).

The head is read with git protocol v2 ``ls-refs`` through the smart HTTP endpoint (read-only, anonymous, no clone and
no runner). The registry is read over its plain v2 API. Each build of ours records, in its own image labels, the dev
head, the pinned commits and the infra base it was made from, so the registry is the only state and a lost pod loses
nothing. The decision itself is ``omnimarket.handlers.lab_dev_build_decision``.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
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
#: A packfile opens with its magic, its version and its object count.
_PACK_PREAMBLE = struct.calcsize(">4sII")
_PACK_COMMIT = 1
_SIDEBAND_DATA = 1
_COMMITTER = re.compile(rb"^committer .* (\d+) [+-]\d{4}$", re.MULTILINE)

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


def _upload_pack_request(url: str, body: bytes) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-git-upload-pack-request",
            "Accept": "application/x-git-upload-pack-result",
            "Git-Protocol": "version=2",
            "User-Agent": "git/2.45.0",
        },
    )


def commit_request(oid: str) -> bytes:
    """The protocol v2 ``fetch`` request for one commit object: depth one, no trees."""
    lines = (
        "no-progress\n",
        "deepen 1\n",
        "filter tree:0\n",
        f"want {oid}\n",
        "done\n",
    )
    return (
        _pkt("command=fetch\n")
        + _pkt("agent=lab-dev-build\n")
        + b"0001"
        + b"".join(_pkt(line) for line in lines)
        + b"0000"
    )


def parse_commit_time(body: bytes) -> datetime:
    """The committer time of the first object in a ``fetch`` answer's packfile, or a typed refusal."""
    position = 0
    pack = bytearray()
    in_pack = False
    try:
        while position + 4 <= len(body):
            length = int(body[position : position + 4], 16)
            if length <= _DELIM:
                position += 4
                continue
            payload = body[position + 4 : position + length]
            position += length
            if in_pack and payload[0] == _SIDEBAND_DATA:
                pack += payload[1:]
            elif payload == b"packfile\n":
                in_pack = True
        offset = _PACK_PREAMBLE
        kind = (pack[offset] >> 4) & 7
        while pack[offset] & 0x80:
            offset += 1
        data = zlib.decompressobj().decompress(bytes(pack[offset + 1 :]))
    except (ValueError, IndexError, zlib.error):
        msg = "the fetch answer holds no readable commit"
        raise LabDevBuildError(msg) from None
    committer = _COMMITTER.search(data)
    if kind != _PACK_COMMIT or committer is None:
        msg = "the fetch answer holds no readable commit"
        raise LabDevBuildError(msg)
    return datetime.fromtimestamp(int(committer.group(1)), UTC)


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
    return parse_ls_refs(
        fetch(_upload_pack_request(url, ls_refs_request(branch))), branch
    )


def fetch_commit_time(oid: str, *, url: str, fetch: Fetch) -> datetime:
    """When a commit was committed, read anonymously over HTTPS."""
    return parse_commit_time(fetch(_upload_pack_request(url, commit_request(oid))))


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

    def manifest_digest(
        self,
        repository: str,
        ref: str,
        *,
        expected_head: str | None = None,
        require_base: bool = False,
    ) -> str:
        """Identify the top-level manifest exactly as returned by the registry."""
        raw = self._fetch(
            urllib.request.Request(
                f"{self._base}/v2/{repository}/manifests/{ref}",
                headers={"Accept": MANIFEST_ACCEPT},
            )
        )
        doc = json.loads(raw)
        if (
            not isinstance(doc, dict)
            or doc.get("schemaVersion") != 2
            or doc.get("mediaType") not in MANIFEST_ACCEPT.split(", ")
        ):
            raise LabDevBuildError("unsupported image manifest")
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        if require_base and expected_head is not None:
            raise LabDevBuildError("conflicting image roles")
        if require_base or expected_head is not None:
            if digest != ref:
                raise LabDevBuildError(
                    "revision check requires the exact immutable manifest"
                )
            self._verify_configs(repository, doc, expected_head)
        return digest

    def _pinned_document(
        self, repository: str, kind: str, digest: object
    ) -> dict[str, object]:
        if not isinstance(digest, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", digest
        ):
            raise LabDevBuildError("missing descriptor digest")
        request = urllib.request.Request(
            f"{self._base}/v2/{repository}/{kind}/{digest}",
            headers={
                "Accept": MANIFEST_ACCEPT
                if kind == "manifests"
                else "application/octet-stream"
            },
        )
        raw = self._fetch(request)
        if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
            raise LabDevBuildError("registry descriptor mismatch")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise LabDevBuildError("image descriptor is not an object")
        return parsed

    def _verify_configs(
        self, repository: str, manifest: dict[str, object], expected: str | None
    ) -> None:
        """Reject a base with a dev revision label and check each output commit."""
        images = [manifest]
        if "manifests" in manifest:
            children = manifest["manifests"]
            if not isinstance(children, list):
                raise LabDevBuildError("malformed image index")
            images = []
            for item in children:
                if not isinstance(item, dict):
                    raise LabDevBuildError("malformed image reference")
                annotations = item.get("annotations")
                if (
                    isinstance(annotations, dict)
                    and annotations.get("vnd.docker.reference.type")
                    == "attestation-manifest"
                ):
                    continue
                images.append(
                    self._pinned_document(repository, "manifests", item.get("digest"))
                )
        if not images:
            raise LabDevBuildError("no runnable manifest")
        for image in images:
            config = image.get("config")
            if not isinstance(config, dict):
                raise LabDevBuildError("no image config")
            blob = self._pinned_document(repository, "blobs", config.get("digest"))
            info = blob.get("config")
            if not isinstance(info, dict):
                raise LabDevBuildError("unreadable image configuration")
            labels = info.get("Labels", {})
            if not isinstance(labels, dict):
                raise LabDevBuildError("unreadable image labels")
            if expected is None:
                if LABEL_HEAD in labels:
                    raise LabDevBuildError("runtime base includes a dev overlay")
            elif labels.get("com.omninode.omnimarket_vcs_ref") != expected:
                raise LabDevBuildError("image revision mismatch")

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
    "commit_request",
    "fetch_commit_time",
    "fetch_dev_head",
    "ls_refs_request",
    "make_fetch",
    "parse_commit_time",
    "parse_ls_refs",
    "read_registry",
    "render_env",
]
