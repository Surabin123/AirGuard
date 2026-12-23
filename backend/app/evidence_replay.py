"""Deterministic, read-only counterfactual experiments over recorded observations."""

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.detection.autoencoder_core import combine_scores
from app.detection.rules import (
    RuleConfig,
    check_altitude_velocity_mismatch,
    check_impossible_climb_rate,
    check_position_jump,
)

SCENARIO_VERSION = "evidence-replay-v1"


class ExperimentConfig(BaseModel):
    scenario: Literal[
        "gradual_drift",
        "position_jump",
        "replay_segment",
        "timestamp_shift",
        "missing_field",
        "stale_observation",
        "impossible_speed",
        "abnormal_climb_rate",
        "duplicate_icao",
        "normal_control",
    ]
    intensity: float = Field(default=1.0, gt=0, le=20)
    start_index: int = Field(default=2, ge=1)
    duration: int = Field(default=5, ge=1, le=100)
    seed: int = Field(default=42, ge=0, le=2147483647)
    threshold: float = Field(default=0.65, gt=0, le=1)
    missing_field: Literal["altitude", "velocity", "heading", "vertical_rate"] = (
        "velocity"
    )
    rule_config: RuleConfig = Field(default_factory=RuleConfig)

    @model_validator(mode="after")
    def valid_rule_boundaries(self):
        if (
            self.rule_config.max_implied_speed_kmh <= 0
            or self.rule_config.max_vertical_rate_ms <= 0
        ):
            raise ValueError("Rule boundaries must be positive")
        return self


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _quality(row: dict[str, Any]) -> tuple[set[str], set[str]]:
    quality = row.get("data_quality") or {}
    observed = set(quality.get("observed_fields") or [])
    missing = set(quality.get("missing_fields") or [])
    return observed, missing


def _assess(
    rows: list[dict[str, Any]], threshold: float, rules: RuleConfig
) -> list[dict[str, Any]]:
    results = []
    previous = None
    for index, row in enumerate(rows):
        observed, missing = _quality(row)
        checks: dict[str, dict[str, Any]] = {}
        moment = datetime.fromisoformat(row["received_at"])
        if (row.get("data_quality") or {}).get("counterfactual_stale_seconds", 0) > 120:
            for name in (
                "position_jump",
                "climb_rate",
                "alt_vel_mismatch",
                "duplicate_icao",
                "low_signal_confidence",
            ):
                checks[name] = {
                    "status": "UNAVAILABLE",
                    "reason": "Counterfactual observation is stale",
                }
            results.append(
                {
                    "index": index,
                    "observation_id": row.get("id"),
                    "timestamp": row["received_at"],
                    "checks": checks,
                    "risk_index": None,
                    "status": "INSUFFICIENT_EVIDENCE",
                    "coverage": 0.0,
                    "alert": False,
                    "unavailable_layers": [
                        "all rules: stale observation",
                        "ensemble: disabled/unvalidated for live use",
                        "autoencoder: excluded from this reproducible rules comparison",
                        "receiver consistency: no synchronized receiver evidence",
                    ],
                }
            )
            previous = row
            continue
        if previous is None:
            checks["position_jump"] = {
                "status": "UNAVAILABLE",
                "reason": "No previous observation",
            }
        else:
            before = datetime.fromisoformat(previous["received_at"])
            dt = (moment - before).total_seconds()
            if not 0 < dt <= 120:
                checks["position_jump"] = {
                    "status": "UNAVAILABLE",
                    "reason": "Observation interval is nonpositive or exceeds 120 seconds",
                    "interval_seconds": dt,
                }
            else:
                flag, reason, evidence = check_position_jump(
                    row["latitude"],
                    row["longitude"],
                    moment,
                    previous["latitude"],
                    previous["longitude"],
                    before,
                    rules,
                )
                checks["position_jump"] = {
                    "status": "FLAG" if flag else "PASS",
                    "reason": reason,
                    "evidence": evidence,
                }
        if "vertical_rate" in observed and "vertical_rate" not in missing:
            flag, reason, evidence = check_impossible_climb_rate(
                row["vertical_rate_ms"], rules
            )
            checks["climb_rate"] = {
                "status": "FLAG" if flag else "PASS",
                "reason": reason,
                "evidence": evidence,
            }
        else:
            checks["climb_rate"] = {
                "status": "UNAVAILABLE",
                "reason": "Vertical rate missing",
            }
        if {"altitude", "velocity", "on_ground"}.issubset(observed) and not {
            "altitude",
            "velocity",
        }.intersection(missing):
            flag, reason, evidence = check_altitude_velocity_mismatch(
                row["altitude_m"], row["velocity_ms"], row["on_ground"], rules
            )
            checks["alt_vel_mismatch"] = {
                "status": "FLAG" if flag else "PASS",
                "reason": reason,
                "evidence": evidence,
            }
        else:
            checks["alt_vel_mismatch"] = {
                "status": "UNAVAILABLE",
                "reason": "Altitude, velocity or ground state missing",
            }
        checks["duplicate_icao"] = {
            "status": "UNAVAILABLE",
            "reason": "One observation per track timestamp; no independent same-time report",
        }
        checks["low_signal_confidence"] = {
            "status": "UNAVAILABLE",
            "reason": "NIC is absent from the configured OpenSky state vector",
        }
        flags = [
            item["status"] == "FLAG" if item["status"] != "UNAVAILABLE" else None
            for item in checks.values()
        ]
        risk, alert = combine_scores(flags, None, None, None, threshold)
        coverage = sum(flag is not None for flag in flags) / len(flags)
        results.append(
            {
                "index": index,
                "observation_id": row.get("id"),
                "timestamp": row["received_at"],
                "checks": checks,
                "risk_index": risk,
                "status": (
                    "REVIEW_REQUIRED"
                    if alert
                    else (
                        "PARTIALLY_ASSESSED"
                        if risk is not None
                        else "INSUFFICIENT_EVIDENCE"
                    )
                ),
                "coverage": coverage,
                "alert": alert,
                "unavailable_layers": [
                    "ensemble: disabled/unvalidated for live use",
                    "autoencoder: excluded from this reproducible rules comparison",
                    "receiver consistency: no synchronized receiver evidence",
                ],
            }
        )
        previous = row
    return results


def run_experiment(
    source: list[dict[str, Any]], config: ExperimentConfig
) -> dict[str, Any]:
    if len(source) < 3 or config.start_index >= len(source):
        raise ValueError(
            "At least three recorded observations are required and start_index must be within the track"
        )
    original = json.loads(json.dumps(source, default=str))
    modified = json.loads(json.dumps(original))
    end = min(len(modified), config.start_index + config.duration)
    if config.scenario == "replay_segment" and config.start_index < 2:
        raise ValueError("Replay requires at least two preceding observations")
    for i in range(config.start_index, end):
        row = modified[i]
        if config.scenario == "gradual_drift":
            row["latitude"] = max(
                -90,
                min(
                    90,
                    row["latitude"]
                    + 0.002 * config.intensity * (i - config.start_index + 1),
                ),
            )
            row["longitude"] = max(
                -180,
                min(
                    180,
                    row["longitude"]
                    + 0.002 * config.intensity * (i - config.start_index + 1),
                ),
            )
        elif config.scenario == "position_jump":
            row["latitude"] = max(
                -90, min(90, row["latitude"] + 0.5 * config.intensity)
            )
        elif config.scenario == "impossible_speed":
            # Move the reported position far enough in the existing observation
            # interval for the position-jump physics rule to evaluate its speed.
            row["latitude"] = max(
                -90, min(90, row["latitude"] + 5.0 * config.intensity)
            )
        elif config.scenario == "abnormal_climb_rate":
            row["vertical_rate_ms"] = 100.0 * config.intensity
            quality = row.setdefault("data_quality", {})
            observed = set(quality.get("observed_fields", []))
            observed.add("vertical_rate")
            quality["observed_fields"] = sorted(observed)
            quality["missing_fields"] = [
                name
                for name in quality.get("missing_fields", [])
                if name != "vertical_rate"
            ]
        elif config.scenario == "duplicate_icao":
            # This experiment has no synchronized independent report stream.
            # Keep the duplicate detector unavailable instead of fabricating evidence.
            row.setdefault("data_quality", {})[
                "duplicate_icao_simulation_requested"
            ] = True
        elif config.scenario == "replay_segment":
            prior = original[
                max(0, config.start_index - 2 + ((i - config.start_index) % 2))
            ]
            row["latitude"], row["longitude"] = prior["latitude"], prior["longitude"]
        elif config.scenario == "timestamp_shift":
            row["received_at"] = (
                datetime.fromisoformat(row["received_at"])
                - timedelta(seconds=30 * config.intensity)
            ).isoformat()
        elif config.scenario == "stale_observation":
            row.setdefault("data_quality", {})["counterfactual_stale_seconds"] = (
                180 * config.intensity
            )
        elif config.scenario == "missing_field":
            field = config.missing_field
            quality = row.setdefault("data_quality", {})
            quality["observed_fields"] = [
                name for name in quality.get("observed_fields", []) if name != field
            ]
            quality["missing_fields"] = sorted(
                set(quality.get("missing_fields", [])) | {field}
            )
            row[
                {
                    "altitude": "altitude_m",
                    "velocity": "velocity_ms",
                    "heading": "heading_deg",
                    "vertical_rate": "vertical_rate_ms",
                }[field]
            ] = None
        elif config.scenario == "normal_control":
            # Baseline control intentionally leaves telemetry unchanged.
            pass
        row["counterfactual"] = True
    original_results = _assess(original, config.threshold, config.rule_config)
    modified_results = _assess(modified, config.threshold, config.rule_config)
    first = next(
        (
            item["index"]
            for item in modified_results[config.start_index :]
            if item["alert"]
        ),
        None,
    )
    first_timestamp = datetime.fromisoformat(
        original[config.start_index]["received_at"]
    )
    delay = (
        (
            datetime.fromisoformat(original[first]["received_at"]) - first_timestamp
        ).total_seconds()
        if first is not None
        else None
    )
    flagged_original = sum(item["alert"] for item in original_results)
    flagged_modified = sum(
        item["alert"] for item in modified_results[config.start_index : end]
    )
    return {
        "scenario_version": SCENARIO_VERSION,
        "detector_version": "rules-v2",
        "simulated": True,
        "input_hash": _digest(original),
        "config_hash": _digest(config.model_dump()),
        "original": original,
        "modified": modified,
        "original_assessments": original_results,
        "modified_assessments": modified_results,
        "summary": {
            "original_alerts": flagged_original,
            "modified_alerts_in_window": flagged_modified,
            "detection_delay_seconds": delay,
            "attack_window_observations": end - config.start_index,
            "coverage": sum(item["coverage"] for item in modified_results)
            / len(modified_results),
            "abstention_rate": sum(
                item["status"] == "INSUFFICIENT_EVIDENCE" for item in modified_results
            )
            / len(modified_results),
            "precision": None,
            "recall": None,
            "false_positive_rate": None,
            "pr_auc": None,
            "metric_note": "A single controlled track cannot establish population metrics or real-world detection performance.",
        },
        "experiment_hash": _digest(
            {
                "input": original,
                "config": config.model_dump(),
                "version": SCENARIO_VERSION,
                "detector": "rules-v2",
            }
        ),
    }


def evaluate_saved_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Report controlled-scenario behavior without inventing benign ground truth."""
    by_hash = {run["result"]["experiment_hash"]: run for run in runs}
    unique = list(by_hash.values())
    aircraft = {run["icao24"] for run in unique}
    samples: list[tuple[int, bool, bool]] = []
    delays = []
    for run in unique:
        result = run["result"]
        config = run["configuration"]
        start = config["start_index"]
        end = min(len(result["modified"]), start + config["duration"])
        for item in result["original_assessments"]:
            samples.append(
                (0, item["alert"], item["status"] == "INSUFFICIENT_EVIDENCE")
            )
        for item in result["modified_assessments"][start:end]:
            samples.append(
                (1, item["alert"], item["status"] == "INSUFFICIENT_EVIDENCE")
            )
        if result["summary"]["detection_delay_seconds"] is not None:
            delays.append(result["summary"]["detection_delay_seconds"])
    altered = [item for item in samples if item[0] == 1]
    baseline = [item for item in samples if item[0] == 0]
    common = {
        "scope": "controlled synthetic modifications on recorded baselines",
        "run_count": len(unique),
        "aircraft_count": len(aircraft),
        "sample_count": len(samples),
        "abstention_rate": (
            sum(abstain for _, _, abstain in samples) / len(samples)
            if samples
            else None
        ),
        "mean_detection_delay_seconds": sum(delays) / len(delays) if delays else None,
        "controlled_detection_rate": (
            sum(alert and not abstain for _, alert, abstain in altered) / len(altered)
            if altered
            else None
        ),
        "unmodified_flag_rate": (
            sum(alert and not abstain for _, alert, abstain in baseline) / len(baseline)
            if baseline
            else None
        ),
    }
    return {
        **common,
        "precision": None,
        "recall": None,
        "false_positive_rate": None,
        "pr_auc": None,
        "reason": "Unmodified tracks have no independent benign labels. Precision, recall, false-positive rate and PR-AUC are withheld until independently labeled, time/aircraft-separated evaluation data exist.",
    }
