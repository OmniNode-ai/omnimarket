# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A package index on this computer that can be made slow, and tiny wheels for it.

For the tests that install and update onex with the real uv (OMN-26620 AC228): nothing
leaves the computer, and a download can be held in the middle for as long as a test needs.
Since AC229 it counts every request, gives the rest of a file to who asks for it, and can
spoil a file in the ways that happen on the way.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
import zipfile
from collections import Counter
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Self

_PIECE = 40_000
_WHEEL = "application/octet-stream"


class PackageIndex:
    """Serves ``/simple`` and ``/files`` for uv, and ``/pypi/<name>/json`` for onex.
    It is also a proxy, for requests to itself."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        #: Bytes a second for the body of a wheel; None for as fast as it goes.
        self.rate: int | None = None
        #: Set to lose every connection, the open ones too.
        self.gone = False
        #: How many bytes of each file have been sent.
        self.sent: Counter[str] = Counter()
        #: Every request: its path and, for the rest of a file, the first byte of it.
        self.asked: list[str] = []
        #: How many answers are on their way at this moment.
        self.at_work = 0
        self._count = threading.Lock()
        #: Set to answer who asks for the rest of a file with the whole file.
        self.whole = False
        #: What is wrong with a file: "damaged", "damaged once", "short" (half of it, then
        #: the end), "always short", "nothing" (the end at once, each time), "a page" (a page
        #: of a company's network instead, each time), "from the start" (all of it, said to be
        #: so, for who asks for the rest), "long", "silent" (half of it, then nothing), or a
        #: number that is answered instead, such as "404".
        self.wrong: dict[str, str] = {}
        #: The versions of onex that were withdrawn after their release.
        self.withdrawn: set[str] = set()
        #: Set at the end, for a connection that says nothing more.
        self.over = threading.Event()
        self._requires: dict[tuple[str, str], list[str]] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Self:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.over.set()
        self._server.shutdown()
        self._server.server_close()

    def add(
        self,
        name: str,
        version: str,
        files: Mapping[str, str | bytes],
        *,
        requires: Sequence[str] = (),
        commands: Mapping[str, str] | None = None,
    ) -> None:
        """Publish one pure Python wheel; ``commands`` are its console scripts."""
        module = name.replace("-", "_")
        info = f"{module}-{version}.dist-info"
        self._requires[name, version] = list(requires)
        body: dict[str, str | bytes] = {
            **files,
            f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            + "".join(f"Requires-Dist: {item}\n" for item in requires),
            f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n",
        }
        if commands:
            lines = "".join(f"{key} = {place}\n" for key, place in commands.items())
            body[f"{info}/entry_points.txt"] = f"[console_scripts]\n{lines}"
        rows = []
        wheel = self.folder / f"{module}-{version}-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w", zipfile.ZIP_STORED) as archive:
            for path, content in body.items():
                data = content if isinstance(content, bytes) else content.encode()
                archive.writestr(path, data)
                digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                rows.append(f"{path},sha256={digest.rstrip(b'=').decode()},{len(data)}")
            rows.append(f"{info}/RECORD,,")
            archive.writestr(f"{info}/RECORD", "\n".join(rows) + "\n")

    def wheel(self, name: str, version: str) -> Path:
        """The file of a published version."""
        return self.folder / f"{name.replace('-', '_')}-{version}-py3-none-any.whl"

    def _answer(self, path: str) -> tuple[bytes, str]:
        """The body for ``path``, and what kind of document it is."""
        kind, _, rest = path.strip("/").partition("/")
        if kind == "simple":
            module = rest.strip("/").replace("-", "_")
            links = "".join(
                f'<a href="/files/{wheel.name}#sha256='
                f'{hashlib.sha256(wheel.read_bytes()).hexdigest()}"'
                f' data-core-metadata="true">{wheel.name}</a>\n'
                for wheel in sorted(self.folder.glob(f"{module}-*.whl"))
            )
            page = f"<!DOCTYPE html><html><body>{links}</body></html>"
            return page.encode(), "text/html"
        if kind == "pypi":
            name, *version = rest.removesuffix("/json").split("/")
            known = [key[1] for key in self._requires if key[0] == name]
            told = version[0] if version else known[-1]
            wheel = self.wheel(name, told)
            document = {
                "info": {
                    "version": told,
                    "requires_dist": self._requires[name, told],
                },
                "urls": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": wheel.name,
                        "url": f"{self.url}/files/{wheel.name}",
                        "size": wheel.stat().st_size,
                        "digests": {
                            "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()
                        },
                        "yanked": told in self.withdrawn,
                        "upload_time_iso_8601": "2026-12-25T08:00:00.000000Z",
                    }
                ],
            }
            return json.dumps(document).encode(), "application/json"
        if rest.endswith(".metadata"):
            wheel = self.folder / rest.removesuffix(".metadata")
            with zipfile.ZipFile(wheel) as archive:
                (found,) = (n for n in archive.namelist() if n.endswith("/METADATA"))
                return archive.read(found), "text/plain"
        return (self.folder / rest).read_bytes(), _WHEEL

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        index = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return None

            def do_HEAD(self) -> None:
                self._reply(body=False)

            def do_GET(self) -> None:
                with index._count:
                    index.at_work += 1
                try:
                    self._reply(body=True)
                finally:
                    with index._count:
                        index.at_work -= 1

            def _reply(self, *, body: bool) -> None:
                self.close_connection = index.gone
                if index.gone:
                    return
                self.path = self.path.removeprefix(index.url)
                name = self.path.rsplit("/", 1)[-1]
                wanted = self.headers.get("Range", "")
                index.asked.append(f"{self.path} {wanted}".strip())
                wrong = index.wrong.get(name, "")
                if wrong.isdigit():
                    self.send_error(int(wrong))
                    return
                try:
                    data, kind = index._answer(self.path)
                except (OSError, KeyError, IndexError, ValueError):
                    self.send_error(404)
                    return
                if wrong.startswith("damaged"):
                    data = data[:-1] + bytes([data[-1] ^ 1])
                    if wrong == "damaged once":
                        del index.wrong[name]
                elif wrong == "long":
                    data += data
                elif wrong == "a page":
                    data, kind, wanted = b"<p>Blocked</p>", "text/html", ""
                all_of_it = len(data)
                rest = re.fullmatch(r"bytes=(\d+)-", wanted)
                if rest and not index.whole:
                    first = 0 if wrong == "from the start" else int(rest[1])
                    data = data[first:]
                    self.send_response(206)
                    self.send_header(
                        "Content-Range", f"bytes {first}-{all_of_it - 1}/{all_of_it}"
                    )
                else:
                    self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if not body:
                    return
                if wrong in ("short", "silent"):
                    del index.wrong[name]
                if wrong in ("short", "silent", "always short", "nothing"):
                    self.close_connection = True
                    data = b"" if wrong == "nothing" else data[: len(data) // 2]
                try:
                    for start in range(0, len(data), _PIECE):
                        if index.gone:
                            self.close_connection = True
                            return
                        piece = data[start : start + _PIECE]
                        index.sent[name] += len(piece)
                        self.wfile.write(piece)
                        if kind == _WHEEL and index.rate:
                            time.sleep(len(piece) / index.rate)
                    if wrong == "silent":
                        index.over.wait(60)
                except OSError:  # the other side has gone: a stopped download
                    return

        return Handler
