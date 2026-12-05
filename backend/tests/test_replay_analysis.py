"""Comparison and report checks use only explicitly synthetic fixtures."""

import asyncio
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.api.v1.evidence_replay import get_run_analysis, get_run_report
from app.evidence_replay import ExperimentConfig, run_experiment
from app.replay_analysis import ComparisonConfig, analyze_recording, compare_run


def recorded_track():
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return [
        {
            "id": i + 1,
            "icao24": "a1b2c3",
            "source": "synthetic_test_fixture",
            "is_synthetic": True,
            "received_at": (start + timedelta(seconds=10 * i)).isoformat(),
            "latitude": 20 + i * 0.001,
            "longitude": 77 + i * 0.001,
            "altitude_m": 9000.0,
            "velocity_ms": 230.0,
            "heading_deg": 45.0,
            "vertical_rate_ms": 0.0,
            "on_ground": False,
            "data_quality": {
                "observed_fields": [
                    "altitude",
                    "velocity",
                    "heading",
                    "vertical_rate",
                    "on_ground",
                ],
                "missing_fields": [],
            },
        }
        for i in range(12)
    ]


def _run(scenario="position_jump"):
    config = ExperimentConfig(scenario=scenario)
    result = run_experiment(recorded_track(), config)
    return result, config.model_dump()


def test_comparison_uses_existing_rule_and_preserves_saved_result():
    result, config = _run()
    before = copy.deepcopy(result)
    analysis = compare_run(result, config, ComparisonConfig())
    jump = next(x for x in analysis["detectors"] if x["detector"] == "position_jump")
    assert jump["original_flags"] == 0
    assert jump["modified_window_flags"] > 0
    assert jump["detection_delay_seconds"] == 0
    assert result == before
    assert analysis == compare_run(result, config, ComparisonConfig())


def test_threshold_override_changes_rule_outcome_without_changing_track():
    result, config = _run()
    high = ComparisonConfig()
    high.rule_config.max_implied_speed_kmh = 500000
    ordinary = compare_run(result, config, ComparisonConfig())
    permissive = compare_run(result, config, high)

    def flags(report):
        return next(x for x in report["detectors"] if x["detector"] == "position_jump")[
            "modified_window_flags"
        ]

    assert flags(ordinary) > flags(permissive)


def test_temporal_gap_and_turn_anomaly_are_separate_from_spoofing_claims():
    result, config = _run("timestamp_shift")
    analysis = compare_run(result, config, ComparisonConfig(max_gap_seconds=5))
    gap = next(x for x in analysis["detectors"] if x["detector"] == "temporal_gap")
    assert gap["modified_window_flags"] > 0
    assert "ground truth" in analysis["metrics_unavailable"]
    turn = next(x for x in analysis["detectors"] if x["detector"] == "trajectory_turn")
    assert turn["kind"] == "behavior_anomaly"


def test_missing_history_abstains_and_changes_are_labeled():
    result, config = _run("missing_field")
    analysis = compare_run(result, config, ComparisonConfig())
    rolling = next(x for x in analysis["detectors"] if x["detector"] == "rolling_step")
    assert rolling["original"][0]["status"] == "UNAVAILABLE"
    assert analysis["changed_observations"][0]["index"] == 2
    assert "data_quality" in analysis["changed_observations"][0]["fields"]


def test_recording_behavior_flags_only_observed_motion_and_labels_limit():
    rows = recorded_track()
    rows[5]["longitude"] += 1
    report = analyze_recording(rows, ComparisonConfig())
    assert report["icao24"] == "a1b2c3"
    assert report["flag_count"] > 0
    assert report["timeline"][0]["checks"]["trajectory_turn"]["status"] == "UNAVAILABLE"
    assert "not verified spoofing" in report["interpretation"]


def test_rolling_baseline_abstains_after_noncomparable_prior_interval():
    rows = recorded_track()
    rows[2]["received_at"] = rows[1]["received_at"]
    report = analyze_recording(rows, ComparisonConfig())
    assert report["timeline"][4]["checks"]["rolling_step"]["status"] == "UNAVAILABLE"


def test_analysis_and_report_api_return_saved_evidence_without_writes():
    result, config = _run()
    row = SimpleNamespace(
        id=9,
        icao24="a1b2c3",
        source_kind="synthetic_test_fixture",
        configuration=config,
        result=result,
        experiment_hash=result["experiment_hash"],
        input_hash=result["input_hash"],
        created_at=None,
    )
    db = SimpleNamespace(get=AsyncMock(return_value=row))
    analysis = asyncio.run(get_run_analysis(9, 120, 12, 5, 1000, db, None))
    report = asyncio.run(get_run_report(9, db, None))
    assert analysis["experiment_hash"] == report["experiment"]["experiment_hash"]
    assert report["observation_range"]["count"] == 12
    assert report["simulated_changes"]
    assert (
        report["trajectory_comparison"][0]["fields"]["latitude"]["recorded"]
        != report["trajectory_comparison"][0]["fields"]["latitude"]["simulated"]
    )
    assert report["reproducibility"]["endpoint"].endswith("/9/reproduce")
    assert not hasattr(db, "commit")
