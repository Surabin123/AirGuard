"""Conditional evaluation against caller-supplied labels on saved Replay runs."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class ObservationLabel(BaseModel):
    run_id: int = Field(gt=0)
    track: Literal["original", "modified"]
    index: int = Field(ge=0)
    anomalous: bool
    rationale: str = Field(min_length=8, max_length=1000)


class EvaluationRequest(BaseModel):
    label_origin: Literal["controlled_synthetic", "independent_external_review"]
    dataset_reference: str = Field(min_length=8, max_length=500)
    labels: list[ObservationLabel] = Field(min_length=1, max_length=10000)
    signer_key_id: str | None = Field(default=None, min_length=1, max_length=100)
    signature: str | None = Field(default=None, min_length=80, max_length=128)


def evaluate_labeled_runs(
    request: EvaluationRequest,
    runs: dict[int, dict[str, Any]],
    *,
    signature_verified: bool = False,
) -> dict[str, Any]:
    seen = set()
    assessed = []
    for label in request.labels:
        key = (label.run_id, label.track, label.index)
        if key in seen:
            raise ValueError(
                "Duplicate label for the same run, track and observation index"
            )
        seen.add(key)
        run = runs.get(label.run_id)
        if run is None:
            raise ValueError(f"Saved run {label.run_id} is unavailable")
        if request.label_origin == "independent_external_review" and (
            label.track != "original"
            or run["source_kind"]
            not in {"persisted_real_feed", "signed_recording_export"}
        ):
            raise ValueError(
                "External-review evaluation requires original persisted non-demo feed observations"
            )
        items = run["result"][f"{label.track}_assessments"]
        if label.index >= len(items):
            raise ValueError("Label observation index is outside the saved track")
        item = items[label.index]
        assessed.append(
            {
                "run_id": label.run_id,
                "icao24": run["icao24"],
                "track": label.track,
                "index": label.index,
                "label_anomalous": label.anomalous,
                "alert": item["alert"],
                "risk_index": item["risk_index"],
                "abstained": item["risk_index"] is None,
                "rationale": label.rationale,
            }
        )
    usable = [item for item in assessed if not item["abstained"]]
    positives = [item for item in usable if item["label_anomalous"]]
    negatives = [item for item in usable if not item["label_anomalous"]]
    tp = sum(item["alert"] for item in positives)
    fn = len(positives) - tp
    fp = sum(item["alert"] for item in negatives)
    tn = len(negatives) - fp
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    fpr = fp / (fp + tn) if fp + tn else None
    pr_auc = None
    if (
        positives
        and negatives
        and all(item["risk_index"] is not None for item in usable)
    ):
        ranked = sorted(usable, key=lambda item: item["risk_index"], reverse=True)
        area, previous_recall, previous_precision = 0.0, 0.0, 1.0
        selected = 0
        while selected < len(ranked):
            score = ranked[selected]["risk_index"]
            while selected < len(ranked) and ranked[selected]["risk_index"] == score:
                selected += 1
            prefix = ranked[:selected]
            current_recall = sum(item["label_anomalous"] for item in prefix) / len(
                positives
            )
            current_precision = sum(item["label_anomalous"] for item in prefix) / len(
                prefix
            )
            area += (
                (current_recall - previous_recall)
                * (current_precision + previous_precision)
                / 2
            )
            previous_recall, previous_precision = current_recall, current_precision
        pr_auc = area
    verified_external = (
        request.label_origin == "independent_external_review" and signature_verified
    )
    scope = (
        "signature-verified external-review labels; signer key is operator-configured"
        if verified_external
        else (
            "caller-supplied controlled labels"
            if request.label_origin == "controlled_synthetic"
            else "caller-supplied external-review labels; provenance not verified"
        )
    )
    return {
        "scope": scope,
        "label_provenance": {
            "status": (
                "SIGNATURE_VERIFIED"
                if verified_external
                else (
                    "UNVERIFIED"
                    if request.label_origin == "independent_external_review"
                    else "CONTROLLED_SYNTHETIC"
                )
            ),
            "signer_key_id": request.signer_key_id if verified_external else None,
        },
        "dataset_reference": request.dataset_reference,
        "label_origin": request.label_origin,
        "detector": "saved Evidence Replay rules assessment",
        "sample_count": len(assessed),
        "usable_count": len(usable),
        "abstention_count": len(assessed) - len(usable),
        "aircraft_count": len({item["icao24"] for item in assessed}),
        "confusion_matrix": (
            {"tp": tp, "fp": fp, "tn": tn, "fn": fn}
            if positives and negatives
            else None
        ),
        "precision": precision if positives and negatives else None,
        "recall": recall if positives and negatives else None,
        "false_positive_rate": fpr if positives and negatives else None,
        "pr_auc": pr_auc,
        "samples": assessed,
        "limitations": [
            "A valid signature proves only that the configured key signed this manifest; it does not prove label accuracy, reviewer independence, or scientific ground truth.",
            "Repeated aircraft or related trajectories can bias metrics; no model generalization or trained-ML performance is established.",
            "No real-world spoofing detection claim follows from this evaluation.",
        ],
    }
