"""Read-only detector comparison on recorded and counterfactual tracks.

These are controlled scenario outcomes, not estimates of real-world accuracy.
"""

from datetime import datetime
from statistics import median
from typing import Any

from pydantic import BaseModel, Field

from app.detection.rules import RuleConfig, check_trajectory_turn, haversine_distance
from app.evidence_replay import _assess


class ComparisonConfig(BaseModel):
    max_gap_seconds: float = Field(120, gt=0, le=3600)
    max_turn_rate_deg_s: float = Field(3, gt=0, le=180)
    max_step_multiple: float = Field(5, gt=1, le=100)
    min_step_km: float = Field(0.2, ge=0, le=100)
    rule_config: RuleConfig = Field(default_factory=RuleConfig)


def _distance(a: dict[str, Any], b: dict[str, Any]) -> float:
    return haversine_distance(
        a["latitude"], a["longitude"], b["latitude"], b["longitude"]
    )


def _extra(
    rows: list[dict[str, Any]], config: ComparisonConfig
) -> list[dict[str, Any]]:
    out = []
    for i, row in enumerate(rows):
        checks: dict[str, dict[str, Any]] = {}
        if i == 0:
            for name in ("temporal_gap", "rolling_step", "trajectory_turn"):
                checks[name] = {
                    "status": "UNAVAILABLE",
                    "reason": "Insufficient preceding observations",
                }
            out.append(checks)
            continue
        before = rows[i - 1]
        dt = (
            datetime.fromisoformat(row["received_at"])
            - datetime.fromisoformat(before["received_at"])
        ).total_seconds()
        checks["temporal_gap"] = {
            "status": "FLAG" if dt <= 0 or dt > config.max_gap_seconds else "PASS",
            "reason": (
                "Nonpositive or unusually long observation interval"
                if dt <= 0 or dt > config.max_gap_seconds
                else "Interval within configured bound"
            ),
            "evidence": {
                "interval_seconds": dt,
                "threshold_seconds": config.max_gap_seconds,
            },
        }
        if dt <= 0 or dt > config.max_gap_seconds:
            for name in ("rolling_step", "trajectory_turn"):
                checks[name] = {
                    "status": "UNAVAILABLE",
                    "reason": "Adjacent timestamps are not comparable",
                }
            out.append(checks)
            continue
        prior_intervals = (
            [
                (
                    datetime.fromisoformat(rows[j]["received_at"])
                    - datetime.fromisoformat(rows[j - 1]["received_at"])
                ).total_seconds()
                for j in range(i - 3, i)
            ]
            if i >= 4
            else []
        )
        if i >= 4 and all(
            0 < interval <= config.max_gap_seconds for interval in prior_intervals
        ):
            prior = [_distance(rows[j - 1], rows[j]) for j in range(i - 3, i)]
            reference = max(config.min_step_km, median(prior))
            current = _distance(before, row)
            limit = reference * config.max_step_multiple
            checks["rolling_step"] = {
                "status": "FLAG" if current > limit else "PASS",
                "reason": "Current displacement compared with median of three preceding steps",
                "evidence": {
                    "distance_km": current,
                    "reference_km": reference,
                    "threshold_km": limit,
                    "step_multiple": config.max_step_multiple,
                },
            }
        else:
            checks["rolling_step"] = {
                "status": "UNAVAILABLE",
                "reason": "Requires three preceding comparable displacement steps",
            }
        turn_rules = config.rule_config.model_copy(
            update={
                "max_turn_rate_deg_s": config.max_turn_rate_deg_s,
                "min_turn_step_km": config.min_step_km,
            }
        )
        flagged, reason, evidence = check_trajectory_turn(
            rows[i - 2] if i >= 2 else None, before, row, turn_rules
        )
        checks["trajectory_turn"] = {
            "status": (
                "UNAVAILABLE" if flagged is None else "FLAG" if flagged else "PASS"
            ),
            "reason": reason
            or "Turn rate within configured boundary; behavior anomaly only",
            "evidence": evidence,
        }
        out.append(checks)
    return out


def analyze_recording(
    rows: list[dict[str, Any]], config: ComparisonConfig
) -> dict[str, Any]:
    """Assess observed behavior only; flags are investigation prompts."""
    checks = _extra(rows, config)
    return {
        "scope": "persisted recorded observations",
        "icao24": rows[0]["icao24"] if rows else None,
        "observation_count": len(rows),
        "config": config.model_dump(),
        "timeline": [
            {
                "index": i,
                "observation_id": row.get("id"),
                "timestamp": row["received_at"],
                "checks": checks[i],
            }
            for i, row in enumerate(rows)
        ],
        "flag_count": sum(
            check["status"] == "FLAG" for item in checks for check in item.values()
        ),
        "interpretation": "A flag describes anomalous observed behavior, not verified spoofing or hostile intent.",
    }


def compare_run(
    result: dict[str, Any], configuration: dict[str, Any], config: ComparisonConfig
) -> dict[str, Any]:
    """Compare saved experiment tracks without writing to aircraft or alert tables."""
    original, modified = result["original"], result["modified"]
    if len(original) != len(modified):
        raise ValueError("Experiment tracks have different lengths")
    rule_original = _assess(original, 0.65, config.rule_config)
    rule_modified = _assess(modified, 0.65, config.rule_config)
    extra_original, extra_modified = _extra(original, config), _extra(modified, config)
    detectors = [
        "position_jump",
        "climb_rate",
        "alt_vel_mismatch",
        "temporal_gap",
        "rolling_step",
        "trajectory_turn",
    ]
    start = int(configuration["start_index"])
    end = min(len(modified), start + int(configuration["duration"]))
    comparisons = []
    for name in detectors:
        source = (
            (rule_original, rule_modified)
            if name in {"position_jump", "climb_rate", "alt_vel_mismatch"}
            else (extra_original, extra_modified)
        )
        left = (
            [item["checks"][name] for item in source[0]]
            if source[0] is rule_original
            else [item[name] for item in source[0]]
        )
        right = (
            [item["checks"][name] for item in source[1]]
            if source[1] is rule_modified
            else [item[name] for item in source[1]]
        )
        first = next(
            (i for i in range(start, end) if right[i]["status"] == "FLAG"), None
        )
        delay = (
            (
                datetime.fromisoformat(original[first]["received_at"])
                - datetime.fromisoformat(original[start]["received_at"])
            ).total_seconds()
            if first is not None
            else None
        )
        comparisons.append(
            {
                "detector": name,
                "kind": (
                    "existing_rule"
                    if name in {"position_jump", "climb_rate", "alt_vel_mismatch"}
                    else "behavior_anomaly" if name == "trajectory_turn" else "baseline"
                ),
                "original": left,
                "modified": right,
                "original_flags": sum(x["status"] == "FLAG" for x in left),
                "modified_window_flags": sum(
                    x["status"] == "FLAG" for x in right[start:end]
                ),
                "first_modified_flag_index": first,
                "detection_delay_seconds": delay,
                "unavailable_in_window": sum(
                    x["status"] == "UNAVAILABLE" for x in right[start:end]
                ),
            }
        )
    changes = []
    for i, (before, after) in enumerate(zip(original, modified)):
        fields = [
            key
            for key in sorted(set(before) | set(after))
            if before.get(key) != after.get(key)
        ]
        if fields:
            changes.append(
                {"index": i, "timestamp": before["received_at"], "fields": fields}
            )
    return {
        "scope": "recorded observations with explicitly simulated modifications",
        "scenario": configuration["scenario"],
        "config": config.model_dump(),
        "experiment_hash": result["experiment_hash"],
        "observation_count": len(original),
        "modified_window": {"start": start, "end_exclusive": end},
        "detectors": comparisons,
        "changed_observations": changes,
        "metrics_unavailable": "No independent benign or attack ground truth; precision, recall, false-positive rate and real-world detection performance are unavailable.",
    }
