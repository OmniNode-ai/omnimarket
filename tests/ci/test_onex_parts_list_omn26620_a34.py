# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The release run writes the list of the parts of onex, or releases nothing (OMN-26620 AC238).

The real uv, the real installer, a package index on this computer and tiny wheels.

Failure modes, listed before the code. Writing the list:
  W1  a file on the index is not the file it describes (other bytes, longer, gone).
  W2  a release of a part was withdrawn.
  W3  a file has the right sha256 and cannot be opened, or is another package than its name.
  W4  a part has no wheel for the oldest system that onex supports.
  W5  the file that is listed needs a part that the list does not bring, or another version of
      it: uv reads the needs from what the index says, not from the file.
  W6  a part is listed that nothing needs.
  W7  a marker or an extra is read for the wrong system, so a system gets too much or too little.
  W8  another wheel than the best one for the oldest system is listed.
  W9  a list that was refused replaces the placeholder all the same.
  W10 the built package holds no list, the placeholder or another list.
  W11 the release notes say nothing for the window of /update, so nobody sees what is new.
Trying the release:
  T1  the new onex cannot be installed, or what is installed names another version.
  T2  the update of the release before fails, hangs, or says it went well and changes nothing.
  T3  the list lacks a file, so an install by the list fails.
  T4  the release before reads no list and is not given the folder, or reads one and is.
  T5  a second run, after the upload, takes the new release for the one before.
  T6  the run takes settings or the home of whoever started it.
The release workflow:
  R1  a step is missing, or comes after what it has to protect.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.exact_parts import listed, read_list
from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
    HandlerOnexInstallerRender,
)
from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
    ModelOnexInstallerRequest,
)
from tests.e2e.slow_package_index import PackageIndex
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import _PARTS

pytestmark = [pytest.mark.unit, pytest.mark.timeout(300)]

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = ROOT / "packages/omninode-onex"
NODE = "omnimarket.nodes.node_onex_release_parts_effect"
RUNTIME = [sys.executable, "-m", f"{NODE}.runtime_onex_release_parts"]
PLACEHOLDER = "{}\n"
OLDEST = {
    "macos-arm64": (11, 0),
    "linux-x86_64": (2, 28),
    "linux-arm64": (2, 28),
}


class Index(PackageIndex):
    """The test index with several wheels per version, and files that can disagree."""

    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        #: Bytes served and described instead of the file of this name.
        self.other: dict[str, bytes] = {}
        #: What the index says a file needs, instead of what the file says.
        self.told: dict[str, str] = {}
        #: File names that were withdrawn.
        self.yanked: set[str] = set()

    def tagged(self, name: str, version: str, *tags: str, **how: Any) -> None:
        """One wheel for each tag, in place of the pure one."""
        self.add(name, version, how.pop("files", {}), **how)
        made = self.wheel(name, version)
        targets = [made.with_name(f"{name}-{version}-{tag}.whl") for tag in tags]
        for target in targets:
            if target != made:
                shutil.copy(made, target)
        if made not in targets:
            made.unlink()

    def _wheels(self, name: str, version: str) -> list[Path]:
        return sorted(self.folder.glob(f"{name.replace('-', '_')}-{version}-*.whl"))

    def _bytes(self, wheel: Path) -> bytes:
        return self.other.get(wheel.name, wheel.read_bytes())

    def _files(self, name: str, version: str) -> list[dict[str, Any]]:
        return [
            {
                "packagetype": "bdist_wheel",
                "filename": wheel.name,
                "url": f"{self.url}/files/{wheel.name}",
                "size": len(self._bytes(wheel)),
                "digests": {"sha256": hashlib.sha256(self._bytes(wheel)).hexdigest()},
                "yanked": wheel.name in self.yanked,
            }
            for wheel in self._wheels(name, version)
        ]

    def _answer(self, path: str) -> tuple[bytes, str]:
        kind, _, rest = path.strip("/").partition("/")
        if kind == "pypi":
            name, *asked = rest.removesuffix("/json").split("/")
            known = [key[1] for key in self._requires if key[0] == name]
            told = asked[0] if asked else known[-1]
            document = {
                "info": {"version": told, "requires_dist": self._requires[name, told]},
                "urls": self._files(name, told),
                "releases": {version: self._files(name, version) for version in known},
            }
            return json.dumps(document).encode(), "application/json"
        if rest.endswith(".metadata"):
            file = rest.removesuffix(".metadata")
            if file in self.told:
                return self.told[file].encode(), "text/plain"
        elif kind == "files" and rest in self.other:
            return self.other[rest], "application/octet-stream"
        return super()._answer(path)


@pytest.fixture
def index(tmp_path: Path) -> Iterator[Index]:
    with Index(tmp_path / "index") as served:
        yield served


def _environment(tmp_path: Path, **more: str) -> dict[str, str]:
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("UV_", "ONEX_"))}
    own = {"UV_CACHE_DIR": str(tmp_path / "cache"), "TMPDIR": str(tmp_path)}
    return {**kept, **own, **more}


# -- writing the list -----------------------------------------------------------------


def _package(tmp_path: Path, *dependencies: str) -> Path:
    folder = tmp_path / "package"
    folder.mkdir()
    (folder / "pyproject.toml").write_text(
        '[project]\nname = "omninode-onex"\nversion = "0.0.10"\n'
        f"dependencies = {json.dumps(list(dependencies))}\n"
    )
    (folder / "parts.json").write_text(PLACEHOLDER)
    _notes(tmp_path, {"version": "0.0.10", "news": ["Faster.", "Smaller."]})
    return folder


def _notes(tmp_path: Path, *entries: dict[str, Any]) -> None:
    (tmp_path / "notes.yaml").write_text(yaml.safe_dump({"changelog": list(entries)}))


def _write(
    tmp_path: Path, index: Index, package: Path, *more: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            *RUNTIME,
            "write",
            "--package-dir",
            str(package),
            "--folder",
            str(tmp_path / "loaded"),
            "--index-url",
            f"{index.url}/pypi",
            "--notes",
            str(tmp_path / "notes.yaml"),
            *more,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
        env=_environment(tmp_path),
    )


def test_ac229_ac238_the_list_names_the_right_files_for_each_system(
    tmp_path: Path, index: Index
) -> None:
    """W7, W8."""
    index.add(
        "alpha",
        "1.0",
        {},
        requires=[
            "onmac; sys_platform == 'darwin'",
            "onarm; platform_machine == 'aarch64'",
            "nat",
        ],
    )
    index.add(
        "beta",
        "1.0",
        {},
        requires=["extrapart; extra == 'fast'\nProvides-Extra: fast"],
    )
    for name in ("onmac", "onarm", "extrapart"):
        index.add(name, "1.0", {f"{name}/x.txt": "x" * 1000})
    index.tagged(
        "nat",
        "1.0",
        "cp311-abi3-macosx_11_0_arm64",  # these run too, but the page names them first
        "cp311-abi3-manylinux_2_17_x86_64",
        "cp311-abi3-manylinux_2_17_aarch64",
        "cp312-cp312-macosx_11_0_arm64",
        "cp312-cp312-macosx_14_0_arm64",
        "cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64",
        "cp312-cp312-manylinux_2_34_x86_64",
        "cp312-cp312-manylinux_2_17_aarch64",
        "py3-none-any",
    )
    package = _package(tmp_path, "alpha==1.0", "beta[fast]==1.0")
    run = _write(tmp_path, index, package)
    assert run.returncode == 0, run.stdout + run.stderr
    text = (package / "parts.json").read_text()
    told = json.loads(text)
    assert (told["format"], told["onex"], told["python"]) == (1, "0.0.10", "3.12")
    assert told["news"] == ["Faster.", "Smaller."]
    assert len(told["files"]) == len({row[2] for row in told["files"]})
    assert "omninode-onex" not in {row[0] for row in told["files"]}
    common = {"alpha", "beta", "extrapart", "nat"}
    expected = {
        "macos-arm64": (common | {"onmac"}, "cp312-cp312-macosx_11_0_arm64"),
        "linux-x86_64": (common, "cp312-cp312-manylinux_2_17_x86_64"),
        "linux-arm64": (common | {"onarm"}, "cp312-cp312-manylinux_2_17_aarch64"),
    }
    for system, (names, tag) in expected.items():
        assert told["systems"][system]["oldest"] == ".".join(map(str, OLDEST[system]))
        found = listed(text, (system, OLDEST[system]))
        assert found is not None
        assert {part.name for part in found.parts} == names, system
        (native,) = (part for part in found.parts if part.name == "nat")
        assert tag in native.file, system
        for part in found.parts:
            loaded = tmp_path / "loaded" / part.file
            assert part.sha256 == hashlib.sha256(loaded.read_bytes()).hexdigest()
            assert part.size == loaded.stat().st_size
            with zipfile.ZipFile(loaded) as archive:
                assert part.unpacked == sum(i.file_size for i in archive.infolist())


def _metadata(name: str, version: str, *requires: str) -> str:
    return f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(
        f"Requires-Dist: {item}\n" for item in requires
    )


ALPHA = "alpha-1.0-py3-none-any.whl"


def _damaged(index: Index) -> None:
    index.wrong[ALPHA] = "damaged"


def _long(index: Index) -> None:
    index.wrong[ALPHA] = "long"


def _gone(index: Index) -> None:
    index.wrong[ALPHA] = "404"


def _withdrawn(index: Index) -> None:
    index.yanked.add(ALPHA)


def _no_wheel(index: Index) -> None:
    index.told[ALPHA] = _metadata("alpha", "1.0")
    index.other[ALPHA] = b"not a wheel at all"


def _another_package(index: Index) -> None:
    index.told[ALPHA] = _metadata("alpha", "1.0")
    index.add("other", "1.0", {})
    index.other[ALPHA] = index.wheel("other", "1.0").read_bytes()


def _only_new_macs(index: Index) -> None:
    index.wheel("alpha", "1.0").unlink()
    index.tagged(
        "alpha",
        "1.0",
        "cp312-cp312-macosx_14_0_arm64",
        "cp312-cp312-manylinux_2_17_x86_64",
        "cp312-cp312-manylinux_2_17_aarch64",
    )


def _needs_more(index: Index) -> None:
    index.add("alpha", "1.0", {}, requires=["unlisted-part"])
    index.told[ALPHA] = _metadata("alpha", "1.0")


def _needs_newer(index: Index) -> None:
    index.add("alpha", "1.0", {}, requires=["gamma>=2"])
    index.add("gamma", "1.0", {})
    index.told[ALPHA] = _metadata("alpha", "1.0", "gamma")


def _unneeded(index: Index) -> None:
    index.add("gamma", "1.0", {})
    index.told[ALPHA] = _metadata("alpha", "1.0", "gamma")


@pytest.mark.parametrize(
    ("spoil", "named"),
    [
        (_damaged, "alpha"),
        (_long, "alpha"),
        (_gone, "alpha"),
        (_withdrawn, "alpha"),
        (_no_wheel, "alpha"),
        (_another_package, "alpha"),
        (_only_new_macs, "alpha"),
        (_needs_more, "unlisted-part"),
        (_needs_newer, "gamma"),
        (_unneeded, "gamma"),
    ],
)
def test_ac238_a_wrong_list_is_refused_and_names_the_part(
    tmp_path: Path, index: Index, spoil: Any, named: str
) -> None:
    """W1 to W6, W9."""
    index.add("alpha", "1.0", {})
    spoil(index)
    package = _package(tmp_path, "alpha==1.0")
    run = _write(tmp_path, index, package)
    assert run.returncode == 1, run.stdout + run.stderr
    (sentence,) = run.stderr.strip().splitlines()
    assert named in sentence, sentence
    assert "Traceback" not in sentence
    assert (package / "parts.json").read_text() == PLACEHOLDER


@pytest.mark.parametrize("how", ["no news", "only of the release before"])
def test_ac238_a_release_without_news_for_the_window_is_refused(
    tmp_path: Path, index: Index, how: str
) -> None:
    """W11."""
    index.add("alpha", "1.0", {})
    package = _package(tmp_path, "alpha==1.0")
    before = {"version": "0.0.9", "news": ["Old."]}
    _notes(tmp_path, *([{"version": "0.0.10"}] if how == "no news" else []), before)
    run = _write(tmp_path, index, package)
    assert run.returncode == 1, run.stdout + run.stderr
    assert "onex 0.0.10 have no news" in run.stderr
    assert (package / "parts.json").read_text() == PLACEHOLDER


def test_ac238_the_repository_holds_the_placeholder() -> None:
    assert (PACKAGE_DIR / "parts.json").read_text() == PLACEHOLDER


@pytest.mark.parametrize("held", ["the list", "the placeholder", "another list"])
def test_ac238_the_built_package_must_hold_exactly_the_written_list(
    tmp_path: Path, held: str
) -> None:
    """W10, with the real build settings of the package."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    package = tmp_path / "package"
    shutil.copytree(PACKAGE_DIR, package)
    version = next(
        line.split('"')[1]
        for line in (package / "pyproject.toml").read_text().splitlines()
        if line.startswith("version = ")
    )
    told = {
        "format": 1,
        "onex": version,
        "python": "3.12",
        "news": [],
        "files": [],
        "systems": {name: {"oldest": "1.0", "files": []} for name in OLDEST},
    }
    written = json.dumps(told)
    (package / "parts.json").write_text(
        PLACEHOLDER if held == "the placeholder" else written
    )
    built = subprocess.run(
        [uv, "build", "--out-dir", str(tmp_path / "dist"), str(package)],
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
    )
    assert built.returncode == 0, built.stderr
    (wheel,) = (tmp_path / "dist").glob("*.whl")
    if held != "the placeholder":
        assert read_list(wheel) == written
        (package / "parts.json").write_text(
            written if held == "the list" else written + " "
        )
    run = subprocess.run(
        [
            *RUNTIME,
            "check-wheel",
            str(tmp_path / "dist"),
            "--package-dir",
            str(package),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert run.returncode == (0 if held == "the list" else 1), run.stderr


# -- trying the release ---------------------------------------------------------------

#: A tiny onex: it names its version and updates itself as ``mode`` says.
_ONEX = """
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from importlib.metadata import version
MODE = "@MODE@"

def main():
    args = sys.argv[1:]
    if args == ["--version"]:
        print("onex, version " + ("0.0.9" if MODE == "old-name" else version("omninode-onex")))
        return
    if args[:1] != ["update"]:
        return
    with open(os.path.expanduser("~/update-call.json"), "w") as seen:
        json.dump({"args": args, "env": dict(os.environ)}, seen)
    if MODE == "idle":
        print("onex is up to date")
        return
    if MODE == "broken":
        sys.exit("the update could not read the release")
    if MODE == "hangs":
        time.sleep(120)
    base = args[args.index("--index-url") + 1] + "/omninode-onex"
    target = json.load(urllib.request.urlopen(base + "/json"))["info"]["version"]
    if "--find-links" in args:
        folder = args[args.index("--find-links") + 1]
    else:  # as an onex that reads lists does: from what the index describes
        (file,) = json.load(urllib.request.urlopen(f"{base}/{target}/json"))["urls"]
        folder = tempfile.mkdtemp()
        urllib.request.urlretrieve(file["url"], f"{folder}/{file['filename']}")
    sys.exit(subprocess.call([shutil.which("uv"), "tool", "install", "--python", "3.12",
                              "--no-build", "--find-links", folder,
                              "omninode-onex==" + target]))
"""


class Release:
    """The release before on the index, and the new one in a dist folder."""

    def __init__(
        self,
        tmp_path: Path,
        index: Index,
        *,
        before: str = "ok",
        new: str = "ok",
        before_has_list: bool = False,
        new_needs: str = "onexcode==10",
        lacks: bool = False,
        published: bool = False,
    ) -> None:
        self.index, self.tmp = index, tmp_path
        self.work = tmp_path / "work"
        for number, mode in (("9", before), ("10", new)):
            index.add(
                "onexcode",
                number,
                # _PARTS: what the installer asks of a new onex before it takes it.
                {**_PARTS, "onexcode/__init__.py": _ONEX.replace("@MODE@", mode)},
            )
        parts = "omninode_onex-0.0.9.dist-info/extra_metadata/parts.json"
        self._onex(
            index,
            "0.0.9",
            "onexcode==9",
            {parts: '{"format": 1}'} if before_has_list else {},
        )
        self.dist = tmp_path / "dist"
        with PackageIndex(self.dist) as made:
            list_in_wheel = "omninode_onex-0.0.10.dist-info/extra_metadata/parts.json"
            self._onex(made, "0.0.10", new_needs, {list_in_wheel: self._list(lacks)})
        if published:
            self._onex(index, "0.0.10", new_needs, {})
        request = json.loads((PACKAGE_DIR / "installer.json").read_text())
        script = HandlerOnexInstallerRender().handle(
            ModelOnexInstallerRequest.model_validate(request)
        )
        (self.dist / "install.sh").write_text(script.script)

    @staticmethod
    def _onex(
        index: PackageIndex, version: str, needs: str, files: dict[str, str]
    ) -> None:
        index.add(
            "omninode-onex",
            version,
            files,
            requires=[needs],
            commands={"onex": "onexcode:main"},
        )

    def _list(self, lacks: bool) -> str:
        wheel = self.index.wheel("onexcode", "10")
        data = wheel.read_bytes()
        row = [
            "onexcode",
            "10",
            f"{self.index.url}/files/{wheel.name}",
            len(data),
            hashlib.sha256(data).hexdigest(),
            len(data),
        ]
        numbers = [] if lacks else [0]
        return json.dumps(
            {
                "format": 1,
                "onex": "0.0.10",
                "python": "3.12",
                "news": [],
                "files": [row],
                "systems": {
                    name: {"oldest": "1.0", "files": numbers} for name in OLDEST
                },
            }
        )

    def tried(self, *more: str) -> subprocess.CompletedProcess[str]:
        uv = shutil.which("uv")
        assert uv, "uv is not on PATH"
        pythons = subprocess.run(
            [uv, "python", "dir"], capture_output=True, text=True, check=True
        ).stdout.strip()
        return subprocess.run(
            [
                *RUNTIME,
                "try",
                str(self.dist),
                "--index-url",
                f"{self.index.url}/pypi",
                "--work",
                str(self.work),
                *more,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=280,
            env=_environment(
                self.tmp,
                UV_PYTHON_INSTALL_DIR=pythons,
                UV_FIND_LINKS=str(self.tmp / "of-the-caller"),
                ONEX_INSTALL_FIND_LINKS=str(self.tmp / "of-the-caller"),
                OF_THE_CALLER="yes",
            ),
        )

    def update_call(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(
            (self.work / "home-update/update-call.json").read_text()
        )
        return found


@pytest.mark.parametrize("before_has_list", [False, True])
def test_ac238_a_good_release_is_installed_and_brought_by_the_one_before(
    tmp_path: Path, index: Index, before_has_list: bool
) -> None:
    """T4, T6."""
    release = Release(tmp_path, index, before_has_list=before_has_list)
    run = release.tried()
    assert run.returncode == 0, run.stdout + run.stderr
    call = release.update_call()
    assert ("--find-links" in call["args"]) is not before_has_list
    assert "--yes" in call["args"]
    assert call["env"]["HOME"] == str(release.work / "home-update")
    assert "OF_THE_CALLER" not in call["env"]
    for home in ("home-install", "home-list", "home-update"):
        assert (release.work / home / ".local/bin/onex").exists(), home


def test_ac238_a_second_run_still_updates_from_the_release_before(
    tmp_path: Path, index: Index
) -> None:
    """T5."""
    release = Release(tmp_path, index, published=True)
    run = release.tried()
    assert run.returncode == 0, run.stdout + run.stderr
    assert "0.0.9" in run.stdout
    assert release.update_call()["args"][0] == "update"


@pytest.mark.parametrize(
    ("how", "says"),
    [
        ({"new": "old-name"}, "install.sh"),
        ({"new_needs": "onexcode==99"}, "onexcode"),
        ({"before": "idle"}, "onex is up to date"),
        ({"before": "broken"}, "the update could not read the release"),
        ({"before": "hangs"}, "took longer than"),
        ({"lacks": True}, "by the list"),
    ],
)
def test_ac238_a_release_that_does_not_work_is_refused(
    tmp_path: Path, index: Index, how: dict[str, Any], says: str
) -> None:
    """T1, T2, T3."""
    release = Release(tmp_path, index, **how)
    run = release.tried("--time-limit", "15" if "hangs" in how.values() else "40")
    said = run.stdout + run.stderr
    assert run.returncode == 1, said
    assert says in said, said
    assert "Traceback" not in said


# -- the release workflow -------------------------------------------------------------


def test_ac238_the_release_workflow_writes_checks_and_tries_before_it_publishes() -> (
    None
):
    """R1."""
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-omninode-onex.yml").read_text()
    )
    steps = workflow["jobs"]["release"]["steps"]

    def at(words: str) -> int:
        found = [n for n, step in enumerate(steps) if words in str(step.get("run", ""))]
        assert len(found) == 1, (words, found)
        return found[0]

    clean = at("git diff --cached --exit-code")
    write = at("runtime_onex_release_parts write --folder")
    build = at("uv build --out-dir dist packages/omninode-onex")
    look = at("runtime_onex_release_parts check-wheel dist")
    render = at("> dist/install.sh")
    tried = at("runtime_onex_release_parts try dist")
    publish = at("uv publish")
    assert clean < write < build < look < tried < publish
    assert render < tried
    for number in (write, look, tried, publish):  # each runs only after the one before
        assert "if" not in steps[number]
        assert "continue-on-error" not in steps[number]
        assert "||" not in steps[number]["run"]
    assert "continue-on-error" not in workflow["jobs"]["release"]
