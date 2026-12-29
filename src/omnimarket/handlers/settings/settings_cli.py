# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex settings``: the account view, and ``set|remove|get|list|bootstrap-file|seed`` over the central settings store.

Run alone, ``onex settings`` is the customer's account view: the signed-in account, the environment and the dashboard
address, from node_onex_sign_in_effect (OMN-25070). The six subcommands are operator-only; omnibase_core's command surface
keeps them out of a customer's help and refuses them without the operator switch.


A shim over ``node_overlay_setting_set_effect`` (the set and the remove), the table (get, list and the seed's agreement check) and
``render_bootstrap_file`` (the host's bootstrap file); it holds no store address, kind or setting of its own. The table is
the settings store of record: the database the projection writes, read through the snapshot topic the projection publishes
after it commits (nothing but a runtime connects to a database). A set publishes the declared loaded event and the store's
reply names the committed row; a get or list reads the table, never a cache (OMN-24028), and reads the snapshot topic to its
end, so every read answers with the newest revision. ``get --with-revision`` names that revision and ``set --expect-revision``
refuses a value read from an older one.

A set writes the store only (OMN-27741): the overlay's file under ``ONEX_SKILL_OVERLAY_ROOTS`` is a tracked file in a canonical
clone and is never rewritten, so a bootstrap seeds its defaults from the committed file and the store holds every later value.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sys
from collections.abc import Coroutine, Iterator, Mapping
from contextlib import contextmanager, redirect_stderr
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple, cast

import click
import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import JsonValue

from omnimarket.handlers.cli_failure import fail, log_detail, say
from omnimarket.handlers.node_overlay_reader import (
    find_node_overlay,
)
from omnimarket.handlers.overlay_store.bootstrap_file import (
    BOOTSTRAP_BINDINGS,
    BootstrapInputMissingError,
    parse_bootstrap_file,
    render_bootstrap_file,
)
from omnimarket.handlers.overlay_store.setting_paths import (
    MISSING,
    get_at,
)
from omnimarket.handlers.overlay_store.settings_seed import seed_defaults
from omnimarket.nodes.node_onex_sign_in_effect.cli import settings_command
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_settable_setting import (
    ModelSettableSetting,
)
from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
    EXIT_NO_ANSWER,
    EXIT_NO_GRANT,
    EXIT_REVISION_MOVED,
    EXIT_STORE_UNREAD,
    _contract,
)
from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
    main as _set_main,
)

BOOTSTRAP_FILE_ENV = "ONEX_BOOTSTRAP_FILE"
ACTOR_ENV = "ONEX_ACTOR"
UNSET = "<unset>"
_SET_NODE = "node_overlay_setting_set_effect"
PROVISION_NODE = "node_settings_store_provision_effect"
PROVISION_BOOTSTRAP_KEY = "bootstrap_file"
SEED_ACTOR = "onex-settings-seed"
# The two refusals whose next step differs from the general one, by the class name the setter reports (OMN-27741): the
# reported class picks its sentence even when the exit code does not name the cause.
_REFUSAL_REASONS = {
    "SettingReplyTimeoutError": EXIT_NO_ANSWER,
    "SettingBaseRevisionStaleError": EXIT_REVISION_MOVED,
    "SettingBaseDigestMismatchError": EXIT_REVISION_MOVED,
}


def _declared() -> tuple[ModelSettableSetting, ...]:
    text = (
        resources.files(f"omnimarket.nodes.{_SET_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return load_settable_settings(yaml.safe_load(text))


def _resolve(overlay: str, key: str) -> tuple[ModelSettableSetting, str]:
    for setting in _declared():
        if setting.covers(overlay):
            path = setting.resolve(key)
            if path is not None:
                return setting, path
    raise click.ClickException(say("settings_unknown_key", key=key, overlay=overlay))


_SETTER_LINE = re.compile(r"^(?:[a-z][a-z0-9_]*: )?(\w+): (.*)$")


def _typed_refusal(class_name: str, message: str) -> str:
    """``Class: first line of the message``: the names an operator needs, redacted like the log, never the rest."""
    from omnimarket.nodes.node_onboarding_clean_vm_walk_effect.handlers.receipt_redaction import (
        redact,
    )

    first = next((ln.strip() for ln in message.splitlines() if ln.strip()), "")
    return redact(f"{class_name}: {first}" if first else class_name)


def _setter_refusal(text: str) -> tuple[str, str]:
    """The refusal class (``""`` when no line names one) and the typed line, from the setter's stderr.

    The setter writes ``<node>: <Class>: <message>``. That line is taken over any line written before it.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    first = next(
        (ln for ln in lines if ln.startswith(f"{_SET_NODE}: ")),
        lines[0] if lines else "",
    )
    found = _SETTER_LINE.match(first)
    if found is None:
        return "", _typed_refusal("", first).lstrip(": ")
    return found.group(1), _typed_refusal(found.group(1), found.group(2))


@contextmanager
def _plain_failure(
    command: str, name: str, *, show_typed: bool = False
) -> Iterator[None]:
    """Turn any failure inside the block into the onex sentence ``name``; the raw text goes to the log.
    ``show_typed`` also prints the failure's class and first message line to stderr after the sentence."""
    try:
        yield
    except (click.ClickException, click.Abort, click.exceptions.Exit, SystemExit):
        raise
    except Exception as exc:
        log_detail(command, f"{type(exc).__name__}: {exc}")
        typed = _typed_refusal(type(exc).__name__, str(exc)) if show_typed else ""
        raise click.ClickException(say(name) + (f"\n{typed}" if typed else "")) from exc


def _env_secrets(names: tuple[str, ...]) -> Mapping[str, str]:
    return {name: os.environ.get(name, "") for name in names}


_LOOP: asyncio.AbstractEventLoop | None = None


def _run_on_one_loop[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` on this process's one event loop: a Valkey client belongs to the loop that first used it, so a
    new loop per read made every read after the first fail (measured on the dev store, OMN-24052)."""
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
    return _LOOP.run_until_complete(coro)


async def _read(store: ProtocolOverlayStore, overlay: str) -> Mapping[str, Any] | None:
    return await store.read_current(overlay)


def _current_with_revision(
    store: ProtocolOverlayStore, path: str, overlay: str, *, whole: bool = False
) -> tuple[JsonValue | None, int]:
    """The stored value at ``path`` (``None`` when the store holds no record or the path holds nothing) and the revision
    of the record it was read from (0 when there is none). With ``whole`` the value is the document itself: the key of a
    whole-document setting names no path in it, so a path lookup found nothing and ``get`` said it was unset (OMN-24028)."""
    record = _run_on_one_loop(_read(store, overlay))
    if record is None:
        return None, 0
    revision = int(cast(int, record.get("revision") or 0))
    document = record.get("document")
    if not isinstance(document, dict):
        return None, revision
    if whole:
        return cast(JsonValue, document), revision
    found = get_at(document, path)
    return (None if found is MISSING else cast(JsonValue, found)), revision


def _current(
    store: ProtocolOverlayStore, path: str, overlay: str, *, whole: bool = False
) -> JsonValue | None:
    """The stored value at ``path``, or ``None`` when the store holds no record or the path holds nothing."""
    return _current_with_revision(store, path, overlay, whole=whole)[0]


bootstrap_option = click.option(
    "--bootstrap-file",
    type=click.Path(
        path_type=Path
    ),  # a file onex cannot use is said in onex words, not click's
    default=None,
    help=f"the host's bootstrap file (default: {BOOTSTRAP_FILE_ENV})",
)


@click.group(
    "settings",
    invoke_without_command=True,
    params=list(settings_command.params),
    help=settings_command.help,
)
@click.pass_context
def settings_group(ctx: click.Context, /, **account_view: Any) -> None:
    """Alone: the account view. With a subcommand: the operator's settings store."""
    ctx.ensure_object(dict)
    if ctx.invoked_subcommand is None:
        ctx.invoke(settings_command, **account_view)
        return
    for param in settings_command.params:
        # They belong to the account view; a subcommand would quietly ignore them.
        if param.name and account_view.get(param.name):
            raise click.UsageError(
                f"{param.opts[0]} cannot be used with "
                f"`settings {ctx.invoked_subcommand}`"
            )


@settings_group.command("get")
@click.argument("overlay")
@click.argument("key")
@click.option(
    "--with-revision",
    is_flag=True,
    help='print {"revision": N, "value": ...}; pass N to `settings set --expect-revision`',
)
@click.pass_context
def get_command(
    ctx: click.Context, overlay: str, key: str, with_revision: bool
) -> None:
    """Print one declared setting's stored value as JSON."""
    setting, path = _resolve(overlay, key)
    with _plain_failure(
        "onex settings get", "settings_store_unreachable", show_typed=True
    ):
        value, revision = _current_with_revision(
            _live_table(ctx)[0], path, overlay, whole=setting.whole_document
        )
    if value is None:
        raise click.ClickException(say("settings_no_value", key=key, overlay=overlay))
    click.echo(
        json.dumps({"revision": revision, "value": value})
        if with_revision
        else json.dumps(value)
    )


@settings_group.command("list")
@click.option("--overlay", default=None, help="only this overlay's declared settings")
@click.pass_context
def list_command(ctx: click.Context, overlay: str | None) -> None:
    """List each declared setting, tab-separated: overlay, key, current value (or <unset>)."""
    rows: list[str] = []
    with _plain_failure("onex settings list", "settings_store_unreachable"):
        table = _live_table(ctx)[0]
        for setting in _declared():
            if overlay is not None and not setting.covers(overlay):
                continue
            # A family row with no scope named stands for many records, like a placeholder key.
            overlay_id = overlay or (
                f"{setting.overlay_id}{{name}}"
                if setting.family
                else setting.overlay_id
            )
            value: JsonValue | None = None
            if (
                "{" not in setting.path + overlay_id
            ):  # a placeholder has no one value to show
                value = _current(
                    table,
                    setting.path,
                    overlay_id,
                    whole=setting.whole_document,
                )
            shown = UNSET if value is None else json.dumps(value)
            rows.append(f"{overlay_id}\t{setting.key}\t{shown}")
    for row in rows:
        click.echo(row)


def _why_not_set(code: int, overlay: str, key: str) -> str:
    """The one sentence that says why the setter changed nothing and what to do next (OMN-24028)."""
    if code == EXIT_NO_GRANT:
        topic = _contract()["event_bus"]["publish_topics"][0]
        return say("settings_set_no_grant", topic=topic)
    if code == EXIT_NO_ANSWER:
        config = _contract()["config"]
        waited = round(float(config["reply_timeout_s"]) * int(config["max_attempts"]))
        return say("settings_set_no_answer", seconds=waited, overlay=overlay, key=key)
    if code == EXIT_REVISION_MOVED:
        return say("settings_set_revision_moved", overlay=overlay, key=key)
    if code == EXIT_STORE_UNREAD:
        return say("settings_set_store_unread")
    return say("settings_setter_failed")


def _run_setter(
    command: str,
    overlay: str,
    key: str,
    actor: str,
    expect_revision: int | None,
    expect_digest: str | None,
    change: list[str],
) -> None:
    """Run the setter node's command line for one change; a failure exits with its exit code."""
    # The setter writes its own failure line to stderr (class name and text); it is kept for support,
    # not shown. Its exit code is the command's exit code.
    setter_stderr = io.StringIO()
    try:
        with redirect_stderr(setter_stderr):
            code = _set_main(
                [
                    "--overlay",
                    overlay,
                    "--key",
                    key,
                    "--actor",
                    actor,
                    *change,
                    *(
                        []
                        if expect_revision is None
                        else ["--expect-revision", str(expect_revision)]
                    ),
                    *(
                        []
                        if expect_digest is None
                        else ["--expect-digest", expect_digest]
                    ),
                ]
            )
    except Exception as exc:
        log_detail(command, f"{type(exc).__name__}: {exc}")
        setter_stderr.write(f"{type(exc).__name__}: {exc}\n")
        code = 1
    if code != 0:
        log_detail(command, setter_stderr.getvalue().strip())
        refusal, typed = _setter_refusal(setter_stderr.getvalue())
        reason = _REFUSAL_REASONS.get(refusal, code)
        click.echo(_why_not_set(reason, overlay, key), err=True)
        if typed:
            click.echo(typed, err=True)
        sys.exit(code)
    sys.stderr.write(setter_stderr.getvalue())


expect_digest_option = click.option(
    "--expect-digest",
    default=None,
    help="the digest of the record the value was read from, or its first 8 or more characters; refused when the store "
    "holds another document",
)


@settings_group.command("set")
@click.argument("overlay")
@click.argument("key")
@click.argument("value_json")
@click.option(
    "--actor",
    envvar=ACTOR_ENV,
    required=True,
    help="who sets it: the audit row names it",
)
@click.option(
    "--expect-revision",
    type=click.IntRange(min=0),
    default=None,
    help="the revision the value was read from (`settings get --with-revision`); refused when the store holds another",
)
@expect_digest_option
def set_command(
    overlay: str,
    key: str,
    value_json: str,
    actor: str,
    expect_revision: int | None,
    expect_digest: str | None,
) -> None:
    """Set one declared setting in the store, with an audit row; no overlay file is written."""
    _resolve(overlay, key)
    try:
        json.loads(value_json)
    except json.JSONDecodeError as exc:
        fail(
            "settings_value_not_json",
            command="onex settings set",
            detail=f"{type(exc).__name__}: {exc}",
        )
    _run_setter(
        "onex settings set",
        overlay,
        key,
        actor,
        expect_revision,
        expect_digest,
        ["--value-json", value_json],
    )
    # The store is the settings home (OMN-27741): the overlay file under the roots is a tracked file in a canonical clone and a
    # set never rewrites it.
    click.echo(f"set {overlay} {key} in the store; no overlay file was rewritten")


@settings_group.command("remove")
@click.argument("overlay")
@click.argument("key")
@click.option(
    "--actor",
    envvar=ACTOR_ENV,
    required=True,
    help="who removes it: the audit row names it",
)
@click.option(
    "--expect-revision",
    type=click.IntRange(min=0),
    default=None,
    help="the revision the value was read from (`settings get --with-revision`); refused when the store holds another",
)
@expect_digest_option
def remove_command(
    overlay: str,
    key: str,
    actor: str,
    expect_revision: int | None,
    expect_digest: str | None,
) -> None:
    """Delete one declared setting's stored value, with an audit row; no overlay file is written."""
    _resolve(overlay, key)
    _run_setter(
        "onex settings remove",
        overlay,
        key,
        actor,
        expect_revision,
        expect_digest,
        ["--remove"],
    )
    click.echo(f"removed {overlay} {key} from the store; no overlay file was rewritten")


class _OverlayRef(NamedTuple):
    """The one field of a setting the overlay lookup reads, so every lookup shares one resolution site."""

    overlay_id: str


def _local_overlay_file(
    setting: _OverlayRef | ModelSettableSetting, environ: Mapping[str, str]
) -> Path | None:
    """The local overlay file an overlay id names under the roots, or ``None``."""
    return find_node_overlay(setting.overlay_id, environ)


def _declared_bootstrap_path(environ: Mapping[str, str]) -> Path | None:
    """The bootstrap file path the store provision node's overlay declares (``bootstrap_file``), never a built-in path."""
    file = _local_overlay_file(_OverlayRef(PROVISION_NODE), environ)
    if file is None:
        return None
    document = yaml.safe_load(file.read_text(encoding="utf-8"))
    declared = (
        document.get(PROVISION_BOOTSTRAP_KEY) if isinstance(document, dict) else None
    )
    if not isinstance(declared, str) or not declared.strip():
        return None
    return Path(declared).expanduser()


def _overlay_defaults(
    overlay_ids: list[str], environ: Mapping[str, str]
) -> dict[str, dict[str, JsonValue]]:
    """Each declared overlay's local file as its default document; an overlay with no file is left out."""
    defaults: dict[str, dict[str, JsonValue]] = {}
    for overlay_id in overlay_ids:
        file = _local_overlay_file(_OverlayRef(overlay_id), environ)
        if file is None:
            continue
        document = yaml.safe_load(file.read_text(encoding="utf-8"))
        if isinstance(document, dict) and document:
            defaults[overlay_id] = document
    return defaults


async def _refresh(table: Any) -> None:
    refresh = getattr(table, "refresh", None)
    if refresh is not None:
        await refresh()


def _live_table(ctx: click.Context) -> tuple[ProtocolOverlayStore, Any]:
    """The table reader and its bus opener: injected for a test, the loader's bus and snapshot topic otherwise."""
    injected = (ctx.obj or {}).get("table")
    if injected is not None:
        table: ProtocolOverlayStore = injected
        return table, None
    return open_live_settings_table()


def open_live_settings_table() -> tuple[ProtocolOverlayStore, Any]:
    """The settings table as a host process reads it: the snapshot topic on the loader's bus, and its bus opener."""
    from omnimarket.handlers.node_overlay_reader import load_structured_overlay
    from omnimarket.handlers.overlay_store.bus_opener import (
        open_lane_bus,
        workspace_root,
    )
    from omnimarket.handlers.overlay_store.store_bus_snapshot import (
        BusSnapshotOverlayStore,
    )
    from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        LOADER_NODE,
        _contract,
    )

    contract = _contract()
    # The loader's overlay is the bootstrap pointer to the store's bus: read from the file only.
    overlay = load_structured_overlay(
        LOADER_NODE, ModelOverlayStoreLoadOverlay, os.environ, store=None
    )

    def open_bus() -> Any:
        return open_lane_bus(
            bus=overlay.bus,
            lane=None
            if overlay.kafka_bootstrap or overlay.bus == "inmemory"
            else overlay.bus_lane,
            kafka_bootstrap=overlay.kafka_bootstrap,
            root=workspace_root(os.environ),
        )

    return (
        BusSnapshotOverlayStore(
            open_bus=open_bus,
            topic=contract["snapshot_read"]["topic"],
            group_prefix=contract["config"]["group_prefix"],
            window_s=float(contract["config"]["read_window_s"]),
            # A fresh group replays the snapshot topic from its earliest offset and an overlay's newest record comes last:
            # a fixed window ended part way and each read answered with whichever older revision it had reached
            # (revisions 38, 45, 52 and 56 in four reads, measured 2026-12-15, OMN-24028). Read to the end, as the set does.
            idle_stop_s=float(contract["config"]["read_idle_stop_s"]),
            max_window_s=float(contract["config"]["read_max_window_s"]),
            tail_max_age_s=float(contract["config"]["read_tail_max_age_s"]),
        ),
        (open_bus, contract["event_bus"]["publish_topics"][0]),
    )


def _live_seed_write(
    ctx: click.Context, table: ProtocolOverlayStore, wiring: Any
) -> Any:
    """The write path of a seed: injected for a test, the loaded event on the loader's bus otherwise, then wait for the
    table to show the record (the projection commits it and publishes the snapshot)."""
    injected = (ctx.obj or {}).get("seed_write")
    if injected is not None:
        return injected
    open_bus, loaded_topic = wiring
    # The ceiling and the poll are the node contract's own settings, never a constant here.
    config = _contract()["config"]
    agree_wait_s = float(config["write_agree_wait_s"])
    agree_poll_s = float(config["write_agree_poll_s"])

    async def write(record: Mapping[str, JsonValue]) -> None:
        async with open_bus() as bus:
            await bus.publish(
                loaded_topic,
                str(record["overlay_id"]).encode("utf-8"),
                json.dumps(record).encode("utf-8"),
            )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + agree_wait_s
        while True:
            await _refresh(table)
            current = await table.read_current(str(record["overlay_id"]))
            if current is not None and current.get("digest") == record["digest"]:
                return
            if loop.time() >= deadline:
                overlay = record["overlay_id"]
                seconds = round(agree_wait_s)
                unconfirmed = say(
                    "settings_seed_write_unconfirmed", overlay=overlay, seconds=seconds
                )
                raise click.ClickException(unconfirmed)
            await asyncio.sleep(agree_poll_s)

    return write


@settings_group.command("seed")
@click.option(
    "--overlay",
    default=None,
    help="seed only this overlay's default (default: every declared overlay)",
)
@bootstrap_option
@click.pass_context
def seed_command(
    ctx: click.Context, overlay: str | None, bootstrap_file: Path | None
) -> None:
    """Load each declared overlay's default into the store through the seed, never over a live value.

    An overlay the store already holds is kept as it is and reported; a second run writes nothing. The bootstrap file is
    --bootstrap-file, ONEX_BOOTSTRAP_FILE or the path the store provision node's overlay declares.
    """
    command = "onex settings seed"
    path = bootstrap_file
    with _plain_failure(command, "settings_bootstrap_unreadable"):
        if path is None and os.environ.get(BOOTSTRAP_FILE_ENV):
            path = Path(os.environ[BOOTSTRAP_FILE_ENV])
        if path is None:
            path = _declared_bootstrap_path(os.environ)
    if path is None:
        raise click.ClickException(say("settings_bootstrap_unnamed"))
    try:
        intake = parse_bootstrap_file(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # The file's own text (a name it holds, an OS error with its path) is for support only.
        fail(
            "settings_bootstrap_unreadable",
            command=command,
            detail=f"{type(exc).__name__}: {exc}",
        )
    with _plain_failure(command, "settings_seed_failed"):
        table, wiring = _live_table(ctx)
        # A family row is seeded only for the scope ``--overlay`` names: its members are not listed anywhere here.
        ids = sorted(
            {
                overlay or s.overlay_id
                for s in _declared()
                if (overlay is None and not s.family)
                or (overlay is not None and s.covers(overlay))
            }
        )
        defaults = _overlay_defaults(ids, os.environ)
        kept: list[str] = []
        to_seed: dict[str, dict[str, JsonValue]] = {}
        for overlay_id, document in defaults.items():
            if _run_on_one_loop(_read(table, overlay_id)) is not None:
                kept.append(overlay_id)  # a live value is never overwritten
            else:
                to_seed[overlay_id] = document
        write = _live_seed_write(ctx, table, wiring)
        result = _run_on_one_loop(
            seed_defaults(
                intake,
                to_seed,
                table=table,
                write=write,
                source_ref="onex-settings-seed",
                loaded_by=os.environ.get(ACTOR_ENV, SEED_ACTOR),
                now=datetime.now(UTC),
            )
        )
    for overlay_id in result.written:
        click.echo(f"seeded\t{overlay_id}")
    for overlay_id in sorted([*result.unchanged, *kept]):
        click.echo(f"kept\t{overlay_id}")
    for overlay_id in ids:
        if overlay_id not in defaults:
            click.echo(f"no-default\t{overlay_id}")


@settings_group.command("bootstrap-file")
@click.option("--intake", required=True, type=click.Path(path_type=Path))
@click.option("--out", required=True, type=click.Path(path_type=Path))
def bootstrap_file_command(intake: Path, out: Path) -> None:
    """Render a host's bootstrap file from the intake file: the binding names only, never a setting."""
    command = "onex settings bootstrap-file"
    values: dict[str, str] = {}
    with _plain_failure(command, "settings_intake_unreadable"):
        for raw in intake.read_text(encoding="utf-8").splitlines():
            name, separator, value = raw.partition("=")
            if separator and not raw.lstrip().startswith("#"):
                values[name.strip()] = value.strip()
    try:
        rendered = render_bootstrap_file(values)
    except BootstrapInputMissingError:
        # The first binding the intake leaves empty is the one the renderer refuses by name.
        missing = next(n for n in BOOTSTRAP_BINDINGS if not values.get(n, "").strip())
        raise click.ClickException(
            say("settings_intake_missing", binding=missing)
        ) from None
    with _plain_failure(command, "settings_file_not_written"):
        out.write_text(rendered, encoding="utf-8")
    click.echo(f"wrote {out}")


__all__ = ["settings_group"]
