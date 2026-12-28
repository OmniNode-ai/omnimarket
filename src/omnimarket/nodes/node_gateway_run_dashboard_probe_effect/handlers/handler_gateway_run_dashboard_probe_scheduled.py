# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway run dashboard probe on the runtime's schedule (OMN-26622).

handle takes the runtime tick. A tick inside the overlay's interval returns nothing. The tick that is due claims the run
on disk first, so a restart, a run that died or a second runtime on the same state folder never pays twice; without a
claim nothing is sent and the run alarms. Then it sends one real request through the gateway, grades the local Runs page
against the receipt, asks for the alarm, keeps the run in the history and returns the run event. A runtime with
no overlay leaves the node idle. An overlay that does not load, or a settings store that does not answer, is refused once
and nothing is sent.

One probe, in a scratch HOME it owns:

1. ``onex cloud delegate`` sends the request with the test customer's saved key and leaves ``receipt.json``.
2. The same key asks for an unknown run and for another tenant's run. The gateway must answer 404 to both; a
   connection error is not a refusal.
3. A copy of the recorded run is written to the store under another tenant's id. It differs from the run the page must
   show in its id and its tenant only, and it is read back first: a page that hides a row nobody wrote proves nothing.
4. ``onex dashboard start`` serves the store, and Chrome, signed in with the one-time open code, reads the Runs page.

The key's value is never read here: ``onex`` reads it from where the onex TUI saved it, or from a key file. The
dashboard's session token goes in one request header and never in an address, a detail or the record.
"""

from __future__ import annotations

import asyncio
import base64
import fcntl
import json
import logging
import math
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
import uuid
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.client import HTTPConnection
from pathlib import Path

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from websockets.sync.client import ClientConnection, connect

from omnimarket.handlers.network_bindings import network_host
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.contract_topics import lab_alarm_delivery_requested_topic
from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.models.model_gateway_run_dashboard_probe import (
    EnumProbeVerdict,
    ModelGatewayRunDashboardProbeOverlay,
    ModelGatewayRunDashboardProbeResult,
    ModelProbeClause,
    ModelProbePrecondition,
    ModelProbeProfile,
    ModelProbeReading,
    ModelReceiptFacts,
    ModelRunsPageReading,
    ModelRunsPageRow,
)
from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.protocols.protocol_gateway_run_probe import (
    ProtocolGatewayRunProber,
)

NODE_NAME = "node_gateway_run_dashboard_probe_effect"
ALARM_REQUESTS = lab_alarm_delivery_requested_topic()
_LOG = logging.getLogger(__name__)

ProberFactory = Callable[
    [ModelGatewayRunDashboardProbeOverlay], ProtocolGatewayRunProber
]


class ChromePageError(RuntimeError):
    """Raised when Chrome or the DevTools protocol reports an error."""


class ChromePage:
    """Drive an installed Chrome instance over the DevTools protocol."""

    def __init__(self, *, chrome_binary: str, timeout_s: float, poll_s: float) -> None:
        """Store the Chrome binary path and operation timeout."""
        self._chrome_binary = chrome_binary
        self._timeout_s = timeout_s
        self._poll_s = poll_s
        self._profile: str | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._ws: ClientConnection | None = None
        self._next_id = 1

    def __enter__(self) -> ChromePage:
        """Start Chrome and connect to its DevTools websocket."""
        try:
            self._profile = tempfile.mkdtemp(prefix="gateway-run-probe-chrome-")
            self._process = subprocess.Popen(
                [
                    self._chrome_binary,
                    "--headless=new",
                    "--remote-debugging-port=0",
                    f"--user-data-dir={self._profile}",
                    "--no-first-run",
                    "--password-store=basic",
                    "--disable-background-networking",
                    "--disable-sync",
                    "--window-size=1600,1200",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            port = self._wait_for_port()
            url = self._page_websocket_url(port)
            self._ws = connect(url, max_size=None).__enter__()
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        """Close the websocket, terminate Chrome, and remove the profile."""
        self.close()

    def close(self) -> None:
        """Close resources started by this instance, if any."""
        ws, self._ws = self._ws, None
        process, self._process = self._process, None
        profile, self._profile = self._profile, None
        try:
            if ws is not None:
                ws.close()
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=self._timeout_s)
                except subprocess.TimeoutExpired:
                    process.kill()
                    with suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=self._timeout_s)
            if process is not None:
                # Chrome's helpers share its group and can outlive it.
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            if profile is not None:
                shutil.rmtree(profile, ignore_errors=True)

    def command(self, method: str, **params: object) -> dict[str, object]:
        """Send a DevTools command and return its result."""
        if self._ws is None:
            raise ChromePageError("ChromePage is not connected")
        message_id = self._next_id
        self._next_id += 1
        payload = {"id": message_id, "method": method, "params": params}
        try:
            self._ws.send(json.dumps(payload))
            deadline = time.monotonic() + self._timeout_s
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ChromePageError("timed out waiting for DevTools response")
                raw = self._ws.recv(timeout=remaining)
                if not isinstance(raw, str):
                    continue
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict) or message.get("id") != message_id:
                    continue
                if "error" in message:
                    raise ChromePageError("DevTools command failed")
                result = message.get("result")
                if isinstance(result, dict):
                    return result
                return {}
        except ChromePageError:
            raise
        except Exception as exc:
            raise ChromePageError(
                f"DevTools gave no answer: {type(exc).__name__}"
            ) from None

    def evaluate(self, expression: str) -> object:
        """Evaluate JavaScript and return its value."""
        result = self.command(
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=True,
        )
        if "exceptionDetails" in result:
            raise ChromePageError("JavaScript evaluation failed")
        inner = result.get("result")
        if isinstance(inner, dict) and "value" in inner:
            return inner["value"]
        return None

    def goto(self, url: str, ready: str) -> None:
        """Navigate to a URL and wait until the ready expression is truthy."""
        self.command("Page.navigate", url=url)
        deadline = time.monotonic() + self._timeout_s
        while True:
            try:
                if self.evaluate(ready):
                    return
            except ChromePageError:
                # A page still being replaced has no body to read yet.
                pass
            if time.monotonic() >= deadline:
                raise ChromePageError("the page was not ready")
            time.sleep(self._poll_s)

    def screenshot(self) -> bytes:
        """Capture the current page as PNG bytes."""
        result = self.command("Page.captureScreenshot", format="png")
        data = result.get("data")
        if not isinstance(data, str):
            raise ChromePageError("screenshot failed")
        return base64.b64decode(data)

    def _wait_for_port(self) -> int:
        """Poll DevToolsActivePort until it contains a port and path."""
        if self._profile is None:
            raise ChromePageError("profile was not created")
        port_file = Path(self._profile) / "DevToolsActivePort"
        deadline = time.monotonic() + self._timeout_s
        while time.monotonic() < deadline:
            try:
                lines = port_file.read_text(encoding="utf-8").splitlines()
            except OSError:
                lines = []
            if len(lines) >= 2 and lines[0].strip().isdigit():
                return int(lines[0].strip())
            if self._process is not None and self._process.poll() is not None:
                raise ChromePageError("Chrome exited before DevTools became available")
            time.sleep(self._poll_s)
        raise ChromePageError("timed out waiting for DevTools port")

    def _page_websocket_url(self, port: int) -> str:
        """Fetch the first page target and return its websocket URL."""
        request = HTTPConnection(
            network_host("loopback.ipv4"), port, timeout=self._timeout_s
        )
        with closing(request):
            request.request("GET", "/json")
            targets = json.loads(request.getresponse().read().decode("utf-8"))
        if isinstance(targets, list):
            for target in targets:
                if isinstance(target, dict) and target.get("type") == "page":
                    url = target.get("webSocketDebuggerUrl")
                    if isinstance(url, str) and url:
                        return url
        raise ChromePageError("no page target was available")


_TOKENS_PATTERN = re.compile(r"([\d,]+) tokens in, ([\d,]+) tokens out")
_COST_PATTERN = re.compile(r"\$(\d[\d,]*(?:\.\d+)?)")


def rendered_tokens(title: str) -> tuple[int, int] | None:
    match = _TOKENS_PATTERN.fullmatch(title)
    if match is None:
        return None
    return (int(match.group(1).replace(",", "")), int(match.group(2).replace(",", "")))


def cost_agrees(text: str, cost: float | None) -> bool:
    stripped = text.strip()
    if cost is None:
        return stripped.startswith("Not measured")
    match = _COST_PATTERN.fullmatch(stripped)
    if match is None:
        return False
    shown = Decimal(match.group(1).replace(",", ""))
    decimals = len(match.group(1).partition(".")[2])
    half_unit = Decimal("0.5").scaleb(-decimals)
    return abs(shown - Decimal(str(cost))) <= half_unit


def _served_cost_agrees(served_value: object, receipt_cost: float | None) -> bool:
    if receipt_cost is None:
        return served_value is None
    if not isinstance(served_value, (int, float)) or isinstance(served_value, bool):
        return False
    return math.isclose(float(served_value), receipt_cost, rel_tol=1e-9, abs_tol=0)


def grade_run(
    receipt: ModelReceiptFacts, page: ModelRunsPageReading
) -> tuple[ModelProbeClause, ...]:
    matching_rows = tuple(row for row in page.rows if row.run_id == receipt.run_id)
    matching_served = tuple(
        entry for entry in page.served if entry.get("correlation_id") == receipt.run_id
    )
    once = ModelProbeClause(
        name="the run is on the Runs page once",
        ok=len(matching_rows) == 1 and len(matching_served) == 1,
        detail=(
            f"receipt run_id={receipt.run_id!r} "
            f"matching rows={len(matching_rows)} "
            f"matching served={len(matching_served)}"
        ),
    )
    if not once.ok:
        return (once,)

    row: ModelRunsPageRow = matching_rows[0]
    served: dict[str, object] = matching_served[0]
    clauses: list[ModelProbeClause] = [once]

    served_model = served.get("model_name")
    clauses.append(
        ModelProbeClause(
            name="model equals the receipt",
            ok=row.model == receipt.model and served_model == receipt.model,
            detail=(
                f"receipt model={receipt.model!r} "
                f"shown model={row.model!r} "
                f"served model={served_model!r}"
            ),
        )
    )

    parsed = rendered_tokens(row.tokens_title)
    parsed_in = parsed[0] if parsed is not None else None
    parsed_out = parsed[1] if parsed is not None else None
    served_in = served.get("tokens_input")
    served_out = served.get("tokens_output")

    if receipt.tokens_in is None or receipt.tokens_out is None:
        clauses.append(
            ModelProbeClause(
                name="tokens in equal the receipt",
                ok=False,
                detail=(
                    "the receipt carries no token split; "
                    f"receipt tokens_in={receipt.tokens_in!r} "
                    f"shown tokens_title={row.tokens_title!r} "
                    f"served tokens_input={served_in!r}"
                ),
            )
        )
        clauses.append(
            ModelProbeClause(
                name="tokens out equal the receipt",
                ok=False,
                detail=(
                    "the receipt carries no token split; "
                    f"receipt tokens_out={receipt.tokens_out!r} "
                    f"shown tokens_title={row.tokens_title!r} "
                    f"served tokens_output={served_out!r}"
                ),
            )
        )
    else:
        clauses.append(
            ModelProbeClause(
                name="tokens in equal the receipt",
                ok=parsed_in == receipt.tokens_in and served_in == receipt.tokens_in,
                detail=(
                    f"receipt tokens_in={receipt.tokens_in!r} "
                    f"shown tokens_title={row.tokens_title!r} "
                    f"served tokens_input={served_in!r}"
                ),
            )
        )
        clauses.append(
            ModelProbeClause(
                name="tokens out equal the receipt",
                ok=parsed_out == receipt.tokens_out
                and served_out == receipt.tokens_out,
                detail=(
                    f"receipt tokens_out={receipt.tokens_out!r} "
                    f"shown tokens_title={row.tokens_title!r} "
                    f"served tokens_output={served_out!r}"
                ),
            )
        )

    served_cost = served.get("cost_usd")
    clauses.append(
        ModelProbeClause(
            name="cost equals the receipt",
            ok=cost_agrees(row.cost_text, receipt.cost_usd)
            and _served_cost_agrees(served_cost, receipt.cost_usd),
            detail=(
                f"receipt cost_usd={receipt.cost_usd!r} "
                f"shown cost_text={row.cost_text!r} "
                f"served cost_usd={served_cost!r}"
            ),
        )
    )
    return tuple(clauses)


def grade_refused_runs(
    asked: tuple[str, ...], expected: set[str], page: ModelRunsPageReading
) -> ModelProbeClause:
    """No run the gateway refused shows, under any id: the page keys a run by its receipt's id, not by the one asked for."""
    shown = {row.run_id for row in page.rows} | {
        str(entry.get("correlation_id")) for entry in page.served
    }
    others = sorted(shown - expected)
    return ModelProbeClause(
        name="no run the gateway refused is on the Runs page",
        ok=not others,
        detail=f"asked for {', '.join(asked)}; runs shown that nobody put there: {others or 'none'}",
    )


def grade_absent(
    name: str, run_id: str, page: ModelRunsPageReading
) -> ModelProbeClause:
    row_present = any(row.run_id == run_id for row in page.rows)
    served_present = any(entry.get("correlation_id") == run_id for entry in page.served)
    return ModelProbeClause(
        name=name,
        ok=not row_present and not served_present,
        detail=(
            f"run_id={run_id!r} row_present={row_present} served_present={served_present}"
        ),
    )


#: The exposure the Runs page reads; this node does not own it.
RUNS_EXPOSURE = "onex.snapshot.projection.delegation.decisions.v1"
STORE_PARTS = (".omninode", "delegation", "delegation.sqlite")
RUNS_TABLE = "delegation_events"
#: The client's own words for a 404; the same digits in an address, an id or a gateway's detail are not a refusal.
NOT_FOUND = re.compile(
    r"the gateway refused the request to [a-z ]+ with 404\. Gateway detail:"
)
SCREENSHOT = "runs-page.png"

_ROWS_JS = """(() => [...document.querySelectorAll('table tbody tr')].map((row) => {
  const cell = (name) => row.querySelector(`td[data-label="${name}"]`);
  const link = row.querySelector('td[data-label="Run"] a');
  return {run_id: link ? (link.getAttribute('title') || '') : '',
          model: cell('Model') ? cell('Model').textContent.trim() : '',
          tokens_title: cell('Tokens') ? (cell('Tokens').getAttribute('title') || '') : '',
          cost_text: cell('Cost') ? cell('Cost').textContent.trim() : ''};
}).filter((row) => row.run_id))()"""
_SERVED_JS = (
    "fetch('/projection/" + RUNS_EXPOSURE + "', {cache: 'no-store'})"
    ".then((r) => r.ok ? r.json() : Promise.reject(new Error('not served')))"
    ".then((body) => body.rows)"
)
#: The page has drawn its answer: a row, or the statement that there is none.
_RUNS_READY_JS = (
    "location.pathname === '/runs' && (document.querySelector('td[data-label=\"Run\"] a')"
    " !== null || /No runs/i.test(document.body.innerText))"
)


class ProbeStepError(RuntimeError):
    """A step the check needs did not work, so nothing could be graded."""


def receipt_facts(receipt: dict[str, object]) -> ModelReceiptFacts:
    return ModelReceiptFacts.model_validate(
        {
            "run_id": receipt["correlation_id"],
            "model": receipt["terminal_model_used"],
            "tokens_in": receipt.get("prompt_tokens"),
            "tokens_out": receipt.get("completion_tokens"),
            "cost_usd": receipt.get("cost_usd"),
        }
    )


def plant_other_tenants_run(store: Path, run_id: str) -> str | None:
    """Copy the recorded run under another tenant and a new id; return the id once it is read back.

    None when the client recorded no run: there is nothing to copy, and the page has to show the row as missing.
    """
    other_run, other_tenant = str(uuid.uuid4()), str(uuid.uuid4())
    with closing(sqlite3.connect(store)) as db, db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            f"SELECT * FROM {RUNS_TABLE} WHERE correlation_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return None
        copy = dict(row)
        copy.pop("id", None)
        cursor = db.execute(
            f"SELECT max(projection_cursor) + 1 FROM {RUNS_TABLE}"
        ).fetchone()[0]
        copy.update(
            correlation_id=other_run, tenant_id=other_tenant, projection_cursor=cursor
        )
        db.execute(
            f"INSERT INTO {RUNS_TABLE} ({', '.join(copy)}) VALUES ({', '.join('?' * len(copy))})",
            tuple(copy.values()),
        )
        held = db.execute(
            f"SELECT count(*) FROM {RUNS_TABLE} WHERE correlation_id = ? AND tenant_id = ?",
            (other_run, other_tenant),
        ).fetchone()[0]
    if held != 1:
        raise ProbeStepError("the other tenant's run is not in the store")
    return other_run


class GatewayRunProber:
    """Runs the probe against the ``onex`` and the Chrome its profile names."""

    def __init__(
        self, profile: ModelProbeProfile, *, evidence_dir: Path | None = None
    ) -> None:
        self._profile = profile
        self._evidence_dir = evidence_dir
        self._onex = Path(profile.onex_bin_dir) / "onex"

    @property
    def gateway(self) -> str:
        return self._profile.base_url

    def preconditions(self) -> tuple[ModelProbePrecondition, ...]:
        chrome = Path(self._profile.chrome_binary)
        return (
            self._key_in_place(),
            ModelProbePrecondition(
                name="onex is installed",
                present=os.access(self._onex, os.X_OK),
                detail=str(self._onex),
            ),
            ModelProbePrecondition(
                name="Chrome is installed",
                present=os.access(chrome, os.X_OK),
                detail=str(chrome),
            ),
        )

    def _key_in_place(self) -> ModelProbePrecondition:
        """A saved key counts only for this gateway: the same file holds this host's other credentials."""
        name = "the customer key is in place"
        key = self._key_path()
        if not self._profile.customer_onex_home:
            mode = key.stat().st_mode & 0o777 if key.is_file() else None
            said = "absent" if mode is None else f"mode {mode:04o}, needs 0600"
            present = mode is not None and mode & 0o077 == 0
            return ModelProbePrecondition(
                name=name, present=present, detail=f"{key}: {said}"
            )
        saved_for = "nothing"
        if os.access(self._onex, os.X_OK):
            with tempfile.TemporaryDirectory(prefix="gateway-run-key-") as tmp:
                done = self._run(
                    Path(tmp), "cloud", "status", "--onex-home", str(key.parent)
                )
            for line in done.stdout.splitlines() if done.returncode == 0 else ():
                label, _, value = line.partition(":")
                if label.strip() == "gateway base_url":
                    saved_for = value.strip().rstrip("/")
        return ModelProbePrecondition(
            name=name,
            present=saved_for == str(self._profile.base_url).rstrip("/"),
            detail=f"{key.parent}: a cloud key is saved for {saved_for}",
        )

    def run_probe(self) -> ModelProbeReading:
        preconditions = self.preconditions()
        if any(not p.present for p in preconditions):
            return ModelProbeReading(preconditions=preconditions)
        with tempfile.TemporaryDirectory(prefix="gateway-run-probe-") as tmp:
            home = Path(tmp) / "home"
            home.mkdir(mode=0o700)
            return self._grade(home, preconditions)

    def _grade(
        self,
        home: Path,
        preconditions: tuple[ModelProbePrecondition, ...],
    ) -> ModelProbeReading:
        self._onex_json(home, "local", "init", "--json")
        sent = self._onex_json(
            home, "cloud", "delegate", self._profile.prompt,
            "--task-type", self._profile.task_type, *self._gateway_args(home), "--json",
        )  # fmt: skip
        workflow_id = str(sent["workflow_id"])
        receipt = json.loads(
            (Path(str(sent["run_dir"])) / "receipt.json").read_text(encoding="utf-8")
        )
        facts = receipt_facts(receipt)
        unknown = str(uuid.uuid4())
        other = str(self._profile.other_tenant_workflow_id)
        with ThreadPoolExecutor(2) as pool:
            refusals = tuple(
                pool.map(
                    lambda asked: self._refused(home, *asked),
                    (
                        ("the gateway refuses an unknown run id", unknown),
                        ("the gateway refuses another tenant's run", other),
                    ),
                )
            )
        store = home.joinpath(*STORE_PARTS)
        other_run = plant_other_tenants_run(store, facts.run_id)
        with self._dashboard(home, store) as (url, code):
            page = self._read_runs_page(url, code)
        return ModelProbeReading(
            preconditions=preconditions,
            clauses=(
                *grade_run(facts, page),
                *refusals,
                grade_refused_runs((unknown, other), {facts.run_id, other_run or facts.run_id}, page),
                *(
                    (grade_absent("another tenant's stored run is not on the Runs page", other_run, page),)
                    if other_run
                    else ()
                ),
            ),
            workflow_id=workflow_id,
            run_id=facts.run_id,
        )  # fmt: skip

    # ---------------------------------------------------------------- onex

    def _env(self, home: Path) -> dict[str, str]:
        """Only what ``onex`` needs, so no setting of this host reaches the graded install."""
        return {
            "HOME": str(home),
            "PATH": os.pathsep.join((str(self._onex.parent), "/usr/bin", "/bin")),
            "LANG": "C.UTF-8",
        }

    def _run(self, home: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self._onex), *args],
            capture_output=True,
            text=True,
            timeout=self._profile.onex_timeout_seconds,
            check=False,
            env=self._env(home),
            cwd=home,
        )

    def _onex_json(self, home: Path, *args: str) -> dict[str, object]:
        done = self._run(home, *args)
        step = " ".join(("onex", *args[:2]))
        if done.returncode != 0:
            said = (done.stderr or done.stdout).strip().splitlines()[-1:] or [""]
            raise ProbeStepError(f"{step} exited {done.returncode}: {said[0][:300]}")
        start = done.stdout.find("{")
        try:
            parsed = json.loads(done.stdout[start:]) if start >= 0 else None
        except json.JSONDecodeError:
            parsed = None
        if not isinstance(parsed, dict):
            raise ProbeStepError(f"{step} printed no JSON object")
        return parsed

    def _key_path(self) -> Path:
        saved = self._profile.customer_onex_home
        if saved:
            return Path(saved).expanduser() / "credentials.json"
        return Path(self._profile.api_key_file or "").expanduser()

    def _gateway_args(self, home: Path) -> tuple[str, ...]:
        key = self._key_path()
        source = (
            ("--onex-home", str(key.parent))
            if self._profile.customer_onex_home
            else ("--api-key-file", str(key))
        )
        return (
            "--base-url", str(self._profile.base_url), *source,
            "--output-dir", str(home / "runs"),
        )  # fmt: skip

    def _refused(self, home: Path, name: str, workflow_id: str) -> ModelProbeClause:
        done = self._run(
            home, "cloud", "receipt", workflow_id, *self._gateway_args(home)
        )
        said = " ".join((done.stderr or done.stdout).split())
        return ModelProbeClause(
            name=name,
            ok=done.returncode != 0 and NOT_FOUND.search(said) is not None,
            detail=f"workflow {workflow_id}: exit {done.returncode}, {said[-300:] or 'no message'}",
        )

    # ----------------------------------------------------------- dashboard

    @contextmanager
    def _dashboard(self, home: Path, store: Path) -> Iterator[tuple[str, str]]:
        """Serve the scratch store; yield its address and a one-time open code; always stop it."""
        try:
            self._onex_json(home, "dashboard", "start", "--json")
            evidence = self._onex_json(home, "dashboard", "status", "--json").get(
                "evidence"
            )
            if not isinstance(evidence, dict):
                raise ProbeStepError("onex dashboard status named no address")
            url = str(evidence["url"]).rstrip("/")
            token = asyncio.run(
                LocalByokCredentialStore(db_path=store).get_secret(
                    str(evidence["credential_ref"])
                )
            )
            request = urllib.request.Request(
                f"{url}/local-open",
                data=b"",
                method="POST",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(
                request, timeout=self._profile.page_timeout_seconds
            ) as answer:
                code = str(json.load(answer)["code"])
            yield url, code
        except BaseException:
            # The first failure is the one to report; the stop is still tried.
            with suppress(subprocess.TimeoutExpired):
                self._run(home, "dashboard", "stop", "--json")
            raise
        stopped = self._run(home, "dashboard", "stop", "--json")
        if stopped.returncode != 0:
            raise ProbeStepError(
                f"onex dashboard stop exited {stopped.returncode}: the dashboard may still run"
            )

    def _read_runs_page(self, url: str, code: str) -> ModelRunsPageReading:
        with ChromePage(
            chrome_binary=str(self._profile.chrome_binary),
            timeout_s=self._profile.page_timeout_seconds,
            poll_s=self._profile.page_poll_seconds,
        ) as chrome:
            chrome.goto(
                f"{url}/?open={code}",
                "document.readyState === 'complete' && !location.search.includes('open=')",
            )
            chrome.goto(f"{url}/runs", _RUNS_READY_JS)
            rows = chrome.evaluate(_ROWS_JS)
            served = chrome.evaluate(_SERVED_JS)
            if self._evidence_dir is not None:
                self._evidence_dir.mkdir(parents=True, exist_ok=True)
                (self._evidence_dir / SCREENSHOT).write_bytes(chrome.screenshot())
        if not isinstance(rows, list) or not isinstance(served, list):
            raise ProbeStepError("the Runs page gave no rows to read")
        return ModelRunsPageReading(
            rows=tuple(ModelRunsPageRow.model_validate(row) for row in rows),
            served=tuple(row for row in served if isinstance(row, dict)),
        )


CONDITION = "gateway_run_dashboard_probe"
HISTORY_FILE = "runs.jsonl"
LAST_RUN_FILE = "last-run.json"
#: When the last scheduled run started. Only this file decides whether another may be paid for.
CLAIM_FILE = "last-scheduled-run"
LOCK_FILE = ".lock"


def verdict_of(reading: ModelProbeReading) -> EnumProbeVerdict:
    """What one reading says. A check that graded nothing is an error, never a pass."""
    if any(not p.present for p in reading.preconditions):
        return EnumProbeVerdict.PRECONDITION_ABSENT
    if not reading.clauses:
        return EnumProbeVerdict.ERROR
    if all(c.ok for c in reading.clauses):
        return EnumProbeVerdict.PASS
    return EnumProbeVerdict.FAIL


def run_once(
    prober: ProtocolGatewayRunProber,
    correlation_id: str,
    clock: Callable[[], datetime],
) -> ModelGatewayRunDashboardProbeResult:
    """Grade one run. A prober that raises is an ERROR run with its cause, never a lost one."""
    created, error = clock(), None
    try:
        reading = prober.run_probe()
    except Exception as exc:
        reading = ModelProbeReading()
        error = f"{type(exc).__name__}: {exc}"[-2000:]
    verdict = verdict_of(reading)
    if verdict is EnumProbeVerdict.ERROR and error is None:
        error = "nothing was graded"
    return ModelGatewayRunDashboardProbeResult(
        correlation_id=correlation_id,
        probe_run_id=f"gateway-run-{created:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}",
        created_at=created,
        finished_at=clock(),
        gateway=prober.gateway,
        verdict=verdict,
        reading=reading,
        error=error,
    )


def wrong_parts(
    result: ModelGatewayRunDashboardProbeResult,
) -> tuple[tuple[str, str], ...]:
    """What is wrong with the run, as (name, detail); empty only for a PASS."""
    return (
        *((c.name, c.detail) for c in result.reading.clauses if not c.ok),
        *((p.name, p.detail) for p in result.reading.preconditions if not p.present),
        *((("the check could not run", result.error),) if result.error else ()),
    )


def alarm_request(
    result: ModelGatewayRunDashboardProbeResult,
) -> ModelLabAlarmDeliveryRequest:
    """A PASS ends the episode. Anything else alarms, a check that stopped checking included."""
    where = f"run {result.reading.run_id or 'none'} on {result.gateway}"
    alarms = tuple(
        ModelLabAlarm(condition=CONDITION, subject=name, detail=f"{where}: {detail}")
        for name, detail in wrong_parts(result)
    )
    return ModelLabAlarmDeliveryRequest(
        correlation_id=result.correlation_id,
        condition=CONDITION,
        outcome=EnumDeliveryCondition.ALARM if alarms else EnumDeliveryCondition.OK,
        alarms=alarms,
        evidence=f"{result.verdict.value} {where}",
    )


class ClaimError(RuntimeError):
    """The claim file does not say when the last scheduled run was."""


class UnsentRun:
    """Stands in for the prober of a run that must not be sent, so that run is kept and alarms like any other."""

    def __init__(self, gateway: str, cause: Exception) -> None:
        self.gateway = gateway
        self._cause = cause

    def run_probe(self) -> ModelProbeReading:
        raise self._cause


@contextmanager
def _held(state_dir: Path) -> Iterator[None]:
    """Hold the state folder's lock; it goes with the process, so a killed run leaves none behind."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / LOCK_FILE).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write(path: Path, text: str) -> None:
    held = path.with_name(path.name + ".tmp")
    with held.open("w", encoding="utf-8") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    held.replace(path)


def claim_scheduled_run(
    state_dir: Path, now: datetime, interval: timedelta
) -> tuple[bool, datetime]:
    """Claim the one paid run of this interval, on disk, before anything is sent.

    Answers whether the run is the caller's, and when the run that holds the interval started. A claim that cannot be
    read cannot say that: it is replaced by one from now and raised, so nothing is sent for one interval.
    """
    claim = state_dir / CLAIM_FILE
    with _held(state_dir):
        if claim.is_file():
            try:
                last = datetime.fromisoformat(claim.read_text(encoding="utf-8").strip())
                if last.tzinfo is None:
                    raise ValueError("it names no timezone")
                if last > now:
                    raise ValueError(f"it is dated ahead, {last.isoformat()}")
            except ValueError as exc:
                _write(claim, now.isoformat())
                raise ClaimError(
                    f"{claim} was not usable ({exc}); no request is sent before "
                    f"{(now + interval).isoformat()}"
                ) from exc
            if now - last < interval:
                return False, last
        _write(claim, now.isoformat())
    return True, now


def keep_run(
    state_dir: Path, result: ModelGatewayRunDashboardProbeResult, keep: int
) -> None:
    """Append the run to the history, newest last, and write it as the last run."""
    history = state_dir / HISTORY_FILE
    with _held(state_dir):
        lines = (
            history.read_text(encoding="utf-8", errors="replace").splitlines()
            if history.is_file()
            else []
        )
        _write(history, "\n".join([*lines, result.model_dump_json()][-keep:]) + "\n")
        _write(state_dir / LAST_RUN_FILE, result.model_dump_json(indent=2) + "\n")


def build_prober(
    overlay: ModelGatewayRunDashboardProbeOverlay,
) -> ProtocolGatewayRunProber:
    return GatewayRunProber(
        overlay.probe, evidence_dir=Path(overlay.state_dir).expanduser()
    )


class HandlerGatewayRunDashboardProbeScheduled:
    """Gate on the schedule, claim the run, probe once, ask for the alarm, keep the run, return the run event."""

    def __init__(
        self,
        *,
        event_publisher: Callable[[str, bytes], object] | None = None,
        gate: ScheduleGate | None = None,
        refusals: ScheduledOverlayRefusalLatch | None = None,
        prober_factory: ProberFactory = build_prober,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._publish = event_publisher
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelGatewayRunDashboardProbeOverlay, environ=environ
        )
        self._prober_factory = prober_factory
        self._clock = clock
        self._refusals = refusals or ScheduledOverlayRefusalLatch(NODE_NAME)

    async def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        try:
            overlay = self._gate.declaration()
            if not isinstance(overlay, ModelGatewayRunDashboardProbeOverlay):
                raise NodeOverlayError(
                    f"{NODE_NAME}: the overlay is not a gateway run probe overlay"
                )
        except NodeOverlayNotFoundError:
            # This runtime was never given the check: idle, not refused. A broken overlay still refuses below.
            return None
        except NodeOverlayError as exc:
            self._refusals.refuse(exc)
            return None
        self._refusals.recovered()
        # The wall clock, not the tick's own time: a backlog of old ticks is one run, not one a day.
        now = self._clock()
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        state_dir = Path(overlay.state_dir).expanduser()
        prober = self._prober_factory(overlay)
        try:
            claimed, held_since = claim_scheduled_run(
                state_dir, now, timedelta(seconds=overlay.run_interval_seconds)
            )
        except (ClaimError, OSError) as exc:
            prober = UnsentRun(prober.gateway, exc)
        else:
            if not claimed:
                self._gate.mark(held_since)
                return None
        result = await asyncio.to_thread(
            run_once,
            prober,
            str(request.correlation_id),
            self._clock,
        )
        said = [
            f"{result.verdict.value} {result.probe_run_id} "
            f"run={result.reading.run_id} gateway={result.gateway}"
        ]
        if result.verdict is not EnumProbeVerdict.PASS:
            wrong = "; ".join(f"{name}: {why}" for name, why in wrong_parts(result))
            said.append(f"wrong=[{wrong}]")
        asked = self._ask_for_the_alarm(result, said)
        try:
            keep_run(
                state_dir,
                result.model_copy(update={"alarm_requested": asked}),
                overlay.history_keep,
            )
        except OSError as exc:
            _LOG.exception("%s: the run was not kept", NODE_NAME)
            said.append(f"the run was not kept: {exc}")
        whole = result.verdict is EnumProbeVerdict.PASS and len(said) == 1
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome="completed" if whole else "failed",
            detail=" ".join(said),
        )

    def _ask_for_the_alarm(
        self, result: ModelGatewayRunDashboardProbeResult, said: list[str]
    ) -> bool:
        """Hand the request to the runtime's publisher; a refusal is said in the run event, never raised."""
        if self._publish is None:
            return False
        try:
            self._publish(
                ALARM_REQUESTS, alarm_request(result).model_dump_json().encode()
            )
        except Exception as exc:
            _LOG.exception("%s: the alarm request was refused", NODE_NAME)
            said.append(f"the alarm request was refused: {exc}")
            return False
        return True


__all__: list[str] = ["HandlerGatewayRunDashboardProbeScheduled"]
