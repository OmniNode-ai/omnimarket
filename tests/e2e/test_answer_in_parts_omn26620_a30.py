# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC196 and AC197: what a running ``onex delegate`` tells the onex TUI.

``onex delegate`` prints nothing before it ends, so the TUI showed made-up words
for half a minute and then the whole answer. These run the real command in an
empty home against a stand-in model server that sends its answer in parts, as
Ollama, LM Studio, llama.cpp and vLLM do, and read the pipe the TUI would read.

Failure modes:
  P1  the text is told only when the whole answer is there.
  P2  the result of an answer sent in parts differs from the same answer sent
      whole: its words, its tokens or its model.
  P3  the text of a first model stays in the text of the second one.
  P4  a server that cannot send parts fails the task, or answers it twice.
  P5  a run that nobody listens to asks for parts.
  P6  the connection breaks half way, and the half answer is taken as the result.
  P7  a run fails because its listener has gone.
  P8  in a project folder, where the model may ask for files, the answer is told only
      at the end, or the wish for a file is lost and the answer is empty.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

__all__ = ["pytestmark"]

pytestmark = pytest.mark.e2e

MODEL = "house-model:8b"
SECOND = "third-model"
TASK = "What does this function do? def add(a, b): return a + b"
WORDS = ("The function adds ", "two numbers ", "and returns ", "the sum of both.")
ANSWER = "".join(WORDS)
USAGE = {"prompt_tokens": 9, "completion_tokens": 15, "total_tokens": 24}
#: An answer that the quality check refuses.
NO = ("I am sorry, ", "but I cannot ", "help with ", "that request.")


class _Model:
    """A stand-in model server; ``way`` says how it answers."""

    def __init__(self, name: str = MODEL, way: str = "parts") -> None:
        self.name, self.way = name, way
        self.asked: list[dict[str, Any]] = []
        #: The second half of an answer in parts waits for this.
        self.go_on = threading.Event()
        self.go_on.set()
        #: The last part waits for this: a test that needs two tellings holds the end
        #: until it has heard the earlier one.
        self.end = threading.Event()
        self.end.set()
        owner = self

        class Server(BaseHTTPRequestHandler):
            def _whole(self, body: dict[str, Any], status: int = 200) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _part(self, body: dict[str, Any] | str) -> None:
                text = body if isinstance(body, str) else json.dumps(body)
                self.wfile.write(f"data: {text}\n\n".encode())
                self.wfile.flush()

            def do_GET(self) -> None:
                self._whole({"object": "list", "data": [{"id": owner.name}]})

            def do_POST(self) -> None:
                sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                asked = json.loads(sent)
                owner.asked.append(asked)
                if asked.get("stream") and owner.way == "refuses":
                    said = {"error": {"message": "stream is not supported here"}}
                    self._whole(said, 400)
                elif asked.get("stream") and owner.way != "whole":
                    self._in_parts(asked)
                else:
                    message = {"role": "assistant", "content": owner.answer}
                    one = {"index": 0, "finish_reason": "stop", "message": message}
                    self._whole({**owner.head, "choices": [one], "usage": USAGE})

            def _hold(self, heard: threading.Event) -> None:
                """Write nothing more until the test has heard what is written.

                A run reports at most ten times a second, and only as a part comes, so
                empty parts follow: one of them makes it report all it has by then.
                """
                until = time.monotonic() + 60
                while not heard.wait(0.1) and time.monotonic() < until:
                    self._part(self._choice({"content": ""}))

            def _wish(self) -> None:
                """It says a few words and asks for a file, all in parts."""
                self._part(self._choice({"content": "Let me read it."}))
                time.sleep(0.2)
                name = {"name": "read_file", "arguments": ""}
                first = {"index": 0, "id": "c1", "type": "function", "function": name}
                self._part(self._choice({"tool_calls": [first]}))
                for piece in ('{"path": ', '"app.py"}'):
                    more = {"index": 0, "function": {"arguments": piece}}
                    self._part(self._choice({"tool_calls": [more]}))
                self._part(self._choice({}, "tool_calls"))
                self._part("[DONE]")

            def _in_parts(self, asked: dict[str, Any]) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                files = [one for one in asked["messages"] if one["role"] == "tool"]
                if asked.get("tools") and owner.way == "reads" and not files:
                    self._wish()
                    return
                parts = ("### ", "ANSWER\n", *owner.words)
                for number, words in enumerate(parts):
                    if number == len(parts) - 2:
                        self._hold(owner.go_on)
                    if number == len(parts) - 1:
                        self._hold(owner.end)
                    if number == len(parts) - 1 and owner.way == "breaks":
                        return
                    self._part(self._choice({"content": words}))
                    time.sleep(0.05)
                self._part(self._choice({}, "stop"))
                self._part({**owner.head, "choices": [], "usage": USAGE})
                self._part("[DONE]")

            def _choice(
                self, delta: dict[str, Any], finish: str | None = None
            ) -> dict[str, Any]:
                one = {"index": 0, "delta": delta, "finish_reason": finish}
                return {**owner.head, "choices": [one]}

            def log_message(self, *_: object) -> None:
                """Keep the test output quiet."""

        self.words: tuple[str, ...] = WORDS
        self.head = {"id": "a1", "object": "chat.completion", "model": name}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def answer(self) -> str:
        return "### ANSWER\n" + "".join(self.words)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        self.go_on.set()
        self.end.set()
        self._server.shutdown()


@pytest.fixture
def model() -> Iterator[Callable[..., _Model]]:
    made: list[_Model] = []

    def start(name: str = MODEL, way: str = "parts") -> _Model:
        made.append(_Model(name, way))
        return made[-1]

    yield start
    for one in made:
        one.close()


class _Machine:
    """An empty home, and the real command in it."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self.home = folder / "home"
        self.home.mkdir()
        #: Where the command is run: a model may read the files of a project folder.
        self.where = self.home
        self._environment = {
            "HOME": str(self.home),
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "ONEX_CLI_SHOW_ALL_COMMANDS": "1",
            "ONEX_EMIT_EFFECT_SPOOL_DIR": str(folder / "events"),
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
        }

    def onex(self, *words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*_ONEX, *words],
            env=self._environment,
            cwd=self.home,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=300,
            check=False,
        )

    def add(self, one: _Model) -> None:
        done = self.onex(
            "models", "add", "local", "--url", one.url, "--model", one.name
        )
        assert done.returncode == 0, done.stderr[-2000:]
        one.asked.clear()

    def delegate(
        self,
        hear: Callable[[dict[str, Any]], None] | None = None,
        *,
        gone: bool = False,
    ) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
        """Run the task as the TUI does: a pipe for what it tells, named in the
        environment. ``gone``: nobody holds the other end any more."""
        read, write = os.pipe()
        told: list[dict[str, Any]] = []
        run = subprocess.Popen(
            [*_ONEX, "delegate", TASK, "--json"],
            env={**self._environment, "ONEX_RUN_PROGRESS_FD": str(write)},
            cwd=self.where,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            pass_fds=(write,),
        )
        os.close(write)

        def listen() -> None:
            with os.fdopen(read, encoding="utf-8") as lines:
                for line in lines:
                    told.append(json.loads(line))
                    if hear is not None:
                        hear(told[-1])

        ear = threading.Thread(target=listen, daemon=True)
        if gone:
            os.close(read)
        else:
            ear.start()
        out, err = run.communicate(timeout=300)
        if not gone:
            ear.join(10)
        start = out.find("{")
        assert start >= 0, err[-2000:]
        return run.returncode, json.loads(out[start:]), told


_ONEX = [sys.executable, "-m", "omnimarket.nodes.node_onex_sign_in_effect.launcher"]


@pytest.fixture
def machine(tmp_path: Path) -> _Machine:
    return _Machine(tmp_path)


def _result(document: dict[str, Any]) -> tuple[Any, ...]:
    """What the TUI shows of a finished task."""
    result = document["result"]
    metrics = result["metrics"]
    names = ("input_tokens", "output_tokens", "total_tokens", "cost_usd")
    return (
        result["response"],
        result["model_name"],
        *(metrics.get(name) for name in names),
    )


def _steps(told: list[dict[str, Any]]) -> list[str]:
    """The steps in the order they were told, each once."""
    steps: list[str] = []
    for one in told:
        if not steps or steps[-1] != one["step"]:
            steps.append(one["step"])
    return steps


def test_ac196_the_answer_is_told_while_the_model_writes_it(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P1, P2 and AC197: each step is told as it happens, with its model."""
    server = model()
    machine.add(server)
    server.go_on.clear()  # the end of the answer waits until its start was told
    server.end.clear()

    def hear(one: dict[str, Any]) -> None:
        if one["text"].startswith(WORDS[0]):
            server.go_on.set()
        if WORDS[2].strip() in one["text"]:
            server.end.set()

    code, document, told = machine.delegate(hear)

    assert code == 0, document
    assert _steps(told) == ["choosing", "asking", "writing", "checking"]
    assert {one["model"] for one in told if one["step"] != "choosing"} == {MODEL}
    texts = [one["text"] for one in told if one["step"] == "writing"]
    assert len(set(texts)) > 1
    assert all(ANSWER.startswith(text) for text in texts), texts
    last = told[-1]
    assert (last["text"], last["tokens"], last["about"]) == (ANSWER, 15, False)
    assert next(one for one in told if one["step"] == "asking")["tokens"] is None
    assert any(one["about"] for one in told if one["step"] == "writing")

    server.way = "whole"
    _, whole, _ = machine.delegate()
    assert _result(document) == _result(whole)
    assert _result(document)[0] == ANSWER


def test_ac196_the_answer_is_told_as_it_is_written_in_a_project_folder_too(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P8: the model reads a file first, and what it said then is not in the answer."""
    server = model(way="reads")
    machine.add(server)
    machine.where = machine.home.parent / "project"
    machine.where.mkdir()
    code_line = "def add(a, b): return a + b"
    (machine.where / "app.py").write_text(code_line, encoding="utf-8")
    server.go_on.clear()
    server.end.clear()

    def hear(one: dict[str, Any]) -> None:
        if one["text"].startswith(WORDS[0]):
            server.go_on.set()
        if WORDS[2].strip() in one["text"]:
            server.end.set()

    code, document, told = machine.delegate(hear)

    assert code == 0, document
    first, second = server.asked
    assert [tool["function"]["name"] for tool in first["tools"]] == [
        "list_dir",
        "read_file",
    ]
    assert second["messages"][-1]["content"] == code_line
    assert second["messages"][-1]["tool_call_id"] == "c1"
    assert all(one["stream"] for one in server.asked)
    assert _steps(told) == ["choosing", "asking", "writing", "checking"]
    texts = [one["text"] for one in told if one["step"] == "writing" and one["text"]]
    written = [text for text in texts if ANSWER.startswith(text)]
    assert len(set(written)) > 1, texts
    assert (_result(document)[0], told[-1]["text"]) == (ANSWER, ANSWER)


@pytest.mark.parametrize("way", ["whole", "refuses"])
def test_ac196_a_server_that_cannot_send_parts_still_answers(
    machine: _Machine, model: Callable[..., _Model], way: str
) -> None:
    """P4: one that ignores the wish answers once; one that refuses it is asked again."""
    server = model(way=way)
    machine.add(server)

    code, document, told = machine.delegate()

    assert code == 0, document
    assert _result(document)[0] == ANSWER
    assert _steps(told) == ["choosing", "asking", "checking"]
    wishes = [bool(one.get("stream")) for one in server.asked]
    assert wishes == ([True] if way == "whole" else [True, False])


def test_ac196_a_run_that_nobody_listens_to_asks_as_before(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P5."""
    server = model()
    machine.add(server)
    done = machine.onex("delegate", TASK, "--json")
    assert done.returncode == 0, done.stderr[-2000:]
    assert ANSWER in done.stdout
    assert ["stream" in one for one in server.asked] == [False]


def test_ac196_a_refused_answer_is_told_and_is_not_the_result(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """It is seen while it is checked; the run then ends without an answer."""
    server = model()
    machine.add(server)
    server.words = NO  # only now: adding a model asks it a question of its own
    server.end.clear()

    def hear(one: dict[str, Any]) -> None:
        if one["text"].startswith(NO[0]):
            server.end.set()

    code, document, told = machine.delegate(hear)
    assert code != 0, document
    assert not (document.get("result") or {}).get("response"), document
    assert _steps(told)[:4] == ["choosing", "asking", "writing", "checking"]
    assert any(one["text"].startswith(NO[0]) for one in told)


def test_ac196_a_second_model_answers_with_its_own_text(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P3: nothing of the refused answer is told once the second model is asked."""
    first, second = model(), model(SECOND)
    machine.add(first)
    machine.add(second)
    first.words = NO
    code, document, told = machine.delegate()
    assert code == 0, document
    assert _result(document)[:2] == (ANSWER, SECOND)
    of = [one["model"] for one in told]
    assert MODEL in of
    asked = of.index(SECOND)
    assert (told[asked]["step"], told[asked]["text"]) == ("asking", "")
    assert set(of[asked:]) == {SECOND}
    assert all(ANSWER.startswith(one["text"]) for one in told[asked:])
    assert told[-1]["step"] == "checking"


def test_ac196_half_an_answer_is_never_the_result(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P6."""
    server = model(way="breaks")
    machine.add(server)
    server.end.clear()

    def hear(one: dict[str, Any]) -> None:
        if one["step"] == "writing":
            server.end.set()

    code, document, told = machine.delegate(hear)
    assert code != 0, document
    assert "writing" in _steps(told)
    assert not (document.get("result") or {}).get("response"), document


def test_ac196_a_run_goes_on_when_its_listener_has_gone(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P7."""
    machine.add(model())
    code, document, _ = machine.delegate(gone=True)
    assert code == 0, document
    assert _result(document)[0] == ANSWER
