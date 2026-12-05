"""Evidence explanation tests use explicitly synthetic, isolated observations."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.alert_explanation import explain_alert

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)
CONFIG = {
    "max_implied_speed_kmh": 1200.0,
    "duplicate_icao_dist_km": 50.0,
    "max_vertical_rate_ms": 50.0,
    "max_ground_altitude_m": 100.0,
    "max_ground_speed_ms": 77.0,
    "min_flight_speed_ms": 20.0,
    "min_reliable_nic": 7,
    "min_confidence_jump_km": 10.0,
    "max_turn_rate_deg_s": 3.0,
}


def fixture(rule_ids=None, evidence=None, flags=None, config=CONFIG, quality=None):
    state = SimpleNamespace(
        id=11,
        icao24="a1b2c3",
        callsign="TEST",
        source="synthetic_test_fixture",
        is_synthetic=True,
        received_at=NOW,
        latitude=20.0,
        longitude=77.0,
        altitude_m=150.0,
        velocity_ms=90.0,
        vertical_rate_ms=60.0,
        on_ground=True,
        reported_nic=5,
        data_quality=(
            quality
            if quality is not None
            else {
                "observed_fields": [
                    "altitude",
                    "velocity",
                    "vertical_rate",
                    "on_ground",
                ],
                "missing_fields": [],
            }
        ),
    )
    alert = SimpleNamespace(
        id=7,
        icao24=state.icao24,
        aircraft_state_id=state.id,
        rule_flags=rule_ids or [],
        combined_risk_score=0.86,
        reason_text="Synthetic fixture rule result",
        detected_at=NOW + timedelta(seconds=1),
        is_synthetic=True,
        ensemble_score=None,
        autoencoder_score=None,
        shap_explanation={
            "evidence": {
                "rule_config": config,
                "detector_version": "rules-v2",
                "rule_flags": evidence or {},
            }
        },
    )
    assessment = SimpleNamespace(
        id=9,
        detector_version="rules-v2",
        status="REVIEW_REQUIRED",
        signals={"rule_flags": flags or {}},
    )
    return alert, state, assessment


def explain(alert, state, assessment, observations=None):
    return explain_alert(
        alert, state, assessment, observations if observations is not None else [state]
    )


def test_every_supported_rule_reports_saved_observation_and_threshold():
    evidence = {
        "position_jump": {
            "implied_speed_kmh": 1800.0,
            "distance_km": 5.0,
            "time_delta_sec": 10.0,
        },
        "duplicate_icao": {"distance_km": 70.0, "time_delta_sec": 0.5},
        "climb_rate": {"vertical_rate_ms": 60.0, "abs_vertical_rate_ms": 60.0},
        "alt_vel_mismatch": {
            "altitude_m": 150.0,
            "velocity_ms": 90.0,
            "on_ground": True,
        },
        "low_signal_confidence": {"reported_nic": 5, "distance_km": 12.0},
        "trajectory_turn": {"turn_rate_deg_s": 9.0, "threshold_deg_s": 3.0},
    }
    names = list(evidence)
    alert, state, assessment = fixture(
        [f"rule_{name}" for name in names], evidence, {name: True for name in names}
    )
    # AirGuard's persisted altitude/velocity rule ID uses this abbreviation.
    alert.rule_flags[3] = "rule_alt_vel_mismatch"
    result = explain(alert, state, assessment)
    rules = {rule["rule_id"]: rule for rule in result["rules"]}
    assert all(rule["outcome"] == "FLAG" for rule in rules.values())
    assert rules["rule_position_jump"]["measurements"][0]["observed_value"] == 1800.0
    assert rules["rule_position_jump"]["measurements"][0]["value_state"] == "INFERRED"
    assert rules["rule_position_jump"]["measurements"][0]["threshold"] == 1200.0
    assert rules["rule_duplicate_icao"]["measurements"][0]["threshold"] == 50.0
    assert rules["rule_climb_rate"]["measurements"][0]["observed_value"] == 60.0
    assert rules["rule_climb_rate"]["measurements"][0]["threshold"] == 50.0
    assert [m["threshold"] for m in rules["rule_alt_vel_mismatch"]["measurements"]] == [
        100.0,
        77.0,
    ]
    assert [
        m["threshold"] for m in rules["rule_low_signal_confidence"]["measurements"]
    ] == [7, 10.0]
    assert rules["rule_trajectory_turn"]["measurements"][0]["observed_value"] == 9.0
    assert result["provenance"]["observation_reference"] == "aircraft_states:11"


def test_historical_thresholds_remain_unavailable_when_not_persisted():
    alert, state, assessment = fixture(
        ["rule_climb_rate"],
        {"climb_rate": {"abs_vertical_rate_ms": 60.0}},
        {"climb_rate": True},
        config={},
    )
    result = explain(alert, state, assessment)
    climb = next(
        rule for rule in result["rules"] if rule["rule_id"] == "rule_climb_rate"
    )
    assert climb["measurements"][0]["threshold"] is None
    assert any(
        "Historical rule thresholds" in item for item in result["unavailable_evidence"]
    )


def test_missing_field_is_unavailable_not_normal_evidence():
    alert, state, assessment = fixture(
        quality={
            "observed_fields": ["altitude", "on_ground"],
            "missing_fields": ["vertical_rate", "velocity"],
        }
    )
    result = explain(alert, state, assessment)
    assert any(
        "Vertical rate was not observed" in item
        for item in result["unavailable_evidence"]
    )
    assert result["timeline"][0]["vertical_rate_ms"] is None
    assert result["timeline"][0]["velocity_ms"] is None


def test_conflicting_persisted_flags_are_disclosed():
    alert, state, assessment = fixture(
        ["rule_climb_rate"],
        {"climb_rate": {"abs_vertical_rate_ms": 60.0}},
        {"climb_rate": False},
    )
    result = explain(alert, state, assessment)
    assert result["evidence_state"] == "CONFLICTING_EVIDENCE"
    assert any("disagree" in item for item in result["conflicting_evidence"])


def test_flag_conflicting_with_saved_measurement_is_disclosed():
    alert, state, assessment = fixture(
        ["rule_climb_rate"],
        {"climb_rate": {"abs_vertical_rate_ms": 10.0}},
        {"climb_rate": True},
    )
    result = explain(alert, state, assessment)
    climb = next(
        rule for rule in result["rules"] if rule["rule_id"] == "rule_climb_rate"
    )
    assert climb["outcome"] == "CONFLICTING"
    assert result["evidence_state"] == "CONFLICTING_EVIDENCE"


def test_unsupported_alert_and_empty_observations_are_insufficient():
    alert, _, _ = fixture(["unknown_rule"])
    result = explain(alert, None, None, [])
    assert result["evidence_state"] == "INSUFFICIENT_EVIDENCE"
    assert result["timeline"] == []
    assert any(
        "Unsupported alert flag" in item for item in result["unavailable_evidence"]
    )


def test_missing_trigger_observation_keeps_alert_insufficient():
    alert, _, assessment = fixture(
        ["rule_position_jump"],
        {"position_jump": {"implied_speed_kmh": 1800.0}},
        {"position_jump": True},
    )
    result = explain(alert, None, assessment, [])
    assert result["evidence_state"] == "INSUFFICIENT_EVIDENCE"
    assert result["timeline"] == []


def test_timeline_is_chronological_and_does_not_mutate_inputs():
    alert, state, assessment = fixture(
        ["rule_climb_rate"],
        {"climb_rate": {"abs_vertical_rate_ms": 60.0}},
        {"climb_rate": True},
    )
    older = SimpleNamespace(**vars(state))
    older.id = 10
    older.received_at = NOW - timedelta(seconds=10)
    original_quality = dict(state.data_quality)
    result = explain(alert, state, assessment, [state, older])
    assert [row["id"] for row in result["timeline"]] == [10, 11]
    assert state.data_quality == original_quality
    assert alert.rule_flags == ["rule_climb_rate"]
