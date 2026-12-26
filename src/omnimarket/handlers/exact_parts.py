# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load exactly the files that one version of onex is made of (OMN-26620 AC229 to AC231).

Every release of onex brings the list of its parts, each with its address, size and sha256.
So nothing has to be chosen while a person waits, only the files that differ are loaded, and
the numbers on the screen are those of the bytes that have arrived. What has arrived stays in
the folder when a load is stopped, fails or is killed: the next one goes on there, also in the
middle of a file. Two loads at the same time share the work, for each holds the lock of the
file it writes. Whoever needs the folder holds that too, so nobody takes it away meanwhile.

Standard library only: the installer carries this text and runs it with the Python that uv
brought. It stands in a shell script between single quotes, so it has no backticks.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import http.client
import json
import os
import platform
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import IO, Any, NamedTuple
from urllib.parse import urlsplit

__all__ = [
    "Pace",
    "Part",
    "PartsError",
    "PartsList",
    "clear",
    "in_use",
    "listed",
    "load",
    "loaded",
    "read_list",
    "reason",
    "this_system",
    "trusted",
]

#: A connection on which nothing arrives for so many seconds is given up for a new one.
SILENCE = 15
#: So many seconds are tried again before a load gives up, counted from the last byte
#: that was new.
PATIENCE = 60
#: The same before the first byte: without internet a person hears it soon.
FIRST_PATIENCE = 6
_PIECE = 65536
_WHEEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+!-]*\.whl")
#: An answer after which it makes no sense to ask again.
_FINAL = {
    401: "refused",
    403: "refused",
    404: "gone",
    407: "proxy",
    410: "gone",
    451: "refused",
}
#: What Python says when an address, or the one of a proxy, is none.
_NO_ADDRESS = (ValueError, http.client.InvalidURL)
#: Where a system may keep the certificates it trusts, when Python finds none.
_CERTIFICATES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
    "/etc/ssl/ca-bundle.pem",
)
_FULL = (errno.ENOSPC, errno.EDQUOT, errno.EFBIG)
_NOT_OURS = (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOTDIR, errno.EEXIST)


class Part(NamedTuple):
    """One file that onex is made of."""

    name: str
    version: str
    address: str
    size: int
    sha256: str
    #: Its size on the disk once it is installed.
    unpacked: int = 0

    @property
    def file(self) -> str:
        return self.address.rpartition("/")[2]


class PartsList(NamedTuple):
    """What a release says about itself, for one kind of computer."""

    #: The version of Python that the parts were chosen for.
    python: str
    parts: tuple[Part, ...]
    #: What is new, in a few short lines.
    news: tuple[str, ...]


class PartsError(Exception):
    """Why a load ended before everything was there: one word, and what was seen for the log.

    offline, server, proxy, certificate: nothing came from the address. gone, refused: it
    does not give this file. damaged: what came is not the file. space, folder: it could not
    be written. list: the list is not one of ours. stopped: somebody stopped it.
    """

    def __init__(self, kind: str, detail: object = "") -> None:
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail


class Pace:
    """How fast the bytes arrive, seen over the last seconds, and how long the rest takes.

    Nothing is said before the bytes were seen for the seconds in after.
    """

    def __init__(
        self, over: float, after: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._over = over
        self._after = after
        self._clock = clock
        self._seen: deque[tuple[float, int]] = deque()

    def told(self, there: int) -> None:
        now = self._clock()
        self._seen.append((now, there))
        while len(self._seen) > 2 and self._seen[1][0] <= now - self._over:
            self._seen.popleft()

    @property
    def speed(self) -> float | None:
        """Bytes a second; None while too little was seen, and 0 when nothing arrives."""
        if not self._seen:
            return None
        (began, before), (now, there) = self._seen[0], self._seen[-1]
        if now - began < self._after:
            return None
        return max(there - before, 0) / (now - began)

    def left(self, rest: int) -> float | None:
        """Seconds until the rest is there at this speed; None when that cannot be said."""
        speed = self.speed
        return rest / speed if speed else None


def this_system() -> tuple[str, tuple[int, ...]]:
    """What this kind of computer is called in the list, and the version of its system:
    of macOS, or of the C library on Linux. An empty name when onex has no parts for it."""
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        name, version = {"arm64": "macos-arm64"}.get(machine, ""), platform.mac_ver()[0]
    else:
        known = {
            "x86_64": "linux-x86_64",
            "aarch64": "linux-arm64",
            "arm64": "linux-arm64",
        }
        name, version = known.get(machine, ""), ""
        with contextlib.suppress(ValueError, OSError):  # another C library than glibc
            version = (os.confstr("CS_GNU_LIBC_VERSION") or "").rpartition(" ")[2]
    return name, _numbers(version)


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(number) for number in re.findall(r"\d+", version)[:2])


def read_list(wheel: IO[bytes] | Path) -> str | None:
    """The list that the package omninode-onex brings, or None when it has none."""
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if name.endswith(".dist-info/extra_metadata/parts.json"):
                return archive.read(name).decode()
    return None


def listed(text: str, system: tuple[str, tuple[int, ...]]) -> PartsList | None:
    """The parts for this system out of the text of a list, or None when it has none for it.

    Raises PartsError when the text is not a list of ours.
    """
    try:
        told = json.loads(text)
        if told.get("format") != 1:  # none yet, or one of a later onex
            return None
        ours = told["systems"].get(system[0])
        if ours is None or not system[1] or system[1] < _numbers(ours["oldest"]):
            return None
        rows = [told["files"][number] for number in ours["files"]]
        return PartsList(
            str(told["python"]),
            tuple(
                Part(
                    str(name),
                    str(version),
                    str(address),
                    int(size),
                    str(digest),
                    int(room),
                )
                for name, version, address, size, digest, room in rows
            ),
            tuple(str(line) for line in told.get("news", ())),
        )
    except (
        ArithmeticError,
        AttributeError,
        LookupError,
        RecursionError,
        TypeError,
        ValueError,
    ) as error:
        raise PartsError("list", repr(error)) from error


def _on_the_web(address: str) -> bool:
    try:
        return urlsplit(address).scheme in ("https", "http")
    except ValueError:  # not an address at all
        return False


def loaded(parts: Sequence[Part], folder: Path) -> int:
    """How many bytes of the parts are in the folder already. A whole file counts only when
    it is the right one."""
    count = 0
    for part in parts:
        with contextlib.suppress(OSError):
            if _is(folder / part.file, part):
                count += part.size
            else:
                count += min((folder / f"{part.file}.part").stat().st_size, part.size)
    return count


def _hold(folder: Path, how: int) -> int | None:
    """The folder, opened and locked. None when it is gone, or when another has it."""
    try:
        number = os.open(folder, os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        fcntl.flock(number, how)
    except BlockingIOError:
        os.close(number)
        return None
    except OSError:  # a file system that knows no locks
        pass
    # It may have been taken away between the two steps above.
    with contextlib.suppress(FileNotFoundError):
        if os.path.samestat(os.fstat(number), folder.stat()):
            return number
    os.close(number)
    return None


@contextlib.contextmanager
def in_use(folder: Path) -> Iterator[None]:
    """Have the folder of the parts, and let nobody clear it meanwhile. Raises PartsError."""
    held = None
    try:
        while held is None:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            held = _hold(folder, fcntl.LOCK_SH)
    except OSError as error:
        raise _of_the_disk(error) from error
    try:
        yield
    finally:
        os.close(held)


def clear(folder: Path, but: Sequence[Part] = ()) -> None:
    """Remove what was loaded, except for these parts. All of it stays while another load
    or installation needs the folder, and what cannot be removed stays too."""
    wanted = {name for part in but for name in (part.file, f"{part.file}.part")}
    with contextlib.suppress(OSError):
        held = _hold(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if held is None:
            return
        try:
            for file in folder.iterdir():
                if file.name not in wanted:
                    file.unlink()
            if not wanted:
                folder.rmdir()
        finally:
            os.close(held)


def load(
    parts: Sequence[Part],
    folder: Path,
    told: Callable[[int, int], None] | None = None,
    *,
    opener: Callable[..., Any],
    stop: threading.Event | None = None,
    together: int = 8,
    speed: float | None = None,
) -> None:
    """Have every part in the folder, whole and checked. What is there is not loaded again.

    opener opens an address. The caller hands it in (urllib.request.urlopen); this module has
    none of its own.
    told hears five times a second how many bytes are there and how many there are in all.
    together is how many files arrive at the same time, speed the most bytes a second.
    Raises PartsError.
    """
    for part in parts:
        if not _WHEEL.fullmatch(part.file) or not _on_the_web(part.address):
            raise PartsError("list", part.address)
    with in_use(folder):
        work = _Work(
            sorted(parts, key=lambda part: -part.size), folder, opener, speed, together
        )
        everything = sum(part.size for part in parts)
        hands = [
            threading.Thread(target=work.do, daemon=True)
            for _ in range(min(together, len(parts)))
        ]
        try:
            for hand in hands:
                hand.start()
            there = -1
            while there < everything or any(hand.is_alive() for hand in hands):
                for hand in hands:
                    hand.join(0.2 / len(hands))
                if work.failed:
                    raise work.failed[0]
                if stop is not None and stop.is_set():
                    raise PartsError("stopped")
                there = max(there, sum(work.there(part) for part in parts))
                if told is not None:
                    told(there, everything)
        finally:
            work.over.set()


class _Work:
    """The parts that are still to come, for the threads that fetch them."""

    def __init__(
        self,
        parts: list[Part],
        folder: Path,
        opener: Callable[..., Any],
        speed: float | None,
        together: int,
    ) -> None:
        self.failed: list[PartsError] = []
        #: Set when the load has ended, whatever the reason.
        self.over = threading.Event()
        self._parts = parts
        self._next = iter(parts)
        self._turn = threading.Lock()
        self._folder = folder
        self._opener = opener
        self._speed = speed / together if speed else None
        self._trusted = trusted()
        self._ready: set[Part] = set()
        #: When the last new byte arrived, and whether one has at all.
        self._heard = time.monotonic()
        self._any = False
        #: The most bytes that were there of a part. A network that cuts every answer
        #: brings the same ones again and again: those are not new.
        self._most: dict[Part, int] = {}

    def there(self, part: Part) -> int:
        """How many bytes of a part are there, whoever has loaded them."""
        if part in self._ready:
            return part.size
        with contextlib.suppress(OSError):
            return min((self._folder / f"{part.file}.part").stat().st_size, part.size)
        return 0

    def do(self) -> None:
        """Fetch one part after another until none is left or the load has ended."""
        while not self.over.is_set():
            with self._turn:
                part = next(self._next, None)
            if part is None:
                return
            try:
                if self._have(part):
                    self._ready.add(part)
            except PartsError as error:
                self.failed.append(error)
            except OSError as error:
                self.failed.append(_of_the_disk(error))

    def _have(self, part: Part) -> bool:
        """Get the part and give it its name once it is right; False when the load has ended."""
        ready = self._folder / part.file
        if _is(ready, part):
            return True
        half = self._folder / f"{part.file}.part"
        wrong = 0
        while not self.over.is_set():
            with _held(half) as file:
                if _is(ready, part):  # another load has just given it its name
                    if file is not None:
                        half.unlink()
                    return True
                if file is None:  # another load has it: its bytes count here too
                    self.over.wait(0.2)
                    continue
                if not self._fill(file, part):
                    continue
                if _is(half, part):
                    half.replace(ready)
                    return True
                file.truncate(0)
                self._most.pop(part, None)
            wrong += 1
            if wrong > 1:
                raise PartsError("damaged", part.file)
        return False

    def _fill(self, file: IO[bytes], part: Part) -> bool:
        """Load what the file lacks; False when that has not come to its end."""
        there = file.seek(0, os.SEEK_END)
        if there > part.size:
            there = file.truncate(0)
        if there == part.size:
            return True
        try:
            with self._ask(part, there) as answer:
                if there and not _goes_on(answer, there):
                    there = file.truncate(0)
                file.seek(there)
                while piece := answer.read1(_PIECE):
                    if self.over.is_set():
                        return False
                    there += len(piece)
                    if (
                        there > part.size
                    ):  # not the file of the list: its sha256 says so
                        return True
                    file.write(piece)
                    if there > self._most.get(part, 0):
                        self._most[part] = there
                        self._heard, self._any = time.monotonic(), True
                    if self._speed:
                        self.over.wait(len(piece) / self._speed)
                if there < part.size:
                    raise http.client.IncompleteRead(b"", part.size - there)
        except (http.client.HTTPException, OSError, ValueError) as error:
            if isinstance(error, OSError) and error.errno in _FULL:
                raise
            self._again(error, part)
        return there == part.size

    def _ask(self, part: Part, first: int) -> Any:
        """The answer to a request for the part, or for the rest of it from a byte on."""
        rest = {"Range": f"bytes={first}-"} if first else {}
        request = urllib.request.Request(
            part.address,
            headers={"User-Agent": "onex", "Accept-Encoding": "identity", **rest},
        )
        return self._opener(request, timeout=SILENCE, context=self._trusted)

    def _again(self, error: Exception, part: Part) -> None:
        """Wait a little for another try, or say why there is none."""
        patience = PATIENCE if self._any else min(PATIENCE, FIRST_PATIENCE)
        if _for_good(error) or time.monotonic() - self._heard > patience:
            kind = reason(error, part.address)
            raise PartsError(kind, f"{part.file}: {error!r}") from error
        self.over.wait(0.5)


@contextlib.contextmanager
def _held(half: Path) -> Iterator[IO[bytes] | None]:
    """The file for the bytes that arrive, held alone; None while another load has it."""
    if half.is_symlink():
        half.unlink()
    number = os.open(half, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(number, "r+b", buffering=0) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        except OSError:  # a file system that knows no locks
            pass
        # The other load may have given it its name between the two steps above.
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(os.fstat(number), half.stat()):
                yield file
                return
        yield None


def _is(path: Path, part: Part) -> bool:
    """Whether the file at path is the part, by its sha256."""
    try:
        with path.open("rb") as file:
            if os.fstat(file.fileno()).st_size != part.size:
                return False
            return hashlib.file_digest(file, "sha256").hexdigest() == part.sha256
    except FileNotFoundError:
        return False


def _goes_on(answer: Any, first: int) -> bool:
    """Whether the server sends the rest that was asked for, and not the whole file again."""
    said = answer.headers.get("Content-Range") or ""
    return answer.status == 206 and said.startswith(f"bytes {first}-")


def _for_good(error: Exception) -> bool:
    """Whether another try would get the same answer. A connection that broke is no answer,
    also when there is a proxy between."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code in _FINAL
    if isinstance(error, _NO_ADDRESS):
        return True
    seen = getattr(error, "reason", error)
    return isinstance(seen, ssl.SSLCertVerificationError) or "407" in str(seen)


def reason(error: Exception, address: str) -> str:
    """The word for why nothing came from the address."""
    if isinstance(error, urllib.error.HTTPError):
        return _FINAL.get(error.code, "server")
    seen = getattr(error, "reason", error)
    if isinstance(seen, ssl.SSLCertVerificationError):
        return "certificate"
    parts = urlsplit(address)
    if parts.scheme in urllib.request.getproxies() and not urllib.request.proxy_bypass(
        parts.hostname or ""
    ):
        return "proxy"
    return "list" if isinstance(error, _NO_ADDRESS) else "offline"


def _of_the_disk(error: OSError) -> PartsError:
    kind = "space" if error.errno in _FULL else "folder"
    return PartsError(kind, f"{error.filename or ''}: {error!r}")


def trusted() -> ssl.SSLContext:
    """What this computer trusts. A Python that uv brought may look in another place for it."""
    context = ssl.create_default_context()
    if ssl.get_default_verify_paths().cafile is None:
        for place in _CERTIFICATES:
            with contextlib.suppress(OSError):
                context.load_verify_locations(place)
                break
    return context
