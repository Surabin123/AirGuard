"""Conditional metrics from explicitly synthetic, caller-supplied labels."""

import pytest

from app.labeled_evaluation import EvaluationRequest, evaluate_labeled_runs


def runs(source_kind="signed_recording_export"):
    return {
        1: {
            "icao24": "a1b2c3",
            "source_kind": source_kind,
            "result": {
                "original_assessments": [
                    {"alert": True, "risk_index": 0.9},
                    {"alert": False, "risk_index": 0.1},
                    {"alert": False, "risk_index": None},
                ],
                "modified_assessments": [{"alert": True, "risk_index": 0.8}],
            },
        }
    }


def labels(origin="independent_external_review"):
    return EvaluationRequest(
        label_origin=origin,
        dataset_reference="synthetic independent-review fixture",
        signer_key_id="test-reviewer-v1",
        labels=[
            {
                "run_id": 1,
                "track": "original",
                "index": 0,
                "anomalous": True,
                "rationale": "synthetic positive label",
            },
            {
                "run_id": 1,
                "track": "original",
                "index": 1,
                "anomalous": False,
                "rationale": "synthetic negative label",
            },
            {
                "run_id": 1,
                "track": "original",
                "index": 2,
                "anomalous": False,
                "rationale": "synthetic abstention label",
            },
        ],
    )


def test_conditional_metrics_and_abstention_are_calculated():
    result = evaluate_labeled_runs(labels(), runs())
    assert result["confusion_matrix"] == {"tp": 1, "fp": 0, "tn": 1, "fn": 0}
    assert result["precision"] == result["recall"] == 1
    assert result["false_positive_rate"] == 0
    assert result["abstention_count"] == 1
    assert result["pr_auc"] == 1
    assert "provenance not verified" in result["scope"]


def test_metrics_withheld_without_both_classes():
    request = labels()
    request.labels = request.labels[:1]
    result = evaluate_labeled_runs(request, runs())
    assert result["confusion_matrix"] is None
    assert result["pr_auc"] is None


def test_external_review_rejects_synthetic_demo_and_modified_track():
    with pytest.raises(ValueError, match="persisted non-demo"):
        evaluate_labeled_runs(labels(), runs("synthetic_demo"))
    request = labels()
    request.labels[0].track = "modified"
    with pytest.raises(ValueError, match="persisted non-demo"):
        evaluate_labeled_runs(request, runs())


def test_external_review_rejects_unrecognized_source_kind():
    with pytest.raises(ValueError, match="persisted non-demo"):
        evaluate_labeled_runs(labels(), runs("synthetic_test_fixture"))


def test_signed_external_review_is_reported_as_key_verified_not_ground_truth():
    result = evaluate_labeled_runs(labels(), runs(), signature_verified=True)
    assert result["label_provenance"] == {
        "status": "SIGNATURE_VERIFIED",
        "signer_key_id": "test-reviewer-v1",
    }
    assert "does not prove label accuracy" in result["limitations"][0]


def test_duplicate_label_is_rejected():
    request = labels()
    request.labels.append(request.labels[0])
    with pytest.raises(ValueError, match="Duplicate"):
        evaluate_labeled_runs(request, runs())
