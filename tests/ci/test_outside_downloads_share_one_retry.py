# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21901 -- every outside download in tests goes through one helper.

A short outage of the file host must fail no test, so the retry lives in
``tests/ci/outside_download.py`` and nowhere else. A test file that names the raw
file host and also downloads on its own is refused by its path.
"""

from __future__ import annotations

import ast
import urllib.request
from email.message import Message
from http.client import RemoteDisconnected
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
RAW_HOST = "raw.githubusercontent.com"
RAW_URL = f"https://{RAW_HOST}/OmniNode-ai/example/dev/a.txt"
HELPER_PATH = "tests/ci/outside_download.py"
#: The two test files that read the raw file host; the scan must see both.
KNOWN_READERS = (
    "tests/ci/test_check_wire_compatibility_omn18868.py",
    "tests/ci/test_delegation_health_check_caller_omn19451.py",
)


def _scripted_host(
    monkeypatch: pytest.MonkeyPatch, failures: list[BaseException]
) -> tuple[list[str], list[float]]:
    """Raise each failure in turn, then answer; record the waits, never sleep."""
    requests: list[str] = []
    waits: list[float] = []

    def fake_urlopen(url: str, timeout: float) -> BytesIO:
        requests.append(url)
        if len(requests) <= len(failures):
            raise failures[len(requests) - 1]
        return BytesIO(b"the file")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", waits.append)
    return requests, waits


def _answer(code: int) -> HTTPError:
    return HTTPError(RAW_URL, code, "refused", Message(), None)


def _names_the_raw_file_host(path: Path) -> bool:
    """Whether a string constant of the file names the raw file host."""
    text = path.read_text(encoding="utf-8")
    if RAW_HOST not in text:  # parsing every file of the tree takes minutes
        return False
    tree = ast.parse(text)
    return any(
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and RAW_HOST in node.value
        for node in ast.walk(tree)
    )


def direct_outside_downloads(root: Path) -> list[str]:
    """Paths of the files that name the raw file host and download on their own."""
    return sorted(
        path.relative_to(root).as_posix()
        for base in (root / "tests", root / "src")
        for path in base.rglob("*.py")
        if path.relative_to(root).as_posix() != HELPER_PATH
        and _names_the_raw_file_host(path)
        and _makes_own_download(ast.parse(path.read_text(encoding="utf-8")))
    )


def _makes_own_download(tree: ast.Module) -> bool:
    # Map local names to fully-qualified module / function names.
    modules: dict[str, str] = {}
    functions: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules[alias.asname or alias.name.split(".")[0]] = alias.name
                if alias.asname is None and "." in alias.name:
                    modules[alias.name.split(".")[0]] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name == "*":
                    continue
                functions[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def _resolve(node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return modules.get(node.id) or functions.get(node.id)
        if isinstance(node, ast.Attribute):
            base = _resolve(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        target = _resolve(node.func)
        if target in {"urllib.request.urlopen", "urllib.request.urlretrieve"}:
            return True
        if target in {
            "httpx.get",
            "httpx.stream",
            "httpx.request",
            "requests.get",
            "requests.stream",
            "requests.request",
        }:
            return True
        if (
            target
            in {
                "subprocess.run",
                "subprocess.check_output",
                "subprocess.check_call",
                "subprocess.Popen",
            }
            and node.args
        ):
            first = node.args[0]
            if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
                head = first.elts[0]
                if isinstance(head, ast.Constant) and head.value in {"curl", "wget"}:
                    return True
    return False


@pytest.mark.parametrize(
    "failure",
    [
        _answer(503),
        URLError(ConnectionResetError("reset")),
        RemoteDisconnected("closed without response"),
    ],
    ids=["503", "lost-connection", "remote-disconnected"],
)
def test_outside_download_succeeds_after_four_failures(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    from tests.ci.outside_download import download_outside_file

    requests, waits = _scripted_host(monkeypatch, [failure] * 4)
    assert download_outside_file(RAW_URL) == b"the file"
    assert requests == [RAW_URL] * 5
    assert len(waits) == 4
    assert waits == sorted(set(waits))


def test_outside_download_raises_a_404_after_one_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.ci.outside_download import download_outside_file

    requests, waits = _scripted_host(monkeypatch, [_answer(404)] * 4)
    with pytest.raises(HTTPError) as refusal:
        download_outside_file(RAW_URL)
    assert refusal.value.code == 404
    assert (len(requests), waits) == (1, [])


@pytest.mark.parametrize(
    "body",
    [
        "from urllib.request import urlopen\nurlopen(URL)\n",
        "import urllib.request\nurllib.request.urlretrieve(URL, 'x')\n",
        "from urllib.request import urlopen as read\nread(URL)\n",
        "import httpx\nhttpx.get(URL)\n",
        "import subprocess\nsubprocess.run(['curl', '-fsSL', URL])\n",
    ],
    ids=["urlopen", "urlretrieve", "alias", "httpx", "curl"],
)
def test_outside_download_of_its_own_is_refused_by_path(
    tmp_path: Path, body: str
) -> None:
    planted = tmp_path / "tests" / "ci" / "test_planted.py"
    planted.parent.mkdir(parents=True)
    planted.write_text(f"URL = {RAW_URL!r}\n{body}", encoding="utf-8")
    assert direct_outside_downloads(tmp_path) == ["tests/ci/test_planted.py"]


@pytest.mark.parametrize(
    "body",
    [
        f"URL = {RAW_URL!r}\ndownload_outside_file(URL)\n",
        "from urllib.request import urlopen\nurlopen('http://127.0.0.1:1')\n",
        f"URL = {RAW_URL!r}\nimport subprocess\nsubprocess.run(['git', 'status'])\n",
    ],
    ids=["through-the-helper", "another-host", "another-program"],
)
def test_outside_download_scan_accepts_a_file_with_none(
    tmp_path: Path, body: str
) -> None:
    planted = tmp_path / "tests" / "test_planted.py"
    planted.parent.mkdir(parents=True)
    planted.write_text(body, encoding="utf-8")
    assert direct_outside_downloads(tmp_path) == []


def test_outside_download_tree_has_no_download_of_its_own() -> None:
    for reader in KNOWN_READERS:
        assert _names_the_raw_file_host(REPO_ROOT / reader), reader
    assert direct_outside_downloads(REPO_ROOT) == []
