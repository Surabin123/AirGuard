"""Signature verification for externally reviewed label manifests."""

import base64
import binascii
import json
from typing import Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.labeled_evaluation import EvaluationRequest


def canonical_manifest_bytes(request: EvaluationRequest) -> bytes:
    """Return the deterministic UTF-8 bytes reviewers sign before submission."""
    manifest = request.model_dump(mode="json", exclude={"signature"})
    return json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def verify_external_label_signature(
    request: EvaluationRequest, configured_keys: Mapping[str, str]
) -> str:
    """Verify a configured Ed25519 reviewer signature and return the key ID."""
    if request.label_origin != "independent_external_review":
        raise ValueError("Only external-review manifests require reviewer signatures")
    if not request.signer_key_id or not request.signature:
        raise ValueError("External-review labels require signer_key_id and signature")
    encoded_key = configured_keys.get(request.signer_key_id)
    if not encoded_key:
        raise ValueError("Reviewer key ID is not configured as trusted")
    try:
        public_key_bytes = base64.b64decode(encoded_key, validate=True)
        signature_bytes = base64.b64decode(request.signature, validate=True)
        public_key = Ed25519PublicKey.from_public_bytes(public_key_bytes)
        public_key.verify(signature_bytes, canonical_manifest_bytes(request))
    except (binascii.Error, ValueError, InvalidSignature) as exc:
        raise ValueError("External-review manifest signature is invalid") from exc
    return request.signer_key_id
