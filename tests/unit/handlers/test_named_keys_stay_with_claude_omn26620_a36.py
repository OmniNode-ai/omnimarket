# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A key stays with Claude also under a name of its own and in the shape of any known provider (OMN-26620 AC104).

An independent review found that ``OPENAI_API_KEY=…`` and the keys of several
providers passed the check. Every value here is invented and put together at run time.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.handlers.prompt_screening import sensitivity_gate
from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.projection import sqlite_database
from tests.unit.handlers.gate_growth_timing import SIZE_STEP, assert_time_grows_in_step

pytestmark = pytest.mark.unit

_R = "Zq8" * 14
_HEX = "9f8c2b7a4e1d6053" * 2
_WORD = "tangerine" + "sunrise"

_KEYS = {
    "openai-name": "my .env has OPENAI_API_KEY=" + _R,
    "groq-name": "GROQ_API_KEY=" + _R,
    "export": "export MISTRAL_API_KEY='" + _R + "'",
    "yaml": "openai_api_key: " + _R,
    "json": '{"openai_api_key": "' + _R + '"}',
    "camel": 'const openaiApiKey = "' + _R + '"',
    "own-secret": "MY_SECRET=" + _R,
    "secret-word": "MY_APP_SECRET=" + _WORD,
    "token-name": "HF_TOKEN=" + _HEX,
    "token-name-lower": 'github_token = "' + _HEX + '"',
    "password-name": "ADMIN_PASSWORD=" + _WORD,
    "password-lower": 'smtp_password = "' + _WORD + '"',
    "pass-name": "SMTP_PASS=" + "hunter2Blue",
    "key-name": "AZURE_OPENAI_KEY=" + _HEX,
    "access-key": "MINIO_ACCESS_KEY=" + _R[:20],
    "flag": "mytool login --api-key " + _R,
    "flag-token": "mytool login --token=" + _HEX,
    "groq": "why does gsk_" + _R + " fail",
    "hugging-face": "hf_" + _R,
    "xai": "xai-" + _R,
    "gitlab": "glpat-" + _R[:20],
    "perplexity": "pplx-" + _R,
    "nvidia": "nvapi-" + _R,
    "fireworks": "fw_" + _R[:24],
    "replicate": "r8_" + _R[:37],
    "stripe": "sk_" + "live_" + _R[:24],
    "npm": "npm_" + _R[:36],
    "aws-session": "ASIA" + "Z7Q8" * 4,
    "jwt": "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + _R,
    "password-with-the-word": "ADMIN_PASSWORD=" + "Secret-9912x",
    "public-database": 'public_db_password = "' + _WORD + '"',
    "after-another-name": "env=MY_SECRET=" + _WORD,
    "database-url": "connect to postgres://app:" + _R[:12] + "@localhost:5432/shop",
    "database-word": "DB_URL=mysql://root:" + _WORD + "@db/shop",
    "redis-url": "redis://:" + _R[:12] + "@cache:6379/0",
    # What a second independent review still got through.
    "typed-python": 'api_key: str = "' + _R + '"',
    "typed-password": 'db_password: str = "' + _WORD + '"',
    "typed-optional": 'token: str | None = "' + _HEX + '"',
    "typed-typescript": "const apiKey: string = '" + _R + "';",
    "numbered": "OPENAI_API_KEY_2=" + _R,
    "for-production": "STRIPE_SECRET_PROD=" + _WORD,
    "several": "API_KEYS=" + _R + "," + _HEX,
    "in-a-list": 'secrets = ["' + _R + '"]',
    "glued-name": 'dbpassword = "' + _WORD + '"',
    "glued-upper": "MYSQLPASSWORD=" + _WORD,
    "yaml-upper": "ADMIN_PASSWORD: " + _WORD,
    "windows-setx": "setx MISTRAL_API_KEY " + _R,
    "github-secret": "gh secret set DEPLOY_KEY --body " + _R,
    "flag-next-line": "mytool login --api-key \\\n  " + _R,
    "flag-password": "mytool login --user app --password " + _WORD,
    "sql-user": "CREATE USER app WITH PASSWORD '" + _WORD + "';",
    "sql-identified": "CREATE USER 'app' IDENTIFIED BY '" + _WORD + "';",
    "kubernetes": "- name: SMTP_PASSWORD\n  value: " + _WORD,
    "kubernetes-json": '{"name": "MISTRAL_API_KEY", "value": "' + _R + '"}',
    "next-line": "MISTRAL_API_KEY:\n" + _R,
    "next-line-words": "here is my api key:\n" + _R + "\nwhy is it refused?",
    "url-short": "postgres://app:" + "abc1" + "@db/shop",
    "url-with-at": "postgres://app:" + "p@ss" + "W0rd" + "@db/shop",
    "basic-header": "Authorization: Basic "
    + base64.b64encode(("app:" + _WORD).encode()).decode(),
    "curl-user": "curl -u admin:" + _WORD + " https://example.com/api",
    "netrc": "machine api.example.com login app password " + _WORD,
    "kubeconfig": "client-key-data: LS0t" + _R,
    "own-header": "x-api-key: " + _R,
    "azure-storage": "AccountName=shop;AccountKey=" + _R + "==;",
    "webhook": "whsec_" + _R[:32],
    "sendgrid": "SG." + _R[:22] + "." + _R,
    "digitalocean": "dop_v1_" + _HEX * 2,
    "telegram": "123456789" + ":AA" + _R[:33],
    "slack-webhook": "https://hooks.slack.com/services/" + "T0ZQ8/B0ZQ8/" + _R[:24],
    "google-login": "ya29." + _R,
    "docker": "dckr_pat_" + _R[:27],
    "pypi": "pypi-" + "AgEIcHlwaS5vcmc" + _R,
    "shopify": "shpat_" + _HEX,
    "databricks": "dapi" + _HEX,
    "vault": "hvs." + _R,
    # What a third look still got through.
    "docker-login": "docker login -u app -p " + _WORD + " registry.example.com",
    "docker-login-stdin": "echo " + _WORD + " | docker login -u app --password-stdin",
    "docker-login-printf": "printf '%s' "
    + _WORD
    + " | docker login -u app --password-stdin",
    "docker-login-here": "docker login -u app --password-stdin <<< " + _WORD,
    "docker-login-lines": "docker login -u app \\\n  -p " + _WORD + " example.com",
    "my-key-comma": "Here is my API key, " + _R,
    "my-token-dash": "this is my token - " + _HEX,
    "is-my-key": _R + " is my api key",
    "az-login": "az login --service-principal -u app -p " + _WORD + " --tenant t",
    "aws-configure": "aws configure set aws_secret_access_key " + _R,
    "dockerfile": "FROM postgres\nENV POSTGRES_PASSWORD " + _WORD,
    "here-is-my-key": "here is my key " + _R + ", why does it fail?",
    "use-this-token": "use this token " + _HEX + " to call the API",
    "as-the-api-key": "use " + _R + " as the api key",
    "my-password": "log in for me, my password " + _WORD + "77 stopped working",
    "wifi-pass": "the wifi pass is " + _WORD + "77",
    "cookie": "Cookie: theme=dark; session=" + _R,
    "curl-cookie": "curl -b 'sessionid=" + _HEX + "' https://example.com",
    "fallback": 'const key = process.env.API_KEY || "' + _R + '"',
    "fallback-password": "pw = os.getenv('DB_PASSWORD') or '" + _WORD + "'",
    "fallback-nullish": "process.env.DB_PASSWORD ?? '" + _WORD + "'",
    # Rarer forms, tried by the author against the code of the time.
    "by-index": "cfg['api_key'] = '" + _R + "'",
    "environ-set": 'os.environ["API_KEY"] = "' + _R + '"',
    "getenv-default": 'os.getenv("API_KEY", "' + _R + '")',
    "php-define": "define('DB_PASSWORD', '" + _WORD + "');",
    "xml": "<password>" + _WORD + "</password>",
    "table": "| API key | " + _R + " |",
    "words-without-a-sign": "API key " + _R,
    "mysql": "mysql -u root -p" + _WORD + " shop",
    "redis-cli": "redis-cli -h cache -a " + _WORD,
    "sshpass": "sshpass -p " + _WORD + " ssh host",
    "fish": "set -gx API_KEY " + _R,
    "header-token": "Authorization: token " + _R,
    "phoenix": 'secret_key_base: "' + _R + '"',
}

_ORDINARY = {
    "read-node": "const key = process.env.OPENAI_API_KEY",
    "read-assigned": 'OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]',
    "read-getenv": 'groq_api_key = os.getenv("GROQ_API_KEY")',
    "shell-variable": "export OPENAI_API_KEY=$MY_KEY",
    "shell-braces": "GROQ_API_KEY=${GROQ_API_KEY}",
    "ci-secret": "HF_TOKEN: ${{ secrets.HF_TOKEN }}",
    "placeholder": "Set OPENAI_API_KEY=your_api_key_here in the file.",
    "placeholder-angle": "Set GROQ_API_KEY=<your key> in the file.",
    "placeholder-dots": "OPENAI_API_KEY=...",
    "placeholder-x": "HF_TOKEN=xxxxxxxxxxxxxxxx",
    "name-only": "Explain why OPENAI_API_KEY is not read by the tests.",
    "max-tokens": "Set max_tokens=4096 and temperature=0.2.",
    "token-count": "total_tokens: 18230",
    "annotation": "def login(user: str, api_token: str, app_password: str) -> None:",
    "primary-key": "id = Column(Integer, primary_key=True)",
    "cache-key": 'cache_key = f"user:{user_id}"',
    "sort-key": "rows.sort(key=lambda row: row.created_at)",
    "call": "csrf_token = generate_csrf_token(request)",
    "attribute": "self.api_token = settings.api_token",
    "short-names": "Rename hf_model_name and fw_version in the config.",
    "url-plain": "Open https://example.com:8443/docs?page=2 and http://localhost:8080/a@b",
    "url-placeholder": "Use postgres://user:password@localhost:5432/app as an example.",
    "url-variable": "postgres://app:${DB_PASS}@localhost:5432/app",
    "branch": "Check out feature/xai-provider-support-for-the-new-models",
    # What a second independent review saw held without need.
    "sort-by-column": "rows.sort(key=operator.itemgetter(1))",
    "settings-field": '{"client_key": "tenant_client_key", "header": "x-client-key"}',
    "field-of-a-form": 'FIELDS = {"user_password": "new_password"}',
    "same-origin": "fetch(url, { credentials: 'same-origin' })",
    "object-path": 's3_key = "backups/2024-12/orders.sql.gz"',
    "object-path-upper": 'OBJECT_KEY="images/holiday/cat01.png"',
    "first-pass": 'first_pass = "a draft of the text"',
    "first-pass-call": "first_pass = clean_text2(raw)",
    "ssh-path": "ssh_private_key: ~/.ssh/id_ed25519",
    "ssh-path-quoted": 'ssh_private_key = "/srv/app/.ssh/id_ed25519"',
    "partition": 'partitionKey: "tenant-42-orders-2024"',
    "name-live": "The flag sub_live_preview_mode is off.",
    "name-fw": "Rename fw_authentication to fw_login.",
    "name-hf": "hf_transformersbackend is slow",
    "name-aq": "AQ.configuration_loader fails",
    "name-hash": "Delete " + _HEX + ".manifestfile",
    "words-list": 'tokens = ["alpha", "bravo", "charlie"]',
    "typed-field": "password: str = Field(min_length=8)",
    "typed-empty": 'api_token: str = ""',
    "typed-none": "api_token: str | None = None",
    "translated": "t('password', 'Bitte das Passwort eingeben')",
    "xml-label": "<token>Bearer</token>",
    "mysql-prompt": "mysql -u root -p shop",
    "mysql-port": "mysql -h db -P 3306 --protocol=tcp",
    "table-words": "| API key | where to find it |",
    "api-key-words": "The API key authentication-and-authorization guide",
    "set-options": "set -euo pipefail",
    # What a third look saw newly held.
    "laravel": "'password' => 'required|string|min:8',",
    "laravel-list": "'password' => ['required', 'confirmed', 'min:8'],",
    "laravel-cast": "protected $casts = ['password' => 'hashed'];",
    "laravel-2": "'password' => 'string|min:8',",
    "laravel-3": "'password' => 'min:8|confirmed',",
    "laravel-4": "'password' => 'bail|required|min:8',",
    "laravel-5": "'password' => 'filled|min:8',",
    "laravel-6": "'password' => 'required_if:type,local|string',",
    "laravel-7": "'password' => 'required_without:provider|min:8',",
    "laravel-8": "'password' => 'exclude_if:social,true|required',",
    "laravel-9": "'password' => 'different:current_password',",
    "laravel-10": "'password' => 'current_password:api',",
    "laravel-11": "'password' => 'required|string|min:8|regex:/[a-z]/',",
    "route-with-a-step": "RESET_PASSWORD: '/reset-password?step=2',",
    "class-of-a-token": "the token TokenKind.Identifier2 is emitted twice",
    "class-as-a-token": "use OAuth2AuthorizationCode as the token",
    "translated-question": '"forgot_password": "Forgot your password?",',
    "route": "RESET_PASSWORD: '/reset-password',",
    "route-upper": 'CHANGE_PASSWORD = "/change-password"',
    "lexer": 'token = "identifier"',
    "lexer-upper": 'TOKEN = "IDENTIFIER"',
    "same-words": 'RESET_PASSWORD = "reset_password"',
    "same-words-spaced": "resetPassword: 'Reset password'",
    "html-autocomplete": "<input name='password' autocomplete='current-password'>",
    "cookie-plain": "Cookie: theme=dark; lang=en",
    "sentence-token": "use this token bucket algorithm in the service",
    "sentence-key": "here is my key question about indexing",
    "sentence-hash": "store the password bcrypt hash, not the password",
    "sentence-as-key": "use the customer_id_2024 column as the key",
    "sentence-pass": "the first pass is quick, the second pass is slow",
    "docker-login-words": "docker login -u app -p $REGISTRY_PASSWORD",
    "docker-port": "docker run -p 8080:80 nginx",
    "aws-region": "aws configure set region eu-central-1",
    "fallback-plain": "const env = process.env.NODE_ENV || 'development'",
    "fallback-empty": "process.env.API_KEY || ''",
    "docker-user": "docker run --user node:node app",
    "docker-ids": "docker run -u 1000:1000 app",
    "sql-column": "ALTER TABLE users ADD COLUMN password VARCHAR(255);",
    "kubernetes-reference": "- name: SMTP_PASSWORD\n  valueFrom:\n    secretKeyRef:\n"
    "      name: app-secrets\n      key: smtp-password",
    "schema": "client_key:\n  type: string\n  minLength: 20",
    "basic-words": "Authorization: Basic authentication is used here.",
    "html-input": '<input type="password" name="password" id="password" />',
    "flag-words": "Explain what --password does and when to use it.",
}


@pytest.mark.parametrize("name", sorted(_KEYS))
def test_ac104_a_prompt_with_a_key_stays_with_claude(name: str) -> None:
    prompt = "Summarize this text:\n" + _KEYS[name]
    assert SensitivityGate().check(prompt).is_sensitive, name


@pytest.mark.parametrize("name", sorted(_ORDINARY))
def test_ac104_naming_a_key_without_its_value_is_not_a_key(name: str) -> None:
    result = SensitivityGate().check(_ORDINARY[name])
    assert not result.is_sensitive, (name, result.reasons)


def test_ac104_the_whole_hook_never_starts_a_task_with_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    def run(_self: object, args: list[str], _limit: float) -> ModelDelegateCliRun:
        sent.append(" ".join(args))
        document = {"run_id": "run-1", "result": {"response": "ok", "model_name": "m"}}
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(document)
        )

    (tmp_path / "home").mkdir()
    (tmp_path / "evidence").mkdir()
    monkeypatch.setattr(
        sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", tmp_path / "evidence" / "d.sqlite"
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    for name in (
        "ONEX_HOOKS_MASK",
        "OMNIBASE_ENV_FILE",
        "OMNICLAUDE_HOOKS_DISABLED",
        "PRE_TOOL_DELEGATION_DISABLED",
        "ONEX_HOOK_DELEGATE_TIMEOUT_S",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(HandlerDelegateCli, "run", run)

    def ask(text: str, session: str) -> None:
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "session_id": session,
            "prompt": "Summarize this text:\n" + text,
        }
        done = CliRunner().invoke(
            cli_claude_hook.delegation_hook_command, input=json.dumps(payload)
        )
        assert done.exit_code == 0, done.output

    ask("A mutex has a single owner, a semaphore counts permits.", "control")
    assert len(sent) == 1, "the control prompt has to reach the model"
    for name in sorted(_KEYS):
        ask(_KEYS[name], name)
    assert len(sent) == 1, [text[-60:] for text in sent[1:]]


@pytest.mark.parametrize(
    "piece",
    [
        "a_",
        "a=",
        "a-",
        "api_key",
        "x://",
        "eyJ",
        "A",
        "1",
        "key=",
        "a:b@",
        "://a:",
        "name: KEY ",
        "--key ",
        "curl -u ",
        "AQ.",
        "ub_live_",
        "SG.a",
        "key:\n",
        "f0",
    ],
)
def test_ac104_the_check_time_grows_in_step_on_a_hostile_text(piece: str) -> None:
    count = 60_000 // len(piece)
    assert_time_grows_in_step(piece * (count // SIZE_STEP), piece * count)


def test_the_grows_in_step_check_fails_on_a_slow_pattern(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Control: from every start this pattern reads to the end of the text for a "#".
    slow = (re.compile(r"[\s\S]*#"), "planted slow pattern")
    monkeypatch.setattr(sensitivity_gate, "_CHECKS", [*sensitivity_gate._CHECKS, slow])
    with pytest.raises(AssertionError, match="characters took"):
        assert_time_grows_in_step("a_" * 1_250, "a_" * 5_000)
