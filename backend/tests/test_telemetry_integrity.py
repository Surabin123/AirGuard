"""Synthetic fixtures only; no simulated result is called real-world evidence."""

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.telemetry_integrity import (
    GnssEvidenceRequest,
    GnssSignalEvidence,
    PositionEvidence,
    ReceiverCheckRequest,
    ReceiverRangeEvidence,
    SourceCheckRequest,
    evaluate_gnss_signal_evidence,
    receiver_consistency,
    regional_cooccurrence,
    source_consistency,
)

START = datetime(2026, 9, 1, tzinfo=timezone.utc)


def position(source="feed_a", group="provider_a", latitude=20.0):
    return PositionEvidence(
        icao24="a1b2c3",
        timestamp=START,
        latitude=latitude,
        longitude=77.0,
        altitude_m=10000,
        source_id=source,
        independence_group=group,
        provenance="synthetic test evidence only",
    )


def receiver(receiver_id, group, measured, timestamp=START):
    return ReceiverRangeEvidence(
        receiver_id=receiver_id,
        independence_group=group,
        calibration_reference="synthetic calibration fixture",
        timestamp=timestamp,
        latitude=20.1,
        longitude=77.0,
        altitude_m=0,
        measured_slant_range_km=measured,
        uncertainty_km=1,
    )


def test_receiver_check_abstains_without_two_calibrated_groups():
    result = receiver_consistency(
        ReceiverCheckRequest(
            aircraft=position(), receivers=[receiver("r1", "same", 15)]
        )
    )
    assert result["status"] == "UNAVAILABLE"
    assert result["independent_group_count"] == 1


def test_receiver_check_reports_consistency_and_conflict_from_ranges():
    consistent = receiver_consistency(
        ReceiverCheckRequest(
            aircraft=position(),
            receivers=[receiver("r1", "one", 15), receiver("r2", "two", 15)],
        )
    )
    assert consistent["status"] == "CONSISTENT"
    conflicting = receiver_consistency(
        ReceiverCheckRequest(
            aircraft=position(),
            receivers=[receiver("r1", "one", 15), receiver("r2", "two", 40)],
        )
    )
    assert conflicting["status"] == "CONFLICT"
    assert (
        conflicting["receivers"][1]["residual_km"]
        > conflicting["receivers"][1]["tolerance_km"]
    )


def test_source_check_requires_independence_and_alignment():
    same = source_consistency(
        SourceCheckRequest(observations=[position(), position("feed_b", "provider_a")])
    )
    assert same["status"] == "UNAVAILABLE"
    different = source_consistency(
        SourceCheckRequest(
            observations=[position(), position("feed_b", "provider_b", 21)]
        )
    )
    assert different["status"] == "CONFLICT"
    stale = position("feed_b", "provider_b").model_copy(
        update={"timestamp": START + timedelta(minutes=1)}
    )
    assert (
        source_consistency(SourceCheckRequest(observations=[position(), stale]))[
            "status"
        ]
        == "UNAVAILABLE"
    )


def test_evidence_requires_timezone_aware_timestamps():
    with pytest.raises(
        ValidationError, match="timestamp must include a timezone offset"
    ):
        PositionEvidence(
            icao24="a1b2c3",
            timestamp=datetime(2026, 9, 1),
            latitude=20,
            longitude=77,
            altitude_m=10000,
            source_id="feed_a",
            independence_group="provider_a",
            provenance="test provenance",
        )
    with pytest.raises(
        ValidationError, match="timestamp must include a timezone offset"
    ):
        receiver("r1", "one", 15, timestamp=datetime(2026, 9, 1))


def test_duplicate_sources_and_receivers_cannot_claim_independent_evidence():
    with pytest.raises(ValidationError, match="Each source may appear only once"):
        SourceCheckRequest(
            observations=[
                position("same-source", "group-a"),
                position("SAME-SOURCE", "group-b"),
            ]
        )
    with pytest.raises(ValidationError, match="Each receiver may appear only once"):
        ReceiverCheckRequest(
            aircraft=position(),
            receivers=[
                receiver("same-rx", "group-a", 15),
                receiver("SAME-RX", "group-b", 15),
            ],
        )


def gnss_sensor(sensor_id, group, observed, *, timestamp=START, latitude=20.0):
    return GnssSignalEvidence(
        sensor_id=sensor_id,
        independence_group=group,
        calibration_reference="synthetic calibration reference",
        frequency_band="L1",
        timestamp=timestamp,
        latitude=latitude,
        longitude=77.0,
        observed_cn0_db_hz=observed,
        baseline_cn0_db_hz=45,
        allowed_drop_db=5,
        sample_count=20,
    )


def test_gnss_signal_evaluation_reports_degradation_without_attribution():
    request = GnssEvidenceRequest(
        sensors=[gnss_sensor("s1", "group-a", 44), gnss_sensor("s2", "group-b", 30)]
    )
    result = evaluate_gnss_signal_evidence(request, now=START)
    assert result["status"] == "DEGRADED"
    assert result["measurements"][1]["observed_drop_db"] == 15
    assert "does not establish GNSS interference" in result["interpretation"]


def test_gnss_signal_evaluation_abstains_without_aligned_independent_groups():
    one_group = GnssEvidenceRequest(
        sensors=[gnss_sensor("s1", "group-a", 30), gnss_sensor("s2", "group-a", 30)]
    )
    assert (
        evaluate_gnss_signal_evidence(one_group, now=START)["status"] == "UNAVAILABLE"
    )

    far_apart = GnssEvidenceRequest(
        sensors=[
            gnss_sensor("s1", "group-a", 30),
            gnss_sensor("s2", "group-b", 30, latitude=40),
        ]
    )
    assert (
        evaluate_gnss_signal_evidence(far_apart, now=START)["status"] == "UNAVAILABLE"
    )

    stale = GnssEvidenceRequest(
        sensors=[
            gnss_sensor("s1", "group-a", 30, timestamp=START - timedelta(hours=1)),
            gnss_sensor("s2", "group-b", 30, timestamp=START - timedelta(hours=1)),
        ]
    )
    assert evaluate_gnss_signal_evidence(stale, now=START)["status"] == "UNAVAILABLE"


def test_gnss_sensor_ids_must_be_unique():
    with pytest.raises(ValidationError, match="Each GNSS sensor may appear only once"):
        GnssEvidenceRequest(
            sensors=[
                gnss_sensor("sensor", "group-a", 30),
                gnss_sensor("SENSOR", "group-b", 30),
            ]
        )


def test_regional_cooccurrence_is_not_gnss_attribution():
    rows = [
        {
            "observation_id": 1,
            "icao24": "a1b2c3",
            "timestamp": START,
            "latitude": 20,
            "longitude": 77,
            "rule_flags": {"trajectory_turn": True},
        },
        {
            "observation_id": 2,
            "icao24": "d4e5f6",
            "timestamp": START + timedelta(seconds=10),
            "latitude": 20.01,
            "longitude": 77,
            "rule_flags": {"position_jump": True},
        },
        {
            "observation_id": 3,
            "icao24": "abcdef",
            "timestamp": START,
            "latitude": 40,
            "longitude": 10,
            "rule_flags": {"position_jump": True},
        },
    ]
    result = regional_cooccurrence(rows, radius_km=50)
    assert len(result["events"]) == 1
    assert result["events"][0]["aircraft"] == ["a1b2c3", "d4e5f6"]
    assert result["gnss_interference_status"] == "UNAVAILABLE"
