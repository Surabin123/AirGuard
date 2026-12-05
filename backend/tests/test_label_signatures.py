"""Signature fixtures use a deterministic test key, never a real reviewer key."""

import base64

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.label_signatures import (
    canonical_manifest_bytes,
    verify_external_label_signature,
)
from app.labeled_evaluation import EvaluationRequest


def unsigned_request() -> EvaluationRequest:
    return EvaluationRequest(
        label_origin="independent_external_review",
        dataset_reference="synthetic signature test fixture",
        signer_key_id="test-reviewer-v1",
        labels=[
            {
                "run_id": 1,
                "track": "original",
                "index": 0,
                "anomalous": True,
                "rationale": "synthetic signed-label fixture",
            }
        ],
    )


def test_ed25519_external_label_manifest_signature_verifies():
    private_key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public_key = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    request = unsigned_request()
    signature = base64.b64encode(
        private_key.sign(canonical_manifest_bytes(request))
    ).decode()
    signed = request.model_copy(update={"signature": signature})

    assert (
        verify_external_label_signature(
            signed,
            {
                "test-reviewer-v1": base64.b64encode(public_key).decode(),
            },
        )
        == "test-reviewer-v1"
    )


def test_tampered_manifest_unknown_key_and_missing_signature_are_rejected():
    private_key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public_key = base64.b64encode(
        private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode()
    request = unsigned_request()
    signed = request.model_copy(
        update={
            "signature": base64.b64encode(
                private_key.sign(canonical_manifest_bytes(request))
            ).decode(),
        }
    )
    trusted = {"test-reviewer-v1": public_key}

    tampered = signed.model_copy(
        update={"dataset_reference": "different synthetic dataset"}
    )
    with pytest.raises(ValueError, match="signature is invalid"):
        verify_external_label_signature(tampered, trusted)
    with pytest.raises(ValueError, match="not configured as trusted"):
        verify_external_label_signature(signed, {})
    with pytest.raises(ValueError, match="require signer_key_id and signature"):
        verify_external_label_signature(request, trusted)
