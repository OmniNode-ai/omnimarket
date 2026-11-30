# OmniMarket

OmniMarket provides portable ONEX workflow packages and contract-driven automation.
Documentation: [public knowledge base](https://github.com/OmniNode-ai/knowledge_base).

## Lightweight APR packaging

These tools generate the `omninode-apr` wheel from the Market wheel pinned by the customer release. The builder reads the customer version and exact Market dependency from [the customer package configuration](packages/omninode-onex/pyproject.toml). To select another release, pass its customer `pyproject.toml` with `--release-config`.

The builder checks both input wheels before staging any files. Market 0.4.324 lacks the four APR nodes, the shared MCP stdio node and their CLI registrations, so the input check stops the build. A later release must supply the node contracts, metadata, form assets and entry points.

### Build and verify

Use Python 3.12 and uv. Run the commands from the repository root. Supply trusted release wheels and verify their published digests first.

```sh
uv run python -m omnimarket.nodes.node_apr_packaging_effect.runtime_build_light "$MARKET_WHEEL" "$CUSTOMER_WHEEL" --out dist
uv run python -m omnimarket.nodes.node_apr_packaging_effect.runtime_check_wheels \
  --full-market "$MARKET_WHEEL" --customer-onex "$CUSTOMER_WHEEL" --slim-apr "$APR_WHEEL"
```

The builder copies the five node subtrees and shared Market files. It generates the package metadata, preserves the customer’s `onex` launcher and retains the upstream targets for `performance-review` and `mcp-stdio`. The offline checker compares the source bytes, entry points, versions, dependencies and compressed sizes before the builder places the wheel in the output directory.

### Render the installer

Use the customer release’s installer JSON and the published SHA-256 of the Market wheel. The renderer verifies the wheel set and digest, then runs the installer renderer from that Market wheel. It keeps the customer’s uv settings and selects the APR package, its version and the `onex` launcher.

```sh
uv run python -m omnimarket.nodes.node_apr_packaging_effect.runtime_render_installer \
  --full-market "$MARKET_WHEEL" --customer-onex "$CUSTOMER_WHEEL" --slim-apr "$APR_WHEEL" \
  --customer-installer-json "$CUSTOMER_INSTALLER_JSON" --full-market-sha256 "$MARKET_SHA256" \
  --out dist/install-apr.sh
ONEX_INSTALL_DRY_RUN=1 bash dist/install-apr.sh
```

Use a separate uv tool directory and launcher directory for APR because both packages expose `onex` and the same Python namespace.

### Tests

Run `uv run pytest tests/nodes/node_apr_packaging_effect`. The tests use synthetic wheels. They exercise release selection, archive verification, installer rendering from the matched wheel, offline installation into a temporary tool directory and preservation of an existing launcher.
