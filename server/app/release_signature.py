"""Ed25519 verification for update manifests."""
from __future__ import annotations

import base64
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

RELEASE_PUBLIC_KEY_B64 = "8PVgIv/vYXOhpv9KcAJl9PrjDCHFv5JppaYVjbmwvpg="


def canonical_bytes(payload: dict[str, Any], *, signature_key: str = "signature") -> bytes:
    unsigned = {key: value for key, value in payload.items() if key != signature_key}
    return json.dumps(
        unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def verify_signed_payload(
    payload: dict[str, Any],
    *,
    signature_key: str = "signature",
    public_key_b64: str = RELEASE_PUBLIC_KEY_B64,
) -> bool:
    signature = str(payload.get(signature_key) or "").strip()
    if not signature:
        return False
    try:
        raw_key = base64.b64decode(public_key_b64, validate=True)
        raw_signature = base64.b64decode(signature, validate=True)
        key = Ed25519PublicKey.from_public_bytes(raw_key)
        key.verify(raw_signature, canonical_bytes(payload, signature_key=signature_key))
        return True
    except (ValueError, InvalidSignature):
        return False
