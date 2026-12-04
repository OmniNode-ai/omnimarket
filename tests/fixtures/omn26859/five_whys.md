# Five whys: own-key delegation ended byok-model-unresolved on dev

1. Why did the house tenant's own-key delegation fail? The effect refused before any transport because the request carried the marker byok-model-unresolved instead of a model.
   Reading: delegation_events, correlation 01af0ac9-f54c-4f72-8bf2-f6ce570e267d (12:07:02Z): terminal_ok=f, terminal_failure_cause=provider_error, model_name=byok-model-unresolved, error BYOK_MODEL_NOT_CHOSEN; and live recurrence correlation 319932d1-7bc7-4769-9821-d72042535e47 (15:52:16Z), same marker, house tenant 820272f9-4aaf-5add-a2df-0af942852ab2.

2. Why was the marker in the request? The route is composed on the calling host from its local credential store, and the composer writes the marker when the store's resolved key has no model.
   Reading: _registered_byok_route in src/omnimarket/handlers/routing/local_byok_route.py sets model_id = resolve_local_byok_credential_model(...) or BYOK_MODEL_UNRESOLVED; docker logs of the dev runtime hold no line for the 15:52:16Z run, so the runtime did not compose it.

3. Why did the store resolve a key with no model? The reader took the newest registration, and the newest openrouter row on h201 was a model-less fixture key.
   Reading: ~/.omninode/delegation/delegation.sqlite table local_inference_credentials on h201: 8 rows cred_cli-run-a_openrouter_* (model NULL, registered 2026-11-27 01:06 to 05:42) newer than cred_localinstall_openrouter_89883d7530c24f3c880e8c2135922427 (model nvidia/nemotron-3-ultra-550b-a55b:free, 2026-10-23 08:44:00); ORDER BY registered_at DESC LIMIT 1.

4. Why were fixture rows registered in the install's own store? onex secret register-tenant-key for the dev check tenant cli-run-a folds the minted ref into the local store of the host that ran it, and nothing kept a row minted for another tenant from outranking the install's own key.
   Reading: the cred_cli-run-a_ prefix of those eight refs against the cred_localinstall_ prefix of the install ref; the regression tests in tests/unit/inference/test_omn26859_fixture_key_never_shadows_install_key.py fail on the base ordering and pass with LOCAL_INSTALL_FIRST_ORDER.

5. Why could the install key not answer once it was chosen? Its slot in the dev secret store, the one the credential ref names, was empty, and a tenant-overlay ref never falls back to another key.
   Reading: before the slot was filled, resolving secret://onex/tenant/cred_localinstall_openrouter_89883d7530c24f3c880e8c2135922427 on the dev secret store answered not_found, and run a0af950d-963b-4fbe-834e-d73286a0a151 ended credential_absent for that ref; after it was filled the same command, run bb29c9ee-ae4b-4954-9aef-596a6e79f772, completed naming nvidia/nemotron-3-ultra-550b-a55b:free.
