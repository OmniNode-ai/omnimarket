# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_enola_graph_effect: the pins, the closed network, and every claim it makes.

``tests/fixtures/enola_graph`` holds a small public repository and the facts the pinned
release (0.5.10, extractor v966) wrote for it on a lab host. The cases feed the node those
recorded facts through its real copy, read and settle path; only the process is replaced.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import ValidationError

from omnimarket.nodes.node_enola_graph_effect import runtime_enola_graph
from omnimarket.nodes.node_enola_graph_effect.adapters.enola_process import (
    EnolaFailedError,
    EnolaRefusedError,
    binary_path,
    execute,
    install_binary,
    sandbox_argv,
)
from omnimarket.nodes.node_enola_graph_effect.container.container_enola_graph import (
    handler_for,
    read_settings,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.handler_enola_graph import (
    install_pinned,
)
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaFinding,
    ModelEnolaGraphRequest,
    ModelEnolaGraphResult,
    ModelEnolaSettings,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures" / "enola_graph"
PACKAGE = (
    Path(__file__).parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_enola_graph_effect"
)
BINARY = b"the pinned binary"


def _git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         *arguments],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(),
    ).stdout.strip()  # fmt: skip


def _commit(repo: Path, files: dict[str, str], ref: str) -> None:
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    if not (repo / ".git").is_dir():
        _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", ref)
    _git(repo, "tag", ref)


@pytest.fixture
def settings(tmp_path: Path) -> ModelEnolaSettings:
    shop = yaml.safe_load((FIXTURES / "shop.yaml").read_text(encoding="utf-8"))
    clone, other = tmp_path / "clones" / "shop", tmp_path / "clones" / "till"
    clone.mkdir(parents=True)
    other.mkdir()
    _commit(clone, {**shop["head"], **shop["base"]}, "base")
    _commit(clone, shop["head"], "head")
    _commit(other, {"src/till/a.py": "x = 1\n"}, "head")
    raw = read_settings(PACKAGE / "settings.example.yaml").model_dump()
    raw["release"]["binary_sha256"] = hashlib.sha256(BINARY).hexdigest()
    raw["tool_dir"], raw["work_dir"] = str(tmp_path / "tools"), str(tmp_path / "work")
    shared = {"source_prefix": "src/", "omit_paths": [], "ref": "head"}
    raw["repos"] = [
        {"name": "shop", "clone": str(clone), "root_package": "shop",
         "used_by": ["till"], **shared},
        {"name": "till", "clone": str(other), "root_package": "till",
         "used_by": [], **shared},
    ]  # fmt: skip
    built = ModelEnolaSettings.model_validate(raw)
    binary_path(built).parent.mkdir()
    binary_path(built).write_bytes(BINARY)
    return built


def _tree_of(argv: Sequence[str]) -> Path:
    return next(
        Path(argv[at + 1])
        for at, word in enumerate(argv)
        if word == "--bind" and argv[at + 2].startswith("/read/")
    )


def _recorded(
    seen: list[list[str]] | None = None, facts: Callable[[str], str] = lambda t: t
) -> Callable[[Sequence[str], int], tuple[int, str]]:
    """Stands in for the process: writes the facts recorded for that version."""

    def run(argv: Sequence[str], timeout: int) -> tuple[int, str]:
        tree = _tree_of(argv)
        if seen is not None:
            seen.append(list(argv))
        changed = "rate" in (tree / "src/shop/prices.py").read_text(encoding="utf-8")
        side = "head" if changed else "base"
        output = tree / ".enola"
        output.mkdir()
        text = (FIXTURES / f"{side}.facts.jsonl").read_text(encoding="utf-8")
        (output / "facts.jsonl").write_text(facts(text), encoding="utf-8")
        shutil.copy(FIXTURES / "receipt.json", output / "receipt.json")
        return 0, ""

    return run


class _Ports:
    def __init__(self, settings: ModelEnolaSettings, run: Any) -> None:
        self._settings = settings
        self.run = run

    def settings(self) -> ModelEnolaSettings:
        return self._settings


def _read(
    settings: ModelEnolaSettings, run: Any = None, **request: Any
) -> ModelEnolaGraphResult:
    handler = handler_for(_Ports(settings, run or _recorded()))
    return handler.handle(
        ModelEnolaGraphRequest.model_validate(
            {"correlation_id": "c-1", "repo": "shop", "ref": "head", **request}
        )
    )


def _named(
    claims: Sequence[ModelEnolaFinding], kind: str
) -> dict[str, ModelEnolaFinding]:
    return {c.symbol: c for c in claims if c.finding_type == kind}


def test_the_contract_pins_the_build_from_the_public_commit() -> None:
    built = read_settings(PACKAGE / "settings.example.yaml")
    release = built.release
    assert (release.version, release.extractor_version) == ("dev", "v1028")
    assert release.commit == PUBLIC_COMMIT
    assert release.binary_sha256 == (
        "ee90088c0b38c1e120e19afea1a382eb48cc8a249445d9543d773a107010951e"
    )
    assert release.wheel_sha256 == ""
    assert release.wheel_member == ""
    assert built.wheel_url == ""


def test_every_claim_on_the_recorded_example(settings: ModelEnolaSettings) -> None:
    result = _read(settings)
    assert result.status == "completed", result.reason
    assert result.totals == {
        "CODE_TESTS_ONLY": 1,
        "CODE_UNREACHED": 1,
        "CONTRACT_HANDLER_GONE": 1,
        "HANDLER_WITHOUT_CONTRACT": 1,
        "HANDLER_WITHOUT_TEST": 2,
    }
    assert set(_named(result.findings, "CONTRACT_HANDLER_GONE")) == {"HandlerGone"}
    assert set(_named(result.findings, "HANDLER_WITHOUT_CONTRACT")) == {"HandlerLost"}
    assert set(_named(result.findings, "HANDLER_WITHOUT_TEST")) == {
        "HandlerQuiet",
        "RowWriter",
    }
    # The links of kind calls whose targets are classes come back as hints.
    assert {hint.symbol for hint in result.call_hints} == {
        "HandlerHalf",
        "HandlerPrice",
        "HandlerQuiet",
        "RowWriter",
    }
    assert set(_named(result.findings, "CODE_UNREACHED")) == {"forgotten"}
    assert set(_named(result.findings, "CODE_TESTS_ONLY")) == {"helper"}
    gone = _named(result.findings, "CONTRACT_HANDLER_GONE")["HandlerGone"]
    assert (gone.file_path, gone.line) == (
        "src/shop/nodes/node_gone_effect/contract.yaml",
        9,
    )


def test_what_the_graph_cannot_settle_is_unknown_with_the_reason(
    settings: ModelEnolaSettings,
) -> None:
    result = _read(settings)
    # This build follows the handler the writer module re-exports, so RowWriter
    # is no longer an unknown contract claim; its only graph edge is a call
    # hint, which reaches no test, and no test mentions it either.
    assert "RowWriter" not in _named(result.unknowns, "CONTRACT_HANDLER_GONE")
    # A test that only constructs a handler through a call hint settles nothing.
    priced = _named(result.unknowns, "HANDLER_WITHOUT_TEST")["HandlerPrice"]
    assert (
        priced.unknown_reason == "a test mentions the handler, its module or its node"
    )
    # It has no edge for a function used as the value of a conditional expression.
    read = _named(result.unknowns, "CODE_UNREACHED")["default_read"]
    assert read.evidence[0].note == (
        "chosen = source if source is not None else default_read"
    )
    # A node package's own class is found by its place, and a tested module is not untested.
    assert "NodeWriterEffect" in _named(result.unknowns, "CODE_UNREACHED")
    half = _named(result.unknowns, "HANDLER_WITHOUT_TEST")["HandlerHalf"]
    assert half.evidence[0].path == "tests/test_shop.py"
    # A lambda in a dispatch table has no known target.
    table = _named(result.unknowns, "DISPATCH_TARGET_UNKNOWN")["TABLE"]
    assert 'key "other"' in table.detail
    assert all(c.unknown_reason for c in result.unknowns)
    assert not any(c.unknown_reason for c in result.findings)


def test_coverage_says_what_was_read(settings: ModelEnolaSettings) -> None:
    result = _read(settings)
    covered = result.coverage
    assert (covered.contracts_with_handlers, covered.handler_references) == (5, 5)
    assert covered.handler_references_resolved == 4
    assert covered.dispatch_tables == 1
    assert covered.facts == 55
    assert len(result.sha) == 40


def test_a_changed_signature_names_the_call_that_no_longer_fits(
    settings: ModelEnolaSettings,
) -> None:
    result = _read(settings, base="base")
    assert result.status == "completed", result.reason
    broken = [c for c in result.findings if c.finding_type == "SIGNATURE_BREAKS_CALLER"]
    assert [(c.file_path, c.line, c.symbol) for c in broken] == [
        ("src/shop/bill.py", 5, "total"),
        ("src/shop/bill.py", 5, "Rate"),
    ]
    assert "does not pass rate" in broken[0].detail
    assert "does not pass offset" in broken[1].detail
    hidden = [c for c in result.unknowns if c.finding_type == "SIGNATURE_BREAKS_CALLER"]
    assert [(c.line, c.unknown_reason) for c in hidden] == [
        (13, "a star argument hides what the call passes")
    ]


def test_a_use_in_another_repository_makes_the_claim_unknown(
    settings: ModelEnolaSettings,
) -> None:
    till = Path(settings.repos[1].clone)
    (till / "src/till/a.py").write_text(
        "from shop.tools import forgotten\n", encoding="utf-8"
    )
    _git(till, "commit", "-qam", "use it")
    _git(till, "tag", "-f", "head")
    result = _read(settings)
    assert "CODE_UNREACHED" not in result.totals
    moved = _named(result.unknowns, "CODE_UNREACHED")["forgotten"]
    assert moved.unknown_reason == "another repository mentions the name"
    assert moved.evidence[0].path == "till:src/till/a.py"


def test_the_tool_runs_with_no_network_and_an_empty_home(
    settings: ModelEnolaSettings,
) -> None:
    seen: list[list[str]] = []
    assert _read(settings, _recorded(seen)).status == "completed"
    argv = seen[0]
    assert "--unshare-net" in argv
    assert "--clearenv" in argv
    assert not {"--share-net", "install", "mcp", "serve", "upgrade"} & set(argv)
    assert argv[argv.index("ENOLA_NO_UPDATE_CHECK") + 1] == "1"
    assert {"CPUQuota=400%", "MemoryMax=3072M"} <= set(argv)
    written = {argv[at + 1] for at, word in enumerate(argv) if word == "--bind"}
    assert all(path.startswith(settings.work_dir) for path in written)
    # Nothing of the reading stays behind.
    assert list(Path(settings.work_dir).iterdir()) == []


def test_the_clone_is_never_written(settings: ModelEnolaSettings) -> None:
    clone = Path(settings.repos[0].clone)
    assert _read(settings).status == "completed"
    assert _git(clone, "status", "--porcelain", "--ignored") == ""


def test_a_binary_that_is_not_the_pinned_one_is_refused(
    settings: ModelEnolaSettings,
) -> None:
    binary_path(settings).write_bytes(b"another build")
    seen: list[list[str]] = []
    result = _read(settings, _recorded(seen))
    assert result.status == "refused"
    assert "the pin is" in result.reason
    assert seen == []


def test_a_graph_made_by_another_extractor_is_refused(
    settings: ModelEnolaSettings,
) -> None:
    release = settings.release.model_copy(update={"extractor_version": "v967"})
    result = _read(settings.model_copy(update={"release": release}))
    assert result.status == "refused"
    assert "v1028" in result.reason
    assert "v967" in result.reason


@pytest.mark.parametrize(
    ("request_fields", "said"),
    [
        ({"repo": "elsewhere"}, "not a declared repository"),
        ({"ref": "no-such-ref"}, "has no commit"),
    ],
)
def test_an_input_outside_the_settings_is_refused(
    settings: ModelEnolaSettings, request_fields: dict[str, str], said: str
) -> None:
    result = _read(settings, **request_fields)
    assert result.status == "refused"
    assert said in result.reason


def test_a_run_that_gives_no_graph_failed_and_is_never_an_empty_list(
    settings: ModelEnolaSettings,
) -> None:
    result = _read(settings, lambda _argv, _timeout: (137, "Killed"))
    assert (result.status, result.findings) == ("failed", ())
    assert "exit 137" in result.reason
    empty = _read(settings, _recorded(facts=lambda _text: ""))
    assert empty.status == "failed"
    assert "no symbol" in empty.reason


def test_a_run_past_its_time_is_stopped() -> None:
    with pytest.raises(EnolaFailedError, match="stopped after 1 seconds"):
        execute(["sleep", "30"], 1)
    with pytest.raises(EnolaRefusedError, match="no-such-tool"):
        execute(["no-such-tool"], 1)


def test_limits_cap_the_lists_and_the_totals_still_count(
    settings: ModelEnolaSettings,
) -> None:
    limits = settings.limits.model_copy(update={"max_unknowns": 0})
    result = _read(settings.model_copy(update={"limits": limits}))
    assert result.unknowns == ()
    assert result.unknown_totals["HANDLER_WITHOUT_TEST"] == 2


def _wheel(member: str, payload: bytes) -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr(member, payload)
    return held.getvalue()


def test_install_takes_one_file_and_checks_both_digests(
    settings: ModelEnolaSettings,
) -> None:
    wheel = _wheel(WHEEL_MEMBER, BINARY)
    pinned = _with_wheel(settings, hashlib.sha256(wheel).hexdigest())
    binary_path(pinned).unlink()
    path = install_binary(pinned, lambda _url, _timeout: wheel)
    assert path.read_bytes() == BINARY
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    with pytest.raises(EnolaRefusedError, match="published value"):
        install_binary(
            _with_wheel(settings, hashlib.sha256(b"another wheel").hexdigest()),
            lambda _url, _timeout: wheel,
        )
    other = _wheel(WHEEL_MEMBER, b"changed")
    changed = _with_wheel(settings, hashlib.sha256(other).hexdigest())
    with pytest.raises(EnolaRefusedError, match="the binary hashes to"):
        install_binary(
            changed,
            lambda _url, _timeout: other,
        )


def _no_fetch(url: str, timeout: int) -> bytes:
    raise AssertionError(f"the network was asked for {url}")


WHEEL_MEMBER = "enola_cli-0.5.10.data/scripts/enola"


def _with_wheel(
    settings: ModelEnolaSettings,
    wheel_sha256: str | None = None,
    wheel_member: str | None = WHEEL_MEMBER,
) -> ModelEnolaSettings:
    """The same pin as a published wheel, for the install paths a wheel still has."""
    release = settings.release.model_copy(
        update={
            "commit": None,
            "wheel_sha256": wheel_sha256,
            "wheel_member": wheel_member,
        }
    )
    return settings.model_copy(
        update={"release": release, "wheel_url": "https://example.invalid/enola.whl"}
    )


@pytest.mark.parametrize("kind", ["wheel", "binary"])
def test_install_from_file_takes_the_pinned_wheel_or_binary(
    settings: ModelEnolaSettings, tmp_path: Path, kind: str
) -> None:
    wheel = _wheel(WHEEL_MEMBER, BINARY)
    pinned = _with_wheel(settings, hashlib.sha256(wheel).hexdigest())
    binary_path(pinned).unlink()
    source = tmp_path / "held" / "enola-file"
    source.parent.mkdir()
    source.write_bytes(wheel if kind == "wheel" else BINARY)
    path = install_binary(pinned, _no_fetch, source)
    assert path == binary_path(pinned)
    assert path.read_bytes() == BINARY
    assert path.stat().st_mode & 0o777 == 0o555
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    assert source.is_file()


def test_install_from_file_writes_a_new_name_and_replaces_in_one_move(
    settings: ModelEnolaSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "enola-file"
    source.write_bytes(BINARY)
    target = binary_path(settings)
    target.write_bytes(b"an older build")
    moves: list[tuple[str, bytes, bytes]] = []
    replace = Path.replace

    def watched(staged: Path, final: Path) -> Path:
        moves.append((staged.name, staged.read_bytes(), Path(final).read_bytes()))
        return replace(staged, final)

    monkeypatch.setattr(Path, "replace", watched)
    install_binary(settings, _no_fetch, source)
    ((staged_name, staged_bytes, before),) = moves
    assert staged_name != target.name
    assert (staged_bytes, before) == (BINARY, b"an older build")
    assert target.read_bytes() == BINARY


def test_install_from_file_leaves_nothing_when_the_move_fails(
    settings: ModelEnolaSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "enola-file"
    source.write_bytes(BINARY)
    target = binary_path(settings)
    target.write_bytes(b"an older build")

    def broken(staged: Path, final: Path) -> Path:
        raise OSError("no move")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", broken)
        with pytest.raises(OSError, match="no move"):
            install_binary(settings, _no_fetch, source)
    assert target.read_bytes() == b"an older build"
    assert [p.name for p in target.parent.iterdir()] == [target.name]


@pytest.mark.parametrize("kind", ["other digest", "missing", "directory"])
def test_install_from_file_refuses_by_name_with_nothing_written(
    settings: ModelEnolaSettings, tmp_path: Path, kind: str
) -> None:
    source = tmp_path / "enola-file"
    if kind == "other digest":
        source.write_bytes(b"another build")
    elif kind == "directory":
        source.mkdir()
    tools = tmp_path / "not-yet"
    empty = settings.model_copy(update={"tool_dir": str(tools)})
    with pytest.raises(EnolaRefusedError) as refused:
        install_binary(empty, _no_fetch, source)
    assert str(source) in str(refused.value)
    assert not tools.exists()


def test_install_from_file_checks_the_binary_inside_the_pinned_wheel(
    settings: ModelEnolaSettings, tmp_path: Path
) -> None:
    wheel = _wheel(WHEEL_MEMBER, b"changed")
    source = tmp_path / "enola.whl"
    source.write_bytes(wheel)
    tools = tmp_path / "not-yet"
    empty = _with_wheel(settings, hashlib.sha256(wheel).hexdigest()).model_copy(
        update={"tool_dir": str(tools)}
    )
    with pytest.raises(EnolaRefusedError, match="the binary hashes to"):
        install_binary(empty, _no_fetch, source)
    assert not tools.exists()


def _host_file(settings: ModelEnolaSettings, tmp_path: Path) -> Path:
    raw = json.loads(settings.model_dump_json(exclude={"release"}))
    path = tmp_path / "host.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def test_install_source_file_named_makes_no_network_call(
    settings: ModelEnolaSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []

    def urlopen(url: str, timeout: int) -> io.BytesIO:
        calls.append(url)
        return io.BytesIO(b"")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr(runtime_enola_graph, "read_settings", lambda _path: settings)
    source = tmp_path / "enola-file"
    source.write_bytes(BINARY)
    host = str(_host_file(settings, tmp_path))
    command = ["--settings", host, "install", "--from-file"]
    assert runtime_enola_graph.main([*command, str(source)]) == 0
    assert capsys.readouterr().out.strip() == str(binary_path(settings))
    assert runtime_enola_graph.main([*command, str(tmp_path / "absent")]) == 1
    assert "absent" in capsys.readouterr().err
    assert calls == []


def test_install_source_without_a_file_fetches_as_before(
    settings: ModelEnolaSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wheel = _wheel(WHEEL_MEMBER, BINARY)
    pinned = _with_wheel(settings, hashlib.sha256(wheel).hexdigest())
    calls: list[tuple[str, int]] = []

    def urlopen(url: str, timeout: int) -> io.BytesIO:
        calls.append((url, timeout))
        return io.BytesIO(wheel)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr(runtime_enola_graph, "read_settings", lambda _path: pinned)
    host = str(_host_file(pinned, tmp_path))
    assert runtime_enola_graph.main(["--settings", host, "install"]) == 0
    assert calls == [(pinned.wheel_url, pinned.limits.timeout_seconds)]
    assert binary_path(pinned).read_bytes() == BINARY


def test_the_command_is_built_from_the_settings_only(
    settings: ModelEnolaSettings, tmp_path: Path
) -> None:
    argv = sandbox_argv(settings, Path("/t/enola"), tmp_path / "shop", tmp_path / "h")
    assert argv[-3:] == ["/opt/enola", "--generate", "/read/shop"]
    assert argv[0] == "systemd-run"


def test_a_repository_used_by_an_undeclared_one_is_refused(
    settings: ModelEnolaSettings,
) -> None:
    raw = json.loads(settings.model_dump_json())
    raw["repos"][0]["used_by"] = ["nobody"]
    with pytest.raises(ValidationError, match="undeclared"):
        ModelEnolaSettings.model_validate(raw)


def test_the_answer_is_read_by_the_existing_sweep_shape(
    settings: ModelEnolaSettings,
) -> None:
    """A code finding round reads ``findings`` by these four keys and needs no new parser."""
    document = json.loads(_read(settings).model_dump_json())
    for item in document["findings"]:
        assert {"finding_type", "file_path", "symbol", "detail"} <= set(item)


PUBLIC_COMMIT = "6c6792158aed919b80306d70348908ff0c552666"
PUBLIC_BINARY_SHA256 = (
    "ee90088c0b38c1e120e19afea1a382eb48cc8a249445d9543d773a107010951e"
)


def _commit_release_settings(settings: ModelEnolaSettings) -> ModelEnolaSettings:
    """A release built from one public commit: the full id, the binary digest,
    and no wheel field at all."""
    raw = json.loads(settings.model_dump_json())
    raw["release"] = {
        "version": "dev",
        "extractor_version": "v1028",
        "commit": PUBLIC_COMMIT,
        "binary_sha256": hashlib.sha256(BINARY).hexdigest(),
        "output_dir": ".enola",
    }
    return ModelEnolaSettings.model_validate(raw)


def test_a_source_built_release_is_pinned_by_commit_and_never_fetched(
    settings: ModelEnolaSettings, tmp_path: Path
) -> None:
    built = _commit_release_settings(settings)
    release = built.release
    # The pin names the public commit in full and the digest of its binary.
    assert release.commit == PUBLIC_COMMIT
    assert release.wheel_sha256 == ""
    assert release.wheel_member == ""
    # A build without a wheel is never fetched: with no file on the host the
    # install is refused, and the refusal says what to give.
    with pytest.raises(EnolaRefusedError, match="from-file"):
        install_pinned(built, _no_fetch)
    source = tmp_path / "enola-6c67921"
    source.write_bytes(BINARY)
    assert install_pinned(built, _no_fetch, source).read_bytes() == BINARY
    # Every other binary is refused.
    source.write_bytes(b"another build")
    with pytest.raises(EnolaRefusedError, match="the binary pin is"):
        install_pinned(built, _no_fetch, source)
    # Half a record is refused: one wheel field alone, a commit beside a wheel
    # field, and a commit id that is not the full one.
    halves = [
        {"commit": "", "wheel_sha256": "a" * 64},
        {"commit": "", "wheel_member": "enola_cli.data/scripts/enola"},
        {"commit": PUBLIC_COMMIT, "wheel_sha256": "a" * 64},
        {"commit": PUBLIC_COMMIT, "wheel_member": "enola"},
        {"commit": "6c67921"},
        {"commit": ""},
    ]
    for half in halves:
        raw = json.loads(built.model_dump_json())
        raw["release"].update(half)
        with pytest.raises(ValidationError):
            ModelEnolaSettings.model_validate(raw)


def _annotation_answered_as_a_call(text: str) -> str:
    """The wrong row, built by this test: the annotation of ``plan`` comes back
    as a link of kind calls whose target is a class.

    The pinned build writes kind ``names`` for it; a reader of the graph must
    not trust a row that says ``calls`` and points at a class, whoever writes
    one, so the node is tested against the row itself.
    """
    rows = []
    for line in text.splitlines():
        fact = json.loads(line)
        if fact.get("name") == "src/shop/bill.plan":
            for relation in fact.get("relations") or ():
                if relation.get("kind") == "names":
                    relation["kind"] = "calls"
        rows.append(json.dumps(fact))
    return "\n".join(rows) + "\n"


def test_a_call_to_a_class_is_a_hint_and_never_a_proven_call(
    settings: ModelEnolaSettings,
) -> None:
    result = _read(
        settings, _recorded(facts=_annotation_answered_as_a_call), base="base"
    )
    assert result.status == "completed", result.reason
    # The pinned build writes kind names for an annotation: on the recorded
    # facts, with no wrong row built, Rate is not a hint at all.
    pure = _read(settings)
    assert ("Rate", "src/shop/bill.py") not in {
        (hint.symbol, hint.file_path) for hint in pure.call_hints
    }
    # The wrong row is carried as a hint, named as a call on the class Rate.
    hints = {(hint.symbol, hint.file_path) for hint in result.call_hints}
    assert ("Rate", "src/shop/bill.py") in hints
    proven = [
        (claim.file_path, claim.line, claim.symbol)
        for claim in result.findings
        if claim.finding_type == "SIGNATURE_BREAKS_CALLER"
    ]
    # A real function call: bill calls total, whose signature changed.
    assert ("src/shop/bill.py", 5, "total") in proven
    # A real construction: bill builds Rate, whose __init__ changed.
    assert ("src/shop/bill.py", 5, "Rate") in proven
    # An annotation: plan only names Rate, and the wrong row alone proves
    # nothing; the claim comes back unknown with the reason.
    hidden = [
        claim
        for claim in result.unknowns
        if claim.finding_type == "SIGNATURE_BREAKS_CALLER" and claim.symbol == "Rate"
    ]
    assert [(claim.file_path, claim.line) for claim in hidden] == [
        ("src/shop/bill.py", 8)
    ]
    assert all("hint" in (claim.unknown_reason or "") for claim in hidden)


def _with_links(*links: tuple[str, str, str]) -> Callable[[str], str]:
    """The recorded facts with links of this test's own: (source, kind, target)."""

    def edit(text: str) -> str:
        facts = [json.loads(line) for line in text.splitlines()]
        for source, kind, target in links:
            fact = next(f for f in facts if f["name"] == source)
            fact["relations"] = [
                *(fact.get("relations") or ()),
                {"kind": kind, "target": target, "target_id": "made-by-this-test"},
            ]
        return "".join(f"{json.dumps(fact)}\n" for fact in facts)

    return edit


def test_a_call_to_a_class_is_a_hint_and_the_same_row_s_construction_stays(
    settings: ModelEnolaSettings,
) -> None:
    facts = _with_links(("src/shop/bill.bill", "calls", "src/shop/prices.Rate"))
    result = _read(settings, _recorded(facts=facts), base="base")
    assert result.status == "completed", result.reason
    assert ("Rate", "src/shop/bill.bill") in {
        (hint.symbol, hint.caller) for hint in result.call_hints
    }
    # bill also constructs Rate, so the broken construction stays proven.
    assert ("src/shop/bill.py", "Rate") in {
        (claim.file_path, claim.symbol)
        for claim in result.findings
        if claim.finding_type == "SIGNATURE_BREAKS_CALLER"
    }


def test_a_call_to_a_class_is_a_hint_and_takes_no_other_caller_s_use(
    settings: ModelEnolaSettings,
) -> None:
    quiet = "src/shop/nodes/node_quiet_effect/handlers/handler_quiet.HandlerQuiet"
    facts = _with_links(
        ("tests/test_shop.py", "calls", "src/shop/bill.bill"),
        ("src/shop/bill.bill", "instantiates", quiet),
        ("src/shop/bill.plan", "calls", quiet),
    )
    result = _read(settings, _recorded(facts=facts))
    assert result.status == "completed", result.reason
    # A test reaches bill, which constructs the handler: another place's hint
    # does not undo that.
    assert "HandlerQuiet" not in _named(result.findings, "HANDLER_WITHOUT_TEST")
    assert "HandlerQuiet" not in _named(result.unknowns, "HANDLER_WITHOUT_TEST")


@pytest.mark.parametrize(
    ("source", "kind_of_claim", "module", "symbol"),
    [
        (
            "src/shop/bill.plan",
            "HANDLER_WITHOUT_CONTRACT",
            "src/shop/nodes/node_price_effect/handlers/handler_lost",
            "HandlerLost",
        ),
        (
            "tests/test_shop.py",
            "HANDLER_WITHOUT_TEST",
            "src/shop/nodes/node_quiet_effect/handlers/handler_quiet",
            "HandlerQuiet",
        ),
        (
            "src/shop/nodes/node_price_effect",
            "HANDLER_WITHOUT_CONTRACT",
            "src/shop/nodes/node_price_effect/handlers/handler_lost",
            "HandlerLost",
        ),
    ],
)
def test_a_call_to_a_class_is_a_hint_and_proves_no_absence_either(
    settings: ModelEnolaSettings,
    source: str,
    kind_of_claim: str,
    module: str,
    symbol: str,
) -> None:
    facts = _with_links((source, "calls", f"{module}.{symbol}"))
    result = _read(settings, _recorded(facts=facts))
    assert result.status == "completed", result.reason
    assert symbol not in _named(result.findings, kind_of_claim)
    doubted = _named(result.unknowns, kind_of_claim)[symbol]
    assert "call hint" in (doubted.unknown_reason or "")


def test_the_call_hints_list_is_limited_and_the_count_says_all(
    settings: ModelEnolaSettings,
) -> None:
    full = _read(settings)
    assert full.status == "completed", full.reason
    every = full.call_hint_total
    # The recorded example holds more than one hint, all of them listed.
    assert every == len(full.call_hints) >= 4
    raw = json.loads(settings.model_dump_json())
    raw["limits"]["max_call_hints"] = 1
    result = _read(ModelEnolaSettings.model_validate(raw))
    assert result.status == "completed", result.reason
    # One hint is listed, the first in the answer's own order, and the count
    # beside it still says how many there were.
    assert result.call_hint_total == every
    assert [hint.symbol for hint in result.call_hints] == [full.call_hints[0].symbol]


def test_the_install_command_takes_the_file_or_refuses(
    settings: ModelEnolaSettings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runtime's own install command: the contract pin, or a refusal.

    The command reads its settings through the same reader as every run, and
    that reader pins the release from the node's contract: a file that is not
    that build is refused by digest, and no file at all is refused with what to
    give. Nothing is fetched in either case. A file with the contract's digest
    is exercised at the pin tests above; this is the command's own path.
    """
    file = tmp_path / "settings.yaml"
    file.write_text(
        json.dumps(json.loads(settings.model_dump_json())), encoding="utf-8"
    )
    source = tmp_path / "enola-6c67921"
    source.write_bytes(BINARY)
    built = read_settings(file)
    assert built.release.binary_sha256 == PUBLIC_BINARY_SHA256
    assert (
        runtime_enola_graph.main(
            ["--settings", str(file), "install", "--from-file", str(source)]
        )
        == 1
    )
    refused = capsys.readouterr().err
    assert "refused:" in refused
    assert PUBLIC_BINARY_SHA256 in refused
    source.write_bytes(b"another build")
    assert (
        runtime_enola_graph.main(
            ["--settings", str(file), "install", "--from-file", str(source)]
        )
        == 1
    )
    assert "the binary pin is" in capsys.readouterr().err
    assert runtime_enola_graph.main(["--settings", str(file), "install"]) == 1
    assert "from-file" in capsys.readouterr().err
