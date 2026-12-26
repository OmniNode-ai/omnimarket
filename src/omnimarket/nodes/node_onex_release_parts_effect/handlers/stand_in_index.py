# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Say about the new onex what PyPI will say after the upload (OMN-26620 AC238).

The release is tried before it is published, so for the try this computer answers on the
loopback address with the new wheel as the release's file.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from email.parser import Parser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from omnimarket.nodes.node_onex_release_parts_effect.handlers.release_parts_common import (
    PACKAGE,
)


@contextmanager
def as_pypi(wheel: Path, version: str) -> Iterator[str]:
    """Serve the new release as PyPI will; the address of its ``/pypi``."""
    data = wheel.read_bytes()
    with zipfile.ZipFile(wheel) as archive:
        (name,) = (
            item
            for item in archive.namelist()
            if item.count("/") == 1 and item.endswith(".dist-info/METADATA")
        )
        metadata = Parser().parsestr(archive.read(name).decode())
    pages: dict[str, bytes] = {}

    class PagesLikePyPI(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_GET(self) -> None:
            found = pages.get(self.path)
            if found is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(found)))
            self.end_headers()
            self.wfile.write(found)

    here = str(ipaddress.IPv4Address(socket.INADDR_LOOPBACK))
    server = ThreadingHTTPServer((here, 0), PagesLikePyPI)
    url = f"http://{here}:{server.server_port}"
    files = [
        {
            "packagetype": "bdist_wheel",
            "filename": wheel.name,
            "url": f"{url}/files/{wheel.name}",
            "size": len(data),
            "digests": {"sha256": hashlib.sha256(data).hexdigest()},
            "yanked": False,
        }
    ]
    page = json.dumps(
        {
            "info": {
                "version": version,
                "requires_dist": metadata.get_all("Requires-Dist") or [],
            },
            "urls": files,
            "releases": {version: files},
        }
    ).encode()
    pages[f"/pypi/{PACKAGE}/json"] = page
    pages[f"/pypi/{PACKAGE}/{version}/json"] = page
    pages[f"/files/{wheel.name}"] = data
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"{url}/pypi"
    finally:
        server.shutdown()
        server.server_close()
