# OmniMarket

OmniMarket provides portable ONEX workflow packages and contract-driven automation.
Documentation: [public knowledge base](https://github.com/OmniNode-ai/knowledge_base).
For lightweight APR packaging, run `uv run python -m omnimarket.nodes.node_apr_packaging_effect.runtime_build_light --help` from the checkout. The [packaging node](src/omnimarket/nodes/node_apr_packaging_effect/) also provides the wheel checker and installer renderer.

## Signing in: people, CI and servers

Local `onex` commands (delegate to a local model, `doctor`, `settings`) run with nobody signed in. Whether they require a cloud sign-in is the `config.sign_in.require_cloud_sign_in_for_local_commands` setting in the [sign-in node contract](src/omnimarket/nodes/node_onex_sign_in_effect/contract.yaml); its default is `false`. When `true`, they refuse with `Sign in first: run onex login.`.

A person signs in with `onex login`. CI and servers need no person: `onex cloud delegate` takes either the machine credential stored by `onex auth login` (or `onex cloud login --api-key-stdin`), or an API key in `ONEX_API_KEY` together with the gateway origin in `ONEX_API_BASE_URL`:

```bash
export ONEX_API_BASE_URL=https://<gateway origin>
export ONEX_API_KEY=onxk_...   # from the CI secret store
onex cloud delegate "summarize this change" --task-type document
```

With neither, it refuses with the reason `no_machine_credential`, which names both ways to sign in.
