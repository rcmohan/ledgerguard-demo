"""Signed JWTs (ES256) for two different things:

* approval grants, signed by the approval service (a Cloud KMS key in the cloud,
  a local key file in development) and verified by the payments tool;
* user tokens, a STAND-IN for the delegated OAuth token of Phase 4, issued by
  the demo UI.

Each uses its own key and `typ`, so one can never be accepted as the other.

Keys come from the environment, with prefix GRANT or USER_TOKEN:
  <P>_KMS_KEY_VERSION   Cloud KMS asymmetric key version (EC P-256, SHA-256)
  <P>_PRIVATE_KEY_FILE  PEM file (signers)
  <P>_PUBLIC_KEY_FILE   PEM file (verifiers)
  <P>_PUBLIC_KEY_B64    base64 of the PEM (verifiers on Cloud Run)
"""

import base64
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

ALGORITHM = "ES256"

GRANT_TYPE = "grant+jwt"
GRANT_ISSUER = "https://approvals.example.com"
GRANT_AUDIENCE = "https://payments.example.com"

USER_TYPE = "user+jwt"
USER_ISSUER = "https://idp.example.com"
USER_AUDIENCE = "ledgerguard"


class TokenError(Exception):
    """The token cannot be trusted."""


def ensure_keypair(directory: Path, name: str) -> tuple[Path, Path]:
    """Create <name>.pem and <name>.pub for local development if missing."""
    private_path, public_path = directory / f"{name}.pem", directory / f"{name}.pub"
    if not (private_path.exists() and public_path.exists()):
        directory.mkdir(parents=True, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        private_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        public_path.write_bytes(
            key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
    return private_path, public_path


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class LocalSigner:
    def __init__(self, private_pem: bytes) -> None:
        self._key = serialization.load_pem_private_key(private_pem, password=None)

    def sign(self, claims: dict[str, Any], token_type: str) -> str:
        return jwt.encode(claims, self._key, algorithm=ALGORITHM, headers={"typ": token_type})


class KmsSigner:
    """Signs with a key that never leaves Cloud KMS."""

    def __init__(self, key_version: str, client: Any = None) -> None:
        if client is None:
            from google.cloud import kms

            client = kms.KeyManagementServiceClient()
        self._client, self._key_version = client, key_version

    def sign(self, claims: dict[str, Any], token_type: str) -> str:
        header = {"alg": ALGORITHM, "typ": token_type}
        signing_input = ".".join(
            _b64(json.dumps(part, separators=(",", ":")).encode()) for part in (header, claims)
        )
        response = self._client.asymmetric_sign(
            request={
                "name": self._key_version,
                "digest": {"sha256": hashlib.sha256(signing_input.encode()).digest()},
            }
        )
        # KMS returns a DER signature; JWS wants the two integers side by side.
        r, s = decode_dss_signature(response.signature)
        return f"{signing_input}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def signer_from_env(prefix: str) -> LocalSigner | KmsSigner:
    if version := os.environ.get(f"{prefix}_KMS_KEY_VERSION"):
        return _kms_signer(version)
    if path := os.environ.get(f"{prefix}_PRIVATE_KEY_FILE"):
        return LocalSigner(Path(path).read_bytes())
    raise RuntimeError(f"set {prefix}_PRIVATE_KEY_FILE or {prefix}_KMS_KEY_VERSION")


@lru_cache(maxsize=4)
def _kms_signer(version: str) -> KmsSigner:
    return KmsSigner(version)


@lru_cache(maxsize=4)
def _kms_public_key(version: str) -> bytes:
    from google.cloud import kms

    client = kms.KeyManagementServiceClient()
    return client.get_public_key(request={"name": version}).pem.encode()


def public_key_from_env(prefix: str) -> bytes:
    if encoded := os.environ.get(f"{prefix}_PUBLIC_KEY_B64"):
        return base64.b64decode(encoded)
    if path := os.environ.get(f"{prefix}_PUBLIC_KEY_FILE"):
        return Path(path).read_bytes()
    if version := os.environ.get(f"{prefix}_KMS_KEY_VERSION"):
        return _kms_public_key(version)
    raise RuntimeError(f"no public key configured for {prefix}")


def verify(
    token: str, public_pem: bytes, *, token_type: str, issuer: str, audience: str
) -> dict[str, Any]:
    """Check signature, type, issuer and audience, and that required claims exist.

    Expiry is NOT checked here: callers compare `exp` themselves so that an
    expired grant can be reported as expired rather than as invalid.
    """
    try:
        if jwt.get_unverified_header(token).get("typ") != token_type:
            raise TokenError("wrong token type")
        claims = jwt.decode(
            token,
            public_pem,
            algorithms=[ALGORITHM],
            issuer=issuer,
            audience=audience,
            options={"verify_exp": False, "require": ["iss", "aud", "sub", "iat", "exp", "jti"]},
        )
    except jwt.PyJWTError as error:
        raise TokenError(str(error)) from error
    if not isinstance(claims.get("exp"), int):
        raise TokenError("exp must be an integer")
    return claims
