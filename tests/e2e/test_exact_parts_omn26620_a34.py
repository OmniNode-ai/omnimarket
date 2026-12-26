# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The files of a new onex are loaded once, exactly, and with true numbers (OMN-26620
AC229 to AC231).

A server on this computer hands out the files and counts what it sends. Failure modes,
listed before the code:

  L1  a load that was stopped, killed or cut off starts again from nothing.
  L2  a file that was damaged on the way, or on the disk since, is taken for the right one.
  L3  the server answers with the whole file although the rest was asked for, and the two
      are put together.
  L4  a file ends too early, or goes on for longer than the list says.
  L5  the connection stays open and nothing arrives, and the load waits for ever.
  L6  two loads at the same time write into the same file, or load everything twice, one
      takes away what the other has just finished, or the one that is left waits for ever
      for one that was killed. An installation that has ended takes the folder away in
      which another load still works.
  L7  every trouble is "no internet": a file that was withdrawn, a company's proxy or its
      certificate, a folder that cannot be written, a full disk.
  L8  the numbers follow the clock and not the bytes: a time left is claimed while nothing
      arrives, or the speed is made up.
  L9  a stop is only felt when the running file has arrived.
  L10 a name in the list leads out of the folder, or an address to something else than a
      server.
  L11 a network that cuts every answer, or sends a page of its own, is asked thousands of
      times without a pause, and the load never ends (seen in review: 20,851 requests in 150
      seconds).
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import signal
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.handlers import exact_parts
from omnimarket.handlers.exact_parts import (
    Pace,
    Part,
    PartsError,
    clear,
    listed,
)
from tests.e2e.slow_package_index import PackageIndex

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(120)]

LARGE, SMALL = 1_600_000, 40_000

#: The load with the way to open an address that onex and its installer hand in.
load = functools.partial(exact_parts.load, opener=urllib.request.urlopen)

#: A load in a program of its own, for the tests that kill it or run two of them.
_LOAD = """
import json, resource, signal, sys, urllib.request
from pathlib import Path
from omnimarket.handlers.exact_parts import Part, PartsError, load
signal.signal(signal.SIGINT, signal.default_int_handler)  # a test run may ignore it
if len(sys.argv) > 3:
    resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[3]), int(sys.argv[3])))
try:
    load(
        [Part(*row) for row in json.loads(sys.argv[1])],
        Path(sys.argv[2]),
        opener=urllib.request.urlopen,
    )
except PartsError as error:
    print(error.kind)
"""


@pytest.fixture
def index(tmp_path: Path) -> Iterator[PackageIndex]:
    with PackageIndex(tmp_path / "wheels") as served:
        served.add("large-part", "1.0", {"large.bin": os.urandom(LARGE)})
        served.add("small-part", "2.0", {"small.bin": os.urandom(SMALL)})
        yield served


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "parts"


def _part(index: PackageIndex, name: str = "large-part", version: str = "1.0") -> Part:
    wheel = index.wheel(name, version)
    content = wheel.read_bytes()
    return Part(
        name,
        version,
        f"{index.url}/files/{wheel.name}",
        len(content),
        hashlib.sha256(content).hexdigest(),
    )


def _both(index: PackageIndex) -> list[Part]:
    return [_part(index), _part(index, "small-part", "2.0")]


def _right(folder: Path, part: Part) -> bool:
    content = (folder / part.file).read_bytes()
    return hashlib.sha256(content).hexdigest() == part.sha256


def _in_a_program(folder: Path, parts: list[Part], *more: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", _LOAD, json.dumps(parts), str(folder), *more],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _until(index: PackageIndex, part: Part, sent: int) -> None:
    end = time.monotonic() + 30
    while index.sent[part.file] < sent:
        assert time.monotonic() < end, dict(index.sent)
        time.sleep(0.01)


def test_ac229_every_part_is_there_and_right(index: PackageIndex, folder: Path) -> None:
    parts = _both(index)
    load(parts, folder)
    assert all(_right(folder, part) for part in parts)
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        part.file for part in parts
    )
    assert len(index.asked) == 2, index.asked
    load(parts, folder)
    assert len(index.asked) == 2, "what is there is not loaded again"


@pytest.mark.parametrize(
    "how", ["stopped", "killed", "cut off", "cut off behind a proxy"]
)
def test_ac230_a_load_goes_on_in_the_middle_of_a_file(
    index: PackageIndex, folder: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """L1, L9."""
    part = _part(index)
    index.rate = 800_000
    if "proxy" in how:
        monkeypatch.setenv("http_proxy", index.url)
        monkeypatch.setenv("no_proxy", "")
    if how == "killed":
        running = _in_a_program(folder, [part])
        _until(index, part, part.size // 2)
        running.kill()
        running.wait()
    else:
        stop = threading.Event()
        said: list[str] = []

        def run() -> None:
            try:
                load([part], folder, stop=stop)
            except PartsError as error:
                said.append(error.kind)

        at_work = threading.Thread(target=run)
        at_work.start()
        _until(index, part, part.size // 2)
        if how == "stopped":
            stop.set()
            at_work.join(1)
            assert not at_work.is_alive(), "a stop is felt at once"
            assert said == ["stopped"]
        else:
            index.gone = True
            time.sleep(1)
            index.gone = False
            at_work.join(30)
            assert said == []
    end = time.monotonic() + 30
    while index.at_work:  # the server hears of the end with its next piece
        assert time.monotonic() < end
        time.sleep(0.01)
    index.rate = None
    load([part], folder)
    assert _right(folder, part)
    # What was on its way when the load ended is sent again, and no more.
    assert index.sent[part.file] < part.size + 400_000, dict(index.sent)
    assert any("bytes=" in line for line in index.asked), index.asked


def test_ac229_a_file_that_was_damaged_on_the_way_is_loaded_again(
    index: PackageIndex, folder: Path
) -> None:
    """L2."""
    part = _part(index)
    index.wrong[part.file] = "damaged once"
    load([part], folder)
    assert _right(folder, part)


def test_ac229_what_another_load_has_just_finished_stays(
    index: PackageIndex, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L6: the file gets its name right after this load has looked for it."""
    part = _part(index, "small-part", "2.0")
    look, looks = exact_parts._is, []

    def looked(path: Path, wanted: Part) -> bool:
        found = look(path, wanted)
        if not looks:
            path.write_bytes(index.wheel("small-part", "2.0").read_bytes())
        looks.append(path)
        return found

    monkeypatch.setattr(exact_parts, "_is", looked)
    load([part], folder)
    assert looks[0] == folder / part.file
    assert index.asked == [], "it was taken away and loaded again"
    assert [path.name for path in folder.iterdir()] == [part.file]


@pytest.mark.parametrize("wrong", ["damaged", "long"])
def test_ac229_a_file_that_stays_wrong_is_never_given_out(
    index: PackageIndex, folder: Path, wrong: str
) -> None:
    """L2, L4: neither its name nor more bytes than the list says are on the disk."""
    part = _part(index)
    index.wrong[part.file] = wrong
    with pytest.raises(PartsError) as refused:
        load([part], folder)
    assert refused.value.kind == "damaged"
    assert part.file in str(refused.value.detail)
    assert not (folder / part.file).exists()
    assert sum(path.stat().st_size for path in folder.iterdir()) <= part.size


def test_ac229_a_file_that_was_damaged_on_the_disk_is_loaded_again(
    index: PackageIndex, folder: Path
) -> None:
    """L2."""
    part = _part(index)
    load([part], folder)
    with (folder / part.file).open("r+b") as file:
        file.seek(1000)
        file.write(b"something else")
    load([part], folder)
    assert _right(folder, part)
    assert len(index.asked) == 2


@pytest.mark.parametrize("wrong", ["short", "silent"])
def test_ac230_a_connection_that_ends_or_falls_silent_is_taken_up_again(
    index: PackageIndex, folder: Path, wrong: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L4, L5."""
    monkeypatch.setattr(exact_parts, "SILENCE", 1)
    part = _part(index)
    index.wrong[part.file] = wrong
    load([part], folder)
    assert _right(folder, part)
    assert index.sent[part.file] < part.size + 100_000


def test_ac230_a_server_that_only_sends_whole_files_is_no_trouble(
    index: PackageIndex, folder: Path
) -> None:
    """L3."""
    part = _part(index)
    index.whole = True
    index.wrong[part.file] = "short"
    load([part], folder)
    assert _right(folder, part)


def test_ac230_the_rest_from_another_place_is_not_put_together(
    index: PackageIndex, folder: Path
) -> None:
    """L3: the answer says that it begins with the first byte."""
    part = _part(index)
    folder.mkdir()
    right = index.wheel("large-part", "1.0").read_bytes()
    (folder / f"{part.file}.part").write_bytes(right[: part.size // 2])
    index.wrong[part.file] = "from the start"
    load([part], folder)
    assert _right(folder, part)
    assert len(index.asked) == 1, "a file put together wrong was loaded once more"


@pytest.mark.parametrize("wrong", ["always short", "nothing", "a page"])
def test_ac236_a_network_that_never_sends_the_file_is_given_up(
    index: PackageIndex, folder: Path, wrong: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L11."""
    monkeypatch.setattr(exact_parts, "PATIENCE", 2)
    monkeypatch.setattr(exact_parts, "FIRST_PATIENCE", 1)
    part = _part(index, "small-part", "2.0")
    index.wrong[part.file] = wrong
    stop = threading.Event()
    ends = threading.Timer(30, stop.set)
    ends.start()
    try:
        with pytest.raises(PartsError) as refused:
            load([part], folder, stop=stop)
    finally:
        ends.cancel()
    assert refused.value.kind == "offline"
    assert len(index.asked) < 60, "it is asked again without a pause"


def test_ac230_the_folder_stays_while_a_load_works_in_it(
    index: PackageIndex, folder: Path
) -> None:
    """L6."""
    parts = _both(index)
    index.rate = 800_000
    said: list[PartsError] = []

    def run() -> None:
        try:
            load(parts, folder)
        except PartsError as error:
            said.append(error)

    at_work = threading.Thread(target=run)
    at_work.start()
    _until(index, parts[0], parts[0].size // 2)
    clear(folder)
    at_work.join(30)
    assert said == []
    assert all(_right(folder, part) for part in parts)
    assert index.sent.total() == sum(part.size for part in parts), dict(index.sent)
    clear(folder, parts[:1])
    assert [path.name for path in folder.iterdir()] == [parts[0].file]
    clear(folder)
    assert not folder.exists()
    clear(folder)


def test_ac230_two_loads_at_the_same_time_share_the_work(
    index: PackageIndex, folder: Path
) -> None:
    """L6."""
    parts = _both(index)
    index.rate = 1_500_000
    both = [_in_a_program(folder, parts) for _ in range(2)]
    assert [one.communicate(timeout=60)[0] for one in both] == ["", ""]
    assert all(_right(folder, part) for part in parts)
    assert index.sent.total() == sum(part.size for part in parts), dict(index.sent)


def test_ac230_when_one_of_two_loads_is_killed_the_other_goes_on(
    index: PackageIndex, folder: Path
) -> None:
    """L6."""
    part = _part(index)
    index.rate = 600_000
    first = _in_a_program(folder, [part])
    _until(index, part, part.size // 4)
    second = _in_a_program(folder, [part])
    time.sleep(1)
    first.kill()
    first.wait()
    assert second.communicate(timeout=60)[0] == ""
    assert _right(folder, part)
    assert index.sent[part.file] < part.size + 400_000, dict(index.sent)


@pytest.mark.parametrize(
    ("answer", "kind"),
    [("404", "gone"), ("403", "refused"), ("407", "proxy"), ("503", "server")],
)
def test_ac236_a_server_that_refuses_is_named(
    index: PackageIndex,
    folder: Path,
    answer: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L7."""
    monkeypatch.setattr(exact_parts, "PATIENCE", 2)
    part = _part(index)
    index.wrong[part.file] = answer
    with pytest.raises(PartsError) as refused:
        load([part], folder)
    assert refused.value.kind == kind


def test_ac236_no_internet_is_said_within_seconds(folder: Path) -> None:
    """L7: with onex's own patience."""
    began = time.monotonic()
    nowhere = Part(
        "a", "1", "http://nowhere.invalid/a-1-py3-none-any.whl", 10, "0" * 64
    )
    with pytest.raises(PartsError) as refused:
        load([nowhere], folder)
    assert refused.value.kind == "offline"
    assert time.monotonic() - began < 20


def test_ac236_a_proxy_that_does_not_answer_is_named(
    index: PackageIndex, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L7: port 9 of this computer takes no connection."""
    monkeypatch.setattr(exact_parts, "PATIENCE", 2)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "")
    with pytest.raises(PartsError) as refused:
        load([_part(index)], folder)
    assert refused.value.kind == "proxy"


def test_ac236_a_certificate_that_nobody_knows_is_named(
    index: PackageIndex, folder: Path, tmp_path: Path
) -> None:
    """L7: as behind a company's proxy that reads along."""
    made = subprocess.run(
        [
            *("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"),
            *("-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"),
            *("-keyout", str(tmp_path / "key"), "-out", str(tmp_path / "own.pem")),
        ],
        capture_output=True,
        check=False,
    )
    if made.returncode:
        pytest.skip("no openssl to make a certificate with")
    secured = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    secured.minimum_version = ssl.TLSVersion.TLSv1_2
    secured.load_cert_chain(tmp_path / "own.pem", tmp_path / "key")
    index._server.socket = secured.wrap_socket(index._server.socket, server_side=True)
    part = _part(index)
    part = part._replace(address=part.address.replace("http://", "https://"))
    with pytest.raises(PartsError) as refused:
        load([part], folder)
    assert refused.value.kind == "certificate"


def test_ac236_a_full_disk_is_said_and_what_arrived_stays(
    index: PackageIndex, folder: Path
) -> None:
    """L7: the largest file that the program may write is smaller than the part."""
    part = _part(index)
    told = _in_a_program(folder, [part], str(LARGE // 2)).communicate(timeout=60)[0]
    assert told.strip() == "space"
    assert 0 < sum(path.stat().st_size for path in folder.iterdir()) <= LARGE // 2


def test_ac236_a_folder_that_cannot_be_written_is_named(
    index: PackageIndex, folder: Path
) -> None:
    """L7."""
    folder.mkdir()
    folder.chmod(0o500)
    if os.access(folder, os.W_OK):
        pytest.skip("this account may write everywhere")
    try:
        with pytest.raises(PartsError) as refused:
            load([_part(index)], folder)
        assert refused.value.kind == "folder"
    finally:
        folder.chmod(0o700)


def test_ac231_the_numbers_come_from_the_bytes(
    index: PackageIndex, folder: Path
) -> None:
    """L8."""
    parts = _both(index)
    everything = sum(part.size for part in parts)
    index.rate = 400_000
    pace, seen = Pace(5, 1), []

    def told(there: int, wanted: int) -> None:
        assert wanted == everything
        assert there <= index.sent.total()
        pace.told(there)
        seen.append((there, pace.speed, pace.left(wanted - there)))

    load(parts, folder, told)
    there = [one[0] for one in seen]
    assert there == sorted(there)
    assert there[-1] == everything
    assert len(set(there)) > 8, "the numbers move while a file is on its way"
    _, speed, left = min(seen, key=lambda one: abs(one[0] - everything * 0.75))
    assert speed is not None
    assert 0.6 * index.rate < speed < 1.4 * index.rate
    assert left is not None
    assert left < 3


def test_ac231_no_time_is_claimed_while_nothing_arrives() -> None:
    """L8."""
    now = [100.0]
    pace = Pace(5, 1, clock=lambda: now[0])
    assert (pace.speed, pace.left(1000)) == (None, None)
    pace.told(0)
    now[0] += 0.2
    pace.told(500_000)
    assert pace.speed is None, "a fifth of a second says nothing"
    now[0] += 1.8
    pace.told(2_000_000)
    assert pace.speed == pytest.approx(1_000_000, rel=0.01)
    assert pace.left(4_000_000) == pytest.approx(4, rel=0.01)
    for _ in range(40):
        now[0] += 0.2
        pace.told(2_000_000)
    assert pace.left(4_000_000) is None, "nothing has come for eight seconds"


def test_ac234_a_quiet_load_keeps_to_its_speed(
    index: PackageIndex, folder: Path
) -> None:
    part = _part(index)
    began = time.monotonic()
    load([part], folder, together=1, speed=800_000)
    assert time.monotonic() - began > 0.8 * part.size / 800_000
    assert _right(folder, part)


@pytest.mark.parametrize(
    "text",
    [
        "{no list",
        "[" * 100_000,
        '{"format": 1}',
        (
            '{"format": 1, "python": "3.12", "systems": {"a": {"oldest": "2", "files": [0]}},'
            ' "files": [["a", "1", "https://a/a.whl", 1e999, "0", 0]]}'
        ),
    ],
    ids=["no list", "too deep", "nothing in it", "no size"],
)
def test_ac229_a_text_that_is_no_list_is_said_to_be_that(text: str) -> None:
    """L10."""
    with pytest.raises(PartsError) as refused:
        listed(text, ("a", (3,)))
    assert refused.value.kind == "list"


@pytest.mark.parametrize(
    "address",
    [
        "file:///etc/hosts.whl",
        "http://127.0.0.1/files/",
        "http://127.0.0.1/files/..",
        "http://127.0.0.1/files/.lock",
        "http://127.0.0.1/files/a%2F..%2Fb.whl",
        "http://[bad/a-1-py3-none-any.whl",
    ],
)
def test_ac229_an_address_that_leads_elsewhere_is_refused(
    folder: Path, address: str
) -> None:
    """L10."""
    with pytest.raises(PartsError) as refused:
        load([Part("a", "1", address, 10, "0" * 64)], folder)
    assert refused.value.kind == "list"


def _ends(part: Part, folder: Path) -> str:
    """Why the load ended by itself. Whatever is still at work after 20 seconds is stopped."""
    stop = threading.Event()
    late = threading.Timer(20, stop.set)
    late.start()
    try:
        with pytest.raises(PartsError) as refused:
            load([part], folder, stop=stop)
    finally:
        late.cancel()
    return refused.value.kind


@pytest.mark.parametrize(
    "address",
    [
        f"http://{'a' * 70}.invalid/a-1-py3-none-any.whl",
        "http://127..0.1/a-1-py3-none-any.whl",
        "http://127.0.0.1:9/\u00e9/a-1-py3-none-any.whl",
    ],
    ids=["too long", "a gap", "a letter"],
)
def test_ac229_an_address_that_nobody_can_have_ends_the_load(
    folder: Path, address: str
) -> None:
    """L10: Python refuses to ask for it, and there is nothing to wait for."""
    assert _ends(Part("a", "1", address, 10, "0" * 64), folder) == "list"


def test_ac236_a_proxy_that_is_written_wrong_is_named(
    index: PackageIndex, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L7."""
    monkeypatch.setenv("http_proxy", "http://proxy..corp:8080")
    monkeypatch.setenv("no_proxy", "")
    assert _ends(_part(index), folder) == "proxy"


def test_ac229_a_link_in_the_folder_is_not_followed(
    index: PackageIndex, folder: Path, tmp_path: Path
) -> None:
    """L10."""
    part = _part(index)
    other = tmp_path / "somebody's file"
    other.write_text("keep this", encoding="utf-8")
    folder.mkdir()
    (folder / f"{part.file}.part").symlink_to(other)
    load([part], folder)
    assert other.read_text(encoding="utf-8") == "keep this"
    assert _right(folder, part)


def test_ac232_ctrl_c_ends_a_load_at_once(index: PackageIndex, folder: Path) -> None:
    """L9: in a program of its own, as the installer runs it."""
    part = _part(index)
    index.rate = 100_000
    running = _in_a_program(folder, [part])
    _until(index, part, 80_000)
    began = time.monotonic()
    running.send_signal(signal.SIGINT)
    running.wait(5)
    assert time.monotonic() - began < 2
