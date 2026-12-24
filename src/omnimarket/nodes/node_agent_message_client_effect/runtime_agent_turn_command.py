# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one agent turn for a socket-activated unit (OMN-28238). Standard library only.

``runtime_agent_turn_command.py --timeout 600 -- <command> ... {prompt} ...`` reads a prompt on standard input,
runs the declared command with the prompt in place of ``{prompt}``, and writes one JSON line:
``{"ok": true, "text": ...}`` or ``{"ok": false, "error": ...}``. With ``--chat-url <url> --chat-model <name>``
in place of a command, the prompt is one user message to the agent's own chat endpoint on this host. The command
or endpoint is fixed by the unit; the caller chooses only the prompt. Error output is never returned.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

MAX_PROMPT_BYTES = 65536
PLACEHOLDER = "{prompt}"


def run_turn(prompt: str, argv: list[str], timeout: float) -> dict[str, object]:
    if PLACEHOLDER not in argv:
        return {"ok": False, "error": "command_names_no_prompt"}
    if not prompt.strip() or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        return {"ok": False, "error": "prompt_empty_or_too_large"}
    command = [prompt if part == PLACEHOLDER else part for part in argv]
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "command_timeout"}
    except OSError:
        return {"ok": False, "error": "command_not_started"}
    if done.returncode != 0:
        return {"ok": False, "error": f"exit_{done.returncode}"}
    text = done.stdout.decode("utf-8", errors="replace").strip()
    if not text:
        return {"ok": False, "error": "empty_answer"}
    return {"ok": True, "text": text}


def chat_turn(prompt: str, url: str, model: str, timeout: float) -> dict[str, object]:
    """One turn of an agent that serves a chat endpoint on this host; any other host is refused."""
    try:
        local = ipaddress.ip_address(urllib.parse.urlsplit(url).hostname or "")
    except ValueError:
        return {"ok": False, "error": "chat_url_not_local"}
    if not local.is_loopback:
        return {"ok": False, "error": "chat_url_not_local"}
    if not prompt.strip() or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        return {"ok": False, "error": "prompt_empty_or_too_large"}
    body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = str(json.load(response)["choices"][0]["message"]["content"]).strip()
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"http_{exc.code}"}
    except TimeoutError:
        return {"ok": False, "error": "chat_timeout"}
    except OSError:
        return {"ok": False, "error": "chat_unreachable"}
    except (ValueError, KeyError, IndexError, TypeError):
        return {"ok": False, "error": "chat_reply_unreadable"}
    if not text:
        return {"ok": False, "error": "empty_answer"}
    return {"ok": True, "text": text}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="runtime_agent_turn_command")
    parser.add_argument("--timeout", type=float, required=True)
    parser.add_argument("--chat-url", default="")
    parser.add_argument("--chat-model", default="")
    parser.add_argument("command", nargs="*")
    args = parser.parse_args(argv)
    if bool(args.command) == bool(args.chat_url):
        parser.error("name a command or --chat-url, one of the two")
    raw = sys.stdin.buffer.read(MAX_PROMPT_BYTES + 1)
    prompt = raw.decode("utf-8", errors="replace")
    reply = (
        chat_turn(prompt, args.chat_url, args.chat_model, args.timeout)
        if args.chat_url
        else run_turn(prompt, args.command, args.timeout)
    )
    sys.stdout.write(json.dumps(reply) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
