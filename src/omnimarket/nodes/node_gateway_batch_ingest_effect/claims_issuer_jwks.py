# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sign-in issuer's claim verifier: the token a person signed in with names their tenant, as the hosted API reads it.

The issuer's published key set verifies the signature; exact issuer and audience, a bounded lifetime and the overlay's
named tenant claims are required. No tenant is declared anywhere: what the verified token says is the tenant.
"""

from __future__ import annotations

import jwt

from omnimarket.handlers.edge_bearer_jwt_identity import JwksSigningKeyProvider
from omnimarket.models.model_edge_identity_overlay import ModelEdgeIdentityOverlay
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelVerifiedClaims,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelIssuerClaimsOverlay,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_claims import (
    ClaimsRefusedError,
)
from omnimarket.protocols.protocol_signing_key_provider import (
    ProtocolSigningKeyProvider,
    SigningKeyUnavailableError,
)


class IssuerJwksClaims:
    """Verifies a token against the issuer's key set; every refusal is a `ClaimsRefusedError` with a named reason."""

    def __init__(
        self,
        config: ModelIssuerClaimsOverlay,
        keys: ProtocolSigningKeyProvider | None = None,
    ) -> None:
        self._config = config
        self._keys = keys or JwksSigningKeyProvider(
            ModelEdgeIdentityOverlay(
                jwks_url=config.jwks_url,
                issuer=config.issuer,
                audience=config.audience,
                algorithms=config.algorithms,
                tenant_id_claim=config.tenant_id_claim,
                tenant_slug_claim=config.tenant_slug_claim,
                principal_id_claim="sub",
                jwks_cache_seconds=config.jwks_cache_seconds,
                leeway_seconds=config.leeway_seconds,
            )
        )

    def verify(self, token: str) -> ModelVerifiedClaims:
        try:
            jwt.get_unverified_header(token)
            key = self._keys.signing_key_for(token)
        except jwt.PyJWTError:
            raise ClaimsRefusedError("token-malformed") from None
        except SigningKeyUnavailableError:
            raise ClaimsRefusedError("issuer-keys-unavailable") from None
        try:
            claims = jwt.decode(
                token,
                key=key,
                algorithms=list(self._config.algorithms),
                audience=self._config.audience,
                issuer=self._config.issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
                leeway=self._config.leeway_seconds,
            )
        except jwt.ExpiredSignatureError:
            raise ClaimsRefusedError("token-expired") from None
        except jwt.InvalidIssuerError:
            raise ClaimsRefusedError("token-issuer") from None
        except jwt.InvalidAudienceError:
            raise ClaimsRefusedError("token-audience") from None
        except jwt.InvalidSignatureError:
            raise ClaimsRefusedError("token-signature") from None
        except jwt.MissingRequiredClaimError:
            raise ClaimsRefusedError("token-claims-missing") from None
        except jwt.PyJWTError:
            raise ClaimsRefusedError("token-invalid") from None
        exp, iat = claims["exp"], claims["iat"]
        if (
            isinstance(exp, bool)
            or isinstance(iat, bool)
            or not isinstance(exp, int | float)
            or not isinstance(iat, int | float)
        ):
            raise ClaimsRefusedError("token-invalid")
        if not 0 < exp - iat <= self._config.max_lifetime_seconds:
            raise ClaimsRefusedError("token-lifetime")
        tenant_id = claims.get(self._config.tenant_id_claim)
        tenant_slug = claims.get(self._config.tenant_slug_claim)
        if not isinstance(tenant_id, str) or not isinstance(tenant_slug, str):
            raise ClaimsRefusedError("token-claims-missing")
        return ModelVerifiedClaims(
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            subject=str(claims["sub"]),
            issuer=str(claims["iss"]),
            expires_at_epoch=int(exp),
        )


__all__ = ["IssuerJwksClaims"]
